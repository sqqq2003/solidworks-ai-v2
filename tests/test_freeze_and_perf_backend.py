# -*- coding: utf-8 -*-
"""后端/CAD 防卡死与性能优化专项回归测试。

验证：
1. 工艺折弯表进程内缓存命中、快照复用、保存/重置及磁盘篡改实时失效；
2. WorkspaceStore.save() 脏写跳过、变更落盘、文件缺失重建与归档恢复；
3. profile_selection / batch_line_scope / sheet_batch_review 几何等价、缓存校验与真实 DXF 预检性能；
4. 子进程超时兜底（existing_part_resize / full_delivery_pipeline / unified_project）、零 PowerShell 内存查询、动态 STA 超时；
5. 工程安全与词法红线（禁止默认 K 值、保持 production_approved=False、绝不强杀未知 SolidWorks）。
"""

from __future__ import annotations

import hashlib
import inspect
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

REAL_DXF = Path(
    r'D:\工程\滚筒工程\滚筒\直滚筒\1.0米无动力滚筒线（台面650H）\总装\推包模组下料图_720滚筒.dxf'
)


@pytest.fixture()
def isolated_settings(tmp_path, monkeypatch):
    import factory_bend_rules
    import user_settings

    settings_file = tmp_path / 'settings.json'
    monkeypatch.setattr(user_settings, 'settings_path', lambda: settings_file)
    factory_bend_rules.invalidate_shop_table_cache()
    try:
        yield settings_file
    finally:
        factory_bend_rules.invalidate_shop_table_cache()


# ---------------------------------------------------------------------------
# 1. 工艺表与校验缓存 + 实时失效
# ---------------------------------------------------------------------------


def test_shop_table_cache_hit_and_snapshot_parity(isolated_settings, monkeypatch):
    import factory_bend_rules

    first = factory_bend_rules._load_active_shop_table_entry()
    second = factory_bend_rules._load_active_shop_table_entry()
    assert first is second

    snap = factory_bend_rules.get_active_shop_table_snapshot()
    assert snap['table_file_sha256'] == first['table_file_sha256']

    direct_cov = factory_bend_rules.inspect_shop_bend_coverage(2.0, 1.0, 90.0)
    direct_rev = factory_bend_rules.inspect_shop_bend_coverage(2.0, 1.0, 90.0, reverse=True)
    direct_miss = factory_bend_rules.inspect_shop_bend_coverage(7.5, 1.0, 90.0)

    def _boom():
        raise AssertionError('active_table snapshot should bypass _load_active_shop_table_entry')

    monkeypatch.setattr(factory_bend_rules, '_load_active_shop_table_entry', _boom)
    assert factory_bend_rules.inspect_shop_bend_coverage(2.0, 1.0, 90.0, active_table=snap) == direct_cov
    assert factory_bend_rules.inspect_shop_bend_coverage(2.0, 1.0, 90.0, reverse=True, active_table=snap) == direct_rev
    assert factory_bend_rules.inspect_shop_bend_coverage(7.5, 1.0, 90.0, active_table=snap) == direct_miss


