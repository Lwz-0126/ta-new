"""语音服务客户端：把 GPU 容器上的 TTS / ASR 包成后端可调的函数。

远端契约（与 speech-stack 保持一致，本地模型和云端同一套）：
  POST {tts}/v1/tts      JSON ServeTTSRequest  -> 音频二进制
  POST {asr}/transcribe  multipart 字段 file   -> {text, language, duration, segments}
  GET  {tts}/v1/health / {asr}/health          -> {"status": "ok"}

本文件只做三件事：发请求、合成前的文本预处理、把失败翻译成 ServiceError。
地址全部来自配置，换机器 / 换模型只改 .env，不动代码。
"""

import io
import logging
import re
import time
import wave
from collections.abc import AsyncIterator

import httpx
import zhconv

from core.config import settings
from core.errors import ServiceError

logger = logging.getLogger(__name__)

# 远端格式 -> Content-Type；pcm 是无头的裸流，只能按流处理
CONTENT_TYPES = {
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "opus": "audio/ogg",
    "pcm": "audio/pcm",
}

# 货币符号直接进模型会让发音失控：实测「价格是￥199」连跑三次得到三份不同
# 音频，ASR 分别听成「价格适应悠有求」「价格是EU9」「价格是199」。
# 换成中文词之后完全正常，所以统一在送远端前替换掉。
_CURRENCY_WORDS = {
    "￥": "人民币",
    "¥": "人民币",
    "$": "美元",
    "€": "欧元",
    "£": "英镑",
}

_DIGITS = "零一二三四五六七八九"
_SMALL_UNITS = ("", "十", "百", "千")
_BIG_UNITS = ("", "万", "亿")


def _section_to_cn(section: int) -> str:
    """把 1–9999 的一段整数转成中文（含按位补零）。"""
    parts: list[str] = []
    pending_zero = False
    for pos in range(3, -1, -1):
        digit = section // (10**pos) % 10
        if digit == 0:
            if parts:
                pending_zero = True
            continue
        if pending_zero:
            parts.append("零")
            pending_zero = False
        parts.append(_DIGITS[digit] + _SMALL_UNITS[pos])
    text = "".join(parts)
    return text


def _int_to_cn(value: int) -> str:
    if value == 0:
        return _DIGITS[0]
    if value < 0:
        return "负" + _int_to_cn(-value)
    original = value
    groups: list[int] = []
    while value > 0:
        groups.append(value % 10000)
        value //= 10000
    if len(groups) > len(_BIG_UNITS):
        return str(original)
    parts: list[str] = []
    need_zero = False
    for idx in range(len(groups) - 1, -1, -1):
        section = groups[idx]
        if section == 0:
            need_zero = bool(parts)
            continue
        if need_zero or (parts and section < 1000):
            parts.append("零")
        need_zero = False
        parts.append(_section_to_cn(section) + _BIG_UNITS[idx])
    text = "".join(parts)
    # 10–19 读作「十X」而不是「一十X」（只在整串开头成立）
    if text.startswith("一十"):
        text = text[1:]
    return text


def _number_to_cn(num: str) -> str:
    """把阿拉伯数字串（可带小数）转成中文读法。"""
    if len(num.split(".", 1)[0].lstrip("0")) > 12:
        return num  # 超长数字不硬转，避免丢位
    if "." in num:
        integer, fraction = num.split(".", 1)
        return f"{_int_to_cn(int(integer))}点" + "".join(
            _DIGITS[int(digit)] for digit in fraction
        )
    return _int_to_cn(int(num))


# 模型对「数字紧贴 %」的读音不稳定：实测「折扣50%」4 次里 3 次读成「折扣5%」
# 或「折扣百分之虎」，且时长缩水。预写成「百分之五十」后连跑 3 次全对。
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[%％]")


def _expand_percent(text: str) -> str:
    return _PERCENT_RE.sub(lambda m: "百分之" + _number_to_cn(m.group(1)), text)


