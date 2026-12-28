"""本地工具注册表与执行入口。

Function Calling 的本质：模型不会替你运行 Python 函数，它只返回「想调哪个工具 + 参数
JSON」，真正校验和执行的是后端。所以这里把「给模型的工具定义」和「真实执行函数」收在
同一个注册表里，便于单独测试。

执行入口统一做五件事：
1. 未知工具、参数非法、超时、运行时异常都转成模型可读的文本，而不是让整条 SSE 流中断；
2. 按注册时的 timeout_ms 做单工具超时，避免一个慢工具拖死整轮对话；
3. 记录耗时与成功状态，交给 service 写进 AgentRun；
4. 身份信息只从后端传入的 ctx 拿，模型只填业务参数，不能指定 user_id；
5. 同步工具（查库、读文件等阻塞 I/O）统一丢进线程池执行，避免拖住整个事件循环。

工具函数都是同步的查库/本地计算，由 execute_tool 调用 asyncio.to_thread，
从而不阻塞其他会话；未来若加入 async 工具，execute_tool 也会直接 await。
"""

import asyncio
import inspect
import logging
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel, Field, ValidationError

from core.config import settings
from modules.agent import course_bridge, mastery
from modules.agent.schemas import AgentContext, ToolInfo, ToolSideEffect

logger = logging.getLogger(__name__)

# 单次工具输出上限：避免把大段资料一次性塞进模型上下文或 SSE 审计记录。
_MAX_TOOL_OUTPUT_CHARS = 4_000


def _redact(text: str) -> str:
    """脱敏后写入审计记录，避免异常信息携带密钥、token 或查询参数。"""
    text = re.sub(r"sk-[A-Za-z0-9_-]{8,}", "sk-***", text)
    return re.sub(r"(?i)(api[_-]?key|token|secret)=([^&\s]+)", r"\1=***", text)


@dataclass(frozen=True)
class RegisteredTool:
    """注册表里的一项：参数模型、执行函数、超时与副作用等级。"""

    args_model: type[BaseModel]
    func: Callable
    timeout_ms: int
    side_effect: ToolSideEffect


