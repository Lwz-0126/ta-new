"""FastAPI 应用入口。文档：https://fastapi.tiangolo.com/zh/tutorial/first-steps/"""

import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from sqlalchemy import text

from core.database import SessionDep, enging, init_db
from core.errors import install_error_handlers
from core.llm import client
from modules.agent.router import router as agent_router
from modules.auth.router import router as auth_router
from modules.course.router import router as course_router
from modules.resource.router import router as resource_router

_started_at = time.monotonic()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()  # 启动：建表
    yield  # 运行期间
    await client.close()  # 关闭：释放大模型连接
    enging.dispose()  # 关闭：释放连接池


app = FastAPI(lifespan=lifespan)
install_error_handlers(app)  # 统一错误格式 {code, detail}
app.include_router(auth_router)
app.include_router(agent_router)
app.include_router(resource_router)
app.include_router(course_router)


@app.get("/health", tags=["system"])
def health() -> dict:
    """进程健康探针；前端顶栏用它显示「API 正常」。"""
    return {
        "status": "ok",
        "service": "ta-backend",
        "uptimeSeconds": int(time.monotonic() - _started_at),
    }


@app.get("/ready", tags=["system"])
def ready(session: SessionDep) -> dict:
    """数据库就绪探针；连不上时返回 503，前端按「未就绪」展示。"""
    try:
        session.exec(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ready", "checks": {"database": "up"}}
