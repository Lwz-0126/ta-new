"""FastAPI 应用入口。文档：https://fastapi.tiangolo.com/zh/tutorial/first-steps/"""

import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlmodel import Session

from core.config import settings
from core.database import SessionDep, enging, init_db
from core.errors import install_error_handlers
from core.llm import client
from modules.agent.learner import router as learner_router
from modules.agent.router import router as agent_router
from modules.auth.router import router as auth_router
from modules.course import service as course_service
from modules.course.router import router as course_router
from modules.resource import service as resource_service
from modules.resource.router import router as resource_router
from modules.speech.router import router as speech_router

_started_at = time.monotonic()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()  # 启动：建表 / 补列
    # 上次进程被中断时，把卡在「解析中 / 生成中」的任务标成失败并写明原因，
    # 避免前端永远显示加载中、课程永远空着。
    with Session(enging) as session:
        resource_service.backfill_resource_hashes(session)
        resource_service.recover_stale_resources(session)
        course_service.recover_stale_generations(session)
    yield  # 运行期间
    await client.close()  # 关闭：释放大模型连接
    enging.dispose()  # 关闭：释放连接池


app = FastAPI(lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    # 走 Bearer token 的接口需要 credentials；填 "*" 时上面会自动置 False
    allow_credentials=settings.cors_allow_credentials,
    allow_methods=["*"],
    # 必须放行 Authorization / Content-Type，否则带 token 的 POST 会被预检拦掉
    allow_headers=["*"],
    # 前端要读音频文件名（/speech/tts 回了 Content-Disposition），不放行就读不到
    expose_headers=["Content-Disposition"],
    max_age=600,
)
install_error_handlers(app)  # 统一错误格式 {code, detail}
app.include_router(auth_router)
app.include_router(agent_router)
app.include_router(learner_router)
app.include_router(resource_router)
app.include_router(course_router)
app.include_router(speech_router)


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
