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
    # 知识树生成使用的模型；留空沿用 openai_model（DeepSeek 可选 deepseek-v4-pro / deepseek-flash）
    generation_model: str = ""
    # 单次知识树生成调用的超时（秒）
    generation_timeout_seconds: int = 180
    # 前端可切换的模型白名单（英文逗号分隔）；留空时只允许 openai_model。
    # 顺序即前端下拉顺序，第一项作为默认模型。
    agent_models: str = ""
    # 白名单为空时是否放行任意模型 id（本地调试/接口试验用）。
    # 默认关闭：生产配置失误导致白名单留空时，不会把任意字符串透传给付费供应商。
    agent_allow_any_model: bool = False
    # 可选：兼容 OpenAI Responses API 的中转地址；不填则使用官方地址
    openai_base_url: str | None = None
    # SDK 层自动重试次数：显式设为 1，避免默认 2 次在计费场景下重复扣费。
    openai_max_retries: int = 1
    # 工具调用历史模式：previous_response 依赖服务端保存响应；full 每轮重放完整对话
    # （DeepSeek 等兼容 Responses API、但不支持跨响应 function_call_output 的供应商用 full）。
    openai_tool_history: str = "previous_response"

    # Agent 循环：单轮最多几次工具调用；response_id 失效时最多重放多少条历史消息
    agent_max_turns: int = 5
    agent_history_messages: int = 20
    # 单次问答的总超时（秒）；工具级超时之外兜住慢模型或长循环。
    agent_run_timeout_seconds: int = 180

    # 用户级滑动窗口限流：默认关闭，避免影响现有部署与测试；生产可按需开启。
    agent_rate_limit_enabled: bool = False
    agent_rate_limit_per_minute: int = 20
    agent_rate_limit_window_seconds: int = 60
    # SSE 事件队列上限：慢客户端导致堆积时形成背压，避免无限占内存。
    agent_sse_queue_maxsize: int = 256
    # 运行记录/消息保留天数：0 表示不自动清理；由 scripts/purge_agent_data.py 触发。
    agent_retention_days: int = 0

    # 副作用工具默认拒绝执行；确认风险后由环境配置显式开启。
    agent_allow_external_tools: bool = False
    agent_allow_paid_tools: bool = False

    # 联网搜索工具：tavily / serper，需同时配置 API Key 才会真正发请求。
    search_provider: str = "tavily"
    search_api_key: str | None = None

    @property
    def available_models(self) -> list[str]:
        """解析模型白名单：去重、去空，保证默认模型始终在列表里。"""
        candidates = [
            item.strip() for item in self.agent_models.split(",") if item.strip()
        ]
        default = self.openai_model.strip()
        if default and default not in candidates:
            candidates.insert(0, default)
        return candidates or ([default] if default else [])


settings = Settings()  # type: ignore[call-arg]
