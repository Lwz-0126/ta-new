"""语音模块单测：只测错误映射与音色管理，不依赖真实云端服务。"""

import io
import json
import wave
from collections.abc import Callable, Iterator

import httpx
import pytest

from modules.speech import service


def _mock_client(response: httpx.Response):
    def factory() -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(lambda request: response))

    return factory


def test_transcribe_hides_upstream_500_detail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        service, "_client", _mock_client(httpx.Response(500, text="Internal Server Error"))
    )

    with pytest.raises(service.SpeechFailed) as excinfo:
        service.transcribe("recording.wav", b"\x00" * 16, "audio/wav")

    detail = excinfo.value.detail
    assert "500" not in detail
    assert "Internal Server Error" not in detail
    assert detail == "语音识别处理失败，请重试；持续失败请缩短单次录音时长"


def test_transcribe_hides_upstream_4xx_detail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        service, "_client", _mock_client(httpx.Response(422, text='{"detail":"bad audio"}'))
    )

    with pytest.raises(service.SpeechFailed) as excinfo:
        service.transcribe("recording.wav", b"\x00" * 16, "audio/wav")

    assert excinfo.value.detail == "音频为空或格式无法解析，请重新录制"


# ---- 参考音色（音色管理） ----


def _mock_handler(handler: Callable[[httpx.Request], httpx.Response]):
    """按请求分发 mock 响应：handler(request) -> Response。"""

    def factory() -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(handler))

    return factory


def _wav(seconds: float, rate: int = 16_000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x00\x00" * int(seconds * rate))
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _reset_voice_cache() -> Iterator[None]:
    service._invalidate_voice_cache()
    yield
    service._invalidate_voice_cache()


def _voices_handler(ids: list[str], add_status: int = 200, delete_status: int = 200):
    """模拟远端 references 接口，并记录收到的请求。"""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/references/list":
            return httpx.Response(200, json={"success": True, "reference_ids": ids})
        if request.url.path == "/v1/references/add":
            if add_status >= 400:
                return httpx.Response(add_status, json={"success": False})
            return httpx.Response(200, json={"success": True, "reference_id": "new"})
        if request.url.path == "/v1/references/delete":
            if delete_status >= 400:
                return httpx.Response(delete_status, json={"success": False})
            return httpx.Response(200, json={"success": True})
        raise AssertionError(f"unexpected request: {request.method} {request.url.path}")

    return handler, seen


def test_create_voice_validates_inputs_without_calling_remote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden() -> httpx.Client:
        raise AssertionError("参数不合法时不该请求远端")

    monkeypatch.setattr(service, "_client", forbidden)
    wav = _wav(10)

    with pytest.raises(service.VoiceInvalid):
        service.create_voice("bad name!", "逐字文本", wav)
    with pytest.raises(service.VoiceInvalid):
        service.create_voice("ok-id", "   ", wav)
    with pytest.raises(service.VoiceInvalid):
        service.create_voice("ok-id", "逐字文本", b"not a wav")
    with pytest.raises(service.VoiceInvalid):
        service.create_voice("ok-id", "逐字文本", _wav(1))
    with pytest.raises(service.VoiceInvalid):
        service.create_voice("ok-id", "逐字文本", _wav(31))


def test_create_voice_registers_with_remote(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, seen = _voices_handler([])
    monkeypatch.setattr(service, "_client", _mock_handler(handler))

    created = service.create_voice("demo-1", " 你好，这是  参考文本。 ", _wav(10))

    assert created["id"] == "demo-1"
    list_requests = [req for req in seen if req.url.path == "/v1/references/list"]
    assert len(list_requests) == 1
    # 远端不声明 Accept JSON 会回 msgpack
    assert list_requests[0].headers["accept"] == "application/json"
    add_requests = [req for req in seen if req.url.path == "/v1/references/add"]
    assert len(add_requests) == 1
    add_req = add_requests[0]
    assert add_req.method == "POST"
    assert add_req.headers["content-type"].startswith("multipart/form-data")
    body = add_req.read().decode("utf-8", "replace")
    assert 'name="id"' in body and "demo-1" in body
    assert 'name="text"' in body and "你好，这是 参考文本。" in body
    assert 'name="audio"' in body


def test_create_voice_rejects_duplicate_id(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, seen = _voices_handler(["xiaojiao"])
    monkeypatch.setattr(service, "_client", _mock_handler(handler))

    with pytest.raises(service.VoiceExists):
        service.create_voice("xiaojiao", "逐字文本", _wav(10))
    assert not any(req.url.path == "/v1/references/add" for req in seen)


def test_create_voice_maps_remote_409_to_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, _ = _voices_handler([], add_status=409)
    monkeypatch.setattr(service, "_client", _mock_handler(handler))

    with pytest.raises(service.VoiceExists):
        service.create_voice("demo-1", "逐字文本", _wav(10))


def test_delete_voice_protects_default_and_builtin(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden() -> httpx.Client:
        raise AssertionError("受保护音色不该请求远端")

    monkeypatch.setattr(service, "_client", forbidden)
    for voice_id in service.protected_voice_ids():
        with pytest.raises(service.VoiceProtected):
            service.delete_voice(voice_id)


def test_delete_voice_requires_existing_id(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, _ = _voices_handler(["xiaojiao"])
    monkeypatch.setattr(service, "_client", _mock_handler(handler))

    with pytest.raises(service.VoiceNotFound):
        service.delete_voice("ghost")


def test_delete_voice_sends_json_reference_id(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, seen = _voices_handler(["xiaojiao", "demo-1"])
    monkeypatch.setattr(service, "_client", _mock_handler(handler))

    service.delete_voice("demo-1")

    delete_requests = [req for req in seen if req.method == "DELETE"]
    assert len(delete_requests) == 1
    assert delete_requests[0].url.path == "/v1/references/delete"
    assert json.loads(delete_requests[0].read()) == {"reference_id": "demo-1"}


def test_delete_voice_maps_remote_404_to_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, _ = _voices_handler(["xiaojiao", "demo-1"], delete_status=404)
    monkeypatch.setattr(service, "_client", _mock_handler(handler))

    with pytest.raises(service.VoiceNotFound):
        service.delete_voice("demo-1")


def test_synthesize_rejects_unknown_reference_id(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, seen = _voices_handler(["xiaojiao"])
    monkeypatch.setattr(service, "_client", _mock_handler(handler))

    with pytest.raises(service.VoiceNotFound):
        service.synthesize("你好", "wav", "ghost")
    assert not any(req.url.path == "/v1/tts" for req in seen)


def test_ensure_voice_ignores_list_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    monkeypatch.setattr(service, "_client", _mock_handler(handler))

    # 列表接口失败时不拦合成，交给合成请求自己报错
    service.ensure_voice("ghost")