def normalize_for_tts(text: str) -> str:
    """合成前的文本预处理：货币符号、百分比换成中文读法，并压缩多余空白。

    多余空格会干扰断句，模型对 "你好  世界" 和 "你好 世界" 的处理不一样。
    """
    for symbol, word in _CURRENCY_WORDS.items():
        text = text.replace(symbol, word)
    text = _expand_percent(text)
    return re.sub(r"\s+", " ", text).strip()


# 远端单次生成超过 ~190 字就会撞 1024 token 上限并在 VQ 解码阶段 OOM（实测
# 200 字必 500）。后端按标点切成不超过 120 字的段逐段合成，再把音频拼起来。
MAX_CHUNK_CHARS = 120
_MIN_BREAK_CHARS = 40
_SENTENCE_END = "。！？；!?;…\n"
_CLAUSE_END = "，、,：:"
_CLOSERS = "”’」』）)】]\"'"


def _find_break(window: str, marks: str) -> int:
    """window 内最后一个 marks 标点之后的位置（吞掉紧跟的引号/括号），找不到返回 0。"""
    for idx in range(len(window) - 1, -1, -1):
        if window[idx] in marks:
            end = idx + 1
            while end < len(window) and window[end] in _CLOSERS:
                end += 1
            return end
    return 0


def split_for_tts(
    text: str,
    max_chars: int = MAX_CHUNK_CHARS,
    min_break_chars: int = _MIN_BREAK_CHARS,
) -> list[str]:
    """按标点把长文本切成不超过 max_chars 的段落；短文本原样返回。"""
    text = text.strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]
    chunks: list[str] = []
    rest = text
    while len(rest) > max_chars:
        window = rest[:max_chars]
        cut = _find_break(window, _SENTENCE_END)
        if cut < min_break_chars:
            cut = _find_break(window, _CLAUSE_END)
        if cut < min_break_chars:
            cut = max_chars
            # 硬切时别把英文单词/数字从中间截断
            while (
                cut > min_break_chars
                and rest[cut - 1].isascii()
                and rest[cut - 1].isalnum()
                and rest[cut].isascii()
                and rest[cut].isalnum()
            ):
                cut -= 1
        chunks.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        chunks.append(rest)
    return [chunk for chunk in chunks if chunk]


class SpeechUnavailable(ServiceError):
    """连不上远端：容器关机、端口没映射、服务没起来。"""

    code = "SPEECH_UNAVAILABLE"
    default_detail = "语音服务不可用，请稍后重试"


class SpeechFailed(ServiceError):
    """连上了但处理失败：远端 4xx/5xx、超时、返回空音频。"""

    code = "SPEECH_FAILED"
    default_detail = "语音服务处理失败"


class VoiceInvalid(ServiceError):
    """音色参数不合法：名称格式、逐字文本为空、参考音频格式/时长不符合要求。"""

    code = "SPEECH_VOICE_INVALID"
    default_detail = "音色参数不合法"


class VoiceExists(ServiceError):
    """音色名称已存在（重名）。"""

    code = "SPEECH_VOICE_EXISTS"
    default_detail = "音色名称已存在，请换一个"
    status_code = 409


class VoiceNotFound(ServiceError):
    """音色不存在：已被删除或从未注册。"""

    code = "SPEECH_VOICE_NOT_FOUND"
    default_detail = "音色不存在"
    status_code = 404


class VoiceProtected(ServiceError):
    """内置音色或默认音色不允许删除。"""

    code = "SPEECH_VOICE_PROTECTED"
    default_detail = "内置或默认音色不能删除"
    status_code = 400


def _client() -> httpx.Client:
    # connect 超时给短一点，连不上要快速失败，别让请求挂 60 秒。
    # trust_env=False：远端是固定的内网 IP，不该被开发机/容器里残留的
    # HTTP_PROXY 转手给代理（代理会把内网请求挡成 403）。
    return httpx.Client(
        timeout=httpx.Timeout(settings.speech_timeout_seconds, connect=5.0),
        trust_env=False,
    )


