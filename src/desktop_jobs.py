"""Presentation labels and desktop job adapter; no Tk/COM side effects."""
from pathlib import Path
import hashlib
import math
from project_workbench import build_command, confirm_job, confirmation_digest

MODES = {
    'unified': ('统一项目', '尺寸链、影响分析与制造资料统一交付。'),
    'sheet': ('钣金零件', '从二维图纸识别轮廓，审核折弯参数并生成零件。'),
    'roller': ('滚筒零件', '识别滚筒规格，规划尺寸并生成独立工作副本。'),
    'turned': ('车削零件', '识别回转轮廓与尺寸，审核后生成可编辑零件。'),
    'tube': ('方管零件', '识别方管截面、总长、斜切与孔位，审核后生成可编辑零件。'),
    'ql5050px': ('整机设计', 'QL-5050PX 参数、装配、传动与制造任务。'),
    'parametric': ('参数规划', '根据目标包络进行参数预检，不直接修改整机。'),
}
ACTIONS = {'识别图纸':'analyze', '生成计划':'plan', '原生生成':'generate'}
QL_ACTIONS = {'参数计划':'plan', '装配预检':'assembly', 'BOM 清单':'bom', '工程图规划':'drawing',
              '参数与交付':'pipeline', '自动装配计划':'auto_assembly', '传动改型':'drive',
              '制造任务':'manufacturing', '整机交付包':'machine_package', '智能识别':'intelligence',
              '建模批处理':'modeling_batch', '配方交付包':'modeling_delivery', 'CAD 特征计划':'cad_features',
              '统一改型计划':'integrated', '制造交付包':'production_package'}
# Show only actions implemented by the current, validated backend.
from ql5050px.workflow import ACTIONS as BACKEND_ACTIONS
QL_ACTIONS={label:action for label,action in QL_ACTIONS.items() if action in BACKEND_ACTIONS}
STATUS_LABELS = {'passed':'通过','failed':'失败','review_required':'待复核','pending_mapping':'待映射',
    'planned':'已规划','analyzed':'已识别','generated_unverified':'已生成 · 待验收',
    'reopen_geometry_verified':'已重开验证','degraded':'部分完成','timed_out':'等待超时',
    'reopen_sheet_parameters_verified':'已重开 · 参数通过',
    'reopen_dimensions_verified':'已重开 · 尺寸通过','reopened_rebuilt':'已重开 · 重建通过',
    'not_run':'未运行','ready_for_native':'待原生验收','completed':'完成','cancelled':'已停止',
    'unverified':'待验证','stopped':'已停止'}


def read_sheet_batch(source, binding):
    from cad_analyzer import analyze_cad_file
    from batch_line_reviews import load_batch_line_reviews
    from batch_export import discover_sheet_parts

    path = Path(source).resolve(strict=True)
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    analysis = analyze_cad_file(path)
    entries = binding['entries'] if binding and binding.get('source') == str(path) else []
    jobs = discover_sheet_parts(analysis, line_role_reviews=load_batch_line_reviews(analysis, entries))
    return checksum, entries, jobs


