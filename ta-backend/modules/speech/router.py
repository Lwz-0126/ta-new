"""语音接口：只做「收参数 -> 调 service -> 返回结果」。

TTS 成功时直接回音频二进制（不是 JSON），所以返回类型是 Response；
转写回 JSON，用 TranscribeResult 收口，远端多给的字段会被丢掉。
两个重接口都要登录：GPU 算力是花钱的，不能匿名刷。
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile
from fastapi.responses import StreamingResponse

from core.config import settings
from modules.auth.deps import get_current_user
from modules.auth.models import User
from modules.speech import service
from modules.speech.schemas import (
    SpeechHealth,
    TranscribeResult,
    TTSRequest,
    VoiceDeleted,
    VoiceInfo,
    VoiceList,
)

router = APIRouter(prefix="/speech", tags=["speech"])

CurrentUser = Annotated[User, Depends(get_current_user)]


@router.get("/health")
def health() -> SpeechHealth:
    """远端 TTS / ASR 连通性。不需要登录，方便部署探活。"""
    return SpeechHealth.model_validate(service.health())


@router.post("/tts")
def tts(req: TTSRequest, _user: CurrentUser) -> Response:
    """文本转语音，返回音频字节流。"""
    audio = service.synthesize(req.text, req.format, req.reference_id)
    return Response(
        content=audio,
        media_type=service.CONTENT_TYPES[req.format],
        headers={
            # inline：前端用 fetch 取 blob 再播放，标记成 attachment 会被浏览器/下载工具（如迅雷）
            # 当成文件下载接管，导致播放失败
            "Content-Disposition": f'inline; filename="tts.{req.format}"',
            # 同一段文本可缓存，避免重复烧 GPU
            "Cache-Control": "no-store",
        },
    )


@router.post("/tts/stream")
async def tts_stream(req: TTSRequest, _user: CurrentUser) -> StreamingResponse:
    """流式文本转语音：固定 WAV，边合成边返回，前端按 PCM 队列即时播放。

    先取第一块（WAV 头）再开始响应：远端连不上/报错时仍能返回正常的 JSON 错误。
    """
    stream = service.stream_synthesize(req.text, req.reference_id)
    try:
        first = await anext(stream)
    except StopAsyncIteration:
        await stream.aclose()
        raise service.SpeechFailed("TTS 返回空音频") from None
    except BaseException:
        await stream.aclose()
        raise

    async def body() -> AsyncIterator[bytes]:
        try:
            yield first
            async for chunk in stream:
                yield chunk
        finally:
            await stream.aclose()

    return StreamingResponse(
        body(),
        media_type="audio/wav",
        headers={
            "Content-Disposition": 'inline; filename="tts.wav"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/transcribe")
async def transcribe(
    _user: CurrentUser, file: Annotated[UploadFile, File()]
) -> TranscribeResult:
    """语音转文本，返回 text + 分段信息。"""
    data = await file.read()
    if not data:
        raise service.SpeechFailed("上传的音频为空")
    result = service.transcribe(file.filename or "audio.wav", data, file.content_type)
    return TranscribeResult.model_validate(result)


@router.get("/voices")
def voices(_user: CurrentUser) -> VoiceList:
    """已注册的参考音色列表（含默认 / 受保护标记）；默认音色排最前。"""
    default_id = settings.speech_tts_reference_id.strip() or None
    protected = service.protected_voice_ids()
    ids = service.list_voices()
    ids.sort(key=lambda voice_id: (voice_id != default_id, voice_id))
    return VoiceList(
        voices=[
            VoiceInfo(
                id=voice_id,
                is_default=voice_id == default_id,
                protected=voice_id in protected,
            )
            for voice_id in ids
        ],
        default_id=default_id,
    )


@router.post("/voices")
async def create_voice(
    _user: CurrentUser,
    id: Annotated[str, Form()],
    text: Annotated[str, Form()],
    file: Annotated[UploadFile, File()],
) -> VoiceInfo:
    """上传参考音频 + 逐字文本，注册一个新的参考音色（WAV 建议 10–30 秒）。"""
    data = await file.read()
    created = service.create_voice(id, text, data)
    return VoiceInfo.model_validate(created)


@router.delete("/voices/{voice_id}")
def delete_voice(voice_id: str, _user: CurrentUser) -> VoiceDeleted:
    """删除自定义音色；默认音色和内置音色受保护不能删。"""
    service.delete_voice(voice_id)
    return VoiceDeleted(deleted=True)