def _tts_payload(
    text: str, audio_format: str, reference_id: str | None
) -> dict[str, object]:
    """组装远端 TTS 请求体：固定参考音色 + 种子，保证跨段音色一致。"""
    payload: dict[str, object] = {"text": text, "format": audio_format}
    # 请求没指定音色时用配置的固定参考音色；没有参考音色时模型每次随机采样音色，
    # 会导致同一句话每次播报音色不同、长文本切段后前后音色不一致。
    ref = reference_id or settings.speech_tts_reference_id or None
    if ref:
        payload["reference_id"] = ref
        # 缓存已编码的参考音频，多段合成时不用每段重新编码
        payload["use_memory_cache"] = "on"
        payload["seed"] = settings.speech_tts_seed
    return payload


def _request_tts(text: str, audio_format: str, reference_id: str | None) -> bytes:
    """调一次远端 TTS，返回单段音频字节。"""
    payload = _tts_payload(text, audio_format, reference_id)
    try:
        with _client() as client:
            resp = client.post(f"{settings.speech_tts_url}/v1/tts", json=payload)
            resp.raise_for_status()
            audio = resp.content
    except httpx.HTTPStatusError as exc:
        raise SpeechFailed(
            f"TTS 返回 {exc.response.status_code}: {exc.response.text[:200]}"
        ) from None
    except httpx.HTTPError:
        raise SpeechUnavailable("TTS 服务连不上，检查 GPU 容器是否在运行") from None
    if not audio:
        raise SpeechFailed("TTS 返回空音频")
    return audio


def _merge_wav(parts: list[bytes]) -> bytes:
    """把多段同参数的 WAV 拼成一段（重写 RIFF 头，PCM 数据原样追加）。"""
    buffer = io.BytesIO()
    expected: tuple[int, int, int] | None = None
    with wave.open(buffer, "wb") as out:
        for idx, data in enumerate(parts):
            try:
                with wave.open(io.BytesIO(data), "rb") as src:
                    params = (
                        src.getnchannels(),
                        src.getsampwidth(),
                        src.getframerate(),
                    )
                    if expected is None:
                        expected = params
                        out.setnchannels(params[0])
                        out.setsampwidth(params[1])
                        out.setframerate(params[2])
                    elif params != expected:
                        raise SpeechFailed(f"第 {idx + 1} 段音频参数不一致，无法拼接")
                    out.writeframes(src.readframes(src.getnframes()))
            except wave.Error, EOFError:
                raise SpeechFailed(
                    f"第 {idx + 1} 段音频不是合法 WAV，无法拼接"
                ) from None
    return buffer.getvalue()


def synthesize(
    text: str, audio_format: str = "wav", reference_id: str | None = None
) -> bytes:
    """调远端 TTS，返回音频字节。长文本按标点切段合成后拼接。"""
    ensure_voice(reference_id)
    chunks = split_for_tts(normalize_for_tts(text))
    if not chunks:
        raise SpeechFailed("文本为空")
    if len(chunks) > 1 and audio_format == "opus":
        # Ogg/Opus 各段是独立逻辑流，直接拼字节播不了；wav / pcm / mp3 可拼
        raise SpeechFailed("长文本暂不支持 opus 格式，请改用 wav")
    parts: list[bytes] = []
    for chunk in chunks:
        try:
            parts.append(_request_tts(chunk, audio_format, reference_id))
        except SpeechFailed as exc:
            if len(chunks) == 1:
                raise
            raise SpeechFailed(
                f"第 {len(parts) + 1}/{len(chunks)} 段合成失败：{exc.detail}"
            ) from None
    if len(parts) == 1:
        return parts[0]
    if audio_format == "wav":
        return _merge_wav(parts)
    # pcm 是无头裸流、mp3 是逐帧流，同参数拼接后播放器可连续解码
    return b"".join(parts)


