# -*- coding: utf-8 -*-
"""滚筒与车件定长参数改型工作流：DXF 识别、锁死配合接口预览、实机生成与重开核验。"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, is_dataclass, replace
import hashlib
import json
import math
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def file_hash(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def digest(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def code_hash() -> str:
    files = (
        "src/roller_turned_workflow.py",
        "src/roller_drawing.py",
        "src/roller_spec.py",
        "src/turned_part.py",
        "src/turned_generate.py",
        "src/turned_features.py",
        "src/solidworks_generator.py",
        "src/part_verification.py",
        "work/roller_turned_parametric.py",
    )
    return digest({name: file_hash(ROOT / name) for name in files})


def _finite_pos(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} 必须是有限数值")
    val = float(value)
    if val <= 0.0:
        raise ValueError(f"{name} 必须大于 0")
    return val


def load_roller_from_dxf(source_path: str | Path, variant_index: int = 0) -> dict[str, Any]:
    """只读提取 DXF 滚筒规格与锁死的轴端/链轮/外径接口约束。"""
    path = Path(source_path).expanduser().resolve(strict=True)
    if path.suffix.casefold() != ".dxf":
        raise ValueError("滚筒改型请选择已转换的 DXF 图纸（仅只读读取，不改原图）")
    import ezdxf
    from roller_drawing import extract_roller_variants
    from roller_spec import spec_from_variant
    from solidworks_generator import compute_roller_layout

    doc = ezdxf.readfile(str(path))
    variants = extract_roller_variants(doc, doc.modelspace())
    if not variants:
        raise ValueError("图纸中未识别到滚筒候选规格")
    if type(variant_index) is not int or not (0 <= variant_index < len(variants)):
        raise ValueError(f"滚筒变体索引超出范围（0..{len(variants) - 1}）：{variant_index}")
    variant = variants[variant_index]
    spec = spec_from_variant(variant)
    layout = compute_roller_layout(spec)
    stickout = (float(spec.overall_length_mm) - float(layout.barrel_length_mm)) / 2.0
    min_len = round(2.0 * stickout + max(2.0 * float(spec.wall_thickness_mm) + 5.0, 20.0), 4)
    return {
        "part_kind": "roller",
        "variant_index": variant_index,
        "variant_count": len(variants),
        "label": f"{spec.roller_type} Φ{spec.outer_diameter_mm:g}×L{spec.overall_length_mm:g}",
        "baseline_length_mm": round(float(spec.overall_length_mm), 4),
        "min_length_mm": min_len,
        "locked_interfaces": {
            "roller_type": spec.roller_type,
            "outer_diameter_mm": round(float(spec.outer_diameter_mm), 4),
            "wall_thickness_mm": round(float(spec.wall_thickness_mm), 4),
            "shaft_diameter_mm": round(float(spec.shaft_diameter_mm), 4),
            "shaft_projection_mm": round(float(spec.shaft_projection_mm), 4),
            "shaft_exposed_mm": float(spec.shaft_exposed_mm) if spec.shaft_exposed_mm is not None else None,
            "sprocket_teeth": spec.sprocket_teeth,
            "chain_pitch_mm": float(spec.chain_pitch_mm) if spec.chain_pitch_mm is not None else None,
            "shaft_thread_designation": spec.shaft_thread_designation,
            "shaft_step_diameter_mm": float(spec.shaft_step_diameter_mm) if spec.shaft_step_diameter_mm is not None else None,
        },
        "_spec": spec,
        "_layout": layout,
        "_stickout": round(stickout, 4),
    }


def _identify_turned_stretch_segment(plan: Any) -> dict[str, Any]:
    pts = list(plan.profile)
    if len(pts) < 4:
        raise ValueError("车件轮廓顶点过少，不能参数化改长")
    xs = [float(p[0]) for p in pts]
    a_min, a_max = min(xs), max(xs)
    candidates: list[dict[str, float]] = []
    for p0, p1 in zip(pts, pts[1:] + pts[:1]):
        x0, r0 = float(p0[0]), float(p0[1])
        x1, r1 = float(p1[0]), float(p1[1])
        if r0 > 1e-4 and r1 > 1e-4 and math.isclose(r0, r1, abs_tol=1e-3):
            span = abs(x1 - x0)
            if span >= 10.0:
                lo, hi = min(x0, x1), max(x0, x1)
                candidates.append(
                    {
                        "a0": round(lo, 6),
                        "a1": round(hi, 6),
                        "span_mm": round(span, 6),
                        "radius_mm": round((r0 + r1) / 2.0, 6),
                    }
                )
    if not candidates:
        raise ValueError("该车件未检测到 >= 10 mm 的等径直轴段，拒绝自动改长")
    seg = max(candidates, key=lambda item: (item["span_mm"], item["radius_mm"]))
    split_coord = round((seg["a0"] + seg["a1"]) / 2.0, 6)
    return {
        "a_min": round(a_min, 6),
        "a_max": round(a_max, 6),
        "span_mm": seg["span_mm"],
        "segment_radius_mm": seg["radius_mm"],
        "segment_start_mm": seg["a0"],
        "segment_end_mm": seg["a1"],
        "split_coord_mm": split_coord,
        "split_local_mm": round(split_coord - a_min, 6),
        "left_locked_mm": round(seg["a0"] - a_min, 6),
        "right_locked_mm": round(a_max - seg["a1"], 6),
    }


def resize_turned_plan(plan: Any, target_length_mm: float) -> Any:
    """保持轴肩、轴径与端面特征不变，仅拉伸最长等径主轴段到目标总长。"""
    target_len = _finite_pos(target_length_mm, "target_length_mm")
    seg = _identify_turned_stretch_segment(plan)
    orig_len = float(plan.length_mm)
    delta = target_len - orig_len
    if seg["span_mm"] + delta < 10.0:
        min_len = round(orig_len - (seg["span_mm"] - 10.0), 4)
        raise ValueError(f"目标总长 {target_len:g} mm 过短：至少须保留 >= 10 mm 等径主轴段（最小总长 {min_len:g} mm）")

    split_coord = seg["split_coord_mm"]
    split_local = seg["split_local_mm"]
    new_profile = tuple(
        (round(float(ax) + delta, 6) if float(ax) >= split_coord - 1e-6 else float(ax), float(rad))
        for ax, rad in plan.profile
    )

    def _shift_interval(item: Any, kind_name: str) -> Any:
        start = float(item.start_mm)
        end = start + float(item.length_mm)
        if start < split_local - 1e-6 and end > split_local + 1e-6:
            raise ValueError(f"{kind_name}特征跨越拉伸段中点（[{start:g}, {end:g}] mm），不能自动单轴拉长")
        if start >= split_local - 1e-6:
            return replace(item, start_mm=round(start + delta, 6))
        return item

    new_keyways = tuple(_shift_interval(kw, "键槽") for kw in getattr(plan, "keyways", ()))
    new_end_turns = tuple(_shift_interval(et, "端部车削") for et in getattr(plan, "end_turns", ()))
    new_bores = tuple(_shift_interval(br, "内孔台阶") for br in getattr(plan, "bores", ()))

    new_threads = []
    for th in getattr(plan, "threads", ()):
        if getattr(plan, "axis", "horizontal") == "horizontal" and getattr(th, "x", None) is not None and float(th.x) >= split_coord - 1e-6:
            new_threads.append(replace(th, x=round(float(th.x) + delta, 6)))
        elif getattr(plan, "axis", "horizontal") == "vertical" and getattr(th, "y", None) is not None and float(th.y) >= split_coord - 1e-6:
            new_threads.append(replace(th, y=round(float(th.y) + delta, 6)))
        else:
            new_threads.append(th)

    new_holes = []
    for hl in getattr(plan, "holes", ()):
        if getattr(plan, "axis", "horizontal") == "horizontal" and getattr(hl, "x", None) is not None and float(hl.x) >= split_coord - 1e-6:
            new_holes.append(replace(hl, x=round(float(hl.x) + delta, 6)))
        elif getattr(plan, "axis", "horizontal") == "vertical" and getattr(hl, "y", None) is not None and float(hl.y) >= split_coord - 1e-6:
            new_holes.append(replace(hl, y=round(float(hl.y) + delta, 6)))
        else:
            new_holes.append(hl)

    bx0, by0, bx1, by1 = getattr(plan, "bounds", (0.0, 0.0, 0.0, 0.0))
    if getattr(plan, "axis", "horizontal") == "horizontal":
        new_bounds = (bx0, by0, round(bx1 + delta, 6), by1)
    else:
        new_bounds = (bx0, by0, bx1, round(by1 + delta, 6))

    return replace(
        plan,
        profile=new_profile,
        bounds=new_bounds,
        keyways=new_keyways,
        end_turns=new_end_turns,
        bores=new_bores,
        threads=tuple(new_threads),
        holes=tuple(new_holes),
    )


def load_turned_from_dxf(source_path: str | Path, variant_index: int = 0) -> dict[str, Any]:
    """只读提取 DXF 车件旋转轮廓，定位可调等径主轴段并锁定肩径接口。"""
    path = Path(source_path).expanduser().resolve(strict=True)
    if path.suffix.casefold() != ".dxf":
        raise ValueError("车件改型请选择已转换的 DXF 图纸（仅只读读取，不改原图）")
    from cad_analyzer import analyze_dxf
    from turned_part import discover_turned_parts

    analysis = analyze_dxf(path)
    plans = discover_turned_parts(analysis)
    if not plans:
        raise ValueError("图纸中未识别到车件候选轮廓")
    if type(variant_index) is not int or not (0 <= variant_index < len(plans)):
        raise ValueError(f"车件变体索引超出范围（0..{len(plans) - 1}）：{variant_index}")
    plan = plans[variant_index]
    seg = _identify_turned_stretch_segment(plan)
    orig_len = float(plan.length_mm)
    min_len = round(orig_len - (seg["span_mm"] - 10.0), 4)
    step_diameters = sorted({round(2.0 * float(rad), 4) for _, rad in plan.profile if float(rad) > 1e-4}, reverse=True)
    return {
        "part_kind": "turned",
        "variant_index": variant_index,
        "variant_count": len(plans),
        "label": f"{plan.label} Φ{2.0 * float(plan.max_radius_mm):g}×L{orig_len:g}",
        "baseline_length_mm": round(orig_len, 4),
        "min_length_mm": min_len,
        "stretch_segment": seg,
        "locked_interfaces": {
            "max_diameter_mm": round(2.0 * float(plan.max_radius_mm), 4),
            "step_diameters_mm": step_diameters,
            "stock": str(plan.stock),
            "stock_size_mm": [round(float(x), 4) for x in getattr(plan, "stock_size_mm", ())],
            "thread_designations": [str(t.designation) for t in getattr(plan, "threads", ())],
            "hole_count": len(getattr(plan, "holes", ())),
            "keyway_count": len(getattr(plan, "keyways", ())),
            "chamfer_mm": float(getattr(plan, "chamfer_mm", 0.0) or 0.0),
        },
        "_plan": plan,
    }


def prepare_roller_turned_request(
    *,
    part_kind: str,
    source_path: str | Path,
    target_length_mm: float,
    variant_index: int = 0,
    configuration_name: str | None = None,
    quantity: int = 1,
) -> dict[str, Any]:
    """生成带来源 SHA256 与代码 SHA256 绑定的滚筒/车件改长预览请求（绝不触发 CAD 写入）。"""
    if part_kind not in {"roller", "turned"}:
        raise ValueError(f"不支持的零件大类：{part_kind!r}（仅支持 roller / turned）")
    if type(variant_index) is not int or variant_index < 0:
        raise ValueError("variant_index 必须为非负整数")
    if type(quantity) is not int or not (1 <= quantity <= 9999):
        raise ValueError("计划数量须为 1–9999 的整数")
    if configuration_name is not None:
        if not isinstance(configuration_name, str) or not configuration_name.strip():
            raise ValueError("配置名称不能为空")
        cfg = configuration_name.strip()
    else:
        cfg = None
    target_len = _finite_pos(target_length_mm, "target_length_mm")
    path = Path(source_path).expanduser().resolve(strict=True)
    info = load_roller_from_dxf(path, variant_index) if part_kind == "roller" else load_turned_from_dxf(path, variant_index)
    if target_len < float(info["min_length_mm"]):
        raise ValueError(
            f"目标总长 {target_len:g} mm 小于结构最小安全总长 {info['min_length_mm']:g} mm，已拒绝。"
        )
    data: dict[str, Any] = {
        "schema_version": 1,
        "part_kind": part_kind,
        "source": str(path),
        "source_sha256": file_hash(path),
        "variant_index": variant_index,
        "label": info["label"],
        "baseline_length_mm": info["baseline_length_mm"],
        "target_length_mm": round(target_len, 4),
        "delta_mm": round(target_len - float(info["baseline_length_mm"]), 4),
        "configuration_name": cfg,
        "quantity": quantity,
        "locked_interfaces": info["locked_interfaces"],
    }
    if part_kind == "roller":
        stickout = float(info["_stickout"])
        data["barrel_layout"] = {
            "barrel_length_before_mm": round(float(info["baseline_length_mm"]) - 2.0 * stickout, 4),
            "barrel_length_after_mm": round(target_len - 2.0 * stickout, 4),
            "shaft_stickout_each_end_mm": stickout,
        }
    else:
        resized_plan = resize_turned_plan(info["_plan"], target_len)
        data["stretch_segment"] = {
            **info["stretch_segment"],
            "resized_length_mm": round(float(resized_plan.length_mm), 4),
        }
    data["code_sha256"] = code_hash()
    data["production_approved"] = False
    data["request_sha256"] = digest(data)
    return data


def validate_roller_turned_request(request: Any) -> dict[str, Any]:
    if not isinstance(request, dict):
        raise ValueError("缺少滚筒/车件改型审核请求")
    expected = prepare_roller_turned_request(
        part_kind=request.get("part_kind"),
        source_path=request.get("source"),
        target_length_mm=request.get("target_length_mm"),
        variant_index=request.get("variant_index", 0),
        configuration_name=request.get("configuration_name"),
        quantity=request.get("quantity", 1),
    )
    if request != expected:
        raise ValueError("来源图纸、目标参数或建模代码已变化，请重新预览并确认")
    return expected


def write_resize_interface_note(
    output_path: str | Path,
    request: dict[str, Any],
    reopen_info: dict[str, Any],
    model_sha256: str,
) -> Path:
    """写出车间可读的《改型尺寸与接口核对说明.txt》，标明已锁死配合接口与重开核验状态。"""
    target = Path(output_path).expanduser().resolve()
    kind_cn = "滚筒参数改长" if request["part_kind"] == "roller" else "车件轴向定长改型"
    dims = reopen_info.get("dimensions_mm") or []
    dims_txt = " × ".join(f"{float(v):.2f}" for v in dims) + " mm" if dims else "未读回"
    lines = [
        f"{kind_cn}尺寸与接口核对说明（未经工程签认与首件检验，不自动放行生产）",
        f"零件标识：{request.get('label', '')}",
        f"来源图纸：{request['source']} (SHA256: {request['source_sha256']})",
        f"配置名称：{reopen_info.get('active_configuration') or request.get('configuration_name') or '默认'}",
        f"模型SHA256：{model_sha256}",
        f"原总长：{request['baseline_length_mm']:g} mm -> 目标总长：{request['target_length_mm']:g} mm（增量 {request['delta_mm']:+g} mm）",
        f"计划数量：{int(request.get('quantity', 1))} 件",
        f"保存重开实测包络：{dims_txt}",
        "已锁定配合接口（改型严禁擅自变动）：",
    ]
    for key, val in (request.get("locked_interfaces") or {}).items():
        lines.append(f"  - {key}: {val}")
    if request.get("barrel_layout"):
        bl = request["barrel_layout"]
        lines.append(
            f"筒身变化：{bl['barrel_length_before_mm']:g} mm -> {bl['barrel_length_after_mm']:g} mm（两端伸出各保持 {bl['shaft_stickout_each_end_mm']:g} mm）"
        )
    if request.get("stretch_segment"):
        ss = request["stretch_segment"]
        lines.append(
            f"车件联动策略：左端锁死 {ss['left_locked_mm']:g} mm，右端锁死 {ss['right_locked_mm']:g} mm，拉伸原 {ss['span_mm']:g} mm 等径主轴段"
        )
    lines.append("说明：本文件仅核验重开包络、配置及锁死接口约束；材料、公差及生产批准以单独工程签认为准（production_approved = false）。")
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def execute_roller_turned_request(request: dict[str, Any], output_dir: str | Path) -> dict[str, Any]:
    """在实机 SolidWorks 会话中生成改长副本，完成保存重开尺寸核验并写回执与接口说明。"""
    validate_roller_turned_request(request)
    from part_verification import verify_saved_part
    from sw_session import require_model_write

    require_model_write()
    folder = Path(output_dir).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=False)
    source_sha_before = file_hash(request["source"])
    cfg_req = request.get("configuration_name")

    if request["part_kind"] == "roller":
        from solidworks_generator import generate_roller_part

        info = load_roller_from_dxf(request["source"], request["variant_index"])
        target_spec = replace(info["_spec"], overall_length_mm=float(request["target_length_mm"]))
        model = folder / "滚筒改型.SLDPRT"
        gen_res = generate_roller_part(target_spec, model, configuration_name=cfg_req)
        expected_cfg = cfg_req or (getattr(gen_res, "configuration", None) or None)
        reopened = verify_saved_part(model, expected_configuration=expected_cfg)
        dims = sorted(float(v) for v in reopened["dimensions_mm"])
        if abs(dims[-1] - float(request["target_length_mm"])) > 1.0:
            raise RuntimeError(f"滚筒重开总长 {dims[-1]:.2f} mm 与目标 {request['target_length_mm']:g} mm 不符")
        locked_od = float(request["locked_interfaces"]["outer_diameter_mm"])
        expected_lat = float(getattr(gen_res, "sprocket_outer_diameter_mm", None) or locked_od)
        if expected_lat < locked_od:
            expected_lat = locked_od
        if abs(dims[1] - expected_lat) > 2.0 and abs(dims[0] - locked_od) > 2.0:
            raise RuntimeError(f"滚筒重开横向包络 {dims[:2]} mm 与锁定外径 Φ{locked_od:g} mm 不一致")
    else:
        from turned_part import generate_turned_part

        info = load_turned_from_dxf(request["source"], request["variant_index"])
        resized_plan = resize_turned_plan(info["_plan"], float(request["target_length_mm"]))
        model = folder / "车件改型.SLDPRT"
        generate_turned_part(resized_plan, str(model), configuration_name=cfg_req)
        reopened = verify_saved_part(model, expected_configuration=cfg_req)
        dims = sorted(float(v) for v in reopened["dimensions_mm"])
        if abs(dims[-1] - float(request["target_length_mm"])) > 1.0:
            raise RuntimeError(f"车件重开总长 {dims[-1]:.2f} mm 与目标 {request['target_length_mm']:g} mm 不符")
        locked_dia = float(request["locked_interfaces"]["max_diameter_mm"])
        if info["_plan"].stock in {"revolve", "tube"} and abs(dims[1] - locked_dia) > 1.2:
            raise RuntimeError(f"车件重开最大外径 {dims[1]:.2f} mm 与锁定外径 Φ{locked_dia:g} mm 不一致")

    source_unchanged = file_hash(request["source"]) == source_sha_before
    if not source_unchanged:
        raise RuntimeError("执行过程中来源图纸发生变化")

    model_sha = file_hash(model)
    note_path = folder / "改型尺寸与接口核对说明.txt"
    write_resize_interface_note(note_path, request, reopened, model_sha)
    note_sha = file_hash(note_path)

    result = {
        "schema_version": 1,
        "kind": "roller_turned_parametric",
        "part_kind": request["part_kind"],
        "status": "reopen_geometry_verified",
        "model_file": model.name,
        "model_sha256": model_sha,
        "spec_note_file": note_path.name,
        "spec_note_sha256": note_sha,
        "request": deepcopy(request),
        "reopened": reopened,
        "source_unchanged": True,
        "production_approved": False,
    }
    with (folder / "roller-turned-model.json").open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
    return result


def validate_roller_turned_result(request: dict[str, Any], folder: str | Path) -> dict[str, str]:
    folder_path = Path(folder).expanduser().resolve(strict=True)
    receipt_path = (folder_path / "roller-turned-model.json").resolve(strict=True)
    receipt = json.loads(receipt_path.read_text(encoding="utf-8-sig"))
    if (
        receipt.get("schema_version") != 1
        or receipt.get("kind") != "roller_turned_parametric"
        or receipt.get("status") != "reopen_geometry_verified"
        or receipt.get("production_approved") is not False
    ):
        raise ValueError("滚筒/车件改型回执状态无效")
    if receipt.get("request") != request:
        raise ValueError("滚筒/车件回执不属于当前审核任务")
    if receipt.get("source_unchanged") is not True:
        raise ValueError("缺少来源图纸未篡改证据")
    model_name = receipt.get("model_file")
    if not isinstance(model_name, str) or Path(model_name).name != model_name or Path(model_name).suffix.casefold() != ".sldprt":
        raise ValueError("滚筒/车件模型路径非法")
    model = (folder_path / model_name).resolve(strict=True)
    if model.parent != folder_path or file_hash(model) != receipt.get("model_sha256"):
        raise ValueError("滚筒/车件模型缺失或哈希不符")
    note_name = receipt.get("spec_note_file")
    if not isinstance(note_name, str) or Path(note_name).name != note_name:
        raise ValueError("改型核对说明路径非法")
    note_path = (folder_path / note_name).resolve(strict=True)
    if note_path.parent != folder_path or file_hash(note_path) != receipt.get("spec_note_sha256"):
        raise ValueError("改型核对说明缺失或已被篡改")
    reopened = receipt.get("reopened") or {}
    if reopened.get("reopened") is not True or reopened.get("rebuilt") is not True:
        raise ValueError("缺少 SolidWorks 保存重开核验证据")
    return {"path": str(model), "sha256": receipt["model_sha256"]}
