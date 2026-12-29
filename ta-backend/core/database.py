"""数据库引擎、建表与请求级 Session。

文档：SQL 数据库 https://fastapi.tiangolo.com/zh/tutorial/sql-databases/
"""

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from core.config import settings

# check_same_thread=False 仅用于 SQLite，允许连接跨线程使用：
# FastAPI 会把普通 def 接口丢到线程池执行，连接可能在不同线程里被用到。
_connect_args = (
    {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
)
enging = create_engine(url=settings.database_url, connect_args=_connect_args)

if settings.database_url.startswith("sqlite"):

    @event.listens_for(enging, "connect")
    def _sqlite_foreign_keys_on(dbapi_connection, connection_record) -> None:  # noqa: ARG001
        """SQLite 默认不校验外键；打开后悬空引用会在数据库层直接报错。

        级联删除已在 service 里手动处理（SQLite 的 ON DELETE 需要重建表），
        这里只负责「不让坏数据写进来」。
        """
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def init_db() -> None:
    """建表，在应用启动时（main.py 的 lifespan）调用一次。

    必须先 import 所有 table=True 的模型，SQLModel.metadata 才知道要建哪些表；
    放在函数内 import 是为了避免 core -> modules 的循环导入。
    create_all 只建缺失的表。Agent 模块自带轻量列检查，可为已有 agent_run 补新增字段；
    其他结构性变更仍需 Alembic 之类的迁移工具。
    """
    from modules.agent import models as agent_models
    from modules.auth import models as auth_models  # noqa: F401
    from modules.course import models as course_models  # noqa: F401
    from modules.resource import models as resource_models  # noqa: F401

    SQLModel.metadata.create_all(enging)
    agent_models.ensure_run_columns(enging)
    _migrate_missing_columns()


def _migrate_missing_columns() -> None:
    """轻量迁移：给已存在的表补齐新增列，保证旧库升级后新字段可用。

    create_all 不改已有表结构，正式引入 Alembic 前用幂等的 ALTER TABLE 补列。
    """
    from sqlalchemy import inspect, text

    inspector = inspect(enging)
    additions = {
        "agent_message": {"run_id": "VARCHAR"},
        "agent_run": {"model_calls": "INTEGER NOT NULL DEFAULT 0"},
        "agent_session": {"model": "VARCHAR NOT NULL DEFAULT ''"},
        "agent_mastery": {
            "error_tags": "VARCHAR NOT NULL DEFAULT '[]'",
            "last_misconception": "VARCHAR NOT NULL DEFAULT ''",
            "hint_level": "INTEGER NOT NULL DEFAULT 0",
            "last_answer_at": "DATETIME",
        },
        "course": {
            "generation_error": "VARCHAR",
            "generation_status": "VARCHAR NOT NULL DEFAULT 'idle'",
        },
        "resource": {"sha256": "VARCHAR NOT NULL DEFAULT ''"},
    }
    for table, columns in additions.items():
        if table not in inspector.get_table_names():
            continue
        existing = {col["name"] for col in inspector.get_columns(table)}
        for name, ddl in columns.items():
            if name in existing:
                continue
            with enging.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def get_session() -> Iterator[Session]:
    """给每个请求一个 Session：yield 前创建，请求结束（或抛异常）后关闭。"""
    with Session(enging) as session:
        yield session


# 任何模块都能用的 Session 依赖别名，接口参数直接写 session: SessionDep。
SessionDep = Annotated[Session, Depends(get_session)]