# ---- 流式合成 ----
# 远端 /v1/tts 的 streaming 只有把文本用 <|speaker:N|> 标签切成多段才会逐段产出音频：
# 无标签时 S2-Pro 把整段文本当一个 batch，全部生成完才一次性返回（实测 135 字约 40s
# 才收到第一块）。每段前加同一个 <|speaker:0|> 标签后，模型按段连续生成、每段生成完
# 立刻从流里吐出 PCM；speaker:0 对齐参考音色的说话人，段间音色保持一致。
STREAM_SPEAKER_TAG = "<|speaker:0|>"
# 先按标点细切成不超过 22 字的句/分句单元，再合并成朗读段
STREAM_SPLIT_CHARS = 22
# 合并后每个朗读段的字数上限：约 9 秒音频；段间约有 0.2 秒余量，播放比合成快
STREAM_CHUNK_CHARS = 40
# 首段最少字数：太短会出现「第一段播完下一段还没合成好」（实测 15 字会停 0.3~0.6s）
STREAM_FIRST_MIN_CHARS = 26
# 远端按字节数把相邻 speaker 段合并成 batch；100 字节约 30 个中文字，一段一批
STREAM_CHUNK_LENGTH = 100
# 单次请求远端的文本上限：多 batch 会逐批累积上下文，太长 prefill 变慢；组间重开请求
STREAM_GROUP_CHARS = 160


def _merge_stream_segments(segments: list[str]) -> list[str]:
    """把按标点切出的句子/分句合并成 26~40 字的朗读段。"""
    merged: list[str] = []
    current = ""
    for segment in segments:
        candidate = f"{current}{segment}" if current else segment
        if current and len(candidate) > STREAM_CHUNK_CHARS:
            merged.append(current)
            current = segment
        else:
            current = candidate
        if len(current) >= STREAM_FIRST_MIN_CHARS:
            merged.append(current)
            current = ""
    if current:
        merged.append(current)
    return merged


def build_stream_groups(text: str) -> list[list[str]]:
    """预处理并分组：返回若干组朗读段，组内一次流式请求，每组每段带 speaker 标签。"""
    normalized = normalize_for_tts(text)
    if not normalized:
        raise SpeechFailed("文本为空")
    segments = _merge_stream_segments(
        split_for_tts(normalized, STREAM_SPLIT_CHARS, min_break_chars=8)
    )
    groups: list[list[str]] = []
    current: list[str] = []
    size = 0
    for segment in segments:
        if current and size + len(segment) > STREAM_GROUP_CHARS:
            groups.append(current)
            current = []
            size = 0
        current.append(segment)
        size += len(segment)
    if current:
        groups.append(current)
    return groups


def _wav_header_offset(header: bytes) -> int:
    """解析流式 WAV 头，返回 PCM 起始偏移；流式头的 data 长度为 0xFFFFFFFF。"""
    if len(header) < 44 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
        raise SpeechFailed("TTS 返回的不是 WAV 音频")
    pos = 12
    while pos + 8 <= len(header):
        chunk_id = header[pos : pos + 4]
        size = int.from_bytes(header[pos + 4 : pos + 8], "little")
        if chunk_id == b"data":
            return pos + 8
        pos += 8 + size + (size & 1)
    raise SpeechFailed("TTS 返回的 WAV 头缺少 data 块")


