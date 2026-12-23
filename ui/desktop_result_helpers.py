# -*- coding: utf-8 -*-
"""主工作台任务结果解释与产物入口发现纯逻辑模块（顶层零 tkinter / COM 依赖）。"""

from __future__ import annotations

from pathlib import Path

from desktop_jobs import STATUS_LABELS


def _describe_hole_check(status, reason=None):
    if status == 'matched':
        return '\n孔槽已在外轮廓唯一方向下核对。'
    if status == 'legacy_unverified':
        return '\n旧版或无轮廓孔槽证据，仅核对基本下料尺寸与闭合检查（较低验证范围）。'
    if status == 'frame_review_required':
        if reason == 'outer_frame_ambiguous':
            return '\n对称外轮廓存在多个方向，孔槽位置与方向仍待人工确认。'
        if reason in {'curved_outer_unsupported', 'curved_or_complex_outer_frame_not_supported'}:
            return '\n含曲边或复杂外轮廓，孔槽位置与方向仍待人工确认。'
        return '\n外轮廓方向或形状仍待人工确认，孔槽未自动通过。'
    if status in {'unsupported_hole_type', 'review_required'}:
        return '\n存在未支持孔型或需复核特征，孔槽仍待人工确认。'
    if status in {'not_recorded', 'not_requested', None, ''}:
        return '\n未执行孔槽自动核对，孔槽位置与尺寸仍待人工确认。'
    return '\n孔槽核对状态待人工复核（未自动通过）。'


def discover_result_entries(row, report_path=None):
    """UX 3：统一收集任务实际产出的文件入口；存在则可点击，未生成的保持禁用（绝不虚构产物）。"""
    if not isinstance(row, dict):
        return None
    if row.get('status') in {'analyzed', 'planned'} and not row.get('artifact') and not row.get('output_dir'):
        return None
    entries = {
        'model': None,
        'all_models': [],
        'flat_dxf': None,
        'spec_note': None,
        'pdf_or_bom': None,
        'inspection_record': None,
    }
    seen_models = set()

    def _add_model(raw_p):
        if not raw_p:
            return
        try:
            mp = Path(raw_p)
            if not mp.is_file():
                return
            resolved = str(mp.resolve())
        except OSError:
            return
        key = resolved.casefold()
        if key in seen_models:
            return
        seen_models.add(key)
        entries['all_models'].append(resolved)

    art_path = (row.get('artifact') or {}).get('path')
    if art_path and Path(art_path).is_file():
        resolved_art = str(Path(art_path).resolve())
        entries['model'] = resolved_art
        _add_model(resolved_art)
    if 'batch_model_paths' in row:
        for path in row['batch_model_paths']:
            _add_model(path)
        entries['model'] = entries['all_models'][0] if entries['all_models'] else None
    out_dir = row.get('output_dir')
    if out_dir and Path(out_dir).is_dir():
        folder = Path(out_dir).resolve()
        if 'batch_model_paths' not in row:
            models = sorted(folder.rglob('*.SLDPRT')) + sorted(folder.rglob('*.sldprt'))
            for m_path in models:
                _add_model(m_path)
            if entries['model'] is None and entries['all_models']:
                entries['model'] = entries['all_models'][0]
        for cand in (
            list(folder.glob('*下料*.dxf'))
            + list(folder.glob('cutting.DXF'))
            + list(folder.rglob('*展开*.dxf'))
            + list(folder.glob('*.DXF'))
        ):
            if cand.is_file() and '参考' not in cand.name and 'source' not in cand.name.casefold():
                entries['flat_dxf'] = str(cand.resolve())
                break
        for cand in (
            list(folder.glob('方管下料与工艺说明.txt'))
            + list(folder.glob('改型尺寸与接口核对说明.txt'))
            + list(folder.rglob('*尺寸与工艺说明*.txt'))
            + list(folder.rglob('*.txt'))
        ):
            if cand.is_file():
                entries['spec_note'] = str(cand.resolve())
                break
        for cand in list(folder.rglob('*.pdf')) + list(folder.rglob('*.PDF')) + list(folder.rglob('*BOM*.csv')):
            if cand.is_file():
                entries['pdf_or_bom'] = str(cand.resolve())
                break
        for cand in (
            folder / 'delivery-manifest.json',
            folder / 'manifest.json',
            folder / 'part-delivery-manifest.json',
            folder / 'batch_drawing_manifest.json',
            folder / 'tube-model.json',
            folder / 'roller-turned-model.json',
        ):
            if cand.is_file():
                entries['inspection_record'] = str(cand.resolve())
                break
    if entries['inspection_record'] is None and report_path and Path(report_path).is_file():
        entries['inspection_record'] = str(Path(report_path).resolve())
    return entries