def test_shop_table_cache_invalidates_on_save_reset_and_external_tamper(isolated_settings):
    import factory_bend_rules
    import factory_craft_settings

    baseline_cov = factory_bend_rules.inspect_shop_bend_coverage(2.0, 1.0, 90.0)
    assert baseline_cov['status'] == 'ready'
    baseline_ded = baseline_cov['deduction_mm']
    baseline_sha = baseline_cov['table_file_sha256']

    # 1) 通过 Craft Settings 保存新规则后立即生效（无需手动清缓存）
    custom_ded = round(baseline_ded + 0.35, 3)
    factory_craft_settings.upsert_craft_bend_rule(
        {
            'id': 'test_custom_t2',
            'thickness_mm': 2.0,
            'radius_mm': 1.0,
            'angle_degrees': 90.0,
            'direction': 'normal',
            'deduction_mm': custom_ded,
            'v_die_mm': 12.0,
        },
        confirm=True,
    )
    after_save = factory_bend_rules.inspect_shop_bend_coverage(2.0, 1.0, 90.0)
    assert after_save['status'] == 'ready'
    assert after_save['deduction_mm'] == pytest.approx(custom_ded)
    assert after_save['table_file_sha256'] != baseline_sha

    # 2) 模拟外部直接篡改 settings.json（不调用 invalidate_shop_table_cache）
    raw = json.loads(isolated_settings.read_text(encoding='utf-8'))
    tampered_ded = round(custom_ded + 0.42, 3)
    for r in raw[factory_craft_settings.CRAFT_SETTINGS_KEY]['bend_rules']:
        if abs(float(r['thickness_mm']) - 2.0) < 1e-6 and r.get('direction', 'normal') in ('normal', 'both'):
            r['deduction_mm'] = tampered_ded
            r['id'] = 'external_tamper_t2_extra_bytes'
    # 保证 mtime/size 变更立即可见
    isolated_settings.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    after_tamper = factory_bend_rules.inspect_shop_bend_coverage(2.0, 1.0, 90.0)
    assert after_tamper['status'] == 'ready'
    assert after_tamper['deduction_mm'] == pytest.approx(tampered_ded)
    assert after_tamper['table_file_sha256'] != after_save['table_file_sha256']

    # 3) reset_craft_config 后立即回退到基准表
    factory_craft_settings.reset_craft_config()
    after_reset = factory_bend_rules.inspect_shop_bend_coverage(2.0, 1.0, 90.0)
    assert after_reset['deduction_mm'] == pytest.approx(baseline_ded)
    assert after_reset['table_file_sha256'] == baseline_sha


def test_validate_craft_config_avoids_redundant_baseline_and_dir_probe(monkeypatch):
    import factory_bend_rules
    import factory_craft_settings

    def _forbid_baseline(*_args, **_kwargs):
        raise AssertionError('validate_craft_config should not re-read baseline JSON')

    def _forbid_dir_probe():
        raise AssertionError('validate_craft_config should not stat D:\\ when default_chutu_template_dir is present')

    monkeypatch.setattr(factory_bend_rules, 'load_factory_bend_rules', _forbid_baseline)
    monkeypatch.setattr(factory_craft_settings, '_detect_initial_chutu_template_dir', _forbid_dir_probe)

    cfg = factory_craft_settings.validate_craft_config(
        {
            'schema_version': 1,
            'bend_rules': [
                {
                    'id': 'test_validate_t2',
                    'thickness_mm': 2.0,
                    'radius_mm': 1.0,
                    'angle_degrees': 90.0,
                    'direction': 'normal',
                    'deduction_mm': 3.4,
                    'confirmed': True,
                }
            ],
            'materials': [{'name': '碳钢板 (Q235B)', 'density_g_cm3': 7.85, 'default': True}],
            'export_prefs': {'default_chutu_template_dir': ''},
        }
    )
    assert len(cfg['bend_rules']) == 1
    assert cfg['export_prefs']['default_chutu_template_dir'] == ''


# ---------------------------------------------------------------------------
# 2. WorkspaceStore.save() 脏写跳过与一致性
# ---------------------------------------------------------------------------


def test_workspace_store_skips_identical_writes_and_recovers(tmp_path):
    from workbench_state import WorkspaceStore

    db_path = tmp_path / 'workbench.sqlite3'
    store = WorkspaceStore(db_path)
    state = {
        'messages': [{'title': '你', 'body': 'hello sk-1234567890abcdef1234'}],
        'drawer_messages': [],
        'values': {'thickness': '2.0', 'radius': '1.0'},
        'history': [{'task': 't1'}],
        'draft': 'draft-v1',
    }
    for _ in range(10):
        store.save(state)
    assert store.write_count == 1
    loaded = store.load()
    assert loaded['draft'] == 'draft-v1'
    assert '[REDACTED]' in loaded['messages'][0]['body']

    # 内容变更 -> 触发落盘
    state2 = dict(state, draft='draft-v2')
    store.save(state2)
    assert store.write_count == 2
    assert store.load()['draft'] == 'draft-v2'

    # 再次保存相同内容 -> 跳过
    store.save(state2)
    assert store.write_count == 2

    # 归档并读取旧会话后，再 save 必须写回 workspace
    store.archive()
    convs = store.conversations()
    assert len(convs) == 1
    restored = store.load(session_id=convs[0]['id'])
    store.save(restored)
    assert store.write_count == 3

    # 文件被外部删除后，save 必须能自动重建而不是误判命中缓存
    db_path.unlink()
    store.save(restored)
    assert db_path.is_file()
    assert store.write_count == 4
    assert store.load()['draft'] == 'draft-v2'


