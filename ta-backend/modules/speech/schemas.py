"""语音模块的请求 / 响应模型：只描述接口外形。

TTS 返回的是音频二进制，不是 JSON，所以没有对应的响应模型；
转写结果按远端契约（text / language / duration / segments）建模。
"""

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class TTSRequest(BaseModel):
    """文本转语音的请求体。"""

    text: str = Field(min_length=1, max_length=2000)
    # 远端支持 wav / mp3 / opus / pcm；默认 wav，前端 <audio> 直接能播
    format: Literal["wav", "mp3", "opus", "pcm"] = "wav"
    # 可选：远端已注册的参考音色 id（不填用模型默认音色）
    reference_id: str | None = None

    @field_validator("text")
    @classmethod
    def _require_visible_text(cls, value: str) -> str:
        """全是空白也算空：远端收到空串会返回 200 + 一段噪声音频，必须在这里拦住。"""
        stripped = value.strip()
        if not stripped:
            raise ValueError("文本不能为空")
        return stripped


class TranscribeSegment(BaseModel):
    start: float
    end: float
    text: str


class TranscribeResult(BaseModel):
    """语音转文本的结果。"""

    text: str
    language: str | None = None
    duration: float | None = None
    segments: list[TranscribeSegment] = []


class ServiceHealth(BaseModel):
    ok: bool
    detail: str


class SpeechHealth(BaseModel):
    """两个远端服务的连通性，给运维/前端做降级判断用。"""

    tts: ServiceHealth
    asr: ServiceHealth


class VoiceInfo(BaseModel):
    """一个已注册的参考音色。"""

    id: str
    # 当前配置的默认音色（不指定 reference_id 时用它）
    is_default: bool = False
    # 默认音色 / 内置音色：不允许删除
    protected: bool = False


class VoiceList(BaseModel):
    """音色列表：voices 默认音色排最前。"""

    voices: list[VoiceInfo] = []
    default_id: str | None = None


class VoiceDeleted(BaseModel):
    """删除音色的结果。"""

    deleted: bool
