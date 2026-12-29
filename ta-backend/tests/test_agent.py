"""Agent 模块单元测试：工具边界与服务循环，不访问外部 API。

运行：uv run python -m unittest discover -s tests -v
"""

import os
import unittest
import uuid
from unittest.mock import patch

# 测试环境不依赖仓库里的 .env；必须在导入 core.config 之前设置。
os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("OPENAI_API_KEY", "test-key")

from openai import OpenAIError
from pydantic import BaseModel
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from modules.agent import course_bridge, mastery, prompts, service, tools
from modules.agent.models import AgentMessage, AgentRun
from modules.agent.schemas import AgentContext
from modules.agent.tools import RegisteredTool, execute_tool, register_tool
from modules.auth.models import User
from modules.course.models import Course, KnowledgeNode
from modules.resource.models import Resource


class FakeUsage:
    input_tokens = 10
    output_tokens = 5
    total_tokens = 15


class FakeStatusError(OpenAIError):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


class FakeCall:
    type = "function_call"

    def __init__(self, name: str, arguments: str, call_id: str) -> None:
        self.name = name
        self.arguments = arguments
        self.call_id = call_id


class FakeReasoning:
    """模拟 thinking 模型返回的 reasoning 项。"""

    type = "reasoning"

    def __init__(self, text: str = "先想想怎么回答") -> None:
        self._data = {
            "type": "reasoning",
            "id": "rs_1",
            "summary": [],
            "content": [{"type": "reasoning_text", "text": text}],
            "encrypted_content": "enc_1",
            "status": "completed",
        }

    def model_dump(self) -> dict:
        return dict(self._data)


class FakeResponse:
    def __init__(self, output: list, output_text: str, response_id: str) -> None:
        self.id = response_id
        self.output = output
        self.output_text = output_text
        self.usage = FakeUsage()


class FakeResponses:
    def __init__(self, responses: list[FakeResponse | BaseException]) -> None:
        self._responses = iter(responses)
        self.calls: list[dict] = []

    async def create(self, **kwargs) -> FakeResponse:
        self.calls.append(kwargs)
        item = next(self._responses)
        if isinstance(item, BaseException):
            raise item
        return item


class FakeClient:
    def __init__(self, responses: list[FakeResponse | BaseException]) -> None:
        self.responses = FakeResponses(responses)


class FakeEvent:
    def __init__(self, **kwargs) -> None:
        self.__dict__.update(kwargs)


class FakeStreamResponse:
    id = "resp_stream"
    usage = FakeUsage()


class FakeStream:
    def __init__(self, events: list[FakeEvent]) -> None:
        self._events = iter(events)

    def __aiter__(self) -> FakeStream:
        return self

    async def __anext__(self) -> FakeEvent:
        try:
            return next(self._events)
        except StopIteration:
            raise StopAsyncIteration from None


class FakeStreamResponses:
    async def create(self, **kwargs) -> FakeStream:
        return FakeStream(
            [
                FakeEvent(type="response.output_text.delta", delta="你好，"),
                FakeEvent(type="response.output_text.delta", delta="我们开始吧。"),
                FakeEvent(type="response.completed", response=FakeStreamResponse()),
            ]
        )


class FakeStreamClient:
    responses = FakeStreamResponses()


class ToolTest(unittest.IsolatedAsyncioTestCase):
    """工具注册表的边界：命中、未知工具、参数非法。"""

    async def test_search_hit(self) -> None:
        """只查真实知识库：库里没有数据时如实返回未找到，不返回假讲义。"""
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(engine)
        try:
            with patch.object(course_bridge, "enging", engine):
                result = await execute_tool(
                    "search_course_materials",
                    '{"keyword": "隔离级别"}',
                    AgentContext(user_id=1, run_id="run-tool"),
                )
        finally:
            engine.dispose()
        self.assertTrue(result.ok)
        self.assertIn("未找到", result.content)
        self.assertNotIn("ACID", result.content)
        self.assertNotIn("读未提交", result.content)

    async def test_search_reads_real_knowledge_base(self) -> None:
        """检索结果全部来自真实 course/resource 知识库。"""
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(engine)
        with Session(engine) as db:
            user = User(username="kb_user", password_hash="x")
            db.add(user)
            db.commit()
            db.refresh(user)
            course = Course(title="数据库系统", owner_id=user.id, status="published")
            db.add(course)
            db.commit()
            db.refresh(course)
            node = KnowledgeNode(
                course_id=course.id,
                title="事务",
                summary="ACID",
                review_status="approved",
                content_md="事务满足 ACID 四个特性：原子性、一致性、隔离性、持久性。",
            )
            db.add(node)
            res = Resource(
                title="讲义PDF", owner_id=user.id, status="ready",
                parsed_markdown="## 第 12 页\n隔离级别包括读已提交与可重复读。",
            )
            db.add(res)
            db.commit()
            user_id = user.id

        with patch.object(course_bridge, "enging", engine):
            hit_node = await execute_tool(
                "search_course_materials",
                '{"keyword": "ACID"}',
                AgentContext(user_id=user_id, run_id="run-kb-node"),
            )
            hit_res = await execute_tool(
                "search_course_materials",
                '{"keyword": "隔离级别"}',
                AgentContext(user_id=user_id, run_id="run-kb-res"),
            )
        self.assertTrue(hit_node.ok)
        self.assertIn("数据库系统 / 事务", hit_node.content)
        self.assertIn("ACID", hit_node.content)
        self.assertTrue(hit_res.ok)
        self.assertIn("资料·讲义PDF", hit_res.content)
        self.assertIn("第 12 页", hit_res.content)
        engine.dispose()

    async def test_search_is_scoped_to_course(self) -> None:
        """非数字课程 id 不查真实库，也不再回退到硬编码演示讲义。"""
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(engine)
        try:
            with patch.object(course_bridge, "enging", engine):
                result = await execute_tool(
                    "search_course_materials",
                    '{"keyword": "事务"}',
                    AgentContext(user_id=1, run_id="run-scope", course_id="prob-101"),
                )
        finally:
            engine.dispose()
        self.assertTrue(result.ok)
        self.assertIn("未找到", result.content)
        self.assertNotIn("ACID", result.content)
        self.assertNotIn("条件概率", result.content)

    async def test_long_tool_output_is_truncated(self) -> None:
        async def long_probe(ctx: AgentContext, args) -> str:
            return "x" * 5_000

        tools.TOOL_REGISTRY["long_probe"] = RegisteredTool(
            args_model=tools.SearchArgs,
            func=long_probe,
            timeout_ms=5_000,
            side_effect="read",
        )
        try:
            result = await execute_tool(
                "long_probe", '{"keyword": "x"}', AgentContext(user_id=1, run_id="run-long")
            )
            self.assertTrue(result.truncated)
            self.assertTrue(result.content.endswith("…（结果已截断）"))
            self.assertLessEqual(len(result.content), tools._MAX_TOOL_OUTPUT_CHARS + 20)
        finally:
            tools.TOOL_REGISTRY.pop("long_probe", None)

    async def test_tool_error_is_redacted(self) -> None:
        async def bad_probe(ctx: AgentContext, args) -> str:
            raise RuntimeError("请求失败 token=sk-abcdefghijkl key=secret=abc123")

        tools.TOOL_REGISTRY["bad_probe"] = RegisteredTool(
            args_model=tools.SearchArgs,
            func=bad_probe,
            timeout_ms=5_000,
            side_effect="read",
        )
        try:
            result = await execute_tool(
                "bad_probe", '{"keyword": "x"}', AgentContext(user_id=1, run_id="run-redact")
            )
            self.assertFalse(result.ok)
            self.assertNotIn("sk-abcdefghijkl", result.error or "")
            self.assertNotIn("secret=abc123", result.error or "")
            self.assertIn("token=***", result.error or "")
        finally:
            tools.TOOL_REGISTRY.pop("bad_probe", None)

    async def test_unknown_tool(self) -> None:
        result = await execute_tool(
            "no_such_tool", "{}", AgentContext(user_id=1, run_id="run-tool")
        )
        self.assertFalse(result.ok)
        self.assertIn("工具调用失败", result.content)

    async def test_invalid_arguments(self) -> None:
        result = await execute_tool(
            "search_course_materials",
            '{"keyword": ""}',
            AgentContext(user_id=1, run_id="run-tool"),
        )
        self.assertFalse(result.ok)
        self.assertIn("参数不合法", result.content)

    async def test_paid_tool_blocked_unless_enabled(self) -> None:
        async def probe(ctx: AgentContext, args) -> str:
            return "不应执行"

        tools.TOOL_REGISTRY["paid_probe"] = RegisteredTool(
            args_model=tools.SearchArgs,
            func=probe,
            timeout_ms=5_000,
            side_effect="paid",
        )
        ctx = AgentContext(user_id=1, run_id="run-side-effect")
        try:
            blocked = await execute_tool("paid_probe", '{"keyword": "事务"}', ctx)
            self.assertFalse(blocked.ok)
            self.assertIn("配置未启用", blocked.content)

            with patch.object(tools.settings, "agent_allow_paid_tools", True):
                allowed = await execute_tool("paid_probe", '{"keyword": "事务"}', ctx)
            self.assertTrue(allowed.ok)
            self.assertEqual(allowed.content, "不应执行")
        finally:
            tools.TOOL_REGISTRY.pop("paid_probe", None)

    def test_register_tool_rejects_optional_fields(self) -> None:
        class OptionalArgs(BaseModel):
            keyword: str
            limit: int = 10

        async def probe(ctx: AgentContext, args: OptionalArgs) -> str:
            """用于校验 strict schema 的探针工具。"""
            return ""

        with self.assertRaisesRegex(ValueError, "不允许可选字段"):
            register_tool(OptionalArgs, side_effect="read")(probe)