# ---------------------------------------------------------------------------
# 3. 几何包含等价性、批量预检缓存与真实 DXF 性能
# ---------------------------------------------------------------------------


def test_profile_selection_fast_paths_match_bruteforce_on_concave_and_rect():
    from cad_analyzer import Primitive
    import profile_selection as ps

    # 凹 L 形外框 + 矩形外框 + 孔（位于实心区和凹缺口区）
    l_shape = Primitive(
        kind='LINE_LOOP',
        points=(
            (0.0, 0.0), (200.0, 0.0), (200.0, 100.0),
            (100.0, 100.0), (100.0, 200.0), (0.0, 200.0), (0.0, 0.0),
        ),
        closed=True,
        is_bend=False,
        layer='0',
    )
    hole_inside = Primitive(
        kind='LINE_LOOP',
        points=((20.0, 20.0), (40.0, 20.0), (40.0, 40.0), (20.0, 40.0), (20.0, 20.0)),
        closed=True,
        is_bend=False,
        layer='0',
    )
    hole_in_notch = Primitive(
        kind='LINE_LOOP',
        points=((130.0, 130.0), (150.0, 130.0), (150.0, 150.0), (130.0, 150.0), (130.0, 130.0)),
        closed=True,
        is_bend=False,
        layer='0',
    )
    rect_outer = Primitive(
        kind='LINE_LOOP',
        points=((300.0, 0.0), (500.0, 0.0), (500.0, 150.0), (300.0, 150.0), (300.0, 0.0)),
        closed=True,
        is_bend=False,
        layer='0',
    )
    hole_in_rect = Primitive(
        kind='LINE_LOOP',
        points=((350.0, 50.0), (370.0, 50.0), (370.0, 70.0), (350.0, 70.0), (350.0, 50.0)),
        closed=True,
        is_bend=False,
        layer='0',
    )

    profiles = (l_shape, hole_inside, hole_in_notch, rect_outer, hole_in_rect)
    b_l = ps._profile_bounds(0, l_shape)
    b_rect = ps._profile_bounds(3, rect_outer)
    assert b_l is not None and not b_l.is_axis_rect
    assert b_rect is not None and b_rect.is_axis_rect

    assert ps.contained_hole_indices(profiles, 0) == (1,)
    assert ps.contained_hole_indices(profiles, 3) == (4,)


def test_prepared_batch_cache_hit_and_sha_tamper_invalidation(tmp_path):
    import ezdxf
    from sheet_batch_review import (
        get_cached_prepared_sheet_batch,
        inspect_sheet_batch,
        invalidate_prepared_sheet_batch_cache,
    )

    dxf_path = tmp_path / 'sample_sheet.dxf'
    doc = ezdxf.new('R2010')
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (120, 0), (120, 80), (0, 80)], close=True)
    msp.add_line((60, 0), (60, 80), dxfattribs={'color': 1, 'linetype': 'CENTER'})
    msp.add_text('2mm 2件', dxfattribs={'height': 5, 'insert': (10, 90)})
    doc.saveas(dxf_path)

    invalidate_prepared_sheet_batch_cache()
    assert get_cached_prepared_sheet_batch(dxf_path) is None

    res = inspect_sheet_batch(dxf_path)
    assert res['production_approved'] is False
    assert res['cad_written'] is False
    cached = get_cached_prepared_sheet_batch(dxf_path)
    assert cached is not None
    sha_cached, entries_cached, jobs_cached = cached
    assert sha_cached == res['source_sha256']
    assert entries_cached == []
    assert len(jobs_cached) == len(res['candidates'])

    # 修改 DXF 字节后，缓存必须严格失效（防篡改）
    msp.add_text('反折', dxfattribs={'height': 5, 'insert': (62, 40)})
    doc.saveas(dxf_path)
    assert get_cached_prepared_sheet_batch(dxf_path) is None


