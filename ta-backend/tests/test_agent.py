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

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from modules.agent import service
from modules.agent.models import AgentRun
from modules.agent.schemas import AgentContext
from modules.agent.tools import execute_tool
from modules.auth.models import User


class FakeUsage:
    input_tokens = 10
    output_tokens = 5
    total_tokens = 15


class FakeCall:
    type = "function_call"

    def __init__(self, name: str, arguments: str, call_id: str) -> None:
        self.name = name
        self.arguments = arguments
        self.call_id = call_id


class FakeResponse:
    def __init__(self, output: list, output_text: str, response_id: str) -> None:
        self.id = response_id
        self.output = output
        self.output_text = output_text
        self.usage = FakeUsage()


class FakeResponses:
    def __init__(self, responses: list[FakeResponse]) -> None:
        self._responses = iter(responses)
        self.calls: list[dict] = []

    async def create(self, **kwargs) -> FakeResponse:
        self.calls.append(kwargs)
        return next(self._responses)


class FakeClient:
    def __init__(self, responses: list[FakeResponse]) -> None:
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
        result = await execute_tool(
            "search_course_materials",
            '{"keyword": "隔离级别"}',
            AgentContext(user_id=1, run_id="run-tool"),
        )
        self.assertTrue(result.ok)
        self.assertIn("隔离级别", result.content)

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


if __name__ == "__main__":
    unittest.main()
