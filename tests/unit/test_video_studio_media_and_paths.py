"""Tests for safe path containment, FFmpeg/ffprobe resolution & synthesis."""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess

from PIL import Image, ImageDraw
import pytest

from app.video_studio import VideoStudioError, media
from app.video_studio.media import (
    compose_video_sync,
    normalize_probe_payload,
    probe_audio_duration_sync,
    probe_media_sync,
    resolve_canvas_dimensions,
    resolve_ffmpeg_bin,
    resolve_ffprobe_bin,
    subprocess_no_window_kwargs,
)
from app.video_studio.safe_paths import (
    ensure_outside_repo,
    get_video_studio_root,
    validate_and_decode_image_bytes,
    validate_safe_local_image_path,
)

pytestmark = pytest.mark.unit


def _make_image_file(
    target: Path, color: tuple[int, int, int], size: tuple[int, int] = (320, 320)
) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new('RGB', size, color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, size[0] - 40, size[1] - 40], fill=(35, 95, 190))
    fmt = 'PNG' if target.suffix.lower() == '.png' else 'JPEG'
    img.save(target, format=fmt)
    return target


def _make_sample_mp3(target: Path, duration: float = 1.0) -> Path:
    ffmpeg_bin = resolve_ffmpeg_bin()
    target.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [
            ffmpeg_bin,
            '-y',
            '-f',
            'lavfi',
            '-i',
            'anullsrc=r=16000:cl=mono',
            '-t',
            f'{duration:.2f}',
            '-c:a',
            'libmp3lame',
            str(target),
        ],
        capture_output=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr.decode('utf-8', 'replace')
    return target


def test_user_data_dir_must_be_outside_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    inside = repo_root / 'app' / 'video_studio'
    with pytest.raises(VideoStudioError) as exc_info:
        ensure_outside_repo(inside)
    assert exc_info.value.code == 'OUTPUT_DIR_INSIDE_REPO'

    monkeypatch.setenv('VIBE_HOME', str(tmp_path / 'vibe_home'))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    root = get_video_studio_root()
    assert root == tmp_path / 'vibe_home' / 'video_studio'


def test_safe_local_image_path_rejects_traversal_symlinks_and_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vibe_home = tmp_path / 'vibe_home'
    stores_dir = vibe_home / 'stores' / 'tb_demo'
    stores_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('VIBE_HOME', str(vibe_home))
    monkeypatch.delenv('VIDEO_STUDIO_ALLOWED_DIRS', raising=False)

    valid_img = _make_image_file(stores_dir / 'prod_01.jpg', (245, 245, 245))
    assert validate_safe_local_image_path(str(valid_img)) == valid_img.resolve()
    assert (
        validate_safe_local_image_path('tb_demo/prod_01.jpg')
        == valid_img.resolve()
    )

    # Traversal rejected
    with pytest.raises(VideoStudioError) as trav:
        validate_safe_local_image_path('../outside.jpg')
    assert trav.value.code == 'PATH_TRAVERSAL'

    # Outside authorized roots rejected
    outside = _make_image_file(tmp_path / 'outside.jpg', (200, 200, 200))
    with pytest.raises(VideoStudioError) as out_err:
        validate_safe_local_image_path(str(outside))
    assert out_err.value.code == 'PATH_OUTSIDE_ALLOWED_ROOT'

    # Hidden / credential filenames rejected
    hidden = _make_image_file(stores_dir / '.hidden.jpg', (200, 200, 200))
    with pytest.raises(VideoStudioError):
        validate_safe_local_image_path(str(hidden))

    fake_secret = vibe_home / 'vision.json'
    fake_secret.write_text('{}', encoding='utf-8')
    with pytest.raises(VideoStudioError):
        validate_safe_local_image_path(str(fake_secret))

    # Corrupt bytes masquerading as .jpg rejected
    corrupt = stores_dir / 'bad.jpg'
    corrupt.write_bytes(b'not-an-image-at-all')
    with pytest.raises(VideoStudioError) as bad_err:
        validate_safe_local_image_path(str(corrupt))
    assert bad_err.value.code == 'INVALID_IMAGE_BYTES'

    # Allowed dirs env extension works
    extra_dir = tmp_path / 'extra_assets'
    extra_img = _make_image_file(extra_dir / 'hero.png', (230, 240, 250))
    monkeypatch.setenv('VIDEO_STUDIO_ALLOWED_DIRS', str(extra_dir))
    assert validate_safe_local_image_path(str(extra_img)) == extra_img.resolve()