async def stream_synthesize(
    text: str, reference_id: str | None = None
) -> AsyncIterator[bytes]:
    """流式合成：按组请求远端 streaming TTS，边收边产出连续的 WAV 字节。

    第一组带 WAV 头原样输出，后续组各自只取 PCM 追加。路由先取第一块再返回
    StreamingResponse，这样远端连不上 / 返回错误时还能以正常 JSON 错误响应，
    而不是 200 之后半路断流。
    """
    ensure_voice(reference_id)
    groups = build_stream_groups(text)
    timeout = httpx.Timeout(settings.speech_timeout_seconds, connect=5.0)
    expected_header: bytes | None = None
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        for group_index, segments in enumerate(groups):
            payload = _tts_payload(
                "".join(f"{STREAM_SPEAKER_TAG}{segment}" for segment in segments),
                "wav",
                reference_id,
            )
            payload["streaming"] = True
            payload["chunk_length"] = STREAM_CHUNK_LENGTH
            try:
                stream_cm = client.stream(
                    "POST", f"{settings.speech_tts_url}/v1/tts", json=payload
                )
                response = await stream_cm.__aenter__()
            except httpx.HTTPError:
                raise SpeechUnavailable("TTS 服务连不上，检查 GPU 容器是否在运行") from None
            try:
                if response.status_code >= 400:
                    detail = (await response.aread()).decode("utf-8", "replace")[:200]
                    raise SpeechFailed(f"TTS 返回 {response.status_code}: {detail}")
                header_buf = b""
                header_done = False
                pcm_bytes = 0
                try:
                    async for chunk in response.aiter_bytes():
                        if not header_done:
                            header_buf += chunk
                            if len(header_buf) < 44:
                                continue
                            header_offset = _wav_header_offset(header_buf)
                            header = header_buf[:header_offset]
                            if expected_header is None:
                                expected_header = header
                            elif header != expected_header:
                                raise SpeechFailed("多段音频参数不一致，无法拼接")
                            header_done = True
                            chunk = header_buf[header_offset:]
                            if group_index == 0:
                                yield header
                            if not chunk:
                                continue
                        pcm_bytes += len(chunk)
                        yield chunk
                except httpx.HTTPError:
                    raise SpeechUnavailable("TTS 流中断，检查 GPU 容器是否在运行") from None
                if not header_done or pcm_bytes == 0:
                    raise SpeechFailed("TTS 返回空音频")
            finally:
                await stream_cm.__aexit__(None, None, None)


def _to_simplified(text: str) -> str:
    """繁→简兜底：whisper 在带噪语音上偶尔输出繁体字。"""
    return zhconv.convert(text, "zh-cn")


def transcribe(filename: str, data: bytes, content_type: str | None) -> dict:
    """调远端 ASR，返回原始 JSON（由路由用响应模型收口）。"""
    files = {"file": (filename, data, content_type or "application/octet-stream")}
    try:
        with _client() as client:
            resp = client.post(f"{settings.speech_asr_url}/transcribe", files=files)
            resp.raise_for_status()
            result = resp.json()
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        # 远端状态码和原始 body 只写日志：常见是极短录音解码失败返回 500，
        # 原文透传到前端就是「ASR 返回 500: Internal Server Error」这种不可读提示。
        logger.warning(
            "ASR 转写失败: status=%s filename=%s content_type=%s bytes=%d body=%s",
            status_code,
            filename,
            content_type,
            len(data),
            exc.response.text[:500],
        )
        if status_code >= 500:
            raise SpeechFailed(
                "语音识别处理失败，请重试；持续失败请缩短单次录音时长"
            ) from None
        raise SpeechFailed("音频为空或格式无法解析，请重新录制") from None
    except httpx.HTTPError:
        raise SpeechUnavailable("ASR 服务连不上，检查 GPU 容器是否在运行") from None
    if isinstance(result, dict):
        if isinstance(result.get("text"), str):
            result["text"] = _to_simplified(result["text"])
        for segment in result.get("segments") or []:
            if isinstance(segment, dict) and isinstance(segment.get("text"), str):
                segment["text"] = _to_simplified(segment["text"])
    return result


def _probe(url: str) -> tuple[bool, str]:
    """探一个健康检查地址；任何异常都算不健康，不往外抛。"""
    try:
        with httpx.Client(timeout=httpx.Timeout(5.0), trust_env=False) as client:
            resp = client.get(url)
            resp.raise_for_status()
            return True, resp.text[:120]
    except httpx.HTTPError as exc:
        return False, f"{type(exc).__name__}: {exc}"