def confirm_sheet_batch(
    source,
    prepared,
    labels,
    *,
    sw_exe,
    output_dir,
    thickness,
    radius,
    angle,
    delivery,
    part_resizes=None,
    part_thickness_overrides=None,
    part_bend_overrides=None,
    bend_mode='factory_table',
    k_factor=None,
    bend_deduction_mm=None,
    bend_allowance_mm=None,
    flip=False,
    include_text_frame_labels=None,
):
    """Bind the chosen DXF contours and process settings for either desktop entry."""
    from batch_export import (
        batch_process_plan,
        build_explicit_allowance_request,
        normalize_part_bend_overrides,
        require_batch_process_ready,
        selected_sheet_jobs,
    )

    if bend_mode not in {'factory_table', 'k_factor', 'bend_deduction', 'bend_allowance'}:
        raise ValueError(f'不支持的折弯系数模式：{bend_mode!r}')
    if type(flip) is not bool:
        raise ValueError('flip 必须为布尔值')
    for param_name, param_val in (('板厚', thickness), ('折弯内半径', radius), ('折弯角度', angle)):
        if type(param_val) not in (int, float) or not math.isfinite(float(param_val)):
            raise ValueError(f'{param_name}必须为有限数值')
    if float(thickness) <= 0:
        raise ValueError('板厚必须大于 0')
    if float(radius) < 0:
        raise ValueError('折弯内半径不能为负')
    if not (0.0 < float(angle) < 180.0):
        raise ValueError('折弯角度必须在 0°~180° 之间')

    explicit_values = {
        'k_factor': k_factor,
        'bend_deduction': bend_deduction_mm,
        'bend_allowance': bend_allowance_mm,
    }
    provided_keys = [k for k, v in explicit_values.items() if v is not None]
    if bend_mode == 'factory_table':
        if provided_keys:
            raise ValueError('本厂扣除表模式不能同时指定显式 K / BD / BA 参数')
        explicit_allowance = None
    else:
        if provided_keys != [bend_mode]:
            raise ValueError(f'折弯模式 {bend_mode} 需要且仅能提供对应的显式数值')
        if delivery and bend_mode in {'k_factor', 'bend_allowance'}:
            raise ValueError('批量下料资料要求本厂BD表，不支持K或BA模式')
        # 不再拿底部默认板厚 thickness 提前算 resolve_fixed_bend_deduction，
        # 而是构造板厚无关的显式折弯请求，由 batch_process_plan 逐件按各件实际板厚构建与校验。
        explicit_allowance = build_explicit_allowance_request(
            bend_mode,
            k_factor=k_factor,
            bend_deduction_mm=bend_deduction_mm,
            bend_allowance_mm=bend_allowance_mm,
        )

    source_sha, entries, candidates = prepared
    norm_include_frames = []
    if include_text_frame_labels is not None:
        if (
            not isinstance(include_text_frame_labels, (list, tuple))
            or any(not isinstance(v, str) or not v.strip() for v in include_text_frame_labels)
        ):
            raise ValueError('允许转为零件的文字框清单必须是非空编号组成的列表')
        if len(set(include_text_frame_labels)) != len(include_text_frame_labels):
            raise ValueError('允许转为零件的文字框清单包含重复编号')
        cand_by_lbl = {part.label: part for part in candidates}
        for lbl in include_text_frame_labels:
            if lbl not in cand_by_lbl:
                raise ValueError(f'允许转为零件的文字框编号不存在：{lbl}')
            if lbl not in labels:
                raise ValueError(f'允许转为零件的文字框编号不在当前勾选清单内：{lbl}')
            if cand_by_lbl[lbl].text_frame:
                norm_include_frames.append(lbl)
        norm_include_frames = sorted(set(norm_include_frames))
    selected = selected_sheet_jobs(
        candidates,
        labels,
        allow_text_frame_labels=norm_include_frames or None,
    )
    if not selected:
        raise ValueError('请至少勾选一个零件')
    profiles = {part.label: part.profile_index + 1 for part in selected}
    reviews = [entry for entry in entries if entry['profile'] in profiles.values()]

    norm_resizes = []
    if part_resizes:
        from cad_analyzer import analyze_cad_file
        from sheet_part_resize import apply_part_resize, normalize_part_resizes

        norm_resizes = normalize_part_resizes(part_resizes, selected_profiles=profiles)
        if norm_resizes:
            analysis_obj = analyze_cad_file(source)
            for spec in norm_resizes:
                apply_part_resize(analysis_obj, spec['profile'] - 1, spec)

    norm_overrides = {}
    if part_thickness_overrides is not None:
        if not isinstance(part_thickness_overrides, dict):
            raise ValueError('逐件指定板厚必须是字典映射')
        for k in sorted(part_thickness_overrides):
            if k not in profiles:
                raise ValueError(f'逐件指定板厚包含未选中零件：{k}')
            v = part_thickness_overrides[k]
            if type(v) not in (int, float) or not math.isfinite(float(v)) or float(v) <= 0:
                raise ValueError(f'{k} 的指定板厚必须为大于 0 的有限数值')
            norm_overrides[k] = float(v)

    norm_bend_overrides = (
        normalize_part_bend_overrides(part_bend_overrides, selected_labels=profiles)
        if part_bend_overrides is not None
        else {}
    )
    if delivery and any(v['mode'] != 'bend_deduction' for v in norm_bend_overrides.values()):
        raise ValueError('批量下料资料要求本厂BD表，不支持K或BA模式')

    resize_by_label = {spec['label']: spec for spec in norm_resizes}
    plan = batch_process_plan(
        selected,
        thickness,
        radius,
        angle,
        flip_direction=flip,
        allowance=explicit_allowance,
        thickness_overrides=norm_overrides or None,
        part_resizes=resize_by_label or None,
        part_bend_overrides=norm_bend_overrides or None,
    )
    require_batch_process_ready(plan)
    tables = {row['factory_selection']['table_file_sha256'] for row in plan if row['factory_selection']}
    if len(tables) > 1:
        raise ValueError('扣除表在预检期间变化，请重新检查')
    path = Path(source).resolve(strict=True)
    bend_extra = {}
    if bend_mode != 'factory_table':
        bend_extra['bend_mode'] = bend_mode
        if bend_mode == 'k_factor':
            bend_extra['k_factor'] = float(k_factor)
        elif bend_mode == 'bend_deduction':
            bend_extra['bend_deduction_mm'] = float(bend_deduction_mm)
        elif bend_mode == 'bend_allowance':
            bend_extra['bend_allowance_mm'] = float(bend_allowance_mm)
    job = confirm_job({
        'kind': 'sheet', 'action': 'batch', 'name': path.name, 'source': str(path),
        'sw_exe': sw_exe, 'output_dir': str(Path(output_dir).resolve()),
        'thickness': thickness, 'radius': radius, 'angle': angle,
        'selected_labels': list(profiles), 'selected_profiles': profiles,
        'factory_bend_table_sha256': next(iter(tables), None),
        **({'flip': True} if flip else {}),
        **bend_extra,
        **({'sheet_delivery': True} if delivery else {}),
        **({'batch_line_reviews': reviews} if reviews else {}),
        **({'part_resizes': norm_resizes} if norm_resizes else {}),
        **({'part_thickness_overrides': norm_overrides} if norm_overrides else {}),
        **({'part_bend_overrides': norm_bend_overrides} if norm_bend_overrides else {}),
        **({'include_text_frame_labels': list(norm_include_frames)} if norm_include_frames else {}),
    })
    if job['source_sha256'] != source_sha:
        raise ValueError('图纸在确认期间发生变化，请重新预检')
    return job, plan


