"""本地工具注册表与执行入口。

Function Calling 的本质：模型不会替你运行 Python 函数，它只返回「想调哪个工具 + 参数
JSON」，真正校验和执行的是后端。所以这里把「给模型的工具定义」和「真实执行函数」收在
同一个注册表里，便于单独测试。

执行入口统一做四件事：
1. 未知工具、参数非法、超时、运行时异常都转成模型可读的文本，而不是让整条 SSE 流中断；
2. 按注册时的 timeout_ms 做单工具超时，避免一个慢工具拖死整轮对话；
3. 记录耗时与成功状态，交给 service 写进 AgentRun；
4. 身份信息只从后端传入的 ctx 拿，模型只填业务参数，不能指定 user_id。
"""

import asyncio
import inspect
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel, Field, ValidationError

from modules.agent.schemas import AgentContext, ToolInfo, ToolSideEffect

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RegisteredTool:
    """注册表里的一项：参数模型、执行函数、超时与副作用等级。"""

    args_model: type[BaseModel]
    func: Callable
    timeout_ms: int
    side_effect: ToolSideEffect


@dataclass(frozen=True)
class ToolResult:
    """工具执行结果：content 交给模型，其余字段用于运行留痕。"""

    name: str
    ok: bool
    content: str
    duration_ms: int
    error: str | None = None


# 工具注册表：函数名 -> RegisteredTool；TOOL_SCHEMAS 是交给模型的 JSON Schema 清单，
# TOOL_INFOS 是给管理页展示的工具元信息。三者由 register_tool 同步维护。
TOOL_REGISTRY: dict[str, RegisteredTool] = {}
TOOL_SCHEMAS: list[dict] = []
TOOL_INFOS: list[ToolInfo] = []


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
    )


async def execute_tool(name: str, raw_args: str, ctx: AgentContext) -> ToolResult:
    """按名称查注册表，校验参数后执行，所有失败都转成模型可读文本。"""
    started = time.perf_counter()
    tool = TOOL_REGISTRY.get(name)
    if tool is None:
        logger.warning("模型请求了未注册的工具：%s", name)
        return _failure(name, started, "工具不存在或未注册")

    try:
        args = tool.args_model.model_validate_json(raw_args or "{}")
    except ValidationError as exc:
        logger.warning("工具 %s 参数校验失败：%s", name, exc)
        return _failure(name, started, "参数不合法")

    try:
        async with asyncio.timeout(tool.timeout_ms / 1000):
            output = await tool.func(ctx, args)
    except TimeoutError:
        logger.warning("工具 %s 超时（%sms）", name, tool.timeout_ms)
        return _failure(name, started, "执行超时")
    except Exception as exc:
        logger.exception("工具 %s 执行异常", name)
        return _failure(name, started, "执行异常", error=f"{type(exc).__name__}: {exc}")

    return ToolResult(
        name=name,
        ok=True,
        content=str(output),
        duration_ms=int((time.perf_counter() - started) * 1000),
    )


# ── 第一个只读工具：先用内存示例讲义模拟课件检索（后续迭代替换成查课程库）───
# 课程 / 资源模块就绪后，只需替换 search_course_materials 的内部实现，工具签名、
# 超时与权限边界保持不变。
DEMO_NOTES: tuple[tuple[str, str], ...] = (
    (
        "第3章 事务",
        "事务是不可分割的操作序列，满足 ACID 特性：原子性、一致性、隔离性、持久性。",
    ),
    (
        "第3章 隔离级别",
        (
            "SQL 标准定义四种隔离级别：读未提交、读已提交、可重复读、串行化。"
            "级别越高，并发异常越少，但并发度越低。"
        ),
    ),
    (
        "第3章 并发异常",
        "常见并发异常包括脏读、不可重复读和幻读；不同隔离级别分别能避免其中一部分。",
    ),
)


class SearchArgs(BaseModel):
    keyword: str = Field(
        min_length=1,
        max_length=50,
        description="要检索的知识点、章节名或关键词，例如「隔离级别」",
    )


@register_tool(SearchArgs, side_effect="read", timeout_ms=5_000)
async def search_course_materials(ctx: AgentContext, args: SearchArgs) -> str:
    """按关键词检索课程讲义与知识点。

    当学生询问具体课程概念、定义、例题，或需要引用教材原文时调用；
    打招呼、学习方法咨询、与课程无关的问题不要调用。
    检索不到时会返回当前可检索的知识点清单，可据此换关键词再试一次。
    """
    keyword = args.keyword.strip().lower()
    hits = [
        (title, content)
        for title, content in DEMO_NOTES
        if keyword in title.lower() or keyword in content.lower()
    ]
    if not hits:
        topics = "、".join(title for title, _ in DEMO_NOTES)
        return (
            f"未找到与「{args.keyword}」匹配的讲义。"
            f"当前可检索的知识点：{topics}。可以换一个更具体的关键词再试。"
        )
    return "\n".join(f"【{title}】{content}" for title, content in hits)