def health() -> dict[str, dict[str, object]]:
    """并发查两边健康状态，任一挂了也照常返回，前端据此降级。"""
    tts_ok, tts_detail = _probe(f"{settings.speech_tts_url}/v1/health")
    asr_ok, asr_detail = _probe(f"{settings.speech_asr_url}/health")
    return {
        "tts": {"ok": tts_ok, "detail": tts_detail},
        "asr": {"ok": asr_ok, "detail": asr_detail},
    }


# ---- 参考音色（音色管理） ----
# 远端 /v1/references 接口：
#   GET    /v1/references/list    -> {"success": true, "reference_ids": [...]}
#   POST   /v1/references/add     multipart(id / text / audio) -> 409 已存在、400 参数错误
#   DELETE /v1/references/delete  JSON {"reference_id": ...} -> 404 不存在
# 参考音频要求：单人干净人声 10–30 秒 + 与录音逐字一致（含标点）的文本。文本会被存成
# sample.lab 作为音色的文本对齐基准，对不上不会报错，但合成质量会明显下降。

# 只允许字母、数字、- 和 _：比远端（还允许空格）稍严，避免目录名 / URL 出问题
_VOICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
VOICE_MIN_SECONDS = 3.0
VOICE_MAX_SECONDS = 30.0
VOICE_MAX_BYTES = 8 * 1024 * 1024
VOICE_MAX_TEXT_CHARS = 500
# 合成前校验 reference_id 是否存在用的短缓存，避免每次合成多问一次远端列表
_VOICE_CACHE_TTL_SECONDS = 15.0
_voice_cache: list[str] | None = None
_voice_cache_at = 0.0


def _invalidate_voice_cache() -> None:
    global _voice_cache, _voice_cache_at
    _voice_cache = None
    _voice_cache_at = 0.0


def list_voices(use_cache: bool = False) -> list[str]:
    """远端已注册的参考音色 id 列表。"""
    global _voice_cache, _voice_cache_at
    now = time.monotonic()
    if (
        use_cache
        and _voice_cache is not None
        and now - _voice_cache_at < _VOICE_CACHE_TTL_SECONDS
    ):
        return list(_voice_cache)
    try:
        with _client() as client:
            # 远端按 Accept 决定返回 JSON 还是 msgpack：不声明会拿到 application/msgpack
            resp = client.get(
                f"{settings.speech_tts_url}/v1/references/list",
                headers={"Accept": "application/json"},
            )
            resp.raise_for_status()
            result = resp.json()
    except httpx.HTTPStatusError as exc:
        logger.warning(
            "获取音色列表失败: status=%s body=%s",
            exc.response.status_code,
            exc.response.text[:200],
        )
        raise SpeechFailed("获取音色列表失败，请稍后再试") from None
    except httpx.HTTPError:
        raise SpeechUnavailable("TTS 服务连不上，检查 GPU 容器是否在运行") from None
    raw = result.get("reference_ids") if isinstance(result, dict) else None
    voices = [str(item) for item in raw] if isinstance(raw, list) else []
    _voice_cache = voices
    _voice_cache_at = now
    return list(voices)


def protected_voice_ids() -> set[str]:
    """不允许删除的音色：默认音色 + 配置的内置音色（xiaojiao 等）。"""
    return settings.speech_protected_voice_ids


def _wav_seconds(data: bytes) -> float:
    """解析 WAV 头算时长（秒）；不是合法 WAV 直接按参数错误处理。"""
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            frames = wav.getnframes()
            rate = wav.getframerate()
    except (wave.Error, EOFError, OSError):
        raise VoiceInvalid("参考音频需为 WAV 格式，请重新选择或录制") from None
    if frames <= 0 or rate <= 0:
        raise VoiceInvalid("参考音频为空，请重新录制或选择")
    return frames / rate


