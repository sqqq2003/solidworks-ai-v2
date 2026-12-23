# -*- coding: utf-8 -*-
"""装配体配合/方程式/外部引用与特征重建统一因果诊断引擎（离线快照 + 只读 SW2025 API）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cad_checkpoint import digest_file
from mate_repair import diagnose_assembly_mates, propose_mate_repairs
from sw_api.equation_health import analyze_equations


def diagnose_assembly_reconstruction(
    snapshot: dict[str, Any],
    *,
    replaced_entities_map: dict[Any, Any] | None = None,
) -> dict[str, Any]:
    """Perform 4-layer causal diagnostics across external refs, equations, features and mates.

    Strictly read-only diagnostic planning: never deletes mates, never guesses ambiguous
    mate candidates, and keeps ``cad_executed=False`` and ``production_approved=False``.
    """
    if not isinstance(snapshot, dict):
        raise ValueError('snapshot 必须是字典对象')

    asm_id = str(snapshot.get('assembly_id') or snapshot.get('assembly_path') or 'assembly').strip()
    replaced_map = replaced_entities_map if replaced_entities_map is not None else snapshot.get('replaced_entities_map')

    # Layer 1: External references
    ext_findings: list[dict[str, Any]] = []
    for ref in snapshot.get('external_references') or ():
        if not isinstance(ref, dict):
            continue
        rpath = str(ref.get('path') or ref.get('name') or 'unknown').strip()
        rst = str(ref.get('status') or 'ok').strip().lower()
        if rst in {'missing', 'broken', 'not_found'}:
            ext_findings.append({
                'path': rpath,
                'status': rst,
                'severity': 'error',
                'message': f'外部参考缺失或已断开：{rpath} ({rst})',
            })
        elif rst in {'out_of_context', 'suppressed_external'}:
            ext_findings.append({
                'path': rpath,
                'status': rst,
                'severity': 'warning',
                'message': f'外部参考上下文冻结/超界：{rpath} ({rst})',
            })

    # Layer 2: Equations & global variables
    eq_rows_raw = list(snapshot.get('equations') or ())
    eq_rows = [
        {
            'index': int(r.get('index', idx)),
            'equation': str(r.get('equation') or ''),
            'value': r.get('value'),
        }
        for idx, r in enumerate(eq_rows_raw)
        if isinstance(r, dict) and str(r.get('equation') or '').strip()
    ]
    dims_mm = snapshot.get('dimensions_mm') if isinstance(snapshot.get('dimensions_mm'), dict) else None
    eq_parse_error = ''
    if eq_rows:
        try:
            eq_report = analyze_equations(eq_rows, dimensions_mm=dims_mm)
        except ValueError as exc:
            eq_parse_error = str(exc)
            eq_report = {
                'status': 'review_required',
                'expected_mm': {},
                'equation_mismatches': [],
                'pending_formulas': {'_parse_error': eq_parse_error},
                'forward_references': [],
                'linked_dimensions': [],
                'mechanical_checks': 'unverified',
                'cad_release_approved': False,
            }
    else:
        eq_report = {
            'status': 'no_equations',
            'expected_mm': {},
            'equation_mismatches': [],
            'pending_formulas': {},
            'forward_references': [],
            'linked_dimensions': [],
            'mechanical_checks': 'unverified',
            'cad_release_approved': False,
        }

    eq_errors: list[dict[str, Any]] = []
    for k, msg in (eq_report.get('pending_formulas') or {}).items():
        eq_errors.append({'kind': 'formula_or_cycle_error', 'target': k, 'severity': 'error', 'message': f'方程式 "{k}" 无法求值：{msg}'})
    for m in eq_report.get('equation_mismatches') or ():
        eq_errors.append({
            'kind': 'equation_value_mismatch',
            'target': m['target'],
            'severity': 'error',
            'expected_mm': m.get('expected_mm'),
            'actual_mm': m.get('equation_value'),
            'message': f'方程式 "{m["target"]}" 实测值 {m.get("equation_value")} 与期望值 {m.get("expected_mm")} 不一致',
        })
    for ld in eq_report.get('linked_dimensions') or ():
        if ld.get('status') == 'mismatch':
            eq_errors.append({
                'kind': 'linked_dimension_mismatch',
                'target': ld['target'],
                'severity': 'error',
                'message': f'链接尺寸 "{ld["target"]}" 实际 {ld.get("dimension_mm")} != {ld.get("expected_mm")}',
            })
    eq_warnings: list[dict[str, Any]] = [
        {
            'kind': 'forward_reference',
            'target': fr['target'],
            'depends_on': fr['depends_on'],
            'severity': 'warning',
            'message': f'方程式前向依赖："{fr["target"]}" 引用了后置变量 "{fr["depends_on"]}"（须开启自动求解顺序）',
        }
        for fr in eq_report.get('forward_references') or ()
    ]

    # Layer 3: Part/Assembly feature rebuild errors
    feat_findings: list[dict[str, Any]] = []
    for fe in snapshot.get('feature_errors') or ():
        if not isinstance(fe, dict):
            continue
        comp_id = str(fe.get('component') or asm_id).strip()
        fname = str(fe.get('feature') or fe.get('name') or 'unknown_feature').strip()
        sev = str(fe.get('severity') or 'error').strip().lower()
        if sev not in {'error', 'warning'}:
            sev = 'error'
        feat_findings.append({
            'component': comp_id,
            'feature': fname,
            'feature_type': str(fe.get('feature_type') or ''),
            'severity': sev,
            'code': fe.get('error_code', ''),
            'message': str(fe.get('message') or f'{comp_id} 特征 "{fname}" 重建报错'),
        })

    # Layer 4: Assembly mates diagnosis & non-destructive repair proposals
    asm_state = {
        'assembly_id': asm_id,
        'components': list(snapshot.get('components') or ()),
        'mates': list(snapshot.get('mates') or ()),
        'replaced_components': list(snapshot.get('replaced_components') or ()),
        'interferences': list(snapshot.get('interferences') or ()),
    }
    mate_diag = diagnose_assembly_mates(
        asm_state,
        replaced_components=snapshot.get('replaced_components'),
        expected_dof=snapshot.get('expected_dof'),
    )
    mate_props = propose_mate_repairs(
        asm_state,
        mate_diag,
        replaced_entities_map=replaced_map,
    )

    mate_err_count = (
        len(mate_diag.get('broken_mates') or ())
        + (1 if mate_diag.get('over_constrained') else 0)
    )
    mate_warn_count = len(mate_diag.get('under_constrained') or ())

    # Build strict root-cause ordered repair plan (Phase 1 -> 2 -> 3 -> 4)
    repair_sequence: list[dict[str, Any]] = []
    if ext_findings:
        repair_sequence.append({
            'phase': 1,
            'layer': 'external_references',
            'title': '先恢复缺失或断开的外部文件引用',
            'blocking_upstream': True,
            'item_count': len(ext_findings),
            'warning': '外部参考未找回前，下游所有特征与配合均会联动报错，禁止提前修配合。',
            'actions': [f['message'] for f in ext_findings],
        })
    if eq_errors or eq_warnings:
        repair_sequence.append({
            'phase': 2,
            'layer': 'equations',
            'title': '修复全局方程式前向依赖/循环引用及尺寸失配',
            'blocking_upstream': bool(eq_errors),
            'item_count': len(eq_errors) + len(eq_warnings),
            'warning': '建议开启 AutomaticSolveOrder=True 并按依赖顺序重新求解后，再复测下游距离/角度配合。',
            'actions': [x['message'] for x in eq_errors] + [x['message'] for x in eq_warnings],
        })
    if feat_findings:
        repair_sequence.append({
            'phase': 3,
            'layer': 'feature_errors',
            'title': '修复零件特征树红叉/黄叹号',
            'blocking_upstream': any(f['severity'] == 'error' for f in feat_findings),
            'item_count': len(feat_findings),
            'warning': '零件特征失败会导致配合参考面/边线悬空（Dangling Reference），应先修特征再重绑定配合。',
            'actions': [f['message'] for f in feat_findings],
        })
    if mate_err_count or mate_warn_count:
        mate_actions: list[str] = []
        for bm in mate_diag.get('broken_mates') or ():
            mate_actions.append(f"异常配合 {bm['id']} ({bm['type']}): {bm['reason']}")
        for prop in mate_props.get('repair_proposals') or ():
            if prop['status'] == 'unambiguous_candidate':
                mate_actions.append(f"候选清晰（待人工确认写入）：{prop['mate_id']} -> {prop['action']}")
            elif prop['status'] == 'ambiguous_candidates':
                mate_actions.append(f"多候选歧义（保留人工选择）：{prop['mate_id']} 禁止自动猜测")
            else:
                mate_actions.append(f"需人工审查：{prop['mate_id']} ({prop['status']})")
        for uc in mate_diag.get('under_constrained') or ():
            mate_actions.append(f"欠约束提示：{uc['reason']}")
        repair_sequence.append({
            'phase': 4,
            'layer': 'mates',
            'title': '按人工确认后的候选修复装配体配合（绝不静默删配合或猜测歧义参考）',
            'blocking_upstream': False,
            'item_count': mate_err_count + mate_warn_count,
            'warning': '多候选歧义与过约束冲突必须由工程师逐条确认。',
            'actions': mate_actions,
        })

    ext_err = sum(1 for f in ext_findings if f['severity'] == 'error')
    ext_warn = sum(1 for f in ext_findings if f['severity'] == 'warning')
    feat_err = sum(1 for f in feat_findings if f['severity'] == 'error')
    feat_warn = sum(1 for f in feat_findings if f['severity'] == 'warning')

    total_errors = ext_err + len(eq_errors) + feat_err + mate_err_count
    total_warnings = ext_warn + len(eq_warnings) + feat_warn + mate_warn_count
    health_score = max(0, 100 - total_errors * 15 - total_warnings * 5)

    return {
        'schema_version': 1,
        'artifact_type': 'reconstruction_diagnostics_report',
        'kind': 'assembly_reconstruction_diagnostics',
        'assembly_id': asm_id,
        'health_score': health_score,
        'error_count': total_errors,
        'warning_count': total_warnings,
        'status': 'review_required' if total_errors == 0 else 'repair_required',
        'layers': {
            'external_references': {'error_count': ext_err, 'warning_count': ext_warn, 'findings': ext_findings},
            'equations': {'report': eq_report, 'errors': eq_errors, 'warnings': eq_warnings},
            'feature_errors': {'error_count': feat_err, 'warning_count': feat_warn, 'findings': feat_findings},
            'mates': {'diagnosis': mate_diag, 'repair_proposals': mate_props},
        },
        'repair_sequence': repair_sequence,
        'cad_executed': False,
        'production_approved': False,
    }


def render_reconstruction_diagnostics_markdown(report: dict[str, Any]) -> str:
    """Render structured Chinese causal repair plan in Markdown."""
    lines = [
        f"# 装配重建因果诊断与修复方案 ({report.get('assembly_id', '')})",
        '',
        f"- 装配健康评分：**{report.get('health_score', 0)} / 100**",
        f"- 问题统计：阻断错误 **{report.get('error_count', 0)}** 项 / 警告 **{report.get('warning_count', 0)}** 项",
        '- 执行边界：`cad_executed = False`，`production_approved = False`（绝不静默删配合或猜测歧义参考）',
        '',
        '## 按因果根因建议的修复顺序（先上游引用/方程/特征，后装配配合）',
    ]
    seq = report.get('repair_sequence') or []
    if not seq:
        lines.append('- 未发现外部引用、方程式、特征或装配配合错误。')
    else:
        for step in seq:
            lines.append(f"### Phase {step['phase']}: {step['title']}（{step['item_count']} 项）")
            if step.get('warning'):
                lines.append(f"> {step['warning']}")
            for act in step.get('actions') or ():
                lines.append(f'- {act}')
            lines.append('')
    return '\n'.join(lines).rstrip() + '\n'


def _collect_sw2025_reconstruction_snapshot(
    asm_path: Path,
    sw_exe: Path,
    *,
    reuse_existing: bool = False,
) -> tuple[str, dict[str, Any]]:
    import solidworks_generator as sw
    from owned_document_lifetime import adopt_leased_reference_documents
    from sw_owned_launch import select_sw_session
    from sw_session import close_owned_document, require_model_write, run_on_task_sta

    before_sha = digest_file(asm_path)

    def _run() -> dict[str, Any]:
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

            ext_refs: list[dict[str, Any]] = []
            eq_rows: list[dict[str, Any]] = []
            feat_errs: list[dict[str, Any]] = []
            components: list[dict[str, Any]] = []
            mates: list[dict[str, Any]] = []
            try:
                try:
                    deps = list(asm_model.GetDependencies2(True, True, False) or ())
                    for i in range(0, len(deps), 2):
                        d_name = str(deps[i] or '')
                        d_path = str(deps[i + 1] or '') if i + 1 < len(deps) else ''
                        exists = bool(d_path and Path(d_path).exists())
                        ext_refs.append({'name': d_name, 'path': d_path or d_name, 'status': 'ok' if exists else 'missing'})
                except Exception:
                    pass

                try:
                    eq_mgr = asm_model.GetEquationMgr()
                    if eq_mgr is not None:
                        cnt = int(eq_mgr.GetCount() or 0)
                        for idx in range(cnt):
                            eq_rows.append({
                                'index': idx,
                                'equation': str(eq_mgr.Equation(idx) or ''),
                                'value': eq_mgr.Value(idx),
                            })
                except Exception:
                    pass

                try:
                    for raw_c in list(asm_doc.GetComponents(False) or ()):
                        comp = sw._as_interface(module, raw_c, 'IComponent2')
                        cid = str(sw._com_read(comp, 'Name2') or 'comp')
                        sup = False
                        try:
                            sup = bool(comp.IsSuppressed())
                        except Exception:
                            pass
                        components.append({'id': cid, 'suppressed': sup})
                except Exception:
                    pass

                try:
                    for feat in sw._features(asm_model, module):
                        ftype = str(sw._com_read(feat, 'GetTypeName2') or '')
                        fname = str(sw._com_read(feat, 'Name') or ftype)
                        err_c = 0
                        try:
                            err_c = int(feat.GetErrorCode2(False) or 0)
                        except Exception:
                            err_c = 0
                        if err_c != 0:
                            if 'Mate' in ftype:
                                mates.append({
                                    'id': fname,
                                    'type': 'coincident',
                                    'error_code': err_c,
                                    'status': 'over_defined' if err_c == 5 else 'broken',
                                    'references': [],
                                })
                            else:
                                feat_errs.append({
                                    'component': asm_path.stem,
                                    'feature': fname,
                                    'feature_type': ftype,
                                    'error_code': err_c,
                                    'severity': 'error',
                                    'message': f'特征 {fname} ({ftype}) 错误码 {err_c}',
                                })
                except Exception:
                    pass

                return {
                    'assembly_id': str(asm_path),
                    'external_references': ext_refs,
                    'equations': eq_rows,
                    'feature_errors': feat_errs,
                    'components': components,
                    'mates': mates,
                }
            finally:
                try:
                    adopt_leased_reference_documents(lease, app)
                except Exception:
                    pass
                asm_doc = None
                asm_model = None
                raw_asm = None
                close_owned_document(lease, app, asm_title)
                for child_t in list(lease.owned_docs):
                    close_owned_document(lease, app, child_t)

    snap = run_on_task_sta(_run, timeout=300, task_name='assembly-reconstruction-diag')
    if digest_file(asm_path) != before_sha:
        raise RuntimeError(f'装配体原件在只读重建诊断期间发生哈希变化：{asm_path}')
    return before_sha, snap


def run_assembly_reconstruction_diagnostics(
    asm_path: str | Path | None = None,
    *,
    sw_exe: str | Path | None = None,
    out_dir: str | Path | None = None,
    reuse_existing: bool = False,
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """Run causal assembly reconstruction diagnostics from offline fixture or live SolidWorks."""
    asm_sha = ''
    if offline_fixture is not None:
        if isinstance(offline_fixture, dict):
            snap = dict(offline_fixture)
        else:
            snap = json.loads(Path(offline_fixture).expanduser().resolve(strict=True).read_text(encoding='utf-8-sig'))
        if asm_path and not snap.get('assembly_id'):
            snap['assembly_id'] = str(Path(asm_path).expanduser().resolve())
        replaced_map = snap.get('replaced_entities_map')
    else:
        if not asm_path or not sw_exe:
            raise ValueError('实机执行装配重建诊断需要同时提供 --asm 与 --sw-exe（或提供 offline_fixture）')
        asm_res = Path(asm_path).expanduser().resolve(strict=True)
        exe_res = Path(sw_exe).expanduser().resolve(strict=True)
        asm_sha, snap = _collect_sw2025_reconstruction_snapshot(asm_res, exe_res, reuse_existing=reuse_existing)
        replaced_map = None

    rep = diagnose_assembly_reconstruction(snap, replaced_entities_map=replaced_map)
    rep['assembly_sha256'] = asm_sha
    rep['offline'] = offline_fixture is not None

    if out_dir is not None:
        dest = Path(out_dir).expanduser().resolve()
        dest.mkdir(parents=True, exist_ok=True)
        json_p = dest / 'reconstruction_diagnostics_report.json'
        md_p = dest / '装配重建诊断与修复方案.md'
        rep['report_path'] = str(json_p)
        rep['markdown_path'] = str(md_p)
        json_p.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding='utf-8')
        md_p.write_text(render_reconstruction_diagnostics_markdown(rep), encoding='utf-8')
    return rep