class NewToolTest(unittest.IsolatedAsyncioTestCase):
    """精简后的工具集：计算安全、用户/系统错误分级、注册表最小化。"""

    async def call(self, name: str, payload: str, **ctx_kwargs) -> object:
        return await execute_tool(
            name, payload, AgentContext(user_id=7, run_id="run-new-tool", **ctx_kwargs)
        )

    async def test_calculate_basic_and_safe(self) -> None:
        result = await self.call("calculate", '{"expression": "(3+5)*2 + sqrt(16)"}')
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "ok")
        self.assertIn("= 20", result.content)

        blocked = await self.call("calculate", '{"expression": "__import__(\'os\').system(\'id\')"}')
        self.assertTrue(blocked.ok)
        self.assertEqual(blocked.status, "warning")  # 用户输入错误，非系统故障
        self.assertIn("无法计算", blocked.content)

        blocked2 = await self.call("calculate", '{"expression": "1/0"}')
        self.assertTrue(blocked2.ok)
        self.assertEqual(blocked2.status, "warning")
        self.assertIn("无法计算", blocked2.content)

    async def test_calculate_rejects_cpu_bomb(self) -> None:
        """指数/结果位数有上限，9**9**9 这类表达式必须在计算前被拒绝。"""
        # 9**9 = 3.8 亿，作为指数会触发上限（不会真的去算 9**387420489）。
        bomb = await self.call("calculate", '{"expression": "9**9**9"}')
        self.assertTrue(bomb.ok)
        self.assertIn("无法计算", bomb.content)
        self.assertIn("指数过大", bomb.content)

        # pow() 走同一套上限校验。
        bomb2 = await self.call("calculate", '{"expression": "pow(9, 9**9)"}')
        self.assertTrue(bomb2.ok)
        self.assertIn("指数过大", bomb2.content)

        # 指数本身合法，但结果位数超过上限。
        big = await self.call("calculate", '{"expression": "10**5000"}')
        self.assertTrue(big.ok)
        self.assertIn("无法计算", big.content)
        self.assertIn("位数过大", big.content)

        # 三参数模幂（快速幂）不受影响，仍可用。
        mod = await self.call("calculate", '{"expression": "pow(2, 100, 1000)"}')
        self.assertTrue(mod.ok)
        self.assertIn("= 376", mod.content)

    async def test_user_error_is_warning_not_system_failure(self) -> None:
        """用户参数错误标 warning（ok=True）；真实系统故障标 error（ok=False）。"""
        user_err = await self.call("calculate", '{"expression": "1/0"}')
        self.assertTrue(user_err.ok)
        self.assertEqual(user_err.status, "warning")
        self.assertIsNone(user_err.error)

        async def broken(ctx: AgentContext, args) -> str:
            raise RuntimeError("盘符读取失败")

        tools.TOOL_REGISTRY["broken_probe"] = RegisteredTool(
            args_model=tools.SearchArgs,
            func=broken,
            timeout_ms=5_000,
            side_effect="read",
        )
        try:
            sys_err = await self.call("broken_probe", '{"keyword": "x"}')
            self.assertFalse(sys_err.ok)
            self.assertEqual(sys_err.status, "error")
        finally:
            tools.TOOL_REGISTRY.pop("broken_probe", None)

    async def test_registered_tools_are_minimal(self) -> None:
        """只保留教学闭环真正用得上的 5 个工具，避免模型过度调用与误读内部文档。"""
        self.assertEqual(
            set(tools.TOOL_REGISTRY),
            {
                "search_course_materials",
                "find_material_fragment",
                "get_learning_path",
                "get_learner_progress",
                "calculate",
            },
        )
        self.assertEqual(len(tools.TOOL_SCHEMAS), len(tools.TOOL_INFOS))

    async def test_db_failure_logs_real_reason_but_degrades_to_model(self) -> None:
        """查库失败：日志写真实异常原因（脱敏），返回模型的是可读降级文本。"""
        with (
            patch.object(
                course_bridge,
                "read_session",
                side_effect=RuntimeError("sqlite disk I/O secret=abc123 error"),
            ),
            self.assertLogs("modules.agent.tools", level="WARNING") as captured,
        ):
            result = await self.call("search_course_materials", '{"keyword": "事务"}')

        log_text = "\n".join(captured.output)
        self.assertIn("RuntimeError", log_text)  # 真实异常类型进了日志
        self.assertIn("secret=***", log_text)  # 敏感信息已脱敏
        self.assertNotIn("secret=abc123", log_text)
        # 返回给模型的仍是降级文本，不含内部异常。
        self.assertTrue(result.ok)
        self.assertNotIn("RuntimeError", result.content)
        self.assertNotIn("secret", result.content)

