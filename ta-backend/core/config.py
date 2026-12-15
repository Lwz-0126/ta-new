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

    # OpenAI 模型调用（agent 模块使用）
    openai_api_key: str
    openai_model: str = "gpt-4.1"
    # 可选：兼容 OpenAI Responses API 的中转地址；不填则使用官方地址
    openai_base_url: str | None = None
    # 工具调用历史模式：previous_response 依赖服务端保存响应；full 每轮重放完整对话
    # （DeepSeek 等兼容 Responses API、但不支持跨响应 function_call_output 的供应商用 full）。
    openai_tool_history: str = "previous_response"

    # Agent 循环：单轮最多几次工具调用；response_id 失效时最多重放多少条历史消息
    agent_max_turns: int = 5
    agent_history_messages: int = 20
    # 单次问答的总超时（秒）；工具级超时之外兜住慢模型或长循环。
    agent_run_timeout_seconds: int = 180

    # 副作用工具默认拒绝执行；确认风险后由环境配置显式开启。
    agent_allow_external_tools: bool = False
    agent_allow_paid_tools: bool = False


settings = Settings()  # type: ignore[call-arg]
