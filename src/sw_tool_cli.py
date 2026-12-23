"""无界面入口：把现有识别 / 建模管线包成命令行，供 SolidWorks 插件调用。

用法::

    python sw_tool_cli.py --mode sheet  --input 图.dxf --out 件.SLDPRT
    python sw_tool_cli.py --mode roller --input 图.dxf --out 件.SLDPRT [--variant N]
    python sw_tool_cli.py --mode sheet  --input 图.dxf --analyze-only

标准输出是「一行一个 JSON」，插件逐行解析::

    {"event": "progress", "message": "..."}
    {"event": "done", "kind": "sheet", "path": "...", "message": "..."}
    {"event": "error", "message": "...", "detail": "..."}

返回码：0 成功，1 业务失败（含 error 事件），2 参数错误，3 仅退化平板/参考线。
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import logging
import math
import json
import sys
from pathlib import Path

# Direct script launch puts only src/ on sys.path. Shared DXF packages live
# at the project root; do not depend on the parent's cwd or PYTHONPATH.
_PROJECT_ROOT=Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:sys.path.insert(0,str(_PROJECT_ROOT))

from bend_allowance import resolve_bend_allowance_spec
from cad_analyzer import analyze_cad_file
from logging_setup import configure_logging, log_file_path
from profile_selection import outermost_containing_profile_index, profile_area
from roller_spec import RollerSpecError, spec_from_variant
from solidworks_generator import (
    generate_roller_part,
    generate_sheet_metal,
    generate_sheet_metal_with_relief_retries,
    profile_bend_indices,
)


LOGGER = logging.getLogger("sw_tool_cli")
from sheet_safety import bend_note_warning


def emit(event: str, **payload: object) -> None:
    from app_logging import get_journal
    get_journal().record('cli_'+event,level='ERROR' if event=='error' else 'INFO',**payload)
    payload["event"] = event
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, default=lambda value: sorted(value) if isinstance(value,(set,frozenset)) else str(value)) + "\n")
    sys.stdout.flush()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="钣金 / 滚筒 / 车件 / 方管零件一键生成（SolidWorks 插件后端）")
    from app_logging import project_version
    parser.add_argument("--version", action="version", version=project_version(Path(__file__).resolve().parents[1]))
    parser.add_argument("--mode", choices=("sheet", "roller", "turned", "tube"), required=True)
    parser.add_argument("--input", required=True, help="DWG / DXF 图纸路径")
    parser.add_argument("--out", help="输出 .SLDPRT 路径；--analyze-only 时可省略")
    parser.add_argument("--plan-only", action="store_true", help="只输出特征计划；DWG 在显式指定 --sw-exe 时允许转换，不生成零件")
    parser.add_argument("--allow-inferred", action="store_true", help="明确允许滚筒通用默认值；这些不是 OEM 实测数据")
    parser.add_argument("--verify-reopen", action="store_true", help="生成后关闭重开并核对实体尺寸")
    parser.add_argument("--analyze-only", action="store_true", help="只识别图纸并汇报，不建模")
    parser.add_argument("--profile", type=int, default=None, help="钣金：轮廓序号（从 1 开始）")
    parser.add_argument("--uniform-scale", type=float, default=None, help="钣金轮廓与孔按比例缩放；板厚不跟随")
    parser.add_argument("--preserve-circle-holes",action='store_true',help="缩放时圆孔大小保持不变，孔心位置随外形缩放")
    parser.add_argument("--thickness", type=float, default=None, help="钣金：板厚 mm；生成时必须显式填写，无默认值")
    parser.add_argument("--radius", type=float, default=None, help="钣金：折弯半径 mm；生成时必须显式填写，无默认值")
    parser.add_argument("--angle", type=float, default=None, help="钣金：折弯角度；生成时必须显式填写，无默认值")
    parser.add_argument("--sw-exe", type=Path, default=None,
                        help="启动此 SLDWORKS.exe 并验证新 PID 的独占任务会话")
    parser.add_argument("--k-factor", type=float, default=None,
                        help="钣金：显式 K 因子 0~1，创建时传入并要求原生读回一致")
    parser.add_argument('--bend-deduction',type=float,help='本厂每弯固定扣除，单位mm；与 --k-factor / --bend-allowance 互斥')
    parser.add_argument('--bend-allowance',type=float,default=None,help='钣金：显式折弯补偿 BA，单位mm；与 --k-factor / --bend-deduction 互斥')
    parser.add_argument("--flat-only",action="store_true",help="已核对所选轮廓无折弯，仅需板厚；发现折弯线则拒绝")
    parser.add_argument('--line-role-review',type=Path,help='所选单件的来源绑定逐线审核 JSON')
    parser.add_argument('--line-role-review-sha256',help='桌面任务绑定的审核文件哈希')
    parser.add_argument('--sheet-delivery',action='store_true',help='生成后逐件另存下料DXF、折弯参考和工艺说明，限本厂BD或平板')
    parser.add_argument('--part-delivery',action='store_true',help='滚筒/车件/方管：重开验证后输出版本与配置绑定的单件资料包')
    parser.add_argument('--configuration',help='显式指定生成的零件激活配置名称（留空则沿用本机模板默认配置并真实读回）')
    parser.add_argument('--expected-configuration',help='显式要求保存重开与资料包核验匹配的配置名称（不符则拒绝）')
    parser.add_argument("--flip", action="store_true", help="钣金：反向折弯")
    parser.add_argument(
        "--no-auto-bend",
        dest="auto_bend",
        action="store_false",
        help="钣金：只出平板 + 折弯线草图（默认直接折弯）",
    )
    parser.add_argument("--variant", type=int, default=0, help="滚筒：规格序号（从 0 开始）")
    parser.add_argument(
        "--batch",
        action="store_true",
        help="钣金：一键批量导出整张图的全部外轮廓零件（串行，单件失败继续）",
    )
    parser.add_argument(
        "--batch-out-dir",
        type=Path,
        default=None,
        help="钣金批量：输出目录（--batch 时必填，新目录）",
    )
    parser.add_argument('--batch-label',dest='batch_labels',action='append',default=None,help='只导出指定零件编号，可重复；遗漏参数保留旧整图模式')
    parser.add_argument('--batch-source-sha256',help='批量选择所绑定的来源SHA256')
    parser.add_argument('--batch-factory-table-sha256',help='批量工艺确认所绑定的本厂扣除表SHA256')
    parser.add_argument('--batch-line-review',dest='batch_line_reviews',action='append',help='逐件审核引用JSON，可重复；需要显式选择清单')
    parser.add_argument('--batch-part-resize',dest='batch_part_resizes',action='append',default=None,help='批量逐件改尺寸规则JSON，可重复；需要显式选择清单')
    parser.add_argument('--batch-part-thickness',dest='batch_part_thicknesses',action='append',default=None,help='批量逐件指定板厚JSON，可重复；需要显式选择清单')
    parser.add_argument('--part-bend-overrides-json',dest='part_bend_overrides_json',default=None,help='批量逐件显式折弯覆写JSON（支持内联JSON或JSON文件路径）；需要显式选择清单')
    parser.add_argument('--batch-include-text-frame',dest='batch_include_text_frames',action='append',default=None,help='人工确认可将疑似文字框作为零件生成的编号，可重复；需要显式选择清单')
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="把识别 / 建模的详细日志打到标准错误，便于排查",
    )
    parser.set_defaults(auto_bend=True)
    return parser


def validate_sheet_generation_parameters(args: argparse.Namespace) -> bool:
    required=('thickness',) if getattr(args,'flat_only',False) else ('thickness','radius','angle')
    missing = ['--' + name for name in required if getattr(args, name) is None]
    if missing:
        emit('error', message='生成钣金必须显式填写板厚、折弯半径和角度；缺少 '
             + ', '.join(missing) + '。不再使用历史默认值；可先用 --plan-only 查看待确认项。',
             cad_executed=False)
    return not missing


def _largest_closed_profile_index(analysis) -> int:
    best_index = None
    best_area = -1.0
    for index, profile in enumerate(analysis.profiles):
        if not getattr(profile, "closed", False):
            continue
        area = profile_area(profile)
        if area > best_area:
            best_index, best_area = index, area
    if best_index is None:
        raise ValueError("图纸里没有找到闭合轮廓，无法生成钣金。")
    return best_index


def describe_drawing(analysis) -> dict[str, object]:
    profiles = []
    for index, profile in enumerate(analysis.profiles):
        if not getattr(profile, "closed", False):
            continue
        bends = profile_bend_indices(profile, analysis.bend_lines)
        profiles.append(
            {
                "index": index + 1,
                "area_mm2": round(profile_area(profile), 2),
                "bend_count": len(bends),
            }
        )
    profiles.sort(key=lambda item: item["area_mm2"], reverse=True)
    variants = [
        {
            "index": position,
            "roller_type": variant.roller_type,
            "overall_length_mm": variant.overall_length_mm,
            "outer_diameter_mm": variant.outer_diameter_mm,
            "shaft_diameter_mm": variant.shaft_diameter_mm,
            "geometry_inferred": getattr(variant,"geometry_inferred",False),
        }
        for position, variant in enumerate(analysis.roller_variants)
    ]
    from part_detector_status import probe_part_detectors
    detector_probe = probe_part_detectors(analysis)
    warnings_list = [warning] if (warning := bend_note_warning(analysis)) else []
    for fam, err_msg in detector_probe["recognition_errors"].items():
        warnings_list.append(f"{fam} 识别异常：{err_msg}")
    return {
        "path": str(analysis.path),
        "profile_count": len(profiles),
        "bend_line_count": len(analysis.bend_lines),
        "profiles": profiles,
        "roller_variants": variants,
        "detectors": detector_probe["detectors"],
        "recognition_errors": detector_probe["recognition_errors"],
        "failure_reported": detector_probe["failure_reported"],
        "warnings": warnings_list,
    }


def verify_saved_sheet(result,*,bends,thickness_mm,radius_mm,angle_degrees,allowance):
    """The desktop CLI must verify child bends after reopening, like the port."""
    from part_verification import verify_saved_part
    from sheet_metal_windows import WindowsSheetMetalPort
    from sheet_metal_pipeline import validate_native
    geometry=verify_saved_part(result.path)
    port=WindowsSheetMetalPort();port.completed_bend_count=result.bend_count
    native=port.reopen_inspect(result.path)
    spec=asdict(allowance) if allowance is not None else {}
    expected={'bend_indices':list(bends),'parameters':{'thickness_mm':thickness_mm,'radius_mm':radius_mm,
        'angle_degrees':angle_degrees,'k_factor':spec.get('k_factor'),'bend_deduction_mm':spec.get('bend_deduction_mm'),
        'bend_allowance_mm':spec.get('bend_allowance_mm')},
        'bend_allowance':{'spec':spec}}
    validate_native(expected,native,{'native_hole_patterns':getattr(result,'native_hole_patterns',())})
    return {**geometry,'sheet_native':native,'sheet_parameters_verified':True}


def scaled_sheet_analysis(analysis,*,profile,scale,preserve_holes):
    if preserve_holes and scale is None:raise ValueError('保持孔径需要填写缩放倍数')
    if scale is None:return analysis
    if not math.isfinite(scale) or scale<=0:raise ValueError('缩放比例必须是正的有限数值')
    from cad_analyzer import primitive_bounds
    from profile_edit import resize_profile_dimensions
    index=profile-1 if profile is not None else _largest_closed_profile_index(analysis)
    if not 0<=index<len(analysis.profiles):raise ValueError('轮廓序号超出范围')
    if outermost_containing_profile_index(analysis.profiles,index)!=index:raise ValueError('请选择零件外轮廓，而不是内部孔')
    bounds=primitive_bounds(analysis.profiles[index])
    return resize_profile_dimensions(analysis,index,width_mm=(bounds[2]-bounds[0])*scale,
        height_mm=(bounds[3]-bounds[1])*scale,preserve_circle_holes=preserve_holes)


def run_sheet(args: argparse.Namespace) -> int:
    if not args.analyze_only and not args.plan_only and not validate_sheet_generation_parameters(args):
        return 2
    emit("progress", message="正在识别图纸…")
    delivery_requested=bool(getattr(args,'sheet_delivery',False))
    if delivery_requested:
        from sheet_desktop_delivery import sha,delivery_rule
        source_sha=sha(args.input)
    analysis = analyze_cad_file(args.input)
    if delivery_requested:
        if sha(args.input)!=source_sha or analysis.units_name!='Millimeters':raise ValueError('导出下料资料需要来源未变化且单位明确为毫米')
        delivery_selection=delivery_rule(args.thickness,args.radius,args.angle,flat_only=args.flat_only,
            k_factor=args.k_factor,deduction=args.bend_deduction,reverse=args.flip)

    if args.analyze_only:
        emit("analysis", **describe_drawing(analysis))
        return 0

    warning=bend_note_warning(analysis)
    if warning:
        emit('error',message=warning)
        return 1
    from line_role_review import load_line_role_review
    review=load_line_role_review(args.line_role_review,expected_file_sha256=getattr(args,'line_role_review_sha256',None)) if getattr(args,'line_role_review',None) else None

    scale=getattr(args,'uniform_scale',None)
    preserve_holes=getattr(args,'preserve_circle_holes',False)
    analysis=scaled_sheet_analysis(analysis,profile=args.profile,scale=scale,preserve_holes=preserve_holes)
    if scale is not None:
        hole_rule='圆孔孔径不变、孔心随外形缩放' if preserve_holes else '孔槽同步缩放'
        emit('progress',message=f'已按 {scale:g} 倍缩放所选轮廓；{hole_rule}；板厚不变，结果待复核。')

    flat_only=bool(getattr(args,'flat_only',False))
    flat_plan=None
    if flat_only:
        from sheet_metal_pipeline import build_plan
        index=args.profile-1 if args.profile is not None else _largest_closed_profile_index(analysis)
        flat_plan=build_plan(analysis,profile_index=index,thickness_mm=args.thickness,bends_confirmed=True,line_role_review=review)
        if flat_plan['bend_indices']:
            emit('error',message='所选轮廓存在折弯线，不能按无折弯平板生成。',cad_executed=False)
            return 2
        if flat_plan['pending']:
            emit('plan',kind='sheet',plan=flat_plan,cad_executed=False)
            return 3
    if args.plan_only:
        from sheet_metal_pipeline import build_plan
        index = args.profile - 1 if args.profile is not None else _largest_closed_profile_index(analysis)
        plan = flat_plan or build_plan(analysis, profile_index=index, thickness_mm=args.thickness,
            radius_mm=args.radius, angle_degrees=args.angle, k_factor=args.k_factor,
            flip_direction=args.flip, bends_confirmed=False,line_role_review=review,
            bend_deduction_mm=getattr(args,'bend_deduction',None),
            bend_allowance_mm=getattr(args,'bend_allowance',None))
        emit("plan",kind="sheet",plan=plan,cad_executed=False)
        return 3 if plan['pending'] else 0
    if not args.out:
        emit("error", message="缺少 --out 输出路径。")
        return 2

    if args.profile is None:
        profile_index = _largest_closed_profile_index(analysis)
    else:
        profile_index = args.profile - 1
        if not 0 <= profile_index < len(analysis.profiles):
            emit("error", message=f"轮廓序号 {args.profile} 超出范围。")
            return 2
    profile_index = outermost_containing_profile_index(analysis.profiles, profile_index)

    profile = analysis.profiles[profile_index]
    from batch_export import part_bend_indices

    bends = part_bend_indices(analysis, profile_index,line_role_review=review)
    emit(
        "progress",
        message=f"轮廓 #{profile_index + 1}，折弯线 {len(bends)} 条，开始生成钣金…",
    )

    allowance = None
    explicit_modes = sum(
        v is not None
        for v in (args.k_factor, getattr(args, 'bend_deduction', None), getattr(args, 'bend_allowance', None))
    )
    if not flat_only and explicit_modes > 1:
        raise ValueError('固定扣除、折弯补偿与K不可同时指定')
    if not flat_only and args.k_factor is not None:
        allowance, _ = resolve_bend_allowance_spec(
            thickness_mm=args.thickness, radius_mm=args.radius,
            angle_degrees=args.angle, mode="k_factor", k_factor=args.k_factor)
    elif not flat_only and bends:
        if getattr(args,'bend_deduction',None) is not None:
            from bend_allowance import resolve_fixed_bend_deduction
            allowance,_=resolve_fixed_bend_deduction(thickness_mm=args.thickness,radius_mm=args.radius,angle_degrees=args.angle,
                deduction_mm=args.bend_deduction,material_name='explicit_operator_material_unconfirmed')
        elif getattr(args,'bend_allowance',None) is not None:
            from bend_allowance import resolve_fixed_bend_allowance
            allowance,_=resolve_fixed_bend_allowance(thickness_mm=args.thickness,radius_mm=args.radius,angle_degrees=args.angle,
                allowance_mm=args.bend_allowance,material_name='explicit_operator_material_unconfirmed')
        else:
            from factory_bend_rules import shop_bend_spec
            allowance,selection=shop_bend_spec(args.thickness,args.radius,args.angle,reverse=args.flip)
            emit('progress',message=f"本厂每弯扣除 {allowance.bend_deduction_mm:g} mm，中心折弯线；材料牌号仍需确认。")
    generate=generate_sheet_metal if flat_only else generate_sheet_metal_with_relief_retries
    result = generate(
        analysis,
        profile_index,
        bends,
        args.thickness,
        args.thickness if flat_only else args.radius,
        90.0 if flat_only else args.angle,
        args.out,
        flip_direction=False if flat_only else args.flip,
        auto_bend=False if flat_only else args.auto_bend,
        bend_allowance=allowance,
        cad_import=False if flat_only or scale is not None else None,
    )
    if allowance is not None and (not result.bend_allowance_verified or (allowance.mode=='k_factor' and (
        result.k_factor_readback is None or not math.isclose(result.k_factor_readback, allowance.k_factor, abs_tol=1e-8)))):
        raise RuntimeError("requested K factor was not verified; refusing success event")
    if allowance is not None and allowance.mode=='bend_deduction' and (getattr(result,'bend_deduction_readback_mm',None) is None or
            not math.isclose(result.bend_deduction_readback_mm,allowance.bend_deduction_mm,abs_tol=1e-8)):
        raise RuntimeError('requested fixed deduction was not verified; refusing success event')
    if allowance is not None and allowance.mode=='bend_allowance' and (getattr(result,'bend_allowance_readback_mm',None) is None or
            not math.isclose(result.bend_allowance_readback_mm,allowance.bend_allowance_mm,abs_tol=1e-8)):
        raise RuntimeError('requested fixed bend allowance was not verified; refusing success event')
    verification = None
    if args.verify_reopen and not result.auto_bend_abandoned:
        verification = verify_saved_sheet(result,bends=bends,thickness_mm=args.thickness,
            radius_mm=args.radius,angle_degrees=args.angle,allowance=allowance)
    delivery=None
    if delivery_requested:
        if result.auto_bend_abandoned:raise ValueError('折弯未完整完成，已保留模型但不导出下料资料')
        from cad_analyzer import primitive_bounds
        from sheet_desktop_delivery import export_sheet_delivery,resize_metadata
        x0,y0,x1,y1=primitive_bounds(analysis.profiles[profile_index])
        delivery=export_sheet_delivery(result.path,source=args.input,source_sha256=source_sha,
            expected_size_mm=[x1-x0,y1-y0],thickness_mm=args.thickness,bend_count=len(bends),
            selection=delivery_selection,reopen=verification or {},resize=resize_metadata(scale,preserve_holes),source_profile=profile_index+1)
    emit(
        "done",
        kind="sheet",
        parameter_source="explicit_operator_inputs",
        parameter_defaults_applied=[],
        reopen=verification,
        sheet_delivery=delivery,
        mechanical_acceptance="unverified",
        status="degraded" if result.auto_bend_abandoned else "passed",
        auto_bend_attempts=result.auto_bend_attempts,
        flat_only=flat_only,
        not_applicable=flat_plan['not_applicable'] if flat_only else [],
        native_storage_only={'radius_mm':args.thickness,'angle_degrees':90.0,'source':'unused_base_flange_fields_not_manufacturing_parameters','k_factor_assigned':False} if flat_only else None,
        requested_k_factor=None if flat_only else args.k_factor,
        k_factor_readback=result.k_factor_readback,
        bend_allowance_verified=result.bend_allowance_verified,
        native_hole_patterns=getattr(result,"native_hole_patterns",()),
        hole_pattern_decisions=getattr(result,"hole_pattern_decisions",()),
        relief_step_used=result.relief_step_used,
        bend_attempts=result.bend_attempts,
        auto_bend_failed_count=result.auto_bend_failed_count,
        bend_count=result.bend_count,
        path=str(result.path),
        message=f"钣金零件已生成：{Path(result.path).name}",
    )
    return 3 if result.auto_bend_abandoned else 0


def validate_batch_source(args):
    expected=getattr(args,'batch_source_sha256',None)
    if expected is not None:
        import hashlib
        if hashlib.sha256(Path(args.input).read_bytes()).hexdigest()!=expected:
            raise ValueError('图纸与批量选择绑定的来源不一致，请重新预检确认')
    table=getattr(args,'batch_factory_table_sha256',None)
    if table is not None:
        from factory_bend_rules import shop_bend_table_sha256
        if table!=shop_bend_table_sha256():raise ValueError('本厂扣除表已变化，请重新预检确认')


def batch_explicit_allowance(args):
    from batch_export import build_explicit_allowance_request

    k_val = args.k_factor
    bd_val = getattr(args, 'bend_deduction', None)
    ba_val = getattr(args, 'bend_allowance', None)
    if sum(v is not None for v in (k_val, bd_val, ba_val)) > 1:
        raise ValueError('固定扣除、折弯补偿与K不可同时指定')
    if k_val is not None:
        return build_explicit_allowance_request('k_factor', k_factor=k_val)
    if bd_val is not None:
        return build_explicit_allowance_request('bend_deduction', bend_deduction_mm=bd_val)
    if ba_val is not None:
        return build_explicit_allowance_request('bend_allowance', bend_allowance_mm=ba_val)
    return None


def _load_part_bend_overrides_json(raw_value, *, selected_labels=None) -> dict[str, dict]:
    from batch_export import normalize_part_bend_overrides

    if raw_value is None:
        return {}
    text = str(raw_value).strip()
    if not text:
        raise ValueError('--part-bend-overrides-json 不能为空')
    if text.startswith('{'):
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise ValueError(f'--part-bend-overrides-json 内联 JSON 解析失败：{exc}') from exc
    else:
        path = Path(text).expanduser()
        if path.is_file():
            raw_bytes = path.read_bytes()
            if len(raw_bytes) > 1024 * 1024:
                raise ValueError('--part-bend-overrides-json 文件超过 1 MB 上限')
            try:
                parsed = json.loads(raw_bytes.decode('utf-8-sig'))
            except ValueError as exc:
                raise ValueError(f'--part-bend-overrides-json 文件 JSON 解析失败：{exc}') from exc
        else:
            try:
                parsed = json.loads(text)
            except ValueError as exc:
                raise ValueError(f'--part-bend-overrides-json 不是合法 JSON 且文件不存在：{text}') from exc
    return normalize_part_bend_overrides(parsed, selected_labels=selected_labels)


def _parse_batch_part_overrides(args, selected, analysis):
    raw_resizes = getattr(args, 'batch_part_resizes', None)
    raw_thicknesses = getattr(args, 'batch_part_thicknesses', None)
    raw_bend_overrides = getattr(args, 'part_bend_overrides_json', None)
    part_resizes_by_label: dict[str, dict] = {}
    thickness_overrides: dict[str, float] = {}
    selected_profiles = {job.label: job.profile_index + 1 for job in selected}
    if raw_resizes:
        from sheet_part_resize import apply_part_resize, normalize_part_resizes
        parsed_list = []
        for text in raw_resizes:
            obj = json.loads(text)
            parsed_list.append(obj)
        norm_list = normalize_part_resizes(parsed_list, selected_profiles=selected_profiles)
        for spec in norm_list:
            apply_part_resize(analysis, spec['profile'] - 1, spec)
            part_resizes_by_label[spec['label']] = spec
    if raw_thicknesses:
        for text in raw_thicknesses:
            obj = json.loads(text)
            if not isinstance(obj, dict) or not isinstance(obj.get('label'), str):
                raise ValueError('逐件板厚参数格式无效')
            label = obj['label'].strip()
            if label not in selected_profiles:
                raise ValueError(f'逐件板厚指定零件 {label!r} 不在本次已选清单中')
            val = obj.get('thickness_mm')
            if type(val) not in (int, float) or not math.isfinite(float(val)) or float(val) <= 0:
                raise ValueError(f'{label} 的逐件板厚必须大于 0')
            if label in thickness_overrides:
                raise ValueError(f'{label} 存在重复的逐件板厚指定')
            thickness_overrides[label] = float(val)
    part_bend_overrides = (
        _load_part_bend_overrides_json(raw_bend_overrides, selected_labels=selected_profiles)
        if raw_bend_overrides is not None
        else {}
    )
    return part_resizes_by_label, thickness_overrides, part_bend_overrides


def run_sheet_batch(args: argparse.Namespace) -> int:
    """一键批量导出整张钣金图的全部外轮廓零件（串行，单件失败继续）。

    复用 batch_export.export_all_sheet_parts 的识别与串行安全逻辑，输出一行
    一个 JSON 事件。单件失败只标记该件失败并继续下一件，不中断整批；但未知
    原生失败（会话断连等）仍按现有安全策略停止后续 CAD 写入。
    """
    if getattr(args,'line_role_review',None):
        emit('error',message='单份逐线审核不能用于整图；请使用批量逐件审核清单接口。',cad_executed=False)
        return 2
    if getattr(args,'uniform_scale',None) is not None or getattr(args,'preserve_circle_holes',False):
        emit('error',message='整图批量入口暂不支持缩放或保持孔径选项；请使用单件任务，未执行 CAD。',cad_executed=False)
        return 2
    if not validate_sheet_generation_parameters(args):
        return 2
    emit("progress", message="正在识别图纸全部钣金轮廓…")
    validate_batch_source(args)
    analysis = analyze_cad_file(args.input)
    validate_batch_source(args)

    # 折弯线矛盾拦截：图纸说红线是折弯线但识别不到时，禁止批量生成。
    warning = bend_note_warning(analysis)
    if warning:
        emit("error", message=warning)
        return 1

    if not args.batch_out_dir:
        emit("error", message="批量导出需要 --batch-out-dir 指定新输出目录。")
        return 2
    out_root = Path(args.batch_out_dir).expanduser().resolve()
    if out_root.exists() and any(out_root.iterdir()):
        emit("error", message=f"输出目录 {out_root} 已存在且非空，请指定新目录。")
        return 2
    out_root.mkdir(parents=True, exist_ok=True)

    from batch_export import export_all_sheet_parts, discover_sheet_parts,selected_sheet_jobs

    from batch_line_reviews import cli_batch_reviews
    reviews=cli_batch_reviews(args,analysis)
    jobs = discover_sheet_parts(analysis,line_role_reviews=reviews)
    labels=getattr(args,'batch_labels',None)
    allow_frames=getattr(args,'batch_include_text_frames',None)
    selected=selected_sheet_jobs(jobs,labels,allow_text_frame_labels=allow_frames)
    part_resizes_by_label, thickness_overrides, part_bend_overrides = _parse_batch_part_overrides(args, selected, analysis)
    emit(
        "progress",
        message=f"识别到 {len(jobs)} 块候选轮廓，开始串行导出到 {out_root}…",
    )

    allowance=batch_explicit_allowance(args)
    from batch_export import batch_process_plan,require_batch_process_ready
    process_plan=batch_process_plan(
        selected,args.thickness,args.radius,args.angle,args.flip,allowance,
        thickness_overrides=thickness_overrides or None,
        part_resizes=part_resizes_by_label or None,
        part_bend_overrides=part_bend_overrides or None,
    )
    if labels is not None:require_batch_process_ready(process_plan)
    table_hashes={row['factory_selection']['table_file_sha256'] for row in process_plan if row.get('factory_selection')}
    if len(table_hashes)>1:raise ValueError('本厂扣除表在工艺预检期间变化，请重新确认')
    expected_table=getattr(args,'batch_factory_table_sha256',None) or next(iter(table_hashes),None)
    if getattr(args,'sheet_delivery',False):
        from batch_sheet_delivery import delivery_specs
        args.batch_factory_table_sha256=expected_table
        delivery_specs(
            selected,args,
            thickness_overrides=thickness_overrides or None,
            part_bend_overrides=part_bend_overrides or None,
        )
    validate_batch_source(args)
    extra_export_kwargs = {}
    if part_resizes_by_label:
        extra_export_kwargs['part_resizes'] = part_resizes_by_label
    if thickness_overrides:
        extra_export_kwargs['thickness_overrides'] = thickness_overrides
    if part_bend_overrides:
        extra_export_kwargs['part_bend_overrides'] = part_bend_overrides
    results = export_all_sheet_parts(
        analysis,
        thickness_mm=args.thickness,
        radius_mm=args.radius,
        angle_degrees=args.angle,
        flip_direction=args.flip,
        bend_allowance=allowance,
        auto_bend=args.auto_bend,
        output_dir=out_root,
        progress=lambda text: emit("progress", message=text),
        selected_labels=labels,
        jobs=jobs,
        expected_factory_table_sha256=expected_table,
        line_role_reviews=reviews,
        include_text_frame_labels=allow_frames,
        **extra_export_kwargs,
    )

    ok = sum(1 for item in results if item.ok)
    failed = [item for item in results if not item.ok]
    completed_indices={item.job.profile_index for item in results}
    not_run=[job.label for job in selected if job.profile_index not in completed_indices]
    from batch_export import summarize_sheet_batch_accounting
    accounting=summarize_sheet_batch_accounting(selected,results)
    deliveries=None
    if getattr(args,'sheet_delivery',False):
        from batch_sheet_delivery import export_batch_deliveries
        deliveries=export_batch_deliveries(results,selected,analysis,args,verify_saved_sheet,**extra_export_kwargs)
    delivery_incomplete=deliveries is not None and any(row['status']!='exported_pending_engineering_review' for row in deliveries)
    # 单件失败不 emit error（否则 execute_job 会把整批判为 failed）；
    # 通过 done 事件的 failed 计数与 status=degraded 表达局部失败。
    emit(
        "done",
        kind="sheet_batch",
        requested_k_factor=args.k_factor,
        requested_bend_deduction_mm=getattr(args,'bend_deduction',None),
        requested_bend_allowance_mm=getattr(args,'bend_allowance',None),
        part_bend_overrides=part_bend_overrides or None,
        parameter_source="per_part_factory_and_operator_inputs" if table_hashes else "explicit_operator_inputs",
        parameter_defaults_applied=[],
        total=len(results),
        selected_labels=[job.label for job in selected],
        process_plan=process_plan,
        deliveries=deliveries,
        excluded_labels=[job.label for job in jobs if (not job.text_frame or job.label in set(allow_frames or ())) and job not in selected],
        ok=ok,
        failed=len(failed),
        not_run=not_run,
        accounting=accounting,
        output_dir=str(out_root),
        mechanical_acceptance="unverified",
        status="degraded" if failed or not_run or delivery_incomplete else "passed",
        parts=[
            {
                "label": item.job.label,
                "profile": item.job.profile_index+1,
                "path": str(item.path) if item.path else None,
                "status": item.status,
                "bend_count": item.bend_count,
                "k_factor_readback":item.k_factor_readback,
                "bend_allowance_verified":item.bend_allowance_verified,
                "bend_deduction_readback_mm":item.bend_deduction_readback_mm,
                "bend_allowance_readback_mm":item.bend_allowance_readback_mm,
                "process_parameters":item.process_parameters,
                "line_role_review_sha256":item.job.line_role_review_sha256,
                "native_hole_patterns":item.native_hole_patterns,
                "hole_pattern_decisions":item.hole_pattern_decisions,
                "error": item.error if not item.ok else "",
            }
            for item in results
        ],
        message=(
            f"批量导出完成：成功 {ok}/{len(results)}，目录 {out_root}"
            if not failed and not delivery_incomplete
            else f"批量模型成功 {ok}/{len(results)}；模型失败 {len(failed)} 件；下料资料{'未完整完成，请查看逐件记录' if delivery_incomplete else '未申请'}，目录 {out_root}"
        ),
    )
    return 3 if failed or not_run or delivery_incomplete else 0


def _resolve_verified_part_config(
    model_cfg: str | None,
    verification: dict | None,
    args: argparse.Namespace,
) -> tuple[str | None, str | None]:
    expected_cfg = getattr(args, "expected_configuration", None) or getattr(args, "configuration", None)
    if verification is None:
        return (model_cfg or None), None
    reopen_cfg = verification.get("active_configuration")
    if not isinstance(reopen_cfg, str) or not reopen_cfg.strip():
        raise RuntimeError("保存重开未读回到有效的零件激活配置名称，拒绝作为已验证结果")
    reopen_cfg = reopen_cfg.strip()
    clean_model_cfg = model_cfg.strip() if isinstance(model_cfg, str) and model_cfg.strip() else reopen_cfg
    if clean_model_cfg != reopen_cfg:
        raise ValueError(f"模型生成配置 {clean_model_cfg!r} 与保存重开读回配置 {reopen_cfg!r} 不一致")
    if expected_cfg is not None and reopen_cfg != expected_cfg.strip():
        raise ValueError(f"请求的配置 {expected_cfg.strip()!r} 与保存重开读回配置 {reopen_cfg!r} 不一致")
    return clean_model_cfg, reopen_cfg


def run_roller(args: argparse.Namespace) -> int:
    emit("progress", message="正在识别滚筒规格…")
    analysis = analyze_cad_file(args.input)

    if args.analyze_only:
        emit("analysis", **describe_drawing(analysis))
        return 0

    if not args.out and not args.plan_only:
        emit("error", message="缺少 --out 输出路径。")
        return 2
    if not analysis.roller_variants:
        emit("error", message="这张图里没识别到滚筒规格，无法生成滚筒零件。")
        return 1
    if not 0 <= args.variant < len(analysis.roller_variants):
        emit("error", message=f"规格序号 {args.variant} 超出范围。")
        return 2

    variant = analysis.roller_variants[args.variant]
    if getattr(variant,'geometry_inferred',False) and not args.plan_only:
        emit('error',message='滚筒规格仅由几何推测，可能是其他零件；请先核对并使用明确标注的滚筒规格，不能直接生成。')
        return 1
    missing = [name for name in ('overall_length_mm','outer_diameter_mm','wall_thickness_mm',
        'shaft_diameter_mm','shaft_projection_mm','shaft_thread_designation') if getattr(variant,name) is None]
    if variant.is_powered:
        missing.extend(name for name in ('sprocket_teeth','chain_pitch_mm') if getattr(variant,name) is None)
    elif variant.shaft_step_diameter_mm is None:
        missing.append('shaft_step_diameter_mm')
    missing = sorted(set(missing) | set(variant.inferred_fields))
    if missing and not args.allow_inferred:
        emit("plan",kind="roller",status="review_required",pending=missing,
             source_variant=asdict(variant),cad_executed=False,
             message="缺少确认尺寸；核对计划后才可显式允许通用默认值")
        return 3
    try:
        spec = spec_from_variant(variant)
    except RollerSpecError as error:
        emit("error", message=str(error))
        return 1
    if args.plan_only:
        emit("plan",kind="roller",plan=asdict(spec),pending=missing,
             inferred_fields=sorted(variant.inferred_fields),cad_executed=False)
        return 3 if missing or variant.inferred_fields else 0
    emit(
        "progress",
        message=f"{variant.roller_type} 总长 {spec.overall_length_mm:g}，开始生成…",
    )
    req_cfg = getattr(args, "configuration", None)
    exp_cfg = getattr(args, "expected_configuration", None) or req_cfg
    result = generate_roller_part(spec, args.out, configuration_name=req_cfg)
    verification = None
    if args.verify_reopen:
        from part_verification import verify_saved_part
        from solidworks_generator import roller_expected_dims_mm
        verification = verify_saved_part(
            result.path,
            expected_dims_mm=roller_expected_dims_mm(spec),
            expected_body_count=1,
            expected_configuration=exp_cfg,
        )
    model_cfg, reopen_cfg = _resolve_verified_part_config(getattr(result, "configuration", ""), verification, args)
    part_delivery = None
    if getattr(args, "part_delivery", False):
        if verification is None or reopen_cfg is None:
            raise ValueError("滚筒资料包要求先完成保存重开尺寸与配置核验（--verify-reopen）")
        import hashlib
        from square_tube_part import export_part_delivery_bundle, part_delivery_directory
        part_delivery = export_part_delivery_bundle(
            result.path,
            part_delivery_directory(result.path),
            part_kind="roller",
            source_path=args.input,
            expected_source_sha256=hashlib.sha256(Path(args.input).read_bytes()).hexdigest(),
            expected_model_sha256=hashlib.sha256(Path(result.path).read_bytes()).hexdigest(),
            configuration=model_cfg or reopen_cfg,
            verified_configuration=reopen_cfg,
            quantity=1,
            dimensions_summary_mm=verification.get("dimensions_mm") or list(roller_expected_dims_mm(spec)),
            companion_files={"source_dxf_copy": args.input},
            process_notes=(
                f"类型={spec.roller_type}",
                f"总长={spec.overall_length_mm:g} mm，筒径={spec.outer_diameter_mm:g} mm，轴径={spec.shaft_diameter_mm:g} mm",
                f"尺寸来源={'通用默认补充' if missing else '图纸明确标注'}",
            ),
        )
    emit(
        "done",
        kind="roller",
        configuration=reopen_cfg or model_cfg,
        reopen=verification,
        part_delivery=part_delivery,
        mechanical_acceptance="unverified",
        status=verification['status'] if verification else "generated_unverified",
        inferred_fields=missing,dimensions_source="explicitly_allowed_generic_defaults" if missing else "drawing",
        path=str(result.path),
        message=f"滚筒零件已生成：{Path(result.path).name}",
    )
    return 0


def run_turned(args: argparse.Namespace) -> int:
    from turned_part import discover_turned_parts, generate_turned_part
    from turned_generate import build_turned
    analysis = analyze_cad_file(args.input)
    plans = discover_turned_parts(analysis)
    if args.analyze_only:
        emit("analysis",kind="turned",parts=[{'index':i,'label':p.label,'stock':p.stock,
            'length_mm':p.length_mm,'max_radius_mm':p.max_radius_mm} for i,p in enumerate(plans)])
        return 0
    if not 0 <= args.variant < len(plans):
        raise ValueError('车件 --variant 超出范围（从 0 开始）')
    plan = plans[args.variant]
    build = build_turned(plan)
    if args.plan_only:
        emit("plan",kind="turned",plan=asdict(plan),feature_plan=asdict(build),
             pending=list(build.warnings),cad_executed=False,threads="cosmetic_or_pending_not_certified")
        return 3 if build.warnings else 0
    if not args.out:
        raise ValueError('车件生成需要 --out 新零件路径')
    req_cfg = getattr(args, "configuration", None)
    exp_cfg = getattr(args, "expected_configuration", None) or req_cfg
    path = generate_turned_part(plan, args.out, configuration_name=req_cfg)
    from part_verification import KEPT_AFTER_SAVE_STATUSES, execution_exit_code
    from sw_session import current_lease
    lease = current_lease()
    outcome = getattr(lease, "post_save_outcome", None)
    if outcome in KEPT_AFTER_SAVE_STATUSES:
        emit(
            "done",
            kind="turned",
            path=path,
            status=outcome,
            exit_code=execution_exit_code(outcome),
            passed=False,
            sw_live_verified=False,
            native_acceptance="pending_windows_validation",
            file_on_disk=True,
            exit_app=False,
            mechanical_acceptance="unverified",
            warnings=list(build.warnings),
            threads="cosmetic_or_pending_not_certified",
            message=(
                "saved part kept; post-save COM failure is not a hard failure; "
                "ExitApp was not called"
            ),
        )
        return execution_exit_code(outcome)
    verification = None
    if args.verify_reopen:
        from part_verification import verify_saved_part
        verification = verify_saved_part(
            path,
            expected_dims_mm=build.expected_dims_mm,
            expected_configuration=exp_cfg,
        )
    turned_model_cfg = getattr(lease, "last_generated_configuration", None)
    model_cfg, reopen_cfg = _resolve_verified_part_config(turned_model_cfg, verification, args)
    part_delivery = None
    if getattr(args, "part_delivery", False):
        if verification is None or reopen_cfg is None:
            raise ValueError("车件资料包要求先完成保存重开尺寸与配置核验（--verify-reopen）")
        import hashlib
        from square_tube_part import export_part_delivery_bundle, part_delivery_directory
        part_delivery = export_part_delivery_bundle(
            path,
            part_delivery_directory(path),
            part_kind="turned",
            source_path=args.input,
            expected_source_sha256=hashlib.sha256(Path(args.input).read_bytes()).hexdigest(),
            expected_model_sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
            configuration=model_cfg or reopen_cfg,
            verified_configuration=reopen_cfg,
            quantity=1,
            dimensions_summary_mm=verification.get("dimensions_mm") or list(build.expected_dims_mm),
            companion_files={"source_dxf_copy": args.input},
            process_notes=(
                f"车件标签={plan.label}",
                f"毛坯={plan.stock}",
                *(f"待确认：{w}" for w in build.warnings),
            ),
        )
    emit("done",kind="turned",path=path,configuration=reopen_cfg or model_cfg,reopen=verification,part_delivery=part_delivery,mechanical_acceptance="unverified",
         status=verification['status'] if verification else "generated_unverified",
         warnings=list(build.warnings),threads="cosmetic_or_pending_not_certified")
    return 3 if build.warnings or verification is None else 0


def run_tube(args: argparse.Namespace) -> int:
    from square_tube_part import (
        discover_square_tubes,
        expected_tube_volume_mm3,
        export_part_delivery_bundle,
        generate_square_tube_part,
        part_delivery_directory,
    )

    emit("progress", message="正在识别方管/矩管规格…")
    analysis = analyze_cad_file(args.input)
    specs = discover_square_tubes(analysis)
    if args.analyze_only:
        emit(
            "analysis",
            kind="tube",
            parts=[
                {
                    "index": idx,
                    "label": item.label,
                    "section": item.section_text,
                    "outer_width_mm": item.outer_width_mm,
                    "outer_height_mm": item.outer_height_mm,
                    "wall_thickness_mm": item.wall_thickness_mm,
                    "length_mm": item.length_mm,
                    "miter_start_deg": item.miter_start_deg,
                    "miter_end_deg": item.miter_end_deg,
                    "hole_count": len(item.holes),
                }
                for idx, item in enumerate(specs)
            ],
        )
        return 0
    if not 0 <= args.variant < len(specs):
        raise ValueError("方管 --variant 超出范围（从 0 开始）")
    spec = specs[args.variant]
    pending = ["material_confirmation"] if not spec.material_note else ["material_engineering_signoff"]
    if args.plan_only:
        emit(
            "plan",
            kind="tube",
            plan=asdict(spec),
            expected_volume_mm3=round(expected_tube_volume_mm3(spec), 2),
            pending=pending,
            cad_executed=False,
        )
        return 0
    if not args.out:
        raise ValueError("方管生成需要 --out 新零件路径")
    emit("progress", message=f"方管 {spec.section_text} L={spec.length_mm:g} mm，开始生成…")
    req_cfg = getattr(args, "configuration", None)
    exp_cfg = getattr(args, "expected_configuration", None) or req_cfg
    result = generate_square_tube_part(spec, args.out, configuration_name=req_cfg)
    verification = None
    if args.verify_reopen:
        from part_verification import verify_saved_part

        verification = verify_saved_part(
            result.path,
            expected_dims_mm=result.bounds_mm,
            expected_configuration=exp_cfg,
        )
    model_cfg, reopen_cfg = _resolve_verified_part_config(result.configuration, verification, args)
    part_delivery = None
    if getattr(args, "part_delivery", False):
        if verification is None or reopen_cfg is None:
            raise ValueError("方管资料包要求先完成保存重开尺寸与配置核验（--verify-reopen）")
        import hashlib
        part_delivery = export_part_delivery_bundle(
            result.path,
            part_delivery_directory(result.path),
            part_kind="tube",
            source_path=args.input,
            expected_source_sha256=hashlib.sha256(Path(args.input).read_bytes()).hexdigest(),
            expected_model_sha256=hashlib.sha256(Path(result.path).read_bytes()).hexdigest(),
            configuration=model_cfg or reopen_cfg,
            verified_configuration=reopen_cfg,
            quantity=1,
            dimensions_summary_mm=verification.get("dimensions_mm") or list(result.bounds_mm),
            companion_files={"source_dxf_copy": args.input},
            material_value=spec.material_note,
            material_confirmed=False,
            process_notes=(
                f"截面={result.section_text}，总长={result.length_mm:g} mm",
                f"斜切=({result.miter_start_deg:g}°, {result.miter_end_deg:g}°)，孔数={result.hole_count}",
                f"理论体积={result.expected_volume_mm3:.2f} mm³，实测体积={result.measured_volume_mm3:.2f} mm³",
            ),
        )
    emit(
        "done",
        kind="tube",
        path=str(result.path),
        section=result.section_text,
        expected_volume_mm3=result.expected_volume_mm3,
        measured_volume_mm3=result.measured_volume_mm3,
        configuration=reopen_cfg or model_cfg,
        reopen=verification,
        part_delivery=part_delivery,
        mechanical_acceptance="unverified",
        status=verification["status"] if verification else "generated_unverified",
        message=f"方管零件已生成：{Path(result.path).name}",
    )
    return 0 if verification is not None else 3


def compute_batch_sta_timeout(part_count: int) -> int:
    """Compute bounded STA timeout (300s..1800s) for owned SolidWorks CLI batch runs."""
    return min(1800, max(300, 90 * max(1, int(part_count))))


def _preflight_reviewed_sheet(args):
    """Reject invalid reviewed geometry before allocating an owned CAD session.

    The generation path repeats these checks against the bytes it actually uses;
    this early read must never become an authority cache across session launch.
    """
    if not args.line_role_review or args.plan_only or args.analyze_only:
        return
    from line_role_review import load_line_role_review
    from sheet_metal_pipeline import file_hash
    from batch_export import part_bend_indices
    source=Path(args.input).expanduser().resolve(strict=True)
    if source.suffix.casefold()!='.dxf':
        raise ValueError('逐线审核生成请先转换并核对DXF工作副本，不启动CAD转换会话。')
    review=load_line_role_review(args.line_role_review,expected_file_sha256=args.line_role_review_sha256)
    before=file_hash(source)
    if review.get('source_sha256')!=before:
        raise ValueError('逐线审核与当前图纸不一致，请重新读取并核对。')
    analysis=analyze_cad_file(source)
    if file_hash(source)!=before:
        raise ValueError('图纸读取期间发生变化，请重新读取并核对。')
    index=args.profile-1 if args.profile is not None else _largest_closed_profile_index(analysis)
    if not 0<=index<len(analysis.profiles) or outermost_containing_profile_index(analysis.profiles,index)!=index:
        raise ValueError('逐线审核需要有效的零件外轮廓编号。')
    warning=bend_note_warning(analysis)
    if warning:raise ValueError(warning)
    bends=part_bend_indices(analysis,index,line_role_review=review)
    if args.flat_only and bends:
        raise ValueError('所选轮廓存在折弯线，不能按无折弯平板生成。')


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, 'part_delivery', False):
        try:
            if args.mode not in {'roller', 'turned', 'tube'} or args.batch or args.plan_only or args.analyze_only or not args.verify_reopen:
                raise ValueError('单件零件资料包仅支持滚筒/车件/方管的保存重开验证生成；钣金请使用 --sheet-delivery')
            from square_tube_part import part_delivery_directory
            if not args.out or part_delivery_directory(args.out).exists():
                raise ValueError('单件资料包目录已存在或模型输出路径未填写')
        except (OSError, ValueError, TypeError) as error:
            emit('error', message=str(error), cad_executed=False)
            return 2
    if args.sheet_delivery:
        try:
            if args.mode!='sheet' or args.plan_only or args.analyze_only or not args.verify_reopen or (not args.auto_bend and not args.flat_only):
                raise ValueError('下料资料仅支持保存重开验证的完整钣金生成')
            from sheet_desktop_delivery import delivery_directory,delivery_rule,resize_metadata
            if args.batch:
                if not args.batch_labels or not args.batch_source_sha256 or not args.batch_out_dir:
                    raise ValueError('批量下料资料需要明确选择、来源SHA和新输出目录')
                if args.k_factor is not None:raise ValueError('批量下料资料要求本厂BD表，不支持K模式')
                if getattr(args,'bend_allowance',None) is not None:raise ValueError('批量下料资料要求本厂BD表，不支持BA模式')
                if getattr(args,'part_bend_overrides_json',None) is not None:
                    early_ov = _load_part_bend_overrides_json(args.part_bend_overrides_json, selected_labels=args.batch_labels)
                    if any(v.get('mode') != 'bend_deduction' for v in early_ov.values()):
                        raise ValueError('批量下料资料要求本厂BD表，不支持K或BA模式')
            else:
                if not args.out or delivery_directory(args.out).exists():raise ValueError('下料资料目录已存在或模型输出路径未填写')
                if getattr(args,'bend_allowance',None) is not None:raise ValueError('下料资料入口目前要求本厂固定BD表；BA模式请取消同时导出选项。')
                delivery_rule(args.thickness,args.radius,args.angle,flat_only=args.flat_only,
                    k_factor=args.k_factor,deduction=args.bend_deduction,reverse=args.flip)
            resize_metadata(args.uniform_scale,args.preserve_circle_holes)
        except (OSError,ValueError,TypeError) as error:
            emit('error',message=str(error),cad_executed=False);return 2
    if args.line_role_review_sha256:
        try:
            if not args.line_role_review:raise ValueError('审核文件哈希需要对应的审核文件')
            from line_role_review import load_line_role_review
            load_line_role_review(args.line_role_review,expected_file_sha256=args.line_role_review_sha256)
        except (OSError,ValueError) as error:
            emit('error',message=str(error),cad_executed=False);return 2
    if args.flat_only and (args.mode!='sheet' or args.batch):
        emit('error',message='无折弯平板选项仅支持单个钣金轮廓；未执行 CAD。',cad_executed=False)
        return 2
    if (args.batch_labels is not None or args.batch_source_sha256 is not None or args.batch_factory_table_sha256 is not None or args.batch_line_reviews is not None or args.batch_part_resizes is not None or args.batch_part_thicknesses is not None or args.part_bend_overrides_json is not None or args.batch_include_text_frames is not None) and not args.batch:
        emit('error',message='零件选择清单仅适用于批量任务',cad_executed=False);return 2
    if args.batch and (args.mode != 'sheet' or args.plan_only or args.analyze_only):
        emit('error', message='--batch 仅用于钣金生成，不能与 --plan-only 或 --analyze-only 同用；未执行 CAD。')
        return 2
    if args.batch_line_reviews is not None and not args.batch_labels:
        emit('error',message='逐件审核需要明确的批量选择清单',cad_executed=False);return 2
    if (args.batch_part_resizes is not None or args.batch_part_thicknesses is not None or args.part_bend_overrides_json is not None or args.batch_include_text_frames is not None) and not args.batch_labels:
        emit('error',message='逐件改尺寸、板厚指定、折弯覆写或文字框转零件确认需要明确的批量选择清单',cad_executed=False);return 2
    if args.batch and (args.uniform_scale is not None or args.preserve_circle_holes):
        emit('error',message='整图批量入口暂不支持缩放或保持孔径选项；请使用单件任务，未执行 CAD。',cad_executed=False)
        return 2
    if args.line_role_review and (args.batch or args.mode!='sheet' or args.analyze_only or args.uniform_scale is not None):
        emit('error',message='逐线审核文件当前仅支持未缩放的单件钣金；批量请由清单接口逐件传入审核。',cad_executed=False)
        return 2
    batch_selected_count: int | None = None
    if args.mode == 'sheet' and not args.plan_only and not args.analyze_only:
        if not validate_sheet_generation_parameters(args):
            return 2
        try:
            validate_batch_source(args)
            if args.batch_labels is not None:
                if Path(args.input).suffix.casefold()!='.dxf':raise ValueError('显式批量选择需要DXF工作副本')
                from batch_export import discover_sheet_parts,selected_sheet_jobs
                from batch_export import batch_process_plan,require_batch_process_ready
                from batch_line_reviews import cli_batch_reviews
                analysis=analyze_cad_file(args.input)
                selected=selected_sheet_jobs(
                    discover_sheet_parts(analysis,line_role_reviews=cli_batch_reviews(args,analysis)),
                    args.batch_labels,
                    allow_text_frame_labels=args.batch_include_text_frames,
                )
                batch_selected_count = len(selected)
                part_resizes_by_label, thickness_overrides, part_bend_overrides = _parse_batch_part_overrides(args, selected, analysis)
                require_batch_process_ready(
                    batch_process_plan(
                        selected,args.thickness,args.radius,args.angle,args.flip,batch_explicit_allowance(args),
                        thickness_overrides=thickness_overrides or None,
                        part_resizes=part_resizes_by_label or None,
                        part_bend_overrides=part_bend_overrides or None,
                    )
                )
                if args.sheet_delivery:
                    from batch_sheet_delivery import delivery_specs
                    delivery_specs(
                        selected,args,
                        thickness_overrides=thickness_overrides or None,
                        part_bend_overrides=part_bend_overrides or None,
                    )
            if (args.uniform_scale is not None or args.preserve_circle_holes) and Path(args.input).suffix.casefold()=='.dxf':
                scaled_sheet_analysis(analyze_cad_file(args.input),profile=args.profile,scale=args.uniform_scale,preserve_holes=args.preserve_circle_holes)
            _preflight_reviewed_sheet(args)
        except Exception as error:
            emit('error',message=str(error),cad_executed=False)
            return 2
    configured = configure_logging()
    if args.verbose:
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(logging.Formatter("%(levelname)-7s %(name)s: %(message)s"))
        logging.getLogger().addHandler(stream)
    # 详细日志落到文件，插件出错时能回看；事件流仍只走标准输出。
    LOGGER.debug("详细日志：%s", configured or log_file_path())
    try:
        if args.mode == "sheet" and args.batch:
            runner = run_sheet_batch
        else:
            runner = {"sheet": run_sheet, "roller": run_roller, "turned": run_turned, "tube": run_tube}[args.mode]
        needs_conversion = Path(args.input).suffix.casefold() == '.dwg'
        if args.sw_exe is not None and (needs_conversion or (not args.analyze_only and not args.plan_only)):
            from sw_owned_launch import owned_solidworks, sheet_batch_session
            from sw_session import run_on_task_sta
            def owned_job():
                from part_verification import kept_after_save_exit
                from sw_session import current_lease
                session = sheet_batch_session if args.mode == 'sheet' and args.batch else owned_solidworks
                with session(args.sw_exe) as binding:
                    emit("session", **binding.evidence())
                    rc = runner(args)
                evidence = binding.evidence()
                emit("session_end", **evidence)
                lease = current_lease()
                rc = kept_after_save_exit(
                    rc,
                    generation_saved=bool(getattr(lease, "generation_saved", False)),
                    cleanup_status=evidence.get("cleanup_status"),
                    post_save_outcome=getattr(lease, "post_save_outcome", None),
                )
                if evidence.get("cleanup_status") in {
                    "partial_com_disconnect",
                    "saved_com_disconnected_after_generation",
                }:
                    emit(
                        "partial",
                        status="partial_com_disconnect",
                        path=getattr(lease, "generation_path", None),
                        exit_code=0,
                        passed=False,
                        sw_live_verified=False,
                        native_acceptance="pending_windows_validation",
                        file_on_disk=True,
                        exit_app=False,
                        cleanup_status=evidence.get("cleanup_status"),
                        cleanup_disconnect=evidence.get("cleanup_disconnect"),
                        message=(
                            "saved part kept; cleanup/inventory COM disconnect is not a hard failure; "
                            "ExitApp was not called"
                        ),
                    )
                return rc
            sta_timeout = (
                compute_batch_sta_timeout(batch_selected_count if batch_selected_count is not None else 10)
                if (args.mode == "sheet" and args.batch)
                else 300
            )
            return run_on_task_sta(owned_job, timeout=sta_timeout, task_name="owned-cad-cli")
        return runner(args)
    except Exception as error:  # 插件按 error 事件提示用户
        LOGGER.exception("生成失败")
        emit("error", message=str(error), detail=type(error).__name__)
        return 1


if __name__ == "__main__":
    from app_logging import bootstrap, configure_utf8_streams
    configure_utf8_streams()
    bootstrap(Path(__file__).resolve().parents[1],'model-cli')
    sys.exit(main())