class KnowledgeToolTest(unittest.IsolatedAsyncioTestCase):
    """知识库工具：资料切片带定位、学习路径带标题、用户隔离。"""

    def _seed(self):
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(engine)
        with Session(engine) as db:
            user = User(username="ktool_user", password_hash="x")
            other = User(username="ktool_other", password_hash="x")
            db.add(user)
            db.add(other)
            db.commit()
            db.refresh(user)
            db.refresh(other)
            course = Course(title="数据结构", owner_id=user.id, status="published")
            db.add(course)
            db.commit()
            db.refresh(course)
            base = KnowledgeNode(
                course_id=course.id,
                title="数组与链表",
                review_status="approved",
                content_md="顺序存储。",
            )
            db.add(base)
            db.commit()
            db.refresh(base)
            target = KnowledgeNode(
                course_id=course.id,
                title="二叉搜索树",
                review_status="approved",
                content_md="左小右大。",
                prerequisites=str(base.id),
            )
            db.add(target)
            db.commit()
            db.refresh(target)
            res = Resource(
                title="课件", owner_id=user.id, status="ready",
                parsed_markdown="## 第 8 页\n二叉搜索树的插入从根开始比较。\n## 第 9 页\n删除节点分三种情况。",
            )
            secret = Resource(
                title="别人的", owner_id=other.id, status="ready",
                parsed_markdown="## 第 1 页\n二叉搜索树的私密内容。",
            )
            db.add(res)
            db.add(secret)
            db.commit()
            ids = (user.id, other.id, course.id, base.id, target.id)
        return engine, ids

    async def test_find_material_fragment_with_locator(self) -> None:
        engine, (user_id, _other_id, *_rest) = self._seed()
        with patch.object(course_bridge, "enging", engine):
            result = await execute_tool(
                "find_material_fragment",
                '{"keyword": "插入"}',
                AgentContext(user_id=user_id, run_id="kf", course_id="dsa"),
            )
        self.assertTrue(result.ok)
        self.assertIn("第 8 页", result.content)
        self.assertIn("二叉搜索树的插入", result.content)
        self.assertNotIn("别人的", result.content)
        engine.dispose()

    async def test_get_learning_path_with_titles(self) -> None:
        engine, (user_id, other_id, course_id, _base_id, target_id) = self._seed()
        with patch.object(course_bridge, "enging", engine):
            result = await execute_tool(
                "get_learning_path",
                f'{{"unit_id": "{target_id}"}}',
                AgentContext(user_id=user_id, run_id="kp", course_id=str(course_id)),
            )
        self.assertTrue(result.ok)
        self.assertIn("知识点：二叉搜索树", result.content)
        self.assertIn("先修：数组与链表", result.content)

        # 已发布课程全员可读，其他用户也能查到学习路径
        with patch.object(course_bridge, "enging", engine):
            shared = await execute_tool(
                "get_learning_path",
                f'{{"unit_id": "{target_id}"}}',
                AgentContext(user_id=other_id, run_id="kp2", course_id=str(course_id)),
            )
        self.assertTrue(shared.ok)
        self.assertIn("知识点：二叉搜索树", shared.content)
        engine.dispose()


