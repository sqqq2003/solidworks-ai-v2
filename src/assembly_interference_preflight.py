# -*- coding: utf-8 -*-
"""装配体 3D 干涉、最小间隙预检与历史基线漂移比对（离线夹具 + 只读 SolidWorks API）。"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from cad_checkpoint import digest_file
from ql5050px.interference_audit import compare_overlap_groups, component_names


def _extract_volume_mm3(row: dict[str, Any]) -> float:
    keys = [k for k in ('volume_mm3', 'volume_m3') if k in row]
    if len(keys) != 1:
        raise ValueError('干涉记录必须且仅能包含 volume_mm3 或 volume_m3 之一')
    key = keys[0]
    raw = row[key]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(float(raw)) or float(raw) < 0.0:
        raise ValueError(f'干涉体积无效：{raw!r}')
    val = float(raw) * (1e9 if key == 'volume_m3' else 1.0)
    if not math.isfinite(val):
        raise ValueError('干涉体积换算溢出')
    return val


def evaluate_interference_records(
    records: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    clearance_records: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    min_clearance_mm: float = 0.5,
    hard_interference_mm3: float = 1.0,
    minor_interference_mm3: float = 0.01,
    expected_baseline: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    families: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Deterministically validate and classify 3D assembly interference & clearance findings."""
    for pname, pval in (
        ('min_clearance_mm', min_clearance_mm),
        ('hard_interference_mm3', hard_interference_mm3),
        ('minor_interference_mm3', minor_interference_mm3),
    ):
        if isinstance(pval, bool) or not isinstance(pval, (int, float)) or not math.isfinite(float(pval)) or float(pval) < 0:
            raise ValueError(f'{pname} 必须为非负有限数值')
    if float(minor_interference_mm3) > float(hard_interference_mm3):
        raise ValueError('minor_interference_mm3 不能大于 hard_interference_mm3')
    if not isinstance(records, (list, tuple)):
        raise ValueError('records 必须是干涉记录列表')

    findings: list[dict[str, Any]] = []
    normalized_interferences: list[dict[str, Any]] = []

    for idx, row in enumerate(records, start=1):
        if not isinstance(row, dict):
            raise ValueError('每条干涉记录必须是字典对象')
        names = component_names(row)
        if len(names) < 2:
            raise ValueError(f'第 {idx} 条干涉记录至少需要 2 个零部件名称：{names}')
        vol_mm3 = _extract_volume_mm3(row)
        norm_row = {
            'index': idx,
            'components': names,
            'volume_mm3': round(vol_mm3, 6),
        }
        normalized_interferences.append(norm_row)

        pair_label = ' × '.join(names)
        if vol_mm3 > float(hard_interference_mm3):
            findings.append({
                'code': 'hard_interference',
                'severity': 'error',
                'components': names,
                'volume_mm3': round(vol_mm3, 6),
                'message': f'严重实体干涉：{pair_label}，干涉体积 {vol_mm3:.3f} mm³（阈值 > {hard_interference_mm3:g} mm³）',
            })
        elif vol_mm3 > float(minor_interference_mm3):
            findings.append({
                'code': 'minor_interference_or_fit',
                'severity': 'warning',
                'components': names,
                'volume_mm3': round(vol_mm3, 6),
                'message': f'轻微干涉/过盈配合：{pair_label}，体积 {vol_mm3:.4f} mm³（需复核是否为紧配）',
            })
        elif vol_mm3 > 0.0:
            findings.append({
                'code': 'micro_touch',
                'severity': 'info',
                'components': names,
                'volume_mm3': round(vol_mm3, 6),
                'message': f'微接触容差：{pair_label}，体积 {vol_mm3:.6f} mm³',
            })

    normalized_clearances: list[dict[str, Any]] = []
    for idx, crow in enumerate(clearance_records or (), start=1):
        if not isinstance(crow, dict):
            raise ValueError('每条间隙记录必须是字典对象')
        names = component_names(crow)
        if len(names) < 2:
            raise ValueError(f'第 {idx} 条间隙记录至少需要 2 个零部件名称：{names}')
        dist_raw = crow.get('min_distance_mm')
        if isinstance(dist_raw, bool) or not isinstance(dist_raw, (int, float)) or not math.isfinite(float(dist_raw)):
            raise ValueError(f'第 {idx} 条间隙记录缺少合法 min_distance_mm：{dist_raw!r}')
        dist_mm = float(dist_raw)
        normalized_clearances.append({
            'index': idx,
            'components': names,
            'min_distance_mm': round(dist_mm, 4),
        })
        pair_label = ' ↔ '.join(names)
        if dist_mm < 0.0:
            findings.append({
                'code': 'negative_clearance_overlap',
                'severity': 'error',
                'components': names,
                'min_distance_mm': round(dist_mm, 4),
                'message': f'负间隙贯穿：{pair_label}，实测最小距离 {dist_mm:.3f} mm',
            })
        elif dist_mm < float(min_clearance_mm):
            findings.append({
                'code': 'clearance_below_minimum',
                'severity': 'warning',
                'components': names,
                'min_distance_mm': round(dist_mm, 4),
                'message': f'间隙不足：{pair_label}，间距 {dist_mm:.3f} mm < 安全门槛 {min_clearance_mm:g} mm',
            })

    baseline_cmp: dict[str, Any] | None = None
    if expected_baseline is not None:
        if not families:
            raise ValueError('提供 expected_baseline 比对基线时必须显式传入 families 族名列表')
        baseline_cmp = compare_overlap_groups(list(expected_baseline), list(records), families=list(families))
        if baseline_cmp.get('status') != 'pass':
            findings.append({
                'code': 'interference_baseline_drift',
                'severity': 'error',
                'differences': baseline_cmp.get('differences') or [],
                'message': f"装配干涉相对基线发生漂移：{len(baseline_cmp.get('differences') or ())} 处差异",
            })

    error_count = sum(1 for f in findings if f['severity'] == 'error')
    warning_count = sum(1 for f in findings if f['severity'] == 'warning')
    passed = error_count == 0
    return {
        'schema_version': 1,
        'artifact_type': 'interference_preflight_report',
        'kind': 'assembly_interference_preflight',
        'interference_count': len(normalized_interferences),
        'clearance_count': len(normalized_clearances),
        'min_clearance_mm': float(min_clearance_mm),
        'hard_interference_mm3': float(hard_interference_mm3),
        'minor_interference_mm3': float(minor_interference_mm3),
        'interferences': normalized_interferences,
        'clearances': normalized_clearances,
        'baseline_comparison': baseline_cmp,
        'findings': findings,
        'error_count': error_count,
        'warning_count': warning_count,
        'passed_preflight': passed,
        'status': 'review_required' if passed else 'failed',
        'production_approved': False,
    }


