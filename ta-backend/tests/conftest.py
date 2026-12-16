"""pytest 夹具：每个用例一个独立的小环境，不碰真实 ta.db。

环境变量必须在 import app 之前设好：`core.config.Settings` 在导入期就会实例化，
缺 SECRET_KEY / OPENAI_API_KEY 会直接抛 ValidationError。

临时目录刻意不用 pytest 的 `tmp_path`：它依赖系统临时目录，在部分受限环境
（只读 TEMP、ACL 收紧的沙箱）里会直接 PermissionError。这里自己建在
`tests/.runtime/` 下，跑完删掉，已加入 .gitignore。
"""

import os

os.environ.setdefault("SECRET_KEY", "test-secret-key-at-least-32-bytes-long!!")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("DATABASE_URL", "sqlite://")

import shutil  # noqa: E402
import uuid  # noqa: E402
from collections.abc import Callable, Iterator  # noqa: E402
from pathlib import Path  # noqa: E402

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
RUNTIME_ROOT = Path(__file__).resolve().parent / ".runtime"


@pytest.fixture()
def client(monkeypatch) -> Iterator[TestClient]:
    """每个用例一个临时库 + 临时上传目录；上传目录指向工作区，跑完清理。"""
    workdir = RUNTIME_ROOT / uuid.uuid4().hex
    workdir.mkdir(parents=True)

    engine = create_engine(
        f"sqlite:///{(workdir / 'test.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    SQLModel.metadata.create_all(engine)

    def override_session() -> Iterator[Session]:
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    monkeypatch.setattr(settings, "upload_dir", str(workdir / "storage"))
    monkeypatch.setattr(settings, "max_upload_mb", 1)

    # 不用 with：避免触发 lifespan 去初始化真实引擎。
    yield TestClient(app)
    app.dependency_overrides.clear()
    shutil.rmtree(workdir, ignore_errors=True)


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
