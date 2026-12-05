"""Unit tests for the qianniu-growth skill, scripts, manifests, and hygiene.

Covers:
  - title_validator.py: 60-byte (CJK=2 / ASCII=1) counting, mobile 16-CJK
    fold check, 6-segment composer/coverage, <=15-CJK guide title, batch CLI.
  - quality_score_parser.py: SellManage on_sale parsing, fuyou==67 missing
    video classification, snapshot diffing, CSV (UTF-8 & GB18030) and
    Markdown pipe-table ledger round-trip + upsert.
  - video_carousel.py: cross-platform CJK font discovery (macOS/Windows/
    Linux/--font/env), ffmpeg discovery via shutil.which, 1080x1080 CRF17
    2.5M command args, cover-first frame 0 rendering, and MP4 pipeline.
  - Manifest sync, SKILL.md frontmatter (`requires: [qianniu-shared]`),
    knowledge catalog registration (`common/taobao-sites.md`), module-13
    video recipe alignment, zero real-customer-data shapes, and zero
    hardcoded Windows paths.
"""

from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from unittest.mock import MagicMock, patch

from PIL import Image
import pytest
import yaml

from app.video_studio.media import resolve_ffmpeg_bin, resolve_ffprobe_bin

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_SKILL_DIR = _ROOT / 'app' / 'skills_v2' / 'qianniu-growth'
_SCRIPTS_DIR = _SKILL_DIR / 'scripts'
_KNOWLEDGE_DIR = _ROOT / 'app' / 'knowledge'


