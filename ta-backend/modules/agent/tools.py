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

工具函数分两类：纯计算的 async 工具（如 web_search 内部已用 to_thread）直接 await；
查库/读文件的同步工具由 execute_tool 调用 asyncio.to_thread，从而不阻塞其他会话。
"""

import asyncio
import inspect
import json
import logging
import math
import re
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError
from sqlmodel import Session, select

from core.config import settings
from core.database import enging
from modules.agent import course_bridge
from modules.agent.models import AgentSession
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


class StatisticsArgs(BaseModel):
    values: str = Field(
        min_length=1,
        max_length=1000,
        description="逗号分隔的数字，如 78,85,90,66,72",
    )


@register_tool(StatisticsArgs, side_effect="read", timeout_ms=2_000)
def describe_data(ctx: AgentContext, args: StatisticsArgs) -> str:
    """描述性统计：给定一组数字，返回个数、均值、中位数、标准差、最值、总和与极差。

    当学生需要分析成绩分布、实验数据或题目得分时调用；数据用逗号分隔。
    """
    parts = [part.strip() for part in args.values.replace("，", ",").split(",")]
    try:
        numbers = [float(part) for part in parts if part]
    except ValueError:
        raise ToolUserError(
            "数据格式不对：请用逗号分隔的数字，例如 78,85,90,66,72。"
        ) from None
    if not numbers:
        raise ToolUserError("没有解析到任何数字，请检查输入。")

    lines = [
        f"数据个数：{len(numbers)}",
        f"总和：{sum(numbers):.6g}",
        f"均值：{statistics.mean(numbers):.6g}",
        f"中位数：{statistics.median(numbers):.6g}",
        f"总体标准差：{statistics.pstdev(numbers):.6g}" if len(numbers) > 1 else "总体标准差：0（仅一个数据点）",
        f"最小值：{min(numbers):.6g}",
        f"最大值：{max(numbers):.6g}",
        f"极差：{max(numbers) - min(numbers):.6g}",
    ]
    return "统计结果：\n" + "\n".join(lines)


class ConvertBaseArgs(BaseModel):
    value: str = Field(min_length=1, max_length=64, description="要转换的数字字符串")
    from_base: int = Field(ge=2, le=36, description="源进制，2 到 36")
    to_base: int = Field(ge=2, le=36, description="目标进制，2 到 36")


_DIGITS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


@register_tool(ConvertBaseArgs, side_effect="read", timeout_ms=2_000)
def convert_base(ctx: AgentContext, args: ConvertBaseArgs) -> str:
    """进制换算：在二进制、八进制、十进制、十六进制等 2-36 进制之间转换。

    当学生问二进制/十六进制转换、位运算或补码表示时调用。
    """
    raw = args.value.strip().upper().removeprefix("0X").removeprefix("0B").removeprefix("0O")
    try:
        number = int(raw, args.from_base)
    except ValueError:
        raise ToolUserError(
            f"「{args.value}」不是合法的 {args.from_base} 进制数，请检查输入。"
        ) from None

    if number == 0:
        converted = "0"
    else:
        negative = number < 0
        number = abs(number)
        chunks: list[str] = []
        while number:
            number, remainder = divmod(number, args.to_base)
            chunks.append(_DIGITS[remainder])
        converted = ("-" if negative else "") + "".join(reversed(chunks))
    return (
        f"{args.value}（{args.from_base} 进制） = {converted}（{args.to_base} 进制）"
        f"；十进制值为 {int(raw, args.from_base)}"
    )


# ── 项目数据工具：读真实讲义与当前用户会话 ────────────────────────────
_DECKS_DIR = Path(__file__).resolve().parents[2].parent / "PPT-Helper" / "decks"


class SearchLectureArgs(BaseModel):
    keyword: str = Field(
        min_length=1,
        max_length=50,
        description="要检索的讲义关键词，如 二叉搜索树、隔离级别",
    )


@register_tool(SearchLectureArgs, side_effect="read", timeout_ms=5_000)
def search_lecture_docs(ctx: AgentContext, args: SearchLectureArgs) -> str:
    """检索项目 PPT-Helper 目录里真实的 Markdown 讲义与文档，作为兜底检索。

    仅当 search_course_materials 与 find_material_fragment 都没有命中、
    且问题确实需要项目讲义原文时才调用；不要作为首轮兜底与它们同时调用。
    检索是本地文件读取，不访问网络；绑定课程时结果会优先展示相关文档。
    """
    if not _DECKS_DIR.is_dir():
        return "讲义目录不存在，暂时无法检索课件。"

    keyword = args.keyword.strip().lower()
    course = (ctx.course_id or "").lower()
    hits: list[tuple[str, str]] = []

    for path in sorted(_DECKS_DIR.glob("*.md")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        title = next(
            (line.lstrip("# ").strip() for line in text.splitlines() if line.startswith("# ")),
            path.stem,
        )
        if keyword not in text.lower() and keyword not in title.lower():
            continue
        # 截取关键词附近的片段，避免把整篇讲义塞进模型上下文。
        lowered = text.lower()
        position = max(lowered.find(keyword), 0)
        start = max(0, position - 160)
        snippet = text[start : start + 420].replace("\n", " ").strip()
        # 课程相关文档排前面：文件名或正文出现 course_id 即视为相关。
        relevance = 0 if course and course in lowered else 1
        hits.append((f"[{'课程相关' if relevance == 0 else '文档'}] {title}", snippet))

    if not hits:
        return f"没有在讲义中找到与「{args.keyword}」相关的内容。请如实说明，不要反复检索。"
    hits.sort(key=lambda item: item[0])
    return "\n\n".join(f"{title}：{snippet}" for title, snippet in hits[:5])


class RecentSessionsArgs(BaseModel):
    limit: int = Field(ge=1, le=20, description="返回最近多少个会话，1 到 20")


@register_tool(RecentSessionsArgs, side_effect="read", timeout_ms=3_000)
def list_recent_sessions(ctx: AgentContext, args: RecentSessionsArgs) -> str:
    """查看当前用户最近的教学会话标题、绑定模型与更新时间。

    当学生问「我之前问过什么」「有哪些历史会话」「我的学习记录」时调用；
    只能查到当前登录用户自己的会话，不会看到其他人的数据。
    """
    try:
        with Session(enging) as db:
            rows = db.exec(
                select(AgentSession)
                .where(AgentSession.user_id == ctx.user_id)
                .order_by(AgentSession.updated_at.desc())  # type: ignore[union-attr]
                .limit(args.limit)
            ).all()
            # 未命名会话是没发送过消息的空壳，不作为历史记录返回给模型。
            items = [
                (row.title, row.model, row.updated_at.isoformat())
                for row in rows
                if row.title and row.title.strip()
            ]
    except Exception as exc:  # noqa: BLE001 - 工具入口需把所有异常转成模型可读文本
        logger.warning("查询历史会话失败：%s", exc)
        return "暂时无法读取历史会话，请稍后再试。"

    if not items:
        return "你目前还没有历史会话。"
    lines = [f"{index}. {title}（模型：{model or '默认'}，更新于 {updated}）"
             for index, (title, model, updated) in enumerate(items, start=1)]
    return "你的最近会话：\n" + "\n".join(lines)


# ── 联网搜索：external 副作用，默认拒绝 ────────────────────────────────
class WebSearchArgs(BaseModel):
    query: str = Field(min_length=1, max_length=200, description="要搜索的问题或关键词")


async def _http_post_json(url: str, payload: dict, headers: dict) -> dict:
    """在线程池里发 POST，避免阻塞事件循环。"""
    def post() -> dict:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", **headers},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=6) as response:
            return json.loads(response.read().decode("utf-8"))

    return await asyncio.to_thread(post)


@register_tool(WebSearchArgs, side_effect="external", timeout_ms=10_000)
async def web_search(ctx: AgentContext, args: WebSearchArgs) -> str:
    """联网搜索最新资料，返回标题、链接与摘要。

    当学生问到讲义之外的实时信息、最新政策或需要外部事实时调用；
    题目本身能靠课程讲义回答时不要调用。需要服务端配置搜索 API Key。
    """
    provider = (settings.search_provider or "").lower().strip()
    api_key = (settings.search_api_key or "").strip()
    if not api_key:
        return (
            "联网搜索未启用：服务端尚未配置 SEARCH_API_KEY。"
            "请基于课程讲义和已有知识回答，或说明暂时无法查询最新资料。"
        )

    query = args.query.strip()
    try:
        if provider == "tavily":
            data = await _http_post_json(
                "https://api.tavily.com/search",
                {"api_key": api_key, "query": query, "max_results": 5, "search_depth": "basic"},
                {},
            )
            results = data.get("results", [])
            lines = [
                f"- {item.get('title', '无标题')}：{item.get('content', '')}（{item.get('url', '')}）"
                for item in results[:5]
            ]
        elif provider == "serper":
            data = await _http_post_json(
                "https://google.serper.dev/search",
                {"q": query, "num": 5},
                {"X-API-KEY": api_key},
            )
            lines = [
                f"- {item.get('title', '无标题')}：{item.get('snippet', '')}（{item.get('link', '')}）"
                for item in data.get("organic", [])[:5]
            ]
        else:
            return f"未知的搜索服务 {provider!r}，请检查 SEARCH_PROVIDER 配置。"
    except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
        logger.warning("联网搜索失败：%s", _redact(str(exc)))
        return "联网搜索暂时不可用，请基于已有知识继续回答，不要暴露内部错误。"

    if not lines:
        return f"没有找到与「{query}」相关的结果。"
    return f"搜索「{query}」的结果：\n" + "\n".join(lines)