class ToolUserError(Exception):
    """用户输入/参数不合法（非系统故障）。

    工具抛这个异常时，execute_tool 会把它转成 ok=True、status="warning" 的友好文本：
    对话照常继续，但审计里能区分「用户给错了参数」和「工具真的坏了」。
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.friendly_message = message


@dataclass(frozen=True)
class ToolResult:
    """工具执行结果：content 交给模型，其余字段用于运行留痕。"""

    name: str
    ok: bool
    content: str
    duration_ms: int
    error: str | None = None
    truncated: bool = False
    # ok=正常 / warning=用户输入错误降级（ok=True）/ error=系统故障（ok=False）。
    status: str = "ok"


# 工具注册表：函数名 -> RegisteredTool；TOOL_SCHEMAS 是交给模型的 JSON Schema 清单，
# TOOL_INFOS 是给管理页展示的工具元信息。三者由 register_tool 同步维护。
TOOL_REGISTRY: dict[str, RegisteredTool] = {}
TOOL_SCHEMAS: list[dict] = []
TOOL_INFOS: list[ToolInfo] = []


# ── 轻量意图闸：纯社交 / 闲聊输入不挂工具，从源头避免模型过度检索 ──
# 保守策略：只挡明确不需要工具的短句与闲聊，其余一律保留全部工具，避免误伤课程问题。
_NO_TOOL_EXACT = {
    "你好", "您好", "嗨", "哈喽", "hi", "hello", "hey", "在吗", "在么",
    "早上好", "上午好", "中午好", "下午好", "晚上好", "早",
    "谢谢", "感谢", "多谢", "辛苦了", "再见", "拜拜", "bye",
    "好的", "好", "嗯", "嗯嗯", "哦", "哦哦", "知道了", "明白", "收到",
    "是的", "对", "ok", "yes", "?", "？", "!", "！", "...", "。",
}
_NO_TOOL_PATTERNS = (
    re.compile(r"^(你好|您好|嗨|哈喽|hi|hello|hey)[呀啊呢哦啦\s，,。！!？?]*$", re.IGNORECASE),
    re.compile(r"^(谢谢|感谢|多谢|辛苦了|再见|拜拜|bye)[呀啊呢哦啦老师\s，,。！!？?]*$", re.IGNORECASE),
    re.compile(r"^(好的|嗯|哦|知道了|明白|收到|是的|对|ok)[呀啊呢哦啦\s，,。！!？?]*$", re.IGNORECASE),
    re.compile(r"^[\s\W_]+$"),
    re.compile(r"(讲个|来个|说个)(笑话|段子|脑筋急转弯|故事)"),
    re.compile(r"(今天|明天|这周|周末).{0,6}(天气|气温|下雨|温度)"),
    re.compile(r"^(你是谁|你叫什么|你能做什么|介绍一下你自己|你是什么模型)[呀啊呢哦啦\s，,。！!？?]*$"),
    re.compile(r"(聊聊天|闲聊|随便聊聊|陪我聊)"),
    re.compile(r"(帮我|给我).{0,8}(写|生成).{0,8}(请假条|辞职信|邮件|朋友圈|简历|作文|文案)"),
)


def needs_tools(user_text: str) -> bool:
    """判断本轮输入是否可能需要工具；只拦截明确无需工具的社交 / 闲聊。"""
    text = (user_text or "").strip()
    if not text or text.lower() in _NO_TOOL_EXACT:
        return False
    return not any(pattern.search(text) for pattern in _NO_TOOL_PATTERNS)


def tools_for_input(user_text: str) -> list[dict]:
    """本轮下发给模型的工具清单；闲聊 / 问候返回空列表。"""
    return TOOL_SCHEMAS if needs_tools(user_text) else []


def register_tool(
    args_model: type[BaseModel],
    *,
    side_effect: ToolSideEffect = "read",
    timeout_ms: int = 5_000,
) -> Callable[[Callable], Callable]:
    """把函数注册为可供模型调用的工具，并把参数模型转成 JSON Schema。

    - 函数名即工具名，必须唯一；重名直接报错，避免线上悄悄覆盖旧工具；
    - docstring 即工具描述，必须写清楚「什么时候调用」，否则模型容易乱调；
    - strict=True 要求参数模型没有可选字段，所有字段都要在 required 里。
    """

    def decorator(func: Callable) -> Callable:
        name = func.__name__
        if name in TOOL_REGISTRY:
            raise ValueError(f"工具 {name!r} 重复注册")

        description = (inspect.getdoc(func) or "").strip()
        if not description:
            raise ValueError(f"工具 {name!r} 缺少 docstring 描述")

        # strict=True 要求所有字段都出现在 required 中；这里在注册期就挡住可选字段，
        # 避免上线后供应商拒绝 schema 才发现问题。
        optional_fields = [
            field_name
            for field_name, model_field in args_model.model_fields.items()
            if not model_field.is_required()
        ]
        if optional_fields:
            raise ValueError(
                f"工具 {name!r} 的 strict 参数模型不允许可选字段：{', '.join(optional_fields)}"
            )

        schema = args_model.model_json_schema()
        schema["additionalProperties"] = False

        TOOL_REGISTRY[name] = RegisteredTool(
            args_model=args_model,
            func=func,
            timeout_ms=timeout_ms,
            side_effect=side_effect,
        )
        TOOL_SCHEMAS.append(
            {
                "type": "function",
                "name": name,
                "description": description,
                "parameters": schema,
                "strict": True,
            }
        )
        TOOL_INFOS.append(
            ToolInfo(
                name=name,
                description=description.splitlines()[0],
                side_effect=side_effect,
                timeout_ms=timeout_ms,
            )
        )
        return func

    return decorator


def _failure(
    name: str, started: float, reason: str, *, error: str | None = None
) -> ToolResult:
    """构造一条「失败但可继续对话」的工具结果。"""
    content = (
        f"工具调用失败（{name}）：{reason}。"
        "请基于已有信息继续引导学生，必要时说明这部分资料暂时不可用；"
        "不要向学生暴露内部错误、堆栈或工具实现细节。"
    )
    return ToolResult(
        name=name,
        ok=False,
        content=content,
        duration_ms=int((time.perf_counter() - started) * 1000),
        error=error or reason,
        status="error",
    )


def _side_effect_allowed(side_effect: ToolSideEffect) -> bool:
    """只读工具自动执行；有副作用的工具默认拒绝，需显式配置后才放行。"""
    if side_effect == "read":
        return True
    if side_effect == "external":
        return settings.agent_allow_external_tools
    if side_effect == "paid":
        return settings.agent_allow_paid_tools
    return False


async def execute_tool(name: str, raw_args: str, ctx: AgentContext) -> ToolResult:
    """按名称查注册表，校验参数后执行，所有失败都转成模型可读文本。"""
    started = time.perf_counter()
    tool = TOOL_REGISTRY.get(name)
    if tool is None:
        logger.warning("模型请求了未注册的工具：%s", name)
        return _failure(name, started, "工具不存在或未注册")

    if not _side_effect_allowed(tool.side_effect):
        logger.warning("工具 %s 副作用等级 %s 未获放行", name, tool.side_effect)
        return _failure(name, started, f"工具需要审批或配置未启用（{tool.side_effect}）")

    try:
        args = tool.args_model.model_validate_json(raw_args or "{}")
    except ValidationError as exc:
        logger.warning("工具 %s 参数校验失败：%s", name, exc)
        return _failure(name, started, "参数不合法")

    try:
        async with asyncio.timeout(tool.timeout_ms / 1000):
            # 同步工具（查库 / 读文件）丢线程池，不阻塞事件循环；async 工具直接 await。
            if inspect.iscoroutinefunction(tool.func):
                output = await tool.func(ctx, args)
            else:
                output = await asyncio.to_thread(tool.func, ctx, args)
    except ToolUserError as exc:
        # 用户输入错误：对话照常继续，但状态标 warning，审计可与真实故障区分。
        return ToolResult(
            name=name,
            ok=True,
            content=exc.friendly_message,
            duration_ms=int((time.perf_counter() - started) * 1000),
            status="warning",
        )
    except TimeoutError:
        logger.warning("工具 %s 超时（%sms）", name, tool.timeout_ms)
        return _failure(name, started, "执行超时")
    except Exception as exc:
        logger.exception("工具 %s 执行异常", name)
        return _failure(
            name, started, "执行异常", error=_redact(f"{type(exc).__name__}: {exc}")
        )

    content = str(output)
    truncated = len(content) > _MAX_TOOL_OUTPUT_CHARS
    if truncated:
        content = content[:_MAX_TOOL_OUTPUT_CHARS] + "\n…（结果已截断）"
    return ToolResult(
        name=name,
        ok=True,
        content=content,
        duration_ms=int((time.perf_counter() - started) * 1000),
        truncated=truncated,
    )


# ── 课程资料检索：只查 course/resource 真实知识库 ──
# 桥接层负责 user/课程隔离与安全 id 转换；查不到或查库失败时如实降级，
# 绝不返回硬编码的假讲义，避免模型把演示内容当成学生课程资料引用。
class SearchArgs(BaseModel):
    keyword: str = Field(
        min_length=1,
        max_length=50,
        description="要检索的知识点、章节名或关键词，例如「隔离级别」",
    )


@register_tool(SearchArgs, side_effect="read", timeout_ms=5_000)
def search_course_materials(ctx: AgentContext, args: SearchArgs) -> str:
    """按关键词检索当前课程的知识点与已解析资料，课程资料检索的首选工具。

    仅当学生询问具体课程概念、定义、例题，或需要引用讲义时调用，一次通常足够；
    纯问候、告别、致谢、一般常识、学习方法咨询、不依赖讲义的问题不要调用。
    检索范围由后端按当前用户与课程限定，模型不能跨用户或跨课程取资料。
    """
    keyword = args.keyword.strip().lower()
    hits: list[str] = []
    try:
        with course_bridge.read_session() as session:
            for title, snippet in course_bridge.search_nodes(
                session, ctx.user_id, ctx.course_id, keyword
            ):
                hits.append(f"【知识点·{title}】{snippet}")
            for title, locator, snippet in course_bridge.search_resources(
                session, ctx.user_id, keyword
            ):
                mark = f"（{locator}）" if locator else ""
                hits.append(f"【资料·{title}{mark}】{snippet}")
    except Exception as exc:  # noqa: BLE001 - 工具降级：查库失败只返回可读提示，不暴露给模型
        # 真实原因只写日志（脱敏），便于线上排障；返回给模型的仍是降级文本。
        logger.warning("检索真实课程知识库失败：%s", _redact(f"{type(exc).__name__}: {exc}"))
        return "知识库暂时不可用，请基于已有知识回答，不要编造教材原文、页码或出处。"

    if hits:
        return "\n".join(hits[:8])
    return (
        f"知识库中未找到与「{args.keyword}」匹配的知识点或讲义。"
        "请如实说明没有检索到对应资料，基于已有知识回答，不要编造教材原文、页码或出处；"
        "可提示学生上传课件或确认章节，不要反复换关键词检索。"
    )


# ── 知识库工具：资料切片检索与学习路径（读真实库，按用户隔离）──────────
class FindFragmentArgs(BaseModel):
    keyword: str = Field(
        min_length=1,
        max_length=50,
        description="资料里的关键词，如 事务隔离、时间复杂度",
    )


@register_tool(FindFragmentArgs, side_effect="read", timeout_ms=5_000)
def find_material_fragment(ctx: AgentContext, args: FindFragmentArgs) -> str:
    """按关键词检索已解析资料的原文切片，返回页码或时间轴定位。

    仅在学生明确要引用讲义原文、题目出处或「第几页讲了什么」时调用；
    search_course_materials 已给出足够内容时不要重复调用，也不要与它同时调用。
    引用时请说明来自哪份资料的哪个位置；检索范围限定当前用户自己的资料。
    """
    try:
        with course_bridge.read_session() as session:
            hits = course_bridge.resource_fragments(session, ctx.user_id, args.keyword)
    except Exception as exc:  # noqa: BLE001 - 工具降级：查库失败返回可读提示
        logger.warning("检索资料切片失败：%s", _redact(f"{type(exc).__name__}: {exc}"))
        return "资料暂时不可用，请基于已有知识回答，不要编造页码或出处。"

    if not hits:
        return (
            f"没有在已解析资料中找到与「{args.keyword}」相关的片段。"
            "请如实说明并基于已有知识回答，不要反复换关键词或换工具检索。"
        )
    return "\n".join(
        f"【{title}·{locator or '未标注页码'}】{snippet}"
        for title, locator, snippet in hits
    )


class LearningPathArgs(BaseModel):
    unit_id: str = Field(
        min_length=1,
        max_length=64,
        description="知识点 id（数字字符串），如 7；可从课程大纲或当前学习上下文获取",
    )


@register_tool(LearningPathArgs, side_effect="read", timeout_ms=3_000)
def get_learning_path(ctx: AgentContext, args: LearningPathArgs) -> str:
    """查看某知识点的先修与后继，帮助学生规划学习顺序。

    当学生问「学这个之前要先掌握什么」「接下来学什么」「给我排个顺序」时调用。
    只能查当前用户自己课程里的知识点。
    """
    try:
        with course_bridge.read_session() as session:
            path = course_bridge.learning_path_text(
                session, ctx.user_id, ctx.course_id, args.unit_id
            )
    except Exception as exc:  # noqa: BLE001 - 工具降级
        logger.warning("查询学习路径失败：%s", _redact(f"{type(exc).__name__}: {exc}"))
        path = None

    if path is None:
        return (
            "暂时无法查询该知识点的学习路径：请确认它在当前课程里，"
            "或先通过课程大纲获取知识点的数字 id。"
        )
    return path


class LearnerProgressArgs(BaseModel):
    node_id: str = Field(
        min_length=1,
        max_length=64,
        description="知识点 id（数字字符串），可从当前学习上下文或课程大纲获取",
    )


@register_tool(LearnerProgressArgs, side_effect="read", timeout_ms=3_000)
def get_learner_progress(ctx: AgentContext, args: LearnerProgressArgs) -> str:
    """查看当前学生对某个知识点的掌握度与作答评估记录。

    当学生问「我这部分掌握得怎么样」「之前练习答对了吗」或需要据此调整讲解深度时调用；
    身份只从后端 ctx 取，模型不能指定其他用户。
    """
    real_node = course_bridge.parse_real_id(args.node_id)
    if real_node is None:
        raise ToolUserError("请提供知识点的数字 id，例如 7。")
    try:
        with course_bridge.read_session() as session:
            text = mastery.mastery_text(session, ctx.user_id, real_node)
    except Exception as exc:  # noqa: BLE001 - 工具降级
        logger.warning("查询学习掌握度失败：%s", _redact(f"{type(exc).__name__}: {exc}"))
        return "暂时无法读取学习掌握度，请基于已有信息继续引导。"
    return text or "该知识点暂无作答评估记录，可以先用一道小题摸底。"


# ── 实用计算工具：纯本地执行，无外部依赖 ──────────────────────────────
class CalculateArgs(BaseModel):
    expression: str = Field(
        min_length=1,
        max_length=200,
        description="要计算的数学表达式，如 (3+5)*2 或 2**10 + sqrt(16)",
    )


# 幂运算防护上限：9**9**9 这类表达式会先算出 9**9=3.8 亿，再算 9**3.8 亿而把
# CPU/内存打满。同步 CPU 计算无法被 asyncio.timeout 打断，必须在计算前拦截。
_MAX_POW_EXPONENT = 10_000   # 指数绝对值上限
_MAX_RESULT_BITS = 4_096     # 整数结果位数上限（约 1200 位十进制）


def _checked_pow(base: float, exponent: float) -> int | float:
    """带上限的幂运算：先校验指数，再算，再校验结果位数。"""
    if isinstance(exponent, bool) or not isinstance(exponent, (int, float)):
        raise TypeError("指数必须是数字")
    if abs(exponent) > _MAX_POW_EXPONENT:
        raise ValueError(f"指数过大（上限 {_MAX_POW_EXPONENT}）")
    result = base**exponent
    if isinstance(result, int) and result.bit_length() > _MAX_RESULT_BITS:
        raise ValueError("计算结果位数过大")
    return result


def _safe_pow(base: float, exponent: float, mod: int | None = None):
    """pow 的白名单包装：二参数走上限校验；三参数模幂受 mod 限制，无爆炸风险。"""
    if mod is not None:
        return pow(base, exponent, mod)
    return _checked_pow(base, exponent)


_ALLOWED_CALC_NAMES = {
    "sqrt": math.sqrt,
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "pow": _safe_pow,
    "log": math.log,
    "log10": math.log10,
    "exp": math.exp,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "pi": math.pi,
    "e": math.e,
}


def _eval_expression(expression: str) -> float:
    """用 AST 白名单求值，绝不使用 eval/exec，避免任意代码执行。"""
    import ast

    tree = ast.parse(expression, mode="eval")
    allowed_nodes = (
        ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant,
        ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
        ast.USub, ast.UAdd, ast.Call, ast.Name, ast.Load,
    )
    for node in ast.walk(tree):
        if not isinstance(node, allowed_nodes):
            raise TypeError(f"表达式含不支持的语法：{type(node).__name__}")
        if isinstance(node, ast.Call) and not isinstance(node.func, ast.Name):
            raise TypeError("只允许调用白名单内的函数")
        if isinstance(node, ast.Name) and node.id not in _ALLOWED_CALC_NAMES:
            raise ValueError(f"不支持的名称：{node.id}")
        if isinstance(node, ast.Call) and node.keywords:
            raise ValueError("函数调用不支持关键字参数")

    def evaluate(node: ast.AST):
        if isinstance(node, ast.Expression):
            return evaluate(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise TypeError("只允许数字常量")
            return node.value
        if isinstance(node, ast.BinOp):
            left, right = evaluate(node.left), evaluate(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                return left / right
            if isinstance(node.op, ast.FloorDiv):
                return left // right
            if isinstance(node.op, ast.Mod):
                return left % right
            if isinstance(node.op, ast.Pow):
                return _checked_pow(left, right)
            raise ValueError("不支持的运算符")
        if isinstance(node, ast.UnaryOp):
            operand = evaluate(node.operand)
            if isinstance(node.op, ast.USub):
                return -operand
            if isinstance(node.op, ast.UAdd):
                return +operand
            raise ValueError("不支持的一元运算符")
        if isinstance(node, ast.Name):
            value = _ALLOWED_CALC_NAMES[node.id]
            if callable(value):
                raise TypeError(f"{node.id} 是函数，需要用括号调用")
            return value
        if isinstance(node, ast.Call):
            func = _ALLOWED_CALC_NAMES[node.func.id]  # type: ignore[attr-defined]
            if not callable(func):
                raise TypeError(f"{node.func.id} 不是函数")  # type: ignore[attr-defined]
            args = [evaluate(arg) for arg in node.args]
            return func(*args)
        raise ValueError("不支持的表达式")

    return evaluate(tree)


@register_tool(CalculateArgs, side_effect="read", timeout_ms=2_000)
def calculate(ctx: AgentContext, args: CalculateArgs) -> str:
    """安全的数学计算器：求算术表达式、幂、开方与常见三角/对数函数。

    当学生需要算数值、验证公式、比较复杂度量级时调用；不要用它解释概念本身。
    只支持数字与白名单函数，不支持变量赋值、属性访问或任意 Python 代码。
    """
    try:
        value = _eval_expression(args.expression.strip())
    except (ValueError, TypeError, SyntaxError, ZeroDivisionError, OverflowError) as exc:
        raise ToolUserError(
            f"无法计算该表达式：{exc}。请检查表达式是否只含数字与支持的函数。"
        ) from exc
    if isinstance(value, float) and not math.isfinite(value):
        raise ToolUserError("计算结果不是有限数（可能除零或数值溢出），请检查表达式。")
    return f"{args.expression.strip()} = {value}"
