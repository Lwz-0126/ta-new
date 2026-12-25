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
    # 知识树生成使用的模型；留空沿用 openai_model（DeepSeek 当前推荐 deepseek-flash，即 V4.1 Flash）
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

    # ── 语音服务（云端 Fish Speech + faster-whisper，经本机 SSH 隧道访问）──
    # 本地模型和云端接口形状一致，换机器只改这两个地址。
    speech_tts_url: str = "http://127.0.0.1:25770"
    speech_asr_url: str = "http://127.0.0.1:25051"

    # 固定参考音色：远端 /v1/references 注册过的 reference_id。留空则每次随机采样，
    # 音色会不稳定（同一段文本每次都不一样，长文本切段后前后音色也会不同）。
    speech_tts_reference_id: str = ""
    # 采样种子：配合参考音色让每次 / 每段合成更稳定（远端不传则每次随机）。
    speech_tts_seed: int = 42
    # 内置音色（受保护、不能通过音色管理接口删除），多个用逗号分隔；
    # 默认音色本身始终受保护，不用在这里重复写。
    speech_protected_voices: str = "xiaojiao"

    # 单次请求上限（秒）：长文本合成会到几十秒，别按普通接口的 5 秒设
    speech_timeout_seconds: float = 120.0

    @property
    def speech_protected_voice_ids(self) -> set[str]:
        """解析受保护音色：内置音色 + 当前默认音色。"""
        ids = {item.strip() for item in self.speech_protected_voices.split(",")}
        default_id = self.speech_tts_reference_id.strip()
        if default_id:
            ids.add(default_id)
        ids.discard("")
        return ids

    # ── CORS（前端独立部署 / 直连后端时需要）─────────────────────────────
    # 逗号分隔的来源列表；dev 默认只放行 ta-webui 的 5173。
    # 生产环境填真实前端域名，例如 https://ta.example.com。
    # 填 "*" 会自动关闭 allow_credentials（浏览器不允许两者共存）。
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    @property
    def cors_allow_credentials(self) -> bool:
        # 浏览器规范：allow_origins=["*"] 与 credentials=true 不能同时生效
        return "*" not in self.cors_origin_list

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