def test_validate_uploaded_image_bytes_checks_format_and_empty() -> None:
    with pytest.raises(VideoStudioError) as empty_err:
        validate_and_decode_image_bytes(b'')
    assert empty_err.value.code == 'EMPTY_IMAGE'

    buf = io.BytesIO()
    Image.new('RGB', (120, 160), (220, 220, 220)).save(buf, format='PNG')
    w, h, ext = validate_and_decode_image_bytes(buf.getvalue(), filename='x.png')
    assert (w, h, ext) == (120, 160, 'png')


def test_ffmpeg_and_ffprobe_env_resolution_cross_platform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_dir = tmp_path / 'bin'
    fake_dir.mkdir()
    fake_ffmpeg = fake_dir / ('ffmpeg.exe' if Path('.').drive else 'ffmpeg')
    fake_ffprobe = fake_dir / ('ffprobe.exe' if Path('.').drive else 'ffprobe')
    fake_ffmpeg.write_bytes(b'bin')
    fake_ffprobe.write_bytes(b'bin')

    monkeypatch.setenv('VIDEO_STUDIO_FFMPEG_BIN', str(fake_ffmpeg))
    monkeypatch.delenv('VIDEO_STUDIO_FFPROBE_BIN', raising=False)
    monkeypatch.delenv('FFPROBE_BIN', raising=False)
    monkeypatch.delenv('FFPROBE_PATH', raising=False)

    assert resolve_ffmpeg_bin() == str(fake_ffmpeg)
    # Sibling ffprobe resolved automatically from ffmpeg's folder
    assert resolve_ffprobe_bin() == str(fake_ffprobe)

    monkeypatch.setenv('VIDEO_STUDIO_FFMPEG_BIN', str(tmp_path / 'missing_ffmpeg'))
    with pytest.raises(VideoStudioError) as missing_err:
        resolve_ffmpeg_bin()
    assert missing_err.value.code == 'FFMPEG_UNAVAILABLE'
    assert missing_err.value.status_code == 503


def test_normalize_probe_payload_handles_streams_and_errors() -> None:
    sample = json.dumps({
        'streams': [
            {
                'codec_type': 'video',
                'width': 1080,
                'height': 1440,
                'avg_frame_rate': '30000/1001',
                'codec_name': 'h264',
            },
            {'codec_type': 'audio', 'codec_name': 'aac'},
        ],
        'format': {'duration': '6.500'},
    }).encode('utf-8')
    meta = normalize_probe_payload(sample, 123456)
    assert meta.width == 1080
    assert meta.height == 1440
    assert meta.aspect == '3:4'
    assert meta.fps == 29.97
    assert meta.duration == 6.5
    assert meta.has_audio is True
    assert meta.vcodec == 'h264'
    assert meta.acodec == 'aac'
    assert meta.size_bytes == 123456
    camel = meta.to_camel_dict()
    assert camel['hasAudio'] is True
    assert camel['sizeBytes'] == 123456

    audio_only = json.dumps({
        'streams': [{'codec_type': 'audio', 'codec_name': 'mp3'}],
        'format': {'duration': '3.0'},
    }).encode('utf-8')
    with pytest.raises(VideoStudioError) as missing_vid:
        normalize_probe_payload(audio_only, 100)
    assert missing_vid.value.code == 'VIDEO_STREAM_MISSING'
    assert missing_vid.value.status_code == 400


