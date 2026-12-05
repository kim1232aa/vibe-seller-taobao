"""Upstream-parity checks for the Web upload and image-stream parameters."""

from __future__ import annotations

import base64
import io
from types import SimpleNamespace

from PIL import Image
import pytest

from app.chatgpt_core import backend_image_mixin as image_mixin
from app.chatgpt_core.backend_image_mixin import (
    IMAGE_STREAM_TOTAL_TIMEOUT_MS,
    UPLOAD_PACING_SECONDS,
    ImageBackendMixin,
    image_stream_total_timeout,
    local_image_path,
)
from app.chatgpt_core.backend_multimodal import (
    decode_image_base64,
    upload_file,
)


def png_bytes(size: tuple[int, int] = (4, 2)) -> bytes:
    buffer = io.BytesIO()
    Image.new('RGB', size, (10, 20, 30)).save(buffer, format='PNG')
    return buffer.getvalue()


class FakeResponse:
    status_code = 200
    text = ''

    def __init__(self, payload=None):
        self._payload = payload or {}

    def json(self):
        return self._payload


class RecordingSession:
    """Records the call order so pacing can be asserted positionally."""

    def __init__(self, curl_options=None):
        self.calls: list[tuple] = []
        self.payloads: list[dict] = []
        if curl_options is not None:
            self.curl_options = curl_options

    def post(self, url, **kwargs):
        self.calls.append(('POST', url))
        if 'json' in kwargs:
            self.payloads.append(kwargs['json'])
        if url.endswith('/backend-api/files'):
            return FakeResponse({
                'file_id': 'file-abc',
                'upload_url': 'https://upload.example.com/blob',
            })
        return FakeResponse({})

    def put(self, url, **kwargs):
        self.calls.append(('PUT', url))
        return FakeResponse({})


class UploadBackend(ImageBackendMixin):
    def __init__(self, session):
        self.session = session
        self.base_url = 'https://chatgpt.example.com'
        self.user_agent = 'parity-test'
        self.sleep = lambda seconds: session.calls.append(('SLEEP', seconds))

    def _headers(self, path, extra=None):
        return dict(extra or {})


def test_local_image_path_only_matches_short_existing_files(tmp_path):
    target = tmp_path / '参考图.png'
    target.write_bytes(png_bytes())
    assert local_image_path(str(target)) == target
    assert local_image_path(str(tmp_path / 'missing.png')) is None
    assert local_image_path('data:image/png;base64,AAAA') is None
    assert local_image_path('A' * 600) is None
    assert local_image_path('') is None


def test_decode_image_base64_accepts_local_path_and_data_url(tmp_path):
    raw = png_bytes()
    target = tmp_path / 'local.png'
    target.write_bytes(raw)
    assert ImageBackendMixin._decode_image_base64(str(target)) == raw
    encoded = base64.b64encode(raw).decode('ascii')
    assert ImageBackendMixin._decode_image_base64(encoded) == raw
    assert ImageBackendMixin._decode_image_base64(
        f'data:image/png;base64,{encoded}'
    ) == raw
    assert decode_image_base64(str(target)) == raw


def test_upload_image_takes_basename_and_paces_before_put(tmp_path):
    raw = png_bytes()
    target = tmp_path / '商品主图.png'
    target.write_bytes(raw)
    session = RecordingSession()
    backend = UploadBackend(session)

    result = backend._upload_image(str(target))

    assert result['file_name'] == '商品主图.png'
    assert result['file_size'] == len(raw)
    assert result['width'] == 4
    assert result['height'] == 2
    assert session.calls[0][0] == 'POST'
    assert session.calls[1] == ('SLEEP', UPLOAD_PACING_SECONDS)
    assert session.calls[2][0] == 'PUT'
    assert session.calls[3][0] == 'POST'
    assert session.calls[3][1].endswith('/files/file-abc/uploaded')
    assert UPLOAD_PACING_SECONDS == 0.5


def test_upload_file_paces_before_put():
    session = RecordingSession()
    backend = UploadBackend(session)

    result = upload_file(backend, b'video-bytes', file_name='clip.mp4')

    assert result['file_id'] == 'file-abc'
    assert result['file_name'] == 'clip.mp4'
    assert session.calls[1] == ('SLEEP', UPLOAD_PACING_SECONDS)
    assert session.calls[2][0] == 'PUT'


def test_image_payload_keeps_history_and_training_disabled():
    session = RecordingSession()
    backend = UploadBackend(session)
    requirements = SimpleNamespace(token='req-token', proof_token='')

    backend._start_image_generation(
        'draw a mat',
        requirements,
        'conduit-token',
        'auto',
    )

    payload = session.payloads[-1]
    assert payload['history_and_training_disabled'] is False
    assert payload['system_hints'] == ['picture_v2']
    assert payload['paragen_cot_summary_display_override'] == 'allow'
    assert payload['force_parallel_switch'] == 'auto'
    assert payload['client_prepare_state'] == 'sent'
    assert payload['timezone_offset_min'] == -480


def test_image_stream_total_timeout_applies_and_restores(monkeypatch):
    option = 'TOTAL_TIMEOUT_MS'
    monkeypatch.setattr(
        image_mixin, '_curl_total_timeout_option', lambda: option
    )
    session = RecordingSession(curl_options={option: 999})
    seen = {}

    with image_stream_total_timeout(session):
        seen['during'] = session.curl_options[option]

    assert seen['during'] == IMAGE_STREAM_TOTAL_TIMEOUT_MS
    assert session.curl_options[option] == 999


def test_image_stream_total_timeout_removes_absent_option(monkeypatch):
    option = 'TOTAL_TIMEOUT_MS'
    monkeypatch.setattr(
        image_mixin, '_curl_total_timeout_option', lambda: option
    )
    session = RecordingSession(curl_options={})

    with image_stream_total_timeout(session):
        assert session.curl_options[option] == IMAGE_STREAM_TOTAL_TIMEOUT_MS

    assert option not in session.curl_options


def test_image_stream_total_timeout_restores_on_error(monkeypatch):
    option = 'TOTAL_TIMEOUT_MS'
    monkeypatch.setattr(
        image_mixin, '_curl_total_timeout_option', lambda: option
    )
    session = RecordingSession(curl_options={option: 42})

    with pytest.raises(RuntimeError):
        with image_stream_total_timeout(session):
            raise RuntimeError('stream blew up')

    assert session.curl_options[option] == 42


def test_image_stream_total_timeout_noop_without_curl(monkeypatch):
    monkeypatch.setattr(
        image_mixin, '_curl_total_timeout_option', lambda: None
    )
    session = RecordingSession()

    with image_stream_total_timeout(session):
        assert not hasattr(session, 'curl_options')