def _collect_interferences_sw2025(
    asm_path: Path,
    sw_exe: Path,
    *,
    reuse_existing: bool = False,
) -> tuple[str, list[dict[str, Any]]]:
    import solidworks_generator as sw
    from owned_document_lifetime import adopt_leased_reference_documents
    from sw_owned_launch import select_sw_session
    from sw_session import close_owned_document, require_model_write, run_on_task_sta

    before_sha = digest_file(asm_path)

    def _run() -> list[dict[str, Any]]:
        with select_sw_session(sw_exe, reuse_existing=reuse_existing) as binding:
            lease = require_model_write()
            module = sw.ensure_solidworks_typelib()
            app = sw._as_interface(module, binding.app, 'ISldWorks')
            lease.note_bound_application(binding.app)
            lease.note_bound_application(app)
            opened = app.OpenDoc6(str(asm_path), 2, 3, '', 0, 0)
            raw_asm = opened[0] if isinstance(opened, tuple) else opened
            if raw_asm is None:
                raise RuntimeError(f'SolidWorks 无法只读打开装配体：{asm_path}')
            asm_model = sw._as_interface(module, raw_asm, 'IModelDoc2')
            asm_doc = sw._as_interface(module, raw_asm, 'IAssemblyDoc')
            asm_title = str(sw._com_read(asm_model, 'GetTitle'))
            lease.note_owned_document(asm_title, handle_id=id(raw_asm))
            adopt_leased_reference_documents(lease, app)

            collected: list[dict[str, Any]] = []
            mgr = None
            raw_list = None
            try:
                mgr = asm_doc.InterferenceDetectionManager
                try:
                    mgr.TreatCoincidenceAsInterference = False
                except Exception:
                    pass
                try:
                    mgr.IncludeMultibodyPartInterferences = True
                except Exception:
                    pass
                raw_list = mgr.GetInterferences() or ()
                for row in raw_list:
                    try:
                        comps = row.GetComponents() or ()
                        names = [str(sw._com_read(c, 'Name2') or sw._com_read(c, 'Name') or 'Component') for c in comps]
                        vol_m3 = float(sw._com_read(row, 'Volume') or 0.0)
                        if len(names) >= 2:
                            collected.append({'components': names, 'volume_m3': max(0.0, vol_m3)})
                    except Exception:
                        continue
            finally:
                try:
                    if mgr is not None:
                        mgr.Done()
                except Exception:
                    pass
                try:
                    adopt_leased_reference_documents(lease, app)
                except Exception:
                    pass
                raw_list = None
                mgr = None
                asm_doc = None
                asm_model = None
                raw_asm = None
                close_owned_document(lease, app, asm_title)
                for child_t in list(lease.owned_docs):
                    close_owned_document(lease, app, child_t)
            return collected

    records = run_on_task_sta(_run, timeout=300, task_name='assembly-interference-check')
    if digest_file(asm_path) != before_sha:
        raise RuntimeError(f'装配体原件在只读干涉检查期间发生哈希变化：{asm_path}')
    return before_sha, records