def test_audit_profile_line_text_evidence_parity_with_spatial_scope_and_bend_indices(tmp_path):
    import ezdxf
    from batch_export import discover_sheet_parts
    from batch_line_scope import analyze_special_note_spatial_scope, audit_profile_line_text_evidence
    from cad_analyzer import analyze_cad_file
    from line_note_context import build_line_note_context
    from line_role_review import make_line_role_review

    dxf_path = tmp_path / 'line_scope_parity.dxf'
    doc = ezdxf.new('R2010')
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (200, 0), (200, 100), (0, 100)], close=True)
    msp.add_line((70, 0), (70, 100), dxfattribs={'color': 1, 'linetype': 'DASHED'})
    msp.add_line((140, 0), (140, 100), dxfattribs={'color': 1, 'linetype': 'DASHED'})
    msp.add_text('反折90度', dxfattribs={'height': 5, 'insert': (72, 50)})
    msp.add_text('激光打码线', dxfattribs={'height': 5, 'insert': (142, 50)})
    doc.saveas(dxf_path)

    analysis = analyze_cad_file(dxf_path)
    jobs = discover_sheet_parts(analysis)
    assert len(jobs) == 1
    job = jobs[0]
    assert len(job.bend_indices) == 2

    scope_a = analyze_special_note_spatial_scope(analysis)
    scope_b = analyze_special_note_spatial_scope(analysis, jobs=jobs)
    assert scope_a == scope_b

    audit_a = audit_profile_line_text_evidence(analysis, job.profile_index)
    audit_b = audit_profile_line_text_evidence(
        analysis,
        job.profile_index,
        spatial_scope=scope_b,
        bend_indices=job.bend_indices,
    )
    assert audit_a == audit_b
    assert audit_a['confirmed'] is False
    assert audit_a['native_write_allowed'] is False

    # 与 build_line_note_context 逐条核对最近特殊文字完全一致
    snap = make_line_role_review(analysis, job.profile_index)
    for row in audit_a['lines']:
        ctx = build_line_note_context(analysis, snap, row['bend_index'])
        expected_special = [n for n in ctx['nearest_notes'] if n.get('instruction_hint')]
        assert row['nearby_special_notes'] == expected_special


def test_real_dxf_inspect_sheet_batch_fast_and_consistent():
    if not REAL_DXF.is_file():
        pytest.skip('实机测试 DXF 不存在')
    from batch_export import discover_sheet_parts
    from cad_analyzer import analyze_cad_file
    from sheet_batch_review import (
        get_cached_prepared_sheet_batch,
        inspect_sheet_batch,
        invalidate_prepared_sheet_batch_cache,
    )

    invalidate_prepared_sheet_batch_cache()
    t0 = time.perf_counter()
    res = inspect_sheet_batch(REAL_DXF)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert res['production_approved'] is False
    assert res['cad_written'] is False
    assert res['source_sha256'] == hashlib.sha256(REAL_DXF.read_bytes()).hexdigest()
    # 推包模组下料图含 PART 1~PART 4 共 4 个真实钣金件（DIM_TEXT/CENTER 标注参考线不进入轮廓）
    assert len(res['candidates']) == 4
    assert elapsed_ms < 1200.0, f'inspect_sheet_batch 过慢: {elapsed_ms:.1f} ms'

    # 缓存命中且 jobs 数量一致
    cached = get_cached_prepared_sheet_batch(REAL_DXF)
    assert cached is not None
    assert len(cached[2]) == 4

    # 与直接 discover_sheet_parts 结果逐项一致
    analysis = analyze_cad_file(REAL_DXF)
    jobs = discover_sheet_parts(analysis)
    assert [j.label for j in jobs] == [c['label'] for c in res['candidates']]
    assert [j.bend_indices for j in jobs] == [tuple(c['bend_indices']) for c in res['candidates']]


# ---------------------------------------------------------------------------
# 4. 超时兜底、零 PowerShell 内存查询与动态 STA 超时
# ---------------------------------------------------------------------------


def test_call_resize_worker_passes_timeout_and_raises_clear_timeout_error(monkeypatch):
    import existing_part_resize

    captured = {}

    def _fake_run(cmd, **kwargs):
        captured['timeout'] = kwargs.get('timeout')
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get('timeout'))

    monkeypatch.setattr(existing_part_resize.subprocess, 'run', _fake_run)
    with pytest.raises(TimeoutError) as exc_info:
        existing_part_resize.call_resize_worker('preview', 'dummy.sldprt')
    assert captured['timeout'] == 600.0
    assert '超时' in str(exc_info.value)
    assert '未强制结束 SolidWorks' in str(exc_info.value)