def _load_script(name: str):
    path = _SCRIPTS_DIR / f'{name}.py'
    spec = importlib.util.spec_from_file_location(
        f'qianniu_growth_{name}', path
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


title_validator = _load_script('title_validator')
quality_score_parser = _load_script('quality_score_parser')
video_carousel = _load_script('video_carousel')


# ── title_validator.py ────────────────────────────────────────────────


class TestTitleValidator:
    def test_byte_length_cjk_is_2_ascii_is_1(self):
        assert title_validator.taobao_byte_len('ABC123') == 6
        assert title_validator.taobao_byte_len('实验室') == 6
        assert title_validator.taobao_byte_len('PT100温度传感器TP100') == 20
        assert title_validator.taobao_byte_len('MODEL-2000/3000') == 15

    def test_valid_title_at_60_byte_boundary(self):
        title_60 = (
            '旋转蒸发仪电动升降实验室减压蒸馏浓缩主机装置高硼硅玻璃标准款'
        )
        assert title_validator.taobao_byte_len(title_60) == 60
        res = title_validator.validate_title(
            title_60, core_keyword='旋转蒸发仪'
        )
        assert res['ok'] is True
        assert res['byte_len'] == 60
        assert res['remaining_bytes'] == 0
        assert res['core_in_mobile'] is True
        assert res['errors'] == []

    def test_title_over_60_bytes_fails(self):
        too_long = (
            '旋转蒸发仪电动升降实验室减压蒸馏浓缩主机装置高硼硅玻璃标准款A'
        )
        assert title_validator.taobao_byte_len(too_long) == 61
        res = title_validator.validate_title(too_long)
        assert res['ok'] is False
        assert any('exceeds' in e for e in res['errors'])

    def test_warns_on_short_whitespace_punctuation_and_late_core(self):
        title = '通用配件 高硼硅玻璃，防爆耐用耐高温实验室旋转蒸发仪'
        res = title_validator.validate_title(title, core_keyword='旋转蒸发仪')
        assert res['ok'] is True
        assert res['core_in_mobile'] is False
        joined = ' | '.join(res['warnings'])
        assert 'whitespace' in joined
        assert 'punctuation' in joined
        assert 'past first 16 CJK chars' in joined

    def test_missing_core_keyword_is_error(self):
        res = title_validator.validate_title(
            '不锈钢快装卡箍玻璃反应釜实验室紧固配件标准型号套装',
            core_keyword='旋转蒸发仪',
        )
        assert res['ok'] is False
        assert any('not found' in e for e in res['errors'])

    def test_six_segment_composer_and_coverage(self):
        res = title_validator.build_six_segment_title(
            core='不锈钢卡箍',
            model='DN50',
            material='304不锈钢',
            scene='实验室',
            category='玻璃反应釜',
            accessory='快装紧固配件',
        )
        assert res['ok'] is True
        assert res['byte_len'] <= 60
        assert res['segments']['coverage_count'] == 6
        assert res['segments']['meets_min'] is True
        assert ' ' not in res['title']

    def test_guide_title_15_cjk_boundary(self):
        exact_15 = '旋转蒸发仪实验室电动升降减压蒸馏'[:15]
        assert title_validator.taobao_byte_len(exact_15) == 30
        ok_res = title_validator.validate_guide_title(exact_15)
        assert ok_res['ok'] is True
        assert ok_res['cjk_equiv'] == 15.0

        over_15 = exact_15 + '款'
        bad_res = title_validator.validate_guide_title(over_15)
        assert bad_res['ok'] is False
        assert any('exceeds 30' in e for e in bad_res['errors'])

    def test_cli_batch_validation(self, tmp_path, capsys):
        batch_file = tmp_path / 'batch.json'
        batch_file.write_text(
            json.dumps(
                [
                    {
                        'item_id': '100000000001',
                        'title': (
                            '冷凝器卡箍不锈钢管夹玻璃反应釜旋蒸仪实验室快装紧固配件'
                        ),
                        'core_keyword': '冷凝器卡箍',
                        'guide_title': '不锈钢冷凝器卡箍 反应釜配件',
                    },
                    {
                        'item_id': '100000000002',
                        'title': '超长' * 20,
                    },
                ],
                ensure_ascii=False,
            ),
            encoding='utf-8',
        )
        rc = title_validator.main(['batch', str(batch_file), '--json'])
        assert rc == 1
        out = json.loads(capsys.readouterr().out)
        assert out['passed'] == 1
        assert out['failed'] == 1


# ── quality_score_parser.py ───────────────────────────────────────────


_SAMPLE_ON_SALE = """
出售中(4)
不锈钢快装卡箍反应釜管夹实验室配件
ID:100000000001  编码:SKU-001
¥35.00  库存 500  累计销量 200  30日销量 25
基础分 100 分  扶优分 67 分  编辑商品

旋转蒸发仪MODEL-2000电动升降实验室蒸馏装置
ID:100000000002
¥5000.00  库存 20  累计销量 10  30日销量 2
基础分 88 分  扶优分 67 分  编辑商品

四氟密封垫圈DN15反应釜法兰密封耗材
ID:100000000003
¥15.00  库存 300
基础分 100 分  扶优分 —  编辑商品

玻璃反应釜探头PT100温度传感器TP100
ID:100000000004
¥120.00  库存 100
基础分 100 分  扶优分 100 分  编辑商品
"""


class TestQualityScoreParser:
    def test_parse_and_classify_sell_manage_on_sale(self):
        parsed = quality_score_parser.parse_sell_manage_text(_SAMPLE_ON_SALE)
        assert len(parsed) == 4
        report = quality_score_parser.classify_items(parsed)
        summary = report['summary']
        assert summary['total'] == 4
        assert summary['missing_video'] == 2
        assert summary['base_incomplete'] == 1
        assert summary['not_covered'] == 1
        assert summary['healthy'] == 1

        by_id = {item['item_id']: item for item in report['items']}
        assert by_id['100000000001']['missing_video'] is True
        assert by_id['100000000001']['status'] == 'missing_video'
        assert by_id['100000000001']['priority'] == 'P1'
        assert by_id['100000000001']['sales_30d'] == 25

        assert by_id['100000000002']['status'] == 'base_incomplete'
        assert by_id['100000000002']['missing_video'] is True
        assert set(by_id['100000000002']['issues']) == {
            'base_incomplete',
            'missing_video',
        }
        assert by_id['100000000002']['priority'] == 'P0'

        assert by_id['100000000003']['fuyou_score'] is None
        assert by_id['100000000003']['status'] == 'not_covered'

        assert by_id['100000000004']['status'] == 'healthy'

    def test_diff_snapshots_flags_regression_and_improvement(self):
        before = [
            {'item_id': '100000000001', 'base_score': 100, 'fuyou_score': 67},
            {'item_id': '100000000002', 'base_score': 100, 'fuyou_score': 100},
        ]
        after = [
            {'item_id': '100000000001', 'base_score': 100, 'fuyou_score': 100},
            {'item_id': '100000000002', 'base_score': 90, 'fuyou_score': 100},
        ]
        changes = quality_score_parser.diff_snapshots(before, after)
        by_id = {c['item_id']: c for c in changes}
        assert by_id['100000000001']['change'] == 'changed'
        assert by_id['100000000001']['fuyou_delta'] == 33
        assert by_id['100000000002']['change'] == 'regressed'
        assert by_id['100000000002']['base_delta'] == -10

    def test_ledger_csv_and_md_round_trip_and_upsert(self, tmp_path):
        parsed = quality_score_parser.parse_sell_manage_text(_SAMPLE_ON_SALE)
        rows = quality_score_parser.items_to_ledger_rows(parsed)
        rows[0]['old_title'] = '带竖线|符号的测试标题'

        csv_path = tmp_path / 'ledger.csv'
        md_path = tmp_path / 'ledger.md'
        quality_score_parser.write_ledger_csv(csv_path, rows)
        from_csv = quality_score_parser.read_ledger_csv(csv_path)
        assert len(from_csv) == 4
        assert from_csv[0]['old_title'] == '带竖线|符号的测试标题'

        quality_score_parser.write_ledger_md(md_path, from_csv)
        from_md = quality_score_parser.read_ledger_md(md_path)
        assert from_md == from_csv

        # Upsert preserves untouched columns while updating patched fields.
        updated = quality_score_parser.upsert_ledger_row(
            from_md,
            {
                'item_id': '100000000001',
                'video_status': 'uploaded',
                'status': 'done',
            },
        )
        first = next(r for r in updated if r['item_id'] == '100000000001')
        assert first['old_title'] == '带竖线|符号的测试标题'
        assert first['video_status'] == 'uploaded'
        assert first['status'] == 'done'

        # Appending a new item adds one row.
        appended = quality_score_parser.upsert_ledger_row(
            updated,
            {'item_id': '100000000099', 'status': 'pending'},
        )
        assert len(appended) == 5

    def test_read_gb18030_csv_and_chinese_md_aliases(self, tmp_path):
        gb_csv = tmp_path / 'gb18030.csv'
        gb_csv.write_bytes(
            '商品ID,旧标题,基础分,扶优分,状态\n'
            '100000000010,四氟密封垫,100,67,pending\n'.encode('gb18030')
        )
        rows = quality_score_parser.read_ledger_csv(gb_csv)
        assert len(rows) == 1
        assert rows[0]['item_id'] == '100000000010'
        assert rows[0]['old_title'] == '四氟密封垫'
        assert rows[0]['fuyou_score'] == '67'

        zh_md = tmp_path / 'zh_ledger.md'
        zh_md.write_text(
            '| 商品ID | 标题 | 基础分 | 扶优分 | 状态 |\n'
            '| --- | --- | --- | --- | --- |\n'
            '| 100000000011 | 不锈钢卡箍 | 95 | 67 | pending |\n',
            encoding='utf-8',
        )
        md_rows = quality_score_parser.read_ledger_md(zh_md)
        assert md_rows[0]['item_id'] == '100000000011'
        assert md_rows[0]['old_title'] == '不锈钢卡箍'
        assert md_rows[0]['base_score'] == '95'


# ── video_carousel.py ─────────────────────────────────────────────────


class TestVideoCarousel:
    def test_font_candidates_per_platform(self, tmp_path, monkeypatch):
        monkeypatch.delenv('QIANNIU_CJK_FONT', raising=False)
        mac_paths = [
            p.as_posix()
            for p in video_carousel.candidate_cjk_font_paths(platform='darwin')
        ]
        assert any('PingFang.ttc' in p for p in mac_paths)

        linux_paths = [
            p.as_posix()
            for p in video_carousel.candidate_cjk_font_paths(platform='linux')
        ]
        assert any('NotoSansCJK' in p for p in linux_paths)

        fake_win = tmp_path / 'WinDir'
        monkeypatch.setenv('WINDIR', str(fake_win))
        monkeypatch.delenv('LOCALAPPDATA', raising=False)
        win_paths = video_carousel.candidate_cjk_font_paths(platform='win32')
        assert fake_win / 'Fonts' / 'msyh.ttc' in win_paths

    def test_discover_cjk_font_override_and_fallback(
        self, tmp_path, monkeypatch
    ):
        custom_font = tmp_path / 'custom.ttc'
        custom_font.write_bytes(b'fake-font')
        assert video_carousel.discover_cjk_font(custom_font) == custom_font

        with pytest.raises(FileNotFoundError):
            video_carousel.discover_cjk_font(tmp_path / 'missing.ttc')

        # Platform discovery via mocked WINDIR finds dynamically located font.
        fake_win = tmp_path / 'WinRoot'
        fonts_dir = fake_win / 'Fonts'
        fonts_dir.mkdir(parents=True)
        msyh = fonts_dir / 'msyh.ttc'
        msyh.write_bytes(b'fake-msyh')
        monkeypatch.delenv('QIANNIU_CJK_FONT', raising=False)
        monkeypatch.setenv('WINDIR', str(fake_win))
        monkeypatch.delenv('LOCALAPPDATA', raising=False)
        assert video_carousel.discover_cjk_font(platform='win32') == msyh

        # Explicit extra_dirs injection discovers CJK font independently of host.
        injected_dir = tmp_path / 'injected_fonts'
        injected_dir.mkdir()
        noto = injected_dir / 'NotoSansCJK-Regular.ttc'
        noto.write_bytes(b'fake-noto')
        assert (
            video_carousel.discover_cjk_font(
                platform='linux', extra_dirs=[injected_dir]
            )
            == noto
        )

        # Returns None cleanly when no candidate exists.
        monkeypatch.setenv('WINDIR', str(tmp_path / 'empty_win'))
        assert video_carousel.discover_cjk_font(platform='win32') is None

    def test_find_ffmpeg_uses_shutil_which(self):
        with patch.object(
            video_carousel.shutil, 'which', return_value='/usr/bin/ffmpeg'
        ):
            assert video_carousel.find_ffmpeg() == '/usr/bin/ffmpeg'

        with (
            patch.object(video_carousel.shutil, 'which', return_value=None),
            pytest.raises(FileNotFoundError, match='ffmpeg not found'),
        ):
            video_carousel.find_ffmpeg()

    def test_ffmpeg_command_matches_1080_crf17_2500k_spec(self, tmp_path):
        out_mp4 = tmp_path / '100000000001.mp4'
        cmd = video_carousel.build_ffmpeg_command('/usr/bin/ffmpeg', out_mp4)
        assert cmd[0] == '/usr/bin/ffmpeg'
        assert '1080x1080' in cmd
        assert '-crf' in cmd and cmd[cmd.index('-crf') + 1] == '17'
        assert '-b:v' in cmd and cmd[cmd.index('-b:v') + 1] == '2500k'
        assert '-an' in cmd
        assert 'yuv420p' in cmd

    def test_portrait_canvas_encodes_silent_h264_at_the_quality_cap(
        self, tmp_path
    ):
        ffmpeg = resolve_ffmpeg_bin()
        cover = tmp_path / 'cover.png'
        Image.new('RGB', (120, 160), 'red').save(cover)
        out = tmp_path / 'portrait.mp4'
        preview = tmp_path / 'frame-zero.png'

        result = video_carousel.main([
            str(cover), '-o', str(out), '--width', '1080', '--height', '1440',
            '--hold-sec', '0.1', '--preview-frame', str(preview),
            '--ffmpeg', ffmpeg,
        ])
        assert result == 0
        probe = subprocess.run(
            [resolve_ffprobe_bin(), '-v', 'error', '-show_streams',
             '-of', 'json', str(out)],
            capture_output=True,
            check=True,
        )
        streams = json.loads(probe.stdout)['streams']
        assert len(streams) == 1
        assert streams[0]['codec_name'] == 'h264'
        assert streams[0]['pix_fmt'] == 'yuv420p'
        assert streams[0]['avg_frame_rate'] == '30/1'
        assert (streams[0]['width'], streams[0]['height']) == (1080, 1440)
        mp4 = out.read_bytes()
        assert 0 < mp4.index(b'moov') < mp4.index(b'mdat')

        with Image.open(preview) as frame:
            assert frame.size == (1080, 1440)
            assert frame.getpixel((0, 0)) == (255, 255, 255)
            assert frame.getpixel((540, 720)) == (255, 0, 0)
        cmd = video_carousel.build_ffmpeg_command(
            ffmpeg, out, width=1080, height=1440
        )
        assert cmd[cmd.index('-crf') + 1] == '17'
        assert cmd[cmd.index('-b:v') + 1] == '2500k'
        assert cmd[cmd.index('-maxrate') + 1] == '2500k'
        assert cmd[cmd.index('-bufsize') + 1] == '5000k'

    def test_prepare_card_and_cover_first_frame_zero(self, tmp_path):
        img1 = tmp_path / 'p1.png'
        img2 = tmp_path / 'p2.png'
        Image.new('RGBA', (400, 300), (220, 40, 40, 255)).save(img1)
        Image.new('RGB', (300, 400), (40, 80, 220)).save(img2)

        card1 = video_carousel.prepare_card_image(img1, size=120)
        card2 = video_carousel.prepare_card_image(img2, size=120)
        assert card1.size == (120, 120)
        assert card1.mode == 'RGB'
        # Corner pixel stays clean white background.
        assert card1.getpixel((2, 2)) == (255, 255, 255)
        # Center pixel is the product color (red).
        assert card1.getpixel((60, 60))[0] > 180

        frames = list(
            video_carousel.iter_carousel_frames(
                [card1, card2],
                size=120,
                fps=5,
                hold_sec=0.4,
                transition_sec=0.2,
            )
        )
        assert len(frames) == 6
        # Frame 0 is exact full cover (card1 at scale 1.0).
        assert frames[0].tobytes() == card1.tobytes()

    def test_render_carousel_video_with_mocked_ffmpeg(self, tmp_path):
        img1 = tmp_path / 'main.png'
        Image.new('RGB', (200, 200), (30, 120, 200)).save(img1)
        out_mp4 = tmp_path / '100000000001.mp4'
        preview = tmp_path / 'frame0.png'

        fake_proc = MagicMock()
        fake_proc.stdin = io.BytesIO()
        fake_proc.stderr = io.BytesIO(b'')
        fake_proc.wait.return_value = 0

        with (
            patch.object(
                video_carousel, 'find_ffmpeg', return_value='/usr/bin/ffmpeg'
            ),
            patch.object(
                video_carousel.subprocess, 'Popen', return_value=fake_proc
            ) as mock_popen,
        ):
            meta = video_carousel.render_carousel_video(
                [img1],
                out_mp4,
                size=120,
                fps=4,
                hold_sec=0.5,
                transition_sec=0.25,
                preview_frame_path=preview,
            )

        mock_popen.assert_called_once()
        assert meta['frames'] == 2
        assert meta['crf'] == 17
        assert meta['bitrate'] == '2500k'
        assert preview.is_file()

    @pytest.mark.skipif(
        shutil.which('ffmpeg') is None, reason='ffmpeg not on PATH'
    )
    def test_render_carousel_video_real_ffmpeg_smoke(self, tmp_path):
        img1 = tmp_path / 'a.png'
        img2 = tmp_path / 'b.png'
        Image.new('RGB', (160, 160), (200, 50, 50)).save(img1)
        Image.new('RGB', (160, 160), (50, 50, 200)).save(img2)
        out_mp4 = tmp_path / '100000000001.mp4'

        meta = video_carousel.render_carousel_video(
            [img1, img2],
            out_mp4,
            size=128,
            fps=5,
            hold_sec=0.4,
            transition_sec=0.2,
        )
        assert out_mp4.is_file()
        raw = out_mp4.read_bytes()
        assert len(raw) > 500
        assert b'ftyp' in raw[:32]
        assert meta['frames'] == 6


# ── Manifest, Frontmatter, Knowledge, and Hygiene Guards ──────────────


class TestSkillPackagingAndHygiene:
    def _all_deliverable_files(self) -> list[Path]:
        files = sorted(
            p
            for p in _SKILL_DIR.rglob('*')
            if p.is_file() and '__pycache__' not in p.parts
        )
        files.append(_KNOWLEDGE_DIR / 'common' / 'taobao-sites.md')
        return files

    def test_skill_frontmatter_requires_qianniu_shared(self):
        text = (_SKILL_DIR / 'SKILL.md').read_text(encoding='utf-8')
        assert text.startswith('---\n')
        end = text.find('\n---\n', 4)
        assert end != -1
        meta = yaml.safe_load(text[4:end])
        assert meta['name'] == 'qianniu-growth'
        assert 'qianniu-shared' in meta.get('requires', [])

    def test_all_13_modules_and_templates_exist(self):
        refs = _SKILL_DIR / 'references'
        expected = [
            '01-diagnosis.md',
            '02-title-optimization.md',
            '03-attributes.md',
            '04-content-traffic.md',
            '05-automation.md',
            '06-b2b-playbook.md',
            '07-product-video.md',
            '08-geo-qianwen.md',
            '09-guanghe-review-lessons.md',
            '10-bsk-channel.md',
            '11-batch-title-jev-sop.md',
            '12-top-api-channel.md',
            '13-quality-score-audit.md',
            'templates.md',
        ]
        for fname in expected:
            assert (refs / fname).is_file(), f'missing reference: {fname}'

    def test_module_13_fixes_outdated_video_gap(self):
        text = (
            _SKILL_DIR / 'references' / '13-quality-score-audit.md'
        ).read_text(encoding='utf-8')
        assert '待验证' not in text
        assert '配方缺口' not in text
        assert '.claude/skills/qianniu-growth/scripts/video_carousel.py' in text
        assert 'CDP' in text
        assert '1080×1080' in text

    def test_skills_manifest_is_in_sync_with_qianniu_growth_tree(self):
        manifest_entries = set(
            (_ROOT / 'app' / 'skills_v2' / 'MANIFEST.txt')
            .read_text(encoding='utf-8')
            .split()
        )
        actual = {
            p.relative_to(_ROOT / 'app' / 'skills_v2').as_posix()
            for p in _SKILL_DIR.rglob('*')
            if p.is_file() and '__pycache__' not in p.parts
        }
        listed = {
            e for e in manifest_entries if e.startswith('qianniu-growth/')
        }
        assert actual == listed, (
            f'missing from MANIFEST: {sorted(actual - listed)}; '
            f'ghost in MANIFEST: {sorted(listed - actual)}'
        )

    def test_knowledge_taobao_sites_registered_in_manifest_and_catalog(self):
        kb_manifest = set(
            (_KNOWLEDGE_DIR / 'MANIFEST.txt')
            .read_text(encoding='utf-8')
            .split()
        )
        assert 'common/taobao-sites.md' in kb_manifest
        assert (_KNOWLEDGE_DIR / 'common' / 'taobao-sites.md').is_file()

        catalog_lines = (
            (_KNOWLEDGE_DIR / 'CATALOG.md')
            .read_text(encoding='utf-8')
            .splitlines()
        )
        rows = [ln for ln in catalog_lines if 'common/taobao-sites.md' in ln]
        assert len(rows) == 1
        cells = [c.strip() for c in rows[0].strip().strip('|').split('|')]
        assert len(cells) == 3
        assert cells[0] == 'common/taobao-sites.md'

    def test_zero_hardcoded_personal_windows_paths_and_has_cross_platform(self):
        # Never hardcode machine-specific drive/user paths (C:\Users\...,
        # C:\Windows\...); OS-native examples must use env vars ($HOME,
        # %LOCALAPPDATA%) and cover macOS/Linux alongside Windows.
        win_path_re = re.compile(
            r'[A-Za-z]:\\(?:Users|Windows|Program Files|AppData|Administrator)',
            re.IGNORECASE,
        )
        for path in self._all_deliverable_files():
            text = path.read_text(encoding='utf-8')
            assert not win_path_re.search(text), f'Windows path in {path}'

        ref_dir = _SKILL_DIR / 'references'
        for name in (
            '05-automation.md',
            '09-guanghe-review-lessons.md',
            '10-bsk-channel.md',
        ):
            doc = (ref_dir / name).read_text(encoding='utf-8')
            assert 'macOS' in doc and 'Windows' in doc, (
                f'{name} must document both macOS and Windows handling'
            )

    def test_zero_real_customer_data_shapes(self):
        # No real Chinese mobile numbers (13x-19x, 11 digits with optional -).
        phone_re = re.compile(r'(?<!\d)1[3-9]\d[-]?\d{4}[-]?\d{4}(?!\d)')
        # No real Taobao shop<id>.taobao.com URLs.
        shop_url_re = re.compile(r'shop\d+\.taobao\.com', re.IGNORECASE)
        # Any 10+ digit ID must be an obvious synthetic placeholder (e.g.
        # 100000000001..100000000099 or 600000000001..).
        long_id_re = re.compile(r'(?<!\d)\d{10,15}(?!\d)')
        placeholder_id_re = re.compile(r'^[16]0{8,}\d{1,3}$')

        for path in self._all_deliverable_files():
            text = path.read_text(encoding='utf-8')
            assert not phone_re.search(text), f'phone number shape in {path}'
            assert not shop_url_re.search(text), f'shop URL in {path}'
            for match in long_id_re.finditer(text):
                token = match.group(0)
                assert placeholder_id_re.match(token), (
                    f'non-placeholder long ID {token!r} in {path}'
                )