def explain_task_result(row):
    """Summarize failures without turning an incomplete result into a pass."""
    status = row.get('status', 'review_required')
    title = STATUS_LABELS.get(status, status) + ' · ' + str(row.get('name', row.get('kind', '任务')))
    if 'sheet_batch_digest' in row:
        done = next((ev for ev in row.get('events', ()) if ev.get('event') == 'done'), {})
        accounting = done.get('accounting') or {}
        for field, label in (('failed_labels', '失败'), ('pending_confirmation_labels', '待确认'), ('not_run_labels', '未运行')):
            names = accounting.get(field) or []
            if names:
                title += f'\n{label} {len(names)} 件：' + '、'.join(names)
        if row.get('native_session_disconnected'):
            title += '\nSolidWorks 会话已断开，请先检查会话。'
    if 'batch_delivery_verified' in row:
        selected = row.get('batch_selected_parts', row.get('batch_delivery_verified_parts', 0))
        models_ok = row.get('batch_models_completed', row.get('batch_delivery_verified_parts', 0))
        docs_ok = row.get('batch_delivery_verified_parts', 0)
        hole_ok = row.get('hole_checks_matched', 0)
        hole_pending = row.get('hole_checks_pending', 0)
        failed_total = row.get('batch_models_failed', 0) + row.get('batch_delivery_incomplete_parts', 0)
        not_run_total = max(row.get('batch_models_not_run', 0), row.get('batch_delivery_not_run_parts', 0))
        return (
            title + '\n模型完成：' + str(models_ok) + '/' + str(selected) + ' 件；资料完整：' + str(docs_ok) + ' 件。'
            + '\n孔槽匹配：' + str(hole_ok) + ' 件；待确认：' + str(hole_pending) + ' 件；失败：' + str(failed_total) + ' 件；未运行：' + str(not_run_total) + ' 件。'
            + '\n结果目录：' + str(row.get('output_dir', '')) + '\n每件包含下料DXF、适用的折弯参考及尺寸/工艺说明；仍需工程验收。'
        )
    if 'batch_model_paths' in row:
        count = len(row['batch_model_paths'])
        selected = row['batch_selected_parts']
        skipped = row['batch_excluded_parts']
        summary = f'\n已生成 {count}/{selected} 件已选零件。'
        if skipped:
            summary += f'另有 {skipped} 件未选择。'
        return title + summary
    if row.get('kind') == 'plate_variant' and status == 'reopen_geometry_verified':
        return title + '\n已核对保存重开、原生方程和实际孔位。\n结果目录：' + str(row.get('output_dir', '')) + '\n目录含模型、下料DXF及尺寸说明；仍需工程验收。'
    if row.get('kind') == 'tube_parametric' and status == 'reopen_geometry_verified':
        return title + '\n已核对保存重开、方管截面、斜切、孔阵列与草图约束。\n结果目录：' + str(row.get('output_dir', '')) + '\n下次改型请选择目录内 tube-model.json；材料、公差与制造验收仍待核对。'
    if row.get('kind') == 'roller_turned_parametric' and status == 'reopen_geometry_verified':
        return title + '\n已核对保存重开包络、配置及锁死配合接口。\n结果目录：' + str(row.get('output_dir', '')) + '\n目录含模型副本、roller-turned-model.json 及改型尺寸与接口核对说明；仍需工程验收。'
    if status == 'reopen_sheet_parameters_verified':
        bundle = (
            '\n下料资料目录：' + str(row.get('output_dir', '')) + '\n已导出下料DXF、适用的折弯参考和工艺说明。'
            + _describe_hole_check(row.get('hole_check_status', 'not_recorded'), row.get('hole_check_reason'))
        ) if row.get('sheet_delivery_verified') is True else ''
        return title + '\n已核对保存重开、板厚及适用的折弯半径、角度、位置和扣除参数。\n输出文件：' + str((row.get('artifact') or {}).get('path', '')) + bundle + '\n完整尺寸链、孔槽及机械验收仍待核对，未批准生产。'
    if status in {'reopen_dimensions_verified', 'reopened_rebuilt'}:
        done = next((event for event in row.get('events', []) if isinstance(event, dict) and event.get('event') == 'done'), {})
        reopen = done.get('reopen') or {}
        dims = reopen.get('dimensions_mm') or []
        dims_line = ('\n重开实测包络：' + ' × '.join(f'{float(v):.2f}' for v in dims) + ' mm') if dims else ''
        tube_line = ''
        if row.get('kind') == 'tube' and done.get('section'):
            vol = done.get('measured_volume_mm3')
            tube_line = '\n方管截面：' + str(done.get('section')) + (f'；实测体积：{float(vol):.1f} mm³' if isinstance(vol, (int, float)) else '')
        bundle = ('\n零件资料包目录：' + str(row.get('output_dir', '')) + '\n已输出版本与配置绑定的模型副本、来源图纸副本及工艺说明。') if row.get('part_delivery_verified') is True else ''
        return (
            title + '\n输出文件：' + str((row.get('artifact') or {}).get('path', done.get('path', '')))
            + dims_line + tube_line + bundle
            + '\n已核对保存重开与实体包络；包络核对不代表完整几何或生产验收，未批准生产。'
        )
    if status == 'analyzed':
        analysis = next((event for event in row.get('events', []) if isinstance(event, dict) and event.get('event') == 'analysis'), None)
        if analysis:
            warnings = analysis.get('warnings') or []
            if analysis.get('kind') in {'turned', 'tube'} and isinstance(analysis.get('parts'), list):
                parts = analysis['parts']
                brief = '；'.join(
                    f"#{p.get('index', 0)} {p.get('label', '')}({p.get('section') or ('L=' + str(p.get('length_mm', '?')) + 'mm')})"
                    for p in parts[:5]
                )
                return (
                    title + f'\n识别候选规格：{len(parts)} 项' + (f'（{brief}）' if brief else '')
                    + ('\n提醒：' + '；'.join(map(str, warnings)) if warnings else '')
                    + '\n请核对规格索引与关键尺寸，尚未生成或验收 SolidWorks 模型。'
                )
            roller_extra = ''
            if isinstance(analysis.get('roller_variants'), list) and analysis['roller_variants']:
                roller_extra = f"；候选滚筒规格：{len(analysis['roller_variants'])}"
            detector_block = ''
            if isinstance(analysis.get('detectors'), dict):
                from part_detector_status import format_detector_lines
                detector_block = '\n识别器分项状态：\n' + '\n'.join(format_detector_lines(analysis['detectors']))
            return (
                title + '\n候选轮廓：' + str(analysis.get('profile_count', '未知'))
                + '；候选折弯线：' + str(analysis.get('bend_line_count', '未知')) + roller_extra
                + detector_block
                + ('\n提醒：' + '；'.join(map(str, warnings)) if warnings else '')
                + '\n候选线条需逐项核对，尚未生成或验收 SolidWorks 模型。'
            )
    if status == 'planned':
        plan_ev = next((event for event in row.get('events', []) if isinstance(event, dict) and event.get('event') == 'plan'), None)
        if plan_ev:
            pending = plan_ev.get('pending') or []
            plan_obj = plan_ev.get('plan') if isinstance(plan_ev.get('plan'), dict) else {}
            extra = ''
            if plan_ev.get('kind') == 'tube' and plan_obj.get('length_mm'):
                extra = f"\n截面：{plan_obj.get('outer_width_mm')}×{plan_obj.get('outer_height_mm')}×{plan_obj.get('wall_thickness_mm')} mm；总长：{plan_obj.get('length_mm'):g} mm"
            elif plan_ev.get('kind') == 'roller' and plan_obj.get('overall_length_mm'):
                extra = f"\n滚筒类型：{plan_obj.get('roller_type', '')}；总长：{plan_obj.get('overall_length_mm'):g} mm；筒径：{plan_obj.get('outer_diameter_mm'):g} mm"
            return (
                title + extra
                + ('\n待确认项：' + '、'.join(map(str, pending)) if pending else '\n关键计划参数已齐备，请人工复核确认后再执行原生生成。')
                + '\n当前仅生成特征计划，尚未执行 SolidWorks 建模。'
            )
    if status in {'review_required', 'generated_unverified', 'degraded'}:
        artifact = row.get('artifact') or {}
        done = next((event for event in row.get('events', []) if isinstance(event, dict) and event.get('event') == 'done'), {})
        path = artifact.get('path')
        if path:
            result = title + '\n输出文件：' + str(path)
            if 'reopen' in done and done['reopen'] is None:
                result += '\n重开验证尚未完成；请检查运行详情，不能作为生产验收。'
            else:
                result += '\n仍需核对模型和工程要求，不能作为生产验收。'
            return result
    if status not in {'failed', 'timed_out'}:
        return title
    events = row.get('events') or []
    messages = [str(e.get('message', '')) for e in events if isinstance(e, dict) and e.get('event') == 'error']
    detail = str(row.get('error') or (messages[-1] if messages else ''))
    diagnostic = detail + ' ' + str(row.get('stderr') or '')
    if 'Contour search limit reached' in diagnostic:
        return title + '\n图纸中的线条较复杂，暂时无法完整识别轮廓。可先查看图纸概览，确认图层和标注，再准备单个零件的图纸。'
    if status == 'timed_out':
        return title + '\n任务等待超时。后台进程可能仍在运行，请先查看运行记录，不要重复启动。'
    if detail:
        return title + '\n原因：' + detail[:350] + '\n可在“运行详情”中查看完整记录。'
    return title + '\n请打开“运行详情”查看原因。'