class CourseBridgeTest(unittest.TestCase):
    """Agent↔知识库桥接：id 安全转换与已发布课程全员可读 / 草稿隔离。"""

    def test_parse_real_id(self) -> None:
        self.assertEqual(course_bridge.parse_real_id("12"), 12)
        self.assertEqual(course_bridge.parse_real_id(" 7 "), 7)
        self.assertIsNone(course_bridge.parse_real_id("dsa"))
        self.assertIsNone(course_bridge.parse_real_id("array-list"))
        self.assertIsNone(course_bridge.parse_real_id(""))
        self.assertIsNone(course_bridge.parse_real_id(None))
        self.assertIsNone(course_bridge.parse_real_id("-1"))
        self.assertIsNone(course_bridge.parse_real_id("1.5"))

    def test_search_nodes_is_published_scoped(self) -> None:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(engine)
        with Session(engine) as db:
            alice = User(username="bridge_alice", password_hash="x")
            bob = User(username="bridge_bob", password_hash="x")
            db.add(alice)
            db.add(bob)
            db.commit()
            db.refresh(alice)
            db.refresh(bob)

            c1 = Course(title="数据结构", owner_id=alice.id, status="published")
            c2 = Course(title="算法", owner_id=alice.id, status="published")
            c3 = Course(title="别人的课", owner_id=bob.id, status="published")
            db.add(c1)
            db.add(c2)
            db.add(c3)
            db.commit()

            n1 = KnowledgeNode(
                course_id=c1.id, title="二叉搜索树", summary="查找",
                review_status="approved",
                content_md="二叉搜索树的平均查找复杂度是 O(log n)，左子树小于根。",
            )
            n2 = KnowledgeNode(
                course_id=c2.id, title="复杂度分析", summary="渐进记号",
                review_status="approved",
                content_md="渐进复杂度常用 Big O 表示，二叉搜索树查询是对数级。",
            )
            n3 = KnowledgeNode(
                course_id=c3.id, title="私密知识点", summary="",
                review_status="approved",
                content_md="二叉搜索树是 bob 的私有内容。",
            )
            db.add(n1)
            db.add(n2)
            db.add(n3)
            db.commit()

            # demo id（非数字）→ 查全部已发布课程（含 bob 的已发布课）
            hits = course_bridge.search_nodes(db, alice.id, "dsa", "二叉搜索树")
            self.assertEqual(len(hits), 3)

            # 指定真实课程 id → 只查那一门
            only_c1 = course_bridge.search_nodes(db, alice.id, str(c1.id), "二叉搜索树")
            self.assertEqual(len(only_c1), 1)
            self.assertIn("数据结构", only_c1[0][0])

            # 别人的已发布课程 → 与课程模块保持一致，全员可读
            shared = course_bridge.search_nodes(db, alice.id, str(c3.id), "二叉搜索树")
            self.assertEqual(len(shared), 1)
            self.assertIn("别人的课", shared[0][0])

            # 空关键词 → 空
            self.assertEqual(course_bridge.search_nodes(db, alice.id, None, "  "), [])

            # LIKE 通配符按字面量处理：搜 "%" 不应命中所有知识点。
            self.assertEqual(course_bridge.search_nodes(db, alice.id, None, "%"), [])
        engine.dispose()

    def test_prompt_injects_real_outline_and_unit(self) -> None:
        """提示词在真实课程下注入大纲与单元正文，demo id 下退回裸 id。"""
        from modules.agent.prompts import build_teacher_prompt

        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(engine)
        with Session(engine) as db:
            user = User(username="prompt_user", password_hash="x")
            db.add(user)
            db.commit()
            db.refresh(user)
            course = Course(title="数据结构", owner_id=user.id, status="published")
            db.add(course)
            db.commit()
            db.refresh(course)
            root = KnowledgeNode(
                course_id=course.id, title="树与二叉树", summary="树的基本概念",
                review_status="approved",
                content_md="树的高度定义。",
            )
            db.add(root)
            db.commit()
            db.refresh(root)
            unit = KnowledgeNode(
                course_id=course.id, parent_id=root.id, title="二叉搜索树",
                review_status="approved",
                summary="查找结构", content_md="BST 左小右大，查询 O(log n)。",
            )
            db.add(unit)
            db.commit()
            user_id = user.id
            course_sid = str(course.id)
            unit_sid = str(unit.id)

        from modules.agent.schemas import AgentContext
        ctx = AgentContext(
            user_id=user_id, run_id="r", course_id=course_sid, unit_id=unit_sid
        )
        with Session(engine) as db:
            prompt = build_teacher_prompt(ctx, db)
        self.assertIn("课程：数据结构", prompt)
        self.assertIn("树与二叉树", prompt)
        self.assertIn("当前学习单元：二叉搜索树", prompt)
        self.assertIn("BST 左小右大", prompt)

        demo_ctx = AgentContext(user_id=user_id, run_id="r2", course_id="dsa")
        with Session(engine) as db:
            demo_prompt = build_teacher_prompt(demo_ctx, db)
        self.assertIn("课程标识：dsa", demo_prompt)
        self.assertNotIn("课程：数据结构", demo_prompt)
        engine.dispose()

    def test_search_resources_only_ready_and_readable(self) -> None:
        from modules.course.models import CourseResource

        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(engine)
        with Session(engine) as db:
            alice = User(username="res_alice", password_hash="x")
            bob = User(username="res_bob", password_hash="x")
            db.add(alice)
            db.add(bob)
            db.commit()
            db.refresh(alice)
            db.refresh(bob)

            course = Course(title="数据库", owner_id=alice.id, status="published")
            db.add(course)
            db.commit()
            db.refresh(course)

            ready = Resource(
                title="讲义", owner_id=alice.id, status="ready",
                parsed_markdown="## 第 3 页\n事务满足 ACID，隔离级别防止并发异常。",
            )
            imported = Resource(
                title="未解析", owner_id=alice.id, status="imported",
                parsed_markdown="## 第 1 页\n事务的隐藏内容。",
            )
            other = Resource(
                title="别人的私有讲义", owner_id=bob.id, status="ready",
                parsed_markdown="## 第 1 页\n隔离级别是 bob 的私有资料。",
            )
            shared = Resource(
                title="别人共享的讲义", owner_id=bob.id, status="ready",
                parsed_markdown="## 第 7 页\n共享资料里的隔离级别说明。",
            )
            db.add(ready)
            db.add(imported)
            db.add(other)
            db.add(shared)
            db.commit()
            db.refresh(shared)
            db.add(CourseResource(course_id=course.id, resource_id=shared.id))
            db.commit()

            hits = course_bridge.search_resources(db, alice.id, "隔离级别")
            self.assertEqual({h[0] for h in hits}, {"讲义", "别人共享的讲义"})
            fragments = course_bridge.resource_fragments(db, alice.id, "隔离级别")
            self.assertEqual({f[0] for f in fragments}, {"讲义", "别人共享的讲义"})
            # 未解析资料与未绑定的他人私有资料都不可见
            self.assertNotIn("别人的私有讲义", {h[0] for h in hits})
            self.assertNotIn("未解析", {h[0] for h in hits})
        engine.dispose()

    def test_published_course_is_readable_by_other_user(self) -> None:
        """已发布课程全员可读，草稿课程、未确认节点与未绑定私有资料仍隔离。"""
        from modules.course.models import CourseResource

        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(engine)
        with Session(engine) as db:
            owner = User(username="bridge_owner", password_hash="x")
            student = User(username="bridge_student", password_hash="x")
            db.add(owner)
            db.add(student)
            db.commit()
            db.refresh(owner)
            db.refresh(student)

            published = Course(title="共享课", owner_id=owner.id, status="published")
            draft = Course(title="草稿课", owner_id=owner.id, status="draft")
            db.add(published)
            db.add(draft)
            db.commit()
            db.refresh(published)
            db.refresh(draft)

            approved = KnowledgeNode(
                course_id=published.id, title="事务隔离", summary="并发控制",
                review_status="approved", content_md="事务有四种隔离级别。",
            )
            unapproved = KnowledgeNode(
                course_id=published.id, title="未确认点", summary="",
                review_status="draft", content_md="未确认的隔离级别内容。",
            )
            draft_node = KnowledgeNode(
                course_id=draft.id, title="草稿点", summary="",
                review_status="approved", content_md="草稿课里的隔离级别。",
            )
            db.add(approved)
            db.add(unapproved)
            db.add(draft_node)
            db.commit()
            db.refresh(approved)

            shared_res = Resource(
                title="共享讲义", owner_id=owner.id, status="ready",
                parsed_markdown="## 第 12 页\n隔离级别详解。",
            )
            private_res = Resource(
                title="私有讲义", owner_id=owner.id, status="ready",
                parsed_markdown="## 第 1 页\n未公开的隔离级别。",
            )
            db.add(shared_res)
            db.add(private_res)
            db.commit()
            db.refresh(shared_res)
            db.add(CourseResource(course_id=published.id, resource_id=shared_res.id))
            db.commit()

            sid = student.id
            cid = str(published.id)
            uid = str(approved.id)
            self.assertIn("共享课", course_bridge.agent_outline_text(db, sid, cid) or "")
            self.assertIn("事务有四种隔离级别", course_bridge.unit_detail_text(db, sid, cid, uid) or "")
            self.assertIn("事务隔离", course_bridge.learning_path_text(db, sid, cid, uid) or "")
            self.assertEqual(
                [h[0] for h in course_bridge.search_nodes(db, sid, None, "隔离级别")],
                ["共享课 / 事务隔离"],
            )
            self.assertEqual(
                [h[0] for h in course_bridge.search_resources(db, sid, "隔离级别")],
                ["共享讲义"],
            )

            # 草稿课程、未确认节点与未绑定私有资料不向学生泄漏
            self.assertEqual(course_bridge.search_nodes(db, sid, str(draft.id), "隔离级别"), [])
            self.assertIsNone(course_bridge.agent_outline_text(db, sid, str(draft.id)))
            self.assertIsNone(
                course_bridge.unit_detail_text(db, sid, cid, str(unapproved.id))
            )
            self.assertNotIn(
                "私有讲义",
                {h[0] for h in course_bridge.search_resources(db, sid, "隔离级别")},
            )
        engine.dispose()


