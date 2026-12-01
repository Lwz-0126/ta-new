"""pytest 夹具：临时 SQLite + 覆盖 Session 依赖，不碰真实 ta.db。

环境变量必须在 import app 之前设好：`core.config.Settings` 在导入期就会实例化，
缺 SECRET_KEY / OPENAI_API_KEY 会直接抛 ValidationError。
"""

import os

os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("DATABASE_URL", "sqlite://")

from collections.abc import Callable, Iterator  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlmodel import Session, SQLModel, create_engine  # noqa: E402

import modules.auth.models  # noqa: E402, F401
import modules.course.models  # noqa: E402, F401
import modules.resource.models  # noqa: E402, F401
from core.config import settings  # noqa: E402
from core.database import get_session  # noqa: E402
from main import app  # noqa: E402

Headers = dict[str, str]


@pytest.fixture()
def client(tmp_path, monkeypatch) -> Iterator[TestClient]:
    """每个用例一个临时库；上传目录也指到临时目录，跑完自动清理。"""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'test.db'}",
        connect_args={"check_same_thread": False},
    )
    SQLModel.metadata.create_all(engine)

    def override_session() -> Iterator[Session]:
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "storage"))
    monkeypatch.setattr(settings, "max_upload_mb", 1)

    # 不用 with：避免触发 lifespan 去初始化真实引擎。
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture()
def auth(client: TestClient) -> Callable[..., Headers]:
    """`auth("alice")` -> 注册 + 登录 -> 带 Bearer 的请求头。"""

    def _auth(username: str = "alice") -> Headers:
        client.post(
            "/auth/register", json={"username": username, "password": "secret123"}
        )
        token = client.post(
            "/auth/login", json={"username": username, "password": "secret123"}
        ).json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    return _auth