def retryable_sheet_labels(job, row):
    """Only offer ordinary model failures from this exact confirmed batch."""
    if (job.get('kind') != 'sheet' or job.get('action') != 'batch' or job.get('confirmed') is not True
            or row.get('status') not in {'review_required', 'generated_unverified'}
            or row.get('native_session_disconnected')
            or row.get('sheet_batch_digest') != job.get('confirmation_digest')
            or job.get('confirmation_digest') != confirmation_digest(job)):
        return []
    receipts = [ev for ev in row.get('events', ()) if isinstance(ev, dict) and ev.get('event') == 'done']
    if len(receipts) != 1:
        return []
    done = receipts[0]
    accounting = done.get('accounting')
    profiles = job.get('selected_profiles')
    if (done.get('kind') != 'sheet_batch' or not isinstance(accounting, dict) or not profiles
            or not isinstance(done.get('output_dir'), str) or Path(done['output_dir']) != Path(job['output_dir'])
            or done.get('selected_labels') != job.get('selected_labels')
            or accounting.get('invariant_verified') is not True or accounting.get('session_disconnected') is not False):
        return []
    from batch_sheet_delivery import model_inventory
    from batch_export import select_retryable_sheet_labels
    try:
        parts, _, _, _ = model_inventory(done, job, profiles)
        eligible = select_retryable_sheet_labels(accounting)
        failures = set(accounting['failed_labels'])
        pending = set(accounting['pending_confirmation_labels'])
        if (failures & pending or failures | pending != {k for k, v in parts.items() if v['status'] == 'failed'}
                or set(accounting['not_run_labels']) != set(done['not_run'])
                or set(accounting['ok_labels']) != {k for k, v in parts.items() if v['status'] != 'failed'}
                or len(eligible) != len(set(eligible)) or not set(eligible) <= failures
                or any(parts[k].get('profile') != profiles[k] for k in eligible)):
            return []
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return eligible


def confirm_sheet_retry(job, row, labels, output_dir):
    if not labels or labels != retryable_sheet_labels(job, row):
        raise ValueError('原批次的失败清单已变化，请重新核对。')
    output_dir = Path(output_dir).resolve()
    if output_dir == Path(job['output_dir']).resolve() or output_dir.exists():
        raise ValueError('重试需要一个新的结果目录。')
    profiles = {label: job['selected_profiles'][label] for label in labels}
    retry = dict(job, selected_labels=list(labels), selected_profiles=profiles, output_dir=str(output_dir))
    if 'batch_line_reviews' in retry:
        retry['batch_line_reviews'] = [entry for entry in retry['batch_line_reviews'] if entry['profile'] in profiles.values()]
    wanted_labels = set(labels)
    if 'part_resizes' in retry:
        kept_resizes = [item for item in retry['part_resizes'] if item.get('label') in wanted_labels]
        if kept_resizes:
            retry['part_resizes'] = kept_resizes
        else:
            retry.pop('part_resizes', None)
    if 'part_thickness_overrides' in retry:
        kept_overrides = {k: v for k, v in retry['part_thickness_overrides'].items() if k in wanted_labels}
        if kept_overrides:
            retry['part_thickness_overrides'] = kept_overrides
        else:
            retry.pop('part_thickness_overrides', None)
    if 'part_bend_overrides' in retry:
        kept_bend_overrides = {k: v for k, v in retry['part_bend_overrides'].items() if k in wanted_labels}
        if kept_bend_overrides:
            retry['part_bend_overrides'] = kept_bend_overrides
        else:
            retry.pop('part_bend_overrides', None)
    if 'include_text_frame_labels' in retry:
        kept_frames = [lbl for lbl in retry['include_text_frame_labels'] if lbl in wanted_labels]
        if kept_frames:
            retry['include_text_frame_labels'] = kept_frames
        else:
            retry.pop('include_text_frame_labels', None)
    retry = confirm_job(retry)
    if retry['source_sha256'] != job['source_sha256']:
        raise ValueError('原图已变化，请重新识别和确认。')
    build_command(retry)
    return retry