class AgentServiceTest(unittest.IsolatedAsyncioTestCase):
    """服务层：使用内存 SQLite 与假模型客户端，验证循环、落库与权限。"""

    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.user = User(username=f"u{uuid.uuid4().hex[:6]}", password_hash="x")
        self.db.add(self.user)
        self.db.commit()
        self.db.refresh(self.user)
        self.session_id = service.create_session(self.db, self.user.id, "db-101")

    def tearDown(self) -> None:
        self.db.close()
        SQLModel.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_model_errors_carry_http_semantics(self) -> None:
        self.assertEqual(service.AgentModelError.status_code, 502)
        self.assertEqual(service.AgentModelTimeoutError.status_code, 504)
        self.assertEqual(service.AgentRateLimitedError.status_code, 429)
        self.assertEqual(service.AgentSessionNotFound.status_code, 404)

        self.assertIsInstance(
            service._model_error_for(FakeStatusError(429, "rate limit exceeded")),
            service.AgentRateLimitedError,
        )
        self.assertIsInstance(
            service._model_error_for(FakeStatusError(504, "gateway timeout")),
            service.AgentModelTimeoutError,
        )
        self.assertIsInstance(
            service._model_error_for(FakeStatusError(500, "upstream error")),
            service.AgentModelError,
        )

    def test_model_list_and_session_model_binding(self) -> None:
        with (
            patch.object(service.settings, "agent_models", "model-a,model-b"),
            patch.object(service.settings, "openai_model", "model-a"),
        ):
            models = service.list_models()
            self.assertEqual([model.id for model in models], ["model-a", "model-b"])
            self.assertTrue(models[0].is_default)
            self.assertFalse(models[1].is_default)

            # 白名单外的模型必须被拒绝，避免把任意 id 透传给供应商。
            with self.assertRaises(service.AgentModelNotAllowed):
                service.create_session(self.db, self.user.id, None, "evil-model")

            session_id = service.create_session(
                self.db, self.user.id, "db-101", "model-b"
            )
            service.rename_session(self.db, session_id, self.user.id, "模型绑定")
            info = next(
                item
                for item in service.list_sessions(self.db, self.user.id)
                if item.id == session_id
            )
            self.assertEqual(info.model, "model-b")

            # 切换模型只改会话绑定，不改历史。
            changed = service.update_session(
                self.db, session_id, self.user.id, model="model-a"
            )
            self.assertEqual(changed.model, "model-a")

            # 运行上下文与审计记录使用会话绑定的模型。
            state = service._get_session(self.db, session_id, self.user.id)
            ctx = service._new_context(self.db, state, self.user.id, unit_id=None, history=[])
            self.assertEqual(ctx.model, "model-a")
            run = service._start_run(self.db, ctx)
            self.assertEqual(run.model, "model-a")

    def test_default_model_is_first_whitelist_entry(self) -> None:
        with (
            patch.object(
                service.settings, "agent_models", "deepseek-flash,deepseek-v4-pro"
            ),
            patch.object(service.settings, "openai_model", "deepseek-v4-pro"),
        ):
            models = service.list_models()
            self.assertEqual(
                [model.id for model in models],
                ["deepseek-flash", "deepseek-v4-pro"],
            )
            self.assertTrue(models[0].is_default)
            self.assertFalse(models[1].is_default)
            self.assertEqual(service._resolve_model(None), "deepseek-flash")

    def test_custom_model_allowed_without_whitelist(self) -> None:
        # 白名单为空时必须显式开启自由模式，才放行任意模型 id。
        with (
            patch.object(service.settings, "agent_models", ""),
            patch.object(service.settings, "agent_allow_any_model", True),
        ):
            session_id = service.create_session(
                self.db, self.user.id, None, "my-custom-model"
            )
            service.rename_session(self.db, session_id, self.user.id, "自定义模型")
            info = next(
                item
                for item in service.list_sessions(self.db, self.user.id)
                if item.id == session_id
            )
            self.assertEqual(info.model, "my-custom-model")

    def test_empty_whitelist_rejects_any_model_by_default(self) -> None:
        """白名单为空且未显式开启自由模式时，任意模型 id 一律拒绝。"""
        with (
            patch.object(service.settings, "agent_models", ""),
            self.assertRaises(service.AgentModelNotAllowed),
        ):
            service.create_session(self.db, self.user.id, None, "evil-model")

    async def test_session_lock_entries_expire(self) -> None:
        service._session_locks.clear()
        try:
            with (
                patch.object(service, "_LOCK_TTL_SECONDS", -1),
                patch.object(service, "_LOCK_MAX_ENTRIES", 0),
            ):
                # 旧锁进入并退出后处于空闲，last_used 已过期，应被清理。
                async with service._lock_for("old"):
                    self.assertIn("old", service._session_locks)
                async with service._lock_for("new"):
                    self.assertNotIn("old", service._session_locks)
        finally:
            service._session_locks.clear()

    async def test_session_lock_in_use_not_evicted(self) -> None:
        """正在使用的锁即使超过 TTL 也不能被清理，否则同一会话会出现两把锁。"""
        service._session_locks.clear()
        try:
            with (
                patch.object(service, "_LOCK_TTL_SECONDS", -1),
                patch.object(service, "_LOCK_MAX_ENTRIES", 0),
            ):
                async with service._lock_for("busy"):
                    self.assertEqual(service._session_locks["busy"].in_use, 1)
                    # busy 仍在使用中；触发一次新锁申请，清理必须跳过 busy。
                    async with service._lock_for("another"):
                        self.assertIn("busy", service._session_locks)
                    self.assertIn("busy", service._session_locks)
        finally:
            service._session_locks.clear()

    def test_rate_limit_sliding_window(self) -> None:
        """开启限流后，超过窗口内次数上限即 429；不同用户互不影响。"""
        service._rate_windows.clear()
        try:
            with (
                patch.object(service.settings, "agent_rate_limit_enabled", True),
                patch.object(service.settings, "agent_rate_limit_per_minute", 2),
            ):
                service._check_rate_limit(42)  # 1/2
                service._check_rate_limit(42)  # 2/2
                with self.assertRaises(service.AgentRateLimitedError):
                    service._check_rate_limit(42)  # 3/2 → 拒绝
                # 另一个用户不受影响
                service._check_rate_limit(43)
        finally:
            service._rate_windows.clear()

    def test_rate_limit_disabled_by_default(self) -> None:
        service._rate_windows.clear()
        try:
            with patch.object(service.settings, "agent_rate_limit_enabled", False):
                for _ in range(10):
                    service._check_rate_limit(99)  # 不抛错
        finally:
            service._rate_windows.clear()

    def test_sse_event_queue_is_bounded(self) -> None:
        """SSE 事件队列必须有上限，慢客户端才不会让事件无限堆积。"""
        from modules.agent.router import new_event_queue

        with patch.object(service.settings, "agent_sse_queue_maxsize", 8):
            queue = new_event_queue()
        self.assertGreater(queue.maxsize, 0)
        self.assertEqual(queue.maxsize, 8)

    def test_purge_old_data(self) -> None:
        """按保留天数清理旧 run/message，0 天不清理，会话本身保留。"""
        from datetime import timedelta

        from modules.agent.models import utcnow

        # <=0 天不清理
        self.assertEqual(
            service.purge_old_data(self.db, 0), {"runs": 0, "messages": 0, "practices": 0}
        )

        state = service._get_session(self.db, self.session_id, self.user.id)
        service._append_message(self.db, state, "user", "旧消息")
        run = service._start_run(self.db, service._make_context(
            state, self.user.id, unit_id=None, history=[]
        ))
        # 把 run 与 message 的时间戳改成 10 天前。
        old = utcnow() - timedelta(days=10)
        run.created_at = old
        for msg in self.db.exec(select(AgentMessage)).all():
            msg.created_at = old
        self.db.commit()

        removed = service.purge_old_data(self.db, 3)
        self.assertEqual(removed["runs"], 1)
        self.assertGreaterEqual(removed["messages"], 1)
        # 会话本身仍在
        self.assertIsNotNone(service._get_session(self.db, self.session_id, self.user.id))

    def test_session_lifecycle_and_pagination(self) -> None:
        # 刚创建、还没发消息的会话是未命名空壳，不进入历史列表。
        self.assertEqual(service.list_sessions(self.db, self.user.id), [])

        renamed = service.rename_session(self.db, self.session_id, self.user.id, "我的会话")
        self.assertEqual(renamed.title, "我的会话")
        self.assertEqual(len(service.list_sessions(self.db, self.user.id)), 1)

        state = service._get_session(self.db, self.session_id, self.user.id)
        for index in range(5):
            service._append_message(self.db, state, "user", f"m{index}")

        first = service.list_messages(
            self.db, self.session_id, self.user.id, limit=2, offset=0
        )
        self.assertEqual([message.content for message in first], ["m3", "m4"])
        second = service.list_messages(
            self.db, self.session_id, self.user.id, limit=2, offset=2
        )
        self.assertEqual([message.content for message in second], ["m1", "m2"])

        service.delete_session(self.db, self.session_id, self.user.id)
        with self.assertRaises(service.AgentSessionNotFound):
            service.list_messages(self.db, self.session_id, self.user.id)
        self.assertEqual(self.db.exec(select(AgentMessage)).all(), [])
        self.assertEqual(self.db.exec(select(AgentRun)).all(), [])

    async def test_session_model_reaches_model_payload_and_run(self) -> None:
        fake = FakeClient([FakeResponse([], "你好，我是小教。", "resp_model")])
        with (
            patch.object(service.settings, "agent_models", ""),
            patch.object(service.settings, "agent_allow_any_model", True),
            patch.object(service, "client", fake),
        ):
            session_id = service.create_session(
                self.db, self.user.id, None, "custom-model"
            )
            await service.send_message(self.db, session_id, "你好", self.user.id)

        self.assertEqual(fake.responses.calls[0]["model"], "custom-model")
        run = self.db.exec(select(AgentRun)).one()
        self.assertEqual(run.model, "custom-model")

    async def test_tool_loop_and_persistence(self) -> None:
        fake = FakeClient(
            [
                FakeResponse(
                    [
                        FakeCall(
                            "search_course_materials",
                            '{"keyword": "隔离级别"}',
                            "call_1",
                        )
                    ],
                    "",
                    "resp_1",
                ),
                FakeResponse([], "隔离级别有四种，先从读未提交说起。", "resp_2"),
            ]
        )
        with patch.object(service, "client", fake):
            reply = await service.send_message(
                self.db, self.session_id, "第3章有哪些隔离级别？", self.user.id
            )

        self.assertIn("读未提交", reply.message.content)
        messages = service.list_messages(self.db, self.session_id, self.user.id)
        self.assertEqual([m.role for m in messages], ["user", "assistant"])

        run = self.db.exec(select(AgentRun)).one()
        self.assertEqual(run.status, "completed")
        self.assertEqual(run.total_tokens, 30)
        self.assertEqual(run.prompt_version, "tutor.system.v7")
        self.assertIn("苏格拉底", run.prompt_text)
        self.assertIn("检索优先级", run.prompt_text)
        self.assertEqual(len(run.prompt_hash), 64)
        self.assertIn("search_course_materials", run.tools_json)

    async def test_full_history_replays_function_call(self) -> None:
        """DeepSeek 模式：工具调用后必须把 function_call 与输出一起重放。"""
        fake = FakeClient(
            [
                FakeResponse(
                    [
                        FakeCall(
                            "search_course_materials",
                            '{"keyword": "隔离级别"}',
                            "call_full",
                        )
                    ],
                    "",
                    "resp_1",
                ),
                FakeResponse([], "隔离级别有四种。", "resp_2"),
            ]
        )
        ctx = AgentContext(user_id=self.user.id, run_id="run-full")
        with (
            patch.object(service, "client", fake),
            patch.object(service.settings, "openai_tool_history", "full"),
        ):
            reply = await service.run_agent_once("第3章有哪些隔离级别？", ctx)

        self.assertEqual(reply, "隔离级别有四种。")
        second_payload = fake.responses.calls[1]
        self.assertIsNone(second_payload["previous_response_id"])
        self.assertFalse(second_payload["store"])
        items = second_payload["input"]
        self.assertEqual(items[-2]["type"], "function_call")
        self.assertEqual(items[-2]["call_id"], "call_full")
        self.assertEqual(items[-1]["type"], "function_call_output")
        # 工具输出被包进 <tool_data> 数据块，降低资料内容劫持模型的风险。
        self.assertIn("<tool_data>", items[-1]["output"])
        self.assertIn("</tool_data>", items[-1]["output"])

    async def test_reasoning_replayed_before_all_tool_calls(self) -> None:
        """thinking 模型一轮返回多个工具调用时，reasoning 必须在所有 fc 之前。

        逐对交错（reasoning-fc-out-reasoning-fc-out）会被 DeepSeek 以 400 拒绝。
        """
        fake = FakeClient(
            [
                FakeResponse(
                    [
                        FakeReasoning(),
                        FakeCall(
                            "search_course_materials",
                            '{"keyword": "隔离级别"}',
                            "call_a",
                        ),
                        FakeCall(
                            "search_course_materials",
                            '{"keyword": "事务"}',
                            "call_b",
                        ),
                    ],
                    "",
                    "resp_1",
                ),
                FakeResponse([], "两种都查到了。", "resp_2"),
            ]
        )
        ctx = AgentContext(user_id=self.user.id, run_id="run-reasoning")
        with (
            patch.object(service, "client", fake),
            patch.object(service.settings, "openai_tool_history", "full"),
        ):
            reply = await service.run_agent_once("隔离级别和事务？", ctx)

        self.assertEqual(reply, "两种都查到了。")
        items = fake.responses.calls[1]["input"]
        # 顺序：user 消息, reasoning, fc_a, fc_b, out_a, out_b
        self.assertEqual(items[0]["role"], "user")
        self.assertEqual(
            [item["type"] for item in items[1:]],
            [
                "reasoning",
                "function_call",
                "function_call",
                "function_call_output",
                "function_call_output",
            ],
        )
        self.assertEqual(items[1]["content"][0]["type"], "reasoning_text")
        self.assertEqual(items[2]["call_id"], "call_a")
        self.assertEqual(items[3]["call_id"], "call_b")

    async def test_stream_replays_reasoning_before_tool_calls(self) -> None:
        """流式路径同样要把 reasoning 回传，且位置在所有工具调用之前。"""
        reasoning = FakeReasoning()
        call = FakeCall(
            "search_course_materials", '{"keyword": "隔离级别"}', "call_stream"
        )

        class FakeStreamResponsesWithReasoning:
            def __init__(self) -> None:
                self.calls: list[dict] = []

            async def create(self, **kwargs) -> FakeStream:
                self.calls.append(kwargs)
                if len(self.calls) == 1:
                    return FakeStream(
                        [
                            FakeEvent(
                                type="response.output_item.done", item=reasoning
                            ),
                            FakeEvent(type="response.output_item.done", item=call),
                            FakeEvent(
                                type="response.completed",
                                response=FakeStreamResponse(),
                            ),
                        ]
                    )
                return FakeStream(
                    [
                        FakeEvent(
                            type="response.output_text.delta", delta="流式回答。"
                        ),
                        FakeEvent(
                            type="response.completed", response=FakeStreamResponse()
                        ),
                    ]
                )

        class StreamResp:
            def __init__(self) -> None:
                self.responses = FakeStreamResponsesWithReasoning()

        fake = StreamResp()
        ctx = AgentContext(user_id=self.user.id, run_id="run-stream-reasoning")
        with (
            patch.object(service, "client", fake),
            patch.object(service.settings, "openai_tool_history", "full"),
        ):
            events = [
                ev
                async for ev in service.run_agent_stream("隔离级别？", ctx)
            ]

        self.assertEqual(events[-1]["event"], "run.completed")
        second_input = fake.responses.calls[1]["input"]
        self.assertEqual(second_input[1]["type"], "reasoning")
        self.assertEqual(second_input[2]["type"], "function_call")
        self.assertEqual(second_input[3]["type"], "function_call_output")

    def test_model_error_exposes_sanitized_upstream_reason(self) -> None:
        """模型错误必须带出脱敏后的供应商原始原因，而不是只有一句空话。"""
        err = service._model_error_for(
            FakeStatusError(400, "reasoning_text must be passed back token=sk-abcdefghijkl")
        )
        self.assertIsInstance(err, service.AgentModelError)
        self.assertIn("reasoning_text must be passed back", err.detail)
        self.assertNotIn("sk-abcdefghijkl", err.detail)
        self.assertIn("***", err.detail)

    async def test_replay_recovers_after_later_turn_response_id_invalid(self) -> None:
        fake = FakeClient(
            [
                FakeResponse(
                    [
                        FakeCall(
                            "search_course_materials",
                            '{"keyword": "隔离级别"}',
                            "call_replay",
                        )
                    ],
                    "",
                    "resp_1",
                ),
                FakeStatusError(404, "previous_response_id not found"),
                FakeResponse([], "我们从头再讲一次。", "resp_3"),
            ]
        )
        ctx = AgentContext(
            user_id=self.user.id,
            run_id="run-replay",
            course_id="db-101",
            last_response_id="old-response",
        )
        with (
            patch.object(service, "client", fake),
            patch.object(service.settings, "openai_tool_history", "previous_response"),
        ):
            reply = await service.run_agent_once("隔离级别？", ctx, max_turns=3)

        self.assertEqual(reply, "我们从头再讲一次。")
        replay_payload = fake.responses.calls[2]
        self.assertIsNone(replay_payload["previous_response_id"])
        items = replay_payload["input"]
        self.assertEqual(items[0], {"role": "user", "content": "隔离级别？"})
        self.assertEqual(items[-2]["type"], "function_call")
        self.assertEqual(items[-2]["call_id"], "call_replay")
        self.assertEqual(items[-1]["type"], "function_call_output")

    async def test_tool_failure_does_not_break_run(self) -> None:
        fake = FakeClient(
            [
                FakeResponse([FakeCall("no_such_tool", "{}", "call_1")], "", "resp_1"),
                FakeResponse([], "我们换个方式继续。", "resp_2"),
            ]
        )
        with patch.object(service, "client", fake):
            reply = await service.send_message(
                self.db, self.session_id, "随便问问", self.user.id
            )

        self.assertEqual(reply.message.content, "我们换个方式继续。")
        run = self.db.exec(select(AgentRun)).one()
        self.assertEqual(run.status, "completed")
        self.assertIn('"ok": false', run.tools_json)

    async def test_stream_persists_reply(self) -> None:
        with patch.object(service, "client", FakeStreamClient()):
            events = [
                event
                async for event in service.stream_message(
                    self.db, self.session_id, "你好", self.user.id
                )
            ]

        self.assertEqual(events[-1]["event"], "run.completed")
        messages = service.list_messages(self.db, self.session_id, self.user.id)
        self.assertEqual(messages[-1].content, "你好，我们开始吧。")
        run = self.db.exec(select(AgentRun)).one()
        self.assertEqual(run.status, "completed")

    async def test_turn_limit(self) -> None:
        ctx = AgentContext(
            user_id=self.user.id, run_id="run-limit", session_id=self.session_id
        )
        fake = FakeClient(
            [
                FakeResponse(
                    [FakeCall("search_course_materials", '{"keyword": "事务"}', "c1")],
                    "",
                    "resp_1",
                ),
                FakeResponse(
                    [FakeCall("search_course_materials", '{"keyword": "事务"}', "c2")],
                    "",
                    "resp_2",
                ),
            ]
        )
        with (
            patch.object(service, "client", fake),
            self.assertRaises(service.AgentTurnLimitError),
        ):
            await service.run_agent_once("一直查", ctx, max_turns=2)

    async def test_session_ownership(self) -> None:
        other = User(username=f"u{uuid.uuid4().hex[:6]}", password_hash="x")
        self.db.add(other)
        self.db.commit()
        self.db.refresh(other)

        with self.assertRaises(service.AgentSessionNotFound):
            service.list_messages(self.db, self.session_id, other.id)