def test_ffprobe_nonzero_exit_returns_500_retryable_with_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_file = tmp_path / 'corrupt.mp4'
    bad_file.write_bytes(b'not-a-valid-mp4')

    def _fake_run(*_args, **_kwargs):
        return subprocess.CompletedProcess(
            args=['ffprobe'],
            returncode=1,
            stdout=b'',
            stderr=b'moov atom not found\n',
        )

    monkeypatch.setattr('app.video_studio.media.subprocess.run', _fake_run)
    with pytest.raises(VideoStudioError) as exc_info:
        probe_media_sync(bad_file, ffprobe_bin='ffprobe')
    assert exc_info.value.code == 'MEDIA_PROBE_FAILED'
    assert exc_info.value.status_code == 500
    assert exc_info.value.retryable is True
    assert 'moov atom not found' in exc_info.value.upstream_message


def test_subprocess_no_window_kwargs_cross_platform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr('app.video_studio.media.os.name', 'posix')
    assert subprocess_no_window_kwargs() == {}

    monkeypatch.setattr('app.video_studio.media.os.name', 'nt')
    kw = subprocess_no_window_kwargs()
    if hasattr(subprocess, 'CREATE_NO_WINDOW'):
        assert kw == {'creationflags': subprocess.CREATE_NO_WINDOW}


def test_probe_audio_duration_reads_real_mp3(tmp_path: Path) -> None:
    mp3 = _make_sample_mp3(tmp_path / 'sample.mp3', duration=1.1)
    dur = probe_audio_duration_sync(mp3)
    assert dur >= 1.0


def test_real_ffmpeg_compose_and_ffprobe_3_4_and_1_1(tmp_path: Path) -> None:
    img1 = _make_image_file(tmp_path / 'img1.png', (240, 220, 220), (300, 300))
    img2 = _make_image_file(tmp_path / 'img2.jpg', (220, 240, 220), (320, 240))

    out_34, meta_34 = compose_video_sync(
        [(img1, 1.0), (img2, 1.0)],
        tmp_path / 'out_3_4.mp4',
        aspect_ratio='3:4',
        resolution='480p',
        fps=15,
        include_audio=False,
    )
    assert out_34.is_file()
    assert (meta_34.width, meta_34.height) == resolve_canvas_dimensions('3:4', '480p')
    assert meta_34.aspect == '3:4'
    assert meta_34.duration >= 1.8
    assert meta_34.has_audio is False
    assert meta_34.vcodec == 'h264'

    # Probe again directly
    probed = probe_media_sync(out_34)
    assert probed.width == 480
    assert probed.height == 640

    # 1:1 with real audio muxing
    mp3 = _make_sample_mp3(tmp_path / 'voice.mp3', duration=1.4)
    out_11, meta_11 = compose_video_sync(
        [(img1, 0.8), (img2, 0.8)],
        tmp_path / 'out_1_1.mp4',
        aspect_ratio='1:1',
        resolution='480p',
        fps=15,
        audio_path=mp3,
        include_audio=True,
    )
    assert out_11.is_file()
    assert (meta_11.width, meta_11.height) == (480, 480)
    assert meta_11.aspect == '1:1'
    assert meta_11.has_audio is True
    assert meta_11.acodec == 'aac'


def test_compose_uses_original_quality_spec_crf17_and_2_5m_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[list[str]] = []
    real_run = media.subprocess.run

    def spy(cmd, *args, **kwargs):
        captured.append([str(part) for part in cmd])
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(media.subprocess, 'run', spy)
    img = _make_image_file(tmp_path / 'img.png', (240, 220, 220), (300, 300))
    compose_video_sync(
        [(img, 1.0)],
        tmp_path / 'out.mp4',
        aspect_ratio='1:1',
        resolution='480p',
        fps=15,
        include_audio=False,
    )
    cmd = next(c for c in captured if 'libx264' in c)
    assert cmd[cmd.index('-crf') + 1] == '17'
    assert cmd[cmd.index('-maxrate') + 1] == '2.5M'
    assert cmd[cmd.index('-bufsize') + 1] == '5M'
