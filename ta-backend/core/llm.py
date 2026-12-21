"""OpenAI 异步客户端：全项目复用，应用启停时各创建 / 释放一次。

和 core/database.py 里的数据库引擎同一思路：连接池跨请求复用，避免每次请求重复建连。
FastAPI 跑在单线程异步事件循环上，所以用 AsyncOpenAI 而不是同步 OpenAI，否则等模型
吐字会卡住其他请求。密钥从 settings.openai_api_key 注入，不写死在代码里。
"""

from openai import AsyncOpenAI

from core.config import settings

_client_kwargs: dict = {
    "api_key": settings.openai_api_key,
    # 显式限制 SDK 重试次数：默认是 2 次，超时/网络抖动时可能对同一次生成重复计费。
    "max_retries": settings.openai_max_retries,
}
if settings.openai_base_url:
    _client_kwargs["base_url"] = settings.openai_base_url

client = AsyncOpenAI(**_client_kwargs)