class DraftVisibilityTest(unittest.IsolatedAsyncioTestCase):
    async def test_agent_ignores_draft_courses_and_unapproved_nodes(self) -> None:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(engine)
        with Session(engine) as db:
            user = User(username="visibility_user", password_hash="x")
            db.add(user)
            db.commit()
            db.refresh(user)
            draft_course = Course(title="草稿课", owner_id=user.id)
            published_course = Course(
                title="已发布课", owner_id=user.id, status="published"
            )
            db.add(draft_course)
            db.add(published_course)
            db.commit()
            db.refresh(draft_course)
            db.refresh(published_course)
            approved = KnowledgeNode(
                course_id=published_course.id,
                title="确认点",
                review_status="approved",
                content_md="二叉搜索树是确认过的内容。",
            )
            unapproved = KnowledgeNode(
                course_id=published_course.id,
                title="未确认点",
                review_status="draft",
                content_md="二叉搜索树还没确认。",
            )
            draft_course_node = KnowledgeNode(
                course_id=draft_course.id,
                title="草稿课确认点",
                review_status="approved",
                content_md="二叉搜索树属于草稿课程。",
            )
            db.add(approved)
            db.add(unapproved)
            db.add(draft_course_node)
            db.commit()
            user_id = user.id
            draft_id = draft_course.id
            published_id = published_course.id
            approved_id = approved.id
            unapproved_id = unapproved.id

        with patch.object(course_bridge, "enging", engine), Session(engine) as db:
            hits = course_bridge.search_nodes(db, user_id, None, "二叉搜索树")
            self.assertEqual([title for title, _ in hits], ["已发布课 / 确认点"])
            # 指定草稿课程：直接搜不到、大纲也拿不到
            self.assertEqual(
                course_bridge.search_nodes(db, user_id, str(draft_id), "二叉搜索树"), []
            )
            self.assertIsNone(
                course_bridge.agent_outline_text(db, user_id, str(draft_id))
            )
            # 已发布课程里的未确认节点也不能被 Agent 取到
            self.assertIsNone(
                course_bridge.unit_detail_text(
                    db, user_id, str(published_id), str(unapproved_id)
                )
            )
            self.assertIsNotNone(
                course_bridge.unit_detail_text(
                    db, user_id, str(published_id), str(approved_id)
                )
            )
        engine.dispose()