def run_assembly_interference_preflight(
    asm_path: str | Path | None = None,
    *,
    sw_exe: str | Path | None = None,
    out_dir: str | Path | None = None,
    min_clearance_mm: float = 0.5,
    hard_interference_mm3: float = 1.0,
    minor_interference_mm3: float = 0.01,
    expected_baseline: list[dict[str, Any]] | None = None,
    families: list[str] | None = None,
    reuse_existing: bool = False,
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """Run assembly interference & clearance preflight from offline fixture or live SolidWorks."""
    asm_str = ''
    asm_sha = ''
    clearance_records: list[dict[str, Any]] = []

    if offline_fixture is not None:
        if isinstance(offline_fixture, dict):
            fx = offline_fixture
        else:
            fx = json.loads(Path(offline_fixture).expanduser().resolve(strict=True).read_text(encoding='utf-8-sig'))
        if not isinstance(fx, dict):
            raise ValueError('offline_fixture 必须是 JSON 对象')
        asm_str = str(fx.get('assembly_path') or (str(Path(asm_path).expanduser().resolve()) if asm_path else ''))
        asm_sha = str(fx.get('assembly_sha256') or '')
        records = fx.get('interferences') if 'interferences' in fx else fx.get('records')
        if records is None:
            records = []
        clearance_records = list(fx.get('clearances') or fx.get('clearance_records') or ())
        if expected_baseline is None and 'expected_baseline' in fx:
            expected_baseline = fx.get('expected_baseline')
        if families is None and 'families' in fx:
            families = fx.get('families')
    else:
        if not asm_path or not sw_exe:
            raise ValueError('实机执行干涉预检需要同时提供 --asm 与 --sw-exe（或提供 offline_fixture）')
        asm_resolved = Path(asm_path).expanduser().resolve(strict=True)
        exe_resolved = Path(sw_exe).expanduser().resolve(strict=True)
        asm_str = str(asm_resolved)
        asm_sha, records = _collect_interferences_sw2025(asm_resolved, exe_resolved, reuse_existing=reuse_existing)

    report = evaluate_interference_records(
        records,
        clearance_records=clearance_records,
        min_clearance_mm=min_clearance_mm,
        hard_interference_mm3=hard_interference_mm3,
        minor_interference_mm3=minor_interference_mm3,
        expected_baseline=expected_baseline,
        families=families,
    )
    report['assembly_path'] = asm_str
    report['assembly_sha256'] = asm_sha
    report['offline'] = offline_fixture is not None

    if out_dir is not None:
        dest = Path(out_dir).expanduser().resolve()
        dest.mkdir(parents=True, exist_ok=True)
        rep_path = dest / 'interference_preflight_report.json'
        report['report_path'] = str(rep_path)
        rep_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report