def create_voice(voice_id: str, text: str, audio: bytes) -> dict[str, object]:
    """注册参考音色：校验输入 -> 调远端 /v1/references/add。"""
    voice_id = voice_id.strip()
    if not _VOICE_ID_RE.match(voice_id):
        raise VoiceInvalid("音色名称只能用字母、数字、- 和 _，最长 40 个字符")
    voice_text = re.sub(r"\s+", " ", text).strip()
    if not voice_text:
        raise VoiceInvalid("逐字文本不能为空，请填写与录音一致的文字")
    if len(voice_text) > VOICE_MAX_TEXT_CHARS:
        raise VoiceInvalid(f"逐字文本最多 {VOICE_MAX_TEXT_CHARS} 字")
    if not audio:
        raise VoiceInvalid("参考音频为空，请重新录制或选择")
    if len(audio) > VOICE_MAX_BYTES:
        raise VoiceInvalid("参考音频文件过大（不超过 8MB / 30 秒）")
    seconds = _wav_seconds(audio)
    if seconds < VOICE_MIN_SECONDS:
        raise VoiceInvalid(f"参考音频太短（{seconds:.1f} 秒），至少 3 秒，建议 10–30 秒")
    if seconds > VOICE_MAX_SECONDS:
        raise VoiceInvalid(f"参考音频太长（{seconds:.1f} 秒），最多 30 秒")
    # 先查一次列表：重名在这里先拦住，避免远端 409 的英文提示透到前端
    if voice_id in list_voices(use_cache=False):
        raise VoiceExists(f"音色名称「{voice_id}」已存在，请换一个")
    try:
        with _client() as client:
            resp = client.post(
                f"{settings.speech_tts_url}/v1/references/add",
                data={"id": voice_id, "text": voice_text},
                files={"audio": (f"{voice_id}.wav", audio, "audio/wav")},
            )
            resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        logger.warning(
            "注册音色失败: id=%s status=%s body=%s",
            voice_id,
            status_code,
            exc.response.text[:300],
        )
        if status_code == 409:
            raise VoiceExists(f"音色名称「{voice_id}」已存在，请换一个") from None
        if status_code == 400:
            raise VoiceInvalid("音色音频或文本不符合要求，请检查后重试") from None
        raise SpeechFailed("音色注册失败，请稍后再试") from None
    except httpx.HTTPError:
        raise SpeechUnavailable("TTS 服务连不上，检查 GPU 容器是否在运行") from None
    _invalidate_voice_cache()
    return {"id": voice_id, "is_default": False, "protected": False}


def delete_voice(voice_id: str) -> None:
    """删除自定义音色：默认音色 / 内置音色不可删，不存在返回 404。"""
    voice_id = voice_id.strip()
    if not _VOICE_ID_RE.match(voice_id):
        raise VoiceInvalid("音色名称不合法")
    if voice_id in protected_voice_ids():
        raise VoiceProtected(f"「{voice_id}」是默认或内置音色，不能删除")
    if voice_id not in list_voices(use_cache=False):
        raise VoiceNotFound(f"音色「{voice_id}」不存在")
    try:
        with _client() as client:
            resp = client.request(
                "DELETE",
                f"{settings.speech_tts_url}/v1/references/delete",
                json={"reference_id": voice_id},
            )
            resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        logger.warning(
            "删除音色失败: id=%s status=%s body=%s",
            voice_id,
            status_code,
            exc.response.text[:300],
        )
        if status_code == 404:
            raise VoiceNotFound(f"音色「{voice_id}」不存在") from None
        raise SpeechFailed("删除音色失败，请稍后再试") from None
    except httpx.HTTPError:
        raise SpeechUnavailable("TTS 服务连不上，检查 GPU 容器是否在运行") from None
    _invalidate_voice_cache()


def ensure_voice(voice_id: str | None) -> None:
    """显式指定的音色必须存在：远端遇到不存在的 id 会先建空目录再失败。"""
    if not voice_id:
        return
    try:
        known = list_voices(use_cache=True)
    except ServiceError:
        # 列表都查不到时不拦合成，让合成请求按原逻辑处理并报错
        return
    if voice_id not in known:
        raise VoiceNotFound(f"音色「{voice_id}」不存在或已被删除")
