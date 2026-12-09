"""应用配置：从环境变量和 .env 文件读取。

文档：设置与环境变量 https://fastapi.tiangolo.com/zh/advanced/settings/

优先级：系统环境变量 > 项目根目录 .env > 字段默认值。
本地开发请先复制模板：cp .env.example .env
"""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "sqlite:///./ta.db"

    # JWT 签名密钥：必填，泄露 = 任何人都能伪造登录态，切勿提交到仓库。
    secret_key: str
    algorithm: str = "HS256"

    # token 有效期（分钟）
    access_token_expire_minutes: int = 60 * 24

    # 上传文件的落盘目录：相对 ta-backend 根目录，也可以给绝对路径。
    upload_dir: str = "storage/resources"
    # 单个文件大小上限（MB）
    max_upload_mb: int = 20

    # OpenAI 模型调用（agent 模块使用）
    openai_api_key: str
    openai_model: str = "gpt-4.1"

    # Agent 循环：单轮最多几次工具调用；response_id 失效时最多重放多少条历史消息
    agent_max_turns: int = 5
    agent_history_messages: int = 20


settings = Settings()  # type: ignore[call-arg]