class ToolIntentGateTest(unittest.IsolatedAsyncioTestCase):
    """轻量意图闸：社交/闲聊不挂工具，课程与计算问题保留全部工具。"""

    def test_tools_for_input(self) -> None:
        for text in [
            "你好", "你好呀！", "谢谢老师", "再见", "？", "???", "嗯嗯",
            "讲个笑话", "今天天气怎么样", "你是谁", "随便聊聊", "帮我写个请假条",
        ]:
            with self.subTest(text=text):
                self.assertEqual(tools.tools_for_input(text), [])

        for text in [
            "第3章有哪些隔离级别？", "环形队列的特点", "数组是什么？",
            "2**10 + sqrt(16) 等于多少", "我之前问过什么", "大数据概念",
        ]:
            with self.subTest(text=text):
                self.assertEqual(tools.tools_for_input(text), tools.TOOL_SCHEMAS)

    async def test_greeting_payload_has_no_tools(self) -> None:
        fake = FakeClient([FakeResponse([], "你好，我是小教。", "resp_greet")])
        ctx = AgentContext(user_id=1, run_id="run-greet")
        with patch.object(service, "client", fake):
            reply = await service.run_agent_once("你好", ctx)
        self.assertEqual(reply, "你好，我是小教。")
        self.assertEqual(fake.responses.calls[0]["tools"], [])

    async def test_stream_greeting_payload_has_no_tools(self) -> None:
        class RecordingStreamResponses:
            def __init__(self) -> None:
                self.calls: list[dict] = []

            async def create(self, **kwargs) -> FakeStream:
                self.calls.append(kwargs)
                return FakeStream(
                    [
                        FakeEvent(type="response.output_text.delta", delta="你好！"),
                        FakeEvent(type="response.completed", response=FakeStreamResponse()),
                    ]
                )

        class RecordingStreamClient:
            def __init__(self) -> None:
                self.responses = RecordingStreamResponses()

        fake = RecordingStreamClient()
        ctx = AgentContext(user_id=1, run_id="run-greet-stream")
        with patch.object(service, "client", fake):
            events = [
                ev async for ev in service.run_agent_stream("你好呀", ctx)
            ]
        self.assertEqual(events[-1]["event"], "run.completed")
        self.assertEqual(fake.responses.calls[0]["tools"], [])

    async def test_course_question_payload_keeps_tools(self) -> None:
        fake = FakeClient([FakeResponse([], "隔离级别有四种。", "resp_course")])
        ctx = AgentContext(user_id=1, run_id="run-course")
        with patch.object(service, "client", fake):
            await service.run_agent_once("第3章有哪些隔离级别？", ctx)
        self.assertEqual(fake.responses.calls[0]["tools"], tools.TOOL_SCHEMAS)