def build_desktop_job(values, action='plan', *, confirmed=False, flip=False, allow_inferred=False, preserve_circle_holes=False, flat_only=False,sheet_delivery=False,part_delivery=False):
    if type(flat_only) is not bool:raise ValueError('flat_only must be boolean')
    if type(sheet_delivery) is not bool:raise ValueError('sheet_delivery must be boolean')
    if type(part_delivery) is not bool:raise ValueError('part_delivery must be boolean')
    kind=values['kind']
    if kind not in MODES:raise ValueError('请选择有效的任务类型')
    if kind=='unified':
        job={'kind':kind,'config':values['source'],'output_dir':values['output'],'name':'统一项目交付'}
    elif kind=='parametric':
        job={'kind':kind,'machine':values['machine'],**{k:float(values[k]) for k in ('length','width','height')}}
    elif kind=='ql5050px':
        job={'kind':kind,'machine':'QL-5050PX','action':values['ql_action'],'config':values['source'],
             'name':'整机 · '+next((label for label,key in QL_ACTIONS.items() if key==values['ql_action']),values['ql_action'])}
        if values['output']:job['output_dir']=values['output']
    else:
        job={'kind':kind,'action':action,'name':Path(values['source']).name,
             'source':values['source'],'output':values['output'],'sw_exe':values['sw_exe'],
             'confirmed':confirmed,'flip':flip,'allow_inferred':allow_inferred}
        if kind=='sheet' and action!='analyze':
            labels={'thickness':'板厚','radius':'内半径','angle':'折弯角度'}
            has_k = bool(str(values.get('k_factor','')).strip())
            has_bd = bool(str(values.get('bend_deduction_mm','')).strip())
            has_ba = bool(str(values.get('bend_allowance_mm','')).strip())
            if sum((has_k, has_bd, has_ba)) > 1:
                raise ValueError('K 因子、折弯扣除 BD、折弯补偿 BA 不可同时指定')
            if has_k:labels['k_factor']='K 因子'
            if has_bd:labels['bend_deduction_mm']='折弯扣除'
            if has_ba:labels['bend_allowance_mm']='折弯补偿'
            if flat_only:
                labels={'thickness':'板厚'};job['flat_only']=True;job['flip']=False
            for key,label in labels.items():
                if not str(values[key]).strip():raise ValueError('请填写本次任务的'+label)
                job[key]=float(values[key])
            if not flat_only and not any(k in job for k in ('k_factor', 'bend_deduction_mm', 'bend_allowance_mm')):
                from factory_bend_rules import shop_bend_spec
                spec,selection=shop_bend_spec(job['thickness'],job['radius'],job['angle'],reverse=flip)
                job['bend_deduction_mm']=spec.bend_deduction_mm
                job['factory_bend_selection']=selection
            job['profile']=int(values['profile'])
            scale=str(values.get('uniform_scale','')).strip()
            if scale:job['uniform_scale']=float(scale)
            if preserve_circle_holes:job['preserve_circle_holes']=True
        if kind=='sheet' and action!='analyze' and str(values.get('line_role_review','')).strip():
            review_path=Path(values['line_role_review']).expanduser().resolve(strict=True)
            job['line_role_review']=str(review_path);job['line_role_review_file_sha256']=hashlib.sha256(review_path.read_bytes()).hexdigest()
        if kind in {'roller','turned','tube'}:job['variant']=int(values['variant'])
        if kind=='sheet' and action=='generate' and sheet_delivery:job['sheet_delivery']=True
        if kind in {'roller','turned','tube'} and action=='generate' and part_delivery:job['part_delivery']=True
        if action=='generate' and confirmed:job=confirm_job(job)
    build_command(job)
    return job