def test_run_isolated_sw_call_passes_timeout_and_raises_clear_timeout_error(monkeypatch):
    import full_delivery_pipeline

    captured = {}

    def _fake_run(cmd, **kwargs):
        captured['timeout'] = kwargs.get('timeout')
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get('timeout'))

    monkeypatch.setattr(full_delivery_pipeline.subprocess, 'run', _fake_run)
    with pytest.raises(TimeoutError) as exc_info:
        full_delivery_pipeline.run_isolated_sw_call('project_workbench', 'doctor', {})
    assert captured['timeout'] == 660.0
    assert '超时' in str(exc_info.value)

    with pytest.raises(TimeoutError):
        full_delivery_pipeline.run_isolated_sw_call('project_workbench', 'doctor', {}, timeout=12.5)
    assert captured['timeout'] == 12.5


def test_unified_project_git_timeout_graceful_fallback(tmp_path, monkeypatch):
    import unified_project

    seen = {}

    def _fake_run(cmd, **kwargs):
        seen['cmd'] = cmd
        seen['timeout'] = kwargs.get('timeout')
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get('timeout'))

    monkeypatch.setattr(unified_project.subprocess, 'run', _fake_run)
    report = unified_project.build_release({'schema_version': 1, 'source_revision': 'test'}, tmp_path / 'out')
    assert seen['cmd'][:2] == ['git', 'rev-parse']
    assert seen['timeout'] == 5
    assert report['source_revision'] == 'unrecorded_source_archive'
    assert report['cad_executed'] is False
    assert report['manufacturing_approved'] is False


def test_solidworks_memory_mb_uses_win32_without_spawning_subprocess(monkeypatch):
    import batch_export

    def _forbid_subproc(*_args, **_kwargs):
        raise AssertionError('_solidworks_memory_mb must not spawn PowerShell or any subprocess')

    monkeypatch.setattr(subprocess, 'run', _forbid_subproc)
    monkeypatch.setattr(subprocess, 'Popen', _forbid_subproc)

    private_mb, commit_free_mb = batch_export._solidworks_memory_mb()
    assert private_mb is None or isinstance(private_mb, float)
    if sys.platform == 'win32':
        assert isinstance(commit_free_mb, float) and commit_free_mb > 0.0
    else:
        assert private_mb is None and commit_free_mb is None

    # 验证源码中不再有 PowerShell 调用
    src_text = inspect.getsource(batch_export._solidworks_memory_mb)
    assert 'powershell' not in src_text.casefold()


def test_compute_batch_sta_timeout_scaling():
    from sw_tool_cli import compute_batch_sta_timeout

    assert compute_batch_sta_timeout(0) == 300
    assert compute_batch_sta_timeout(1) == 300
    assert compute_batch_sta_timeout(3) == 300
    assert compute_batch_sta_timeout(4) == 360
    assert compute_batch_sta_timeout(10) == 900
    assert compute_batch_sta_timeout(20) == 1800
    assert compute_batch_sta_timeout(50) == 1800


# ---------------------------------------------------------------------------
# 5. 词法与工程安全红线
# ---------------------------------------------------------------------------


def test_backend_owned_files_preserve_safety_redlines():
    owned_src = [
        SRC / 'factory_bend_rules.py',
        SRC / 'factory_craft_settings.py',
        SRC / 'profile_selection.py',
        SRC / 'batch_line_scope.py',
        SRC / 'sheet_batch_review.py',
        SRC / 'workbench_state.py',
        SRC / 'existing_part_resize.py',
        SRC / 'full_delivery_pipeline.py',
        SRC / 'unified_project.py',
        SRC / 'batch_export.py',
        SRC / 'sw_tool_cli.py',
    ]
    forbidden_tokens = ('DEFAULT_BEND_K_FACTOR', 'DEFAULT_K', 'MATERIAL_K_FACTORS')
    for file_path in owned_src:
        text = file_path.read_text(encoding='utf-8')
        for token in forbidden_tokens:
            assert token not in text, f'禁止引入默认 K 值常量 {token} ({file_path.name})'