class MasteryTest(unittest.IsolatedAsyncioTestCase):
    """学情闭环：掌握度规则、只读工具、作答评估落库与提示词注入。"""

    def _setup_db(self):
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(engine)
        with Session(engine) as db:
            user = User(username="mastery_user", password_hash="x")
            db.add(user)
            db.commit()
            db.refresh(user)
            course = Course(
                title="数据结构", owner_id=user.id, status="published"
            )
            db.add(course)
            db.commit()
            db.refresh(course)
            node = KnowledgeNode(
                course_id=course.id,
                title="数组",
                review_status="approved",
                content_md="数组是连续存储的线性结构。",
            )
            db.add(node)
            db.commit()
            db.refresh(node)
            uid, cid, nid = user.id, course.id, node.id
        return engine, uid, cid, nid

    def test_apply_evaluation_rules(self) -> None:
        """后端确定性规则：答对最多升 1 级，部分正确保底 1 级，有误最多降 1 级。"""
        engine, uid, _, nid = self._setup_db()
        try:
            with Session(engine) as db:
                row = mastery.apply_evaluation(db, uid, nid, "correct")
                self.assertEqual((row.level, row.evaluations), (1, 1))
                row = mastery.apply_evaluation(db, uid, nid, "correct")
                self.assertEqual((row.level, row.evaluations), (2, 2))
                row = mastery.apply_evaluation(db, uid, nid, "partial")
                self.assertEqual((row.level, row.evaluations), (2, 3))
                row = mastery.apply_evaluation(db, uid, nid, "incorrect")
                self.assertEqual((row.level, row.evaluations), (1, 4))
                self.assertIn("1/5", mastery.mastery_text(db, uid, nid) or "")
                self.assertIsNone(mastery.mastery_text(db, uid + 999, nid))
                self.assertIsNone(mastery.mastery_text(db, uid, None))
        finally:
            engine.dispose()

    async def test_learner_progress_tool_and_isolation(self) -> None:
        engine, uid, _, nid = self._setup_db()
        try:
            with Session(engine) as db:
                mastery.apply_evaluation(db, uid, nid, "correct")
            with patch.object(course_bridge, "enging", engine):
                result = await execute_tool(
                    "get_learner_progress",
                    f'{{"node_id": "{nid}"}}',
                    AgentContext(user_id=uid, run_id="run-mastery"),
                )
                self.assertTrue(result.ok)
                self.assertIn("1/5", result.content)
                bad = await execute_tool(
                    "get_learner_progress",
                    '{"node_id": "abc"}',
                    AgentContext(user_id=uid, run_id="run-mastery"),
                )
                self.assertEqual(bad.status, "warning")
        finally:
            engine.dispose()

    async def test_evaluate_practice_persists_and_injects_prompt(self) -> None:
        engine, uid, cid, nid = self._setup_db()
        try:
            with patch.object(course_bridge, "enging", engine), Session(engine) as db:
                sid = service.create_session(db, uid, str(cid), None)
                fake = FakeClient(
                    [
                        FakeResponse(
                            [], '{"verdict": "correct", "feedback": "答对了"}', "resp_eval"
                        )
                    ]
                )
                with patch.object(service, "client", fake):
                    result = await service.evaluate_practice(
                        db, sid, uid, nid, "数组有什么特点？", "连续存储、随机访问"
                    )
                self.assertEqual(result.verdict, "correct")
                self.assertEqual(result.level, 1)
                self.assertEqual(result.evaluations, 1)
                ctx = AgentContext(
                    user_id=uid, run_id="run-prompt", course_id=str(cid), unit_id=str(nid)
                )
                prompt = prompts.build_teacher_prompt(ctx, db)
                self.assertIn("# 学情", prompt)
                self.assertIn("当前知识点掌握度：1/5", prompt)
                with self.assertRaises(service.AgentPracticeNodeNotFound):
                    await service.evaluate_practice(
                        db, sid, uid, 999_999, "不存在", "作答"
                    )
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