def summarize_row_failure(row) -> str:
    """提取任务失败的简明中文原因，去掉内部 PID 前缀并突出可直接执行的解决动作。"""
    import re

    if not isinstance(row, dict):
        return '任务执行失败，请点「记录」查看详情。'
    events = row.get('events') or ()
    messages = [
        str(e.get('message', '')).strip()
        for e in events
        if isinstance(e, dict) and e.get('event') == 'error' and str(e.get('message', '')).strip()
    ]
    raw = str(row.get('error') or (messages[-1] if messages else '')).strip()
    if not raw:
        return '任务执行失败，请点「记录」查看详情。'
    cleaned = re.sub(r'^existing PID \d+ was not attached;\s*it was left running:\s*', '', raw, flags=re.IGNORECASE).strip()
    if '请先保存并关闭 SolidWorks 中已打开的文档' in cleaned:
        return 'SolidWorks 里还有未关闭的图纸，请先保存并关闭后再点生成'
    if 'Contour search limit reached' in cleaned:
        return '图纸线条过复杂无法自动识别轮廓，请先简化或拆单件图纸'
    if '检测到多个 SolidWorks 实例' in cleaned:
        return '检测到多个 SolidWorks 窗口，请只保留一个空窗口后再试'
    if len(cleaned) > 120:
        return cleaned[:118] + '…'
    return cleaned


def extract_full_error_detail(row):
    """当失败详情超过 350 字符或包含 stderr 时返回完整诊断文本，供内联展开查看。"""
    if not isinstance(row, dict):
        return None
    if row.get('status') not in {'failed', 'timed_out'} and not row.get('error'):
        return None
    events = row.get('events') or ()
    err_msgs = [str(e.get('message', '')).strip() for e in events if isinstance(e, dict) and e.get('event') == 'error' and str(e.get('message', '')).strip()]
    err_top = str(row.get('error') or '').strip()
    stderr = str(row.get('stderr') or '').strip()
    parts = []
    if err_top:
        parts.append(err_top)
    for msg in err_msgs:
        if msg not in parts:
            parts.append(msg)
    if stderr:
        parts.append('[stderr]\n' + stderr)
    joined = '\n\n'.join(parts).strip()
    if not joined:
        return None
    if len(joined) > 350 or bool(stderr):
        return joined
    return None
