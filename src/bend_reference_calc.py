# -*- coding: utf-8 -*-
"""行业钣金折弯工艺参考推荐计算器（独立只读辅助模块）。

重要安全边界：
- 本模块仅基于工程手册（DIN 6935 / 折弯空弯经验区间）给出**参考推荐值**，
  所有输出均强制带有 ``reference_only=True``、``confirmed=False``、
  ``production_approved=False``。
- 严禁被任何自动建模/预检管线直接当成生产默认值套用；必须由操作员结合本厂
  上下模 V 口与试折样件核对后，显式确认再写入本厂扣除表或单次任务。
"""

from __future__ import annotations

import math
from typing import Any

from bend_allowance import compute_bend_allowance

REFERENCE_MATERIALS: tuple[str, ...] = (
    "碳钢板 (Q235B)",
    "冷轧钢板 (SPCC)",
    "304不锈钢",
    "5052/6061铝合金",
    "黄铜/紫铜",
)

_STANDARD_V_DIES_MM: tuple[float, ...] = (
    6.0,
    8.0,
    10.0,
    12.0,
    16.0,
    20.0,
    25.0,
    32.0,
    40.0,
    50.0,
    63.0,
    80.0,
    100.0,
)

# (r_over_t 上限, k_min, k_max, k_typical) —— 按空弯工程经验区间，仅作参考推荐。
_AIR_BEND_BANDS: dict[str, tuple[tuple[float, float, float, float], ...]] = {
    "mild_steel": (
        (0.5, 0.25, 0.33, 0.30),
        (1.0, 0.31, 0.40, 0.36),
        (2.0, 0.38, 0.44, 0.41),
        (4.0, 0.43, 0.47, 0.45),
        (float("inf"), 0.46, 0.50, 0.48),
    ),
    "stainless": (
        (0.5, 0.28, 0.36, 0.33),
        (1.0, 0.34, 0.42, 0.38),
        (2.0, 0.40, 0.46, 0.43),
        (4.0, 0.44, 0.48, 0.46),
        (float("inf"), 0.47, 0.50, 0.49),
    ),
    "aluminum": (
        (0.5, 0.24, 0.32, 0.28),
        (1.0, 0.30, 0.38, 0.34),
        (2.0, 0.35, 0.42, 0.39),
        (4.0, 0.41, 0.46, 0.43),
        (float("inf"), 0.45, 0.49, 0.47),
    ),
    "copper_brass": (
        (0.5, 0.25, 0.33, 0.29),
        (1.0, 0.31, 0.39, 0.35),
        (2.0, 0.36, 0.43, 0.40),
        (4.0, 0.42, 0.47, 0.44),
        (float("inf"), 0.46, 0.49, 0.48),
    ),
}


def _resolve_material_profile(material: str) -> tuple[str, str]:
    raw = str(material or "").strip()
    upper = raw.upper()
    if any(k in upper for k in ("不锈钢", "SUS", "304", "316", "201")):
        return (raw if raw in REFERENCE_MATERIALS else "304不锈钢"), "stainless"
    if any(k in upper for k in ("铝", "AL", "5052", "6061")):
        return (raw if raw in REFERENCE_MATERIALS else "5052/6061铝合金"), "aluminum"
    if any(k in upper for k in ("铜", "BRASS", "COPPER")):
        return (raw if raw in REFERENCE_MATERIALS else "黄铜/紫铜"), "copper_brass"
    if "SPCC" in upper or "冷轧" in raw or "冷板" in raw:
        return "冷轧钢板 (SPCC)", "mild_steel"
    return (raw if raw in REFERENCE_MATERIALS else "碳钢板 (Q235B)"), "mild_steel"


def _recommended_v_die(thickness_mm: float, family: str) -> float:
    if thickness_mm <= 1.5:
        ratio = 8.0 if family == "stainless" else 6.0
    elif thickness_mm <= 4.0:
        ratio = 8.0
    elif thickness_mm <= 8.0:
        ratio = 10.0 if family == "stainless" else 8.0
    else:
        ratio = 10.0
    target = max(6.0, thickness_mm * ratio)
    return min(_STANDARD_V_DIES_MM, key=lambda v: abs(v - target))


def _lookup_k_band(family: str, r_over_t: float, bend_method: str) -> tuple[float, float, float]:
    bands = _AIR_BEND_BANDS[family]
    k_min, k_max, k_typ = bands[-1][1:]
    for limit, b_min, b_max, b_typ in bands:
        if r_over_t < limit:
            k_min, k_max, k_typ = b_min, b_max, b_typ
            break
    if bend_method == "bottoming":
        # 压底折弯中性层略微外移
        k_min = min(0.50, round(k_min + 0.02, 3))
        k_max = min(0.50, round(k_max + 0.02, 3))
        k_typ = min(0.50, round(k_typ + 0.02, 3))
    elif bend_method == "coining":
        k_min = max(0.20, round(k_min - 0.02, 3))
        k_max = max(0.25, round(k_max - 0.02, 3))
        k_typ = max(0.22, round(k_typ - 0.02, 3))
    return k_min, k_max, k_typ


def recommend_bend_parameters(
    thickness_mm: float,
    *,
    material: str = "碳钢板 (Q235B)",
    radius_mm: float | None = None,
    angle_degrees: float = 90.0,
    v_die_mm: float | None = None,
    bend_method: str = "air_bending",
) -> dict[str, Any]:
    """按板厚、材质、下模 V 口与内 R 给出工程手册参考区间与建议规则草稿（绝不自动确认）。"""

    if type(thickness_mm) not in (int, float) or not math.isfinite(thickness_mm) or thickness_mm <= 0:
        raise ValueError("板厚 thickness_mm 必须为大于 0 的有限数值。")
    if type(angle_degrees) not in (int, float) or not math.isfinite(angle_degrees) or not (0.0 < angle_degrees < 180.0):
        raise ValueError("折弯角度 angle_degrees 必须在 (0°, 180°) 之间。")
    if radius_mm is not None and (
        type(radius_mm) not in (int, float) or not math.isfinite(radius_mm) or radius_mm <= 0
    ):
        raise ValueError("折弯内半径 radius_mm 必须为大于 0 的有限数值。")
    if v_die_mm is not None and (
        type(v_die_mm) not in (int, float) or not math.isfinite(v_die_mm) or v_die_mm <= 0
    ):
        raise ValueError("下模 V 口 v_die_mm 必须为大于 0 的有限数值。")
    method = str(bend_method or "air_bending").strip().lower()
    if method not in {"air_bending", "bottoming", "coining"}:
        raise ValueError("bend_method 仅支持 air_bending / bottoming / coining。")

    t_mm = float(thickness_mm)
    ang = float(angle_degrees)
    canonical_mat, family = _resolve_material_profile(material)
    rec_v = _recommended_v_die(t_mm, family)
    used_v = float(v_die_mm) if v_die_mm is not None else rec_v

    # 空弯自然内 R ≈ 0.16V（不锈钢因屈服高约 0.18V）
    r_coeff = 0.18 if family == "stainless" else 0.16
    natural_r = round(max(0.5, used_v * r_coeff), 2)
    eff_r = float(radius_mm) if radius_mm is not None else natural_r
    r_over_t = eff_r / t_mm

    k_min, k_max, k_typ = _lookup_k_band(family, r_over_t, method)
    result = compute_bend_allowance(t_mm, eff_r, ang, k_typ)

    warnings: list[str] = []
    if used_v < 5.0 * t_mm:
        warnings.append(f"下模 V 口 ({used_v:g} mm) 小于 5×t，折弯吨位偏高且易压伤表面，建议 V≥{rec_v:g} mm。")
    if family == "aluminum" and eff_r < 0.8 * t_mm:
        warnings.append("铝合金（尤其 6061-T6）折弯内R小于 0.8×t 时外侧易开裂，建议加大上模R或改用 5052。")
    elif t_mm >= 4.0 and eff_r < 0.5 * t_mm:
        warnings.append(f"厚板 {t_mm:g}mm 配较小内R ({eff_r:g}mm) 实际空弯常接近自然内R≈{natural_r:g}mm，请以实测展开为准。")
    if not math.isclose(ang, 90.0, rel_tol=0.0, abs_tol=0.05):
        warnings.append(f"非 90° 折弯角（{ang:g}°）回弹量与 90° 存在差异，建议首件试折复测。")

    method_cn = {"air_bending": "自由空弯", "bottoming": "压底折弯", "coining": "压印折弯"}[method]
    basis_note = (
        f"工程参考值（{canonical_mat} · {method_cn} · V={used_v:g}mm · R/t={r_over_t:.2f} · "
        f"参考K区间 {k_min:.2f}~{k_max:.2f}，典型 {k_typ:.2f}）；须按本厂折弯模具核对或首件试折确认。"
    )
    rule_id = f"ref-t{t_mm:g}-r{eff_r:g}-a{ang:g}".replace(".", "p")
    suggested_rule = {
        "id": rule_id,
        "material": canonical_mat,
        "process": f"参考工艺-R{eff_r:g}-{ang:g}度-每弯扣除",
        "thickness_mm": round(t_mm, 4),
        "radius_mm": round(eff_r, 4),
        "angle_degrees": round(ang, 3),
        "deduction_mm": round(result.bend_deduction_mm, 2),
        "direction": "both",
        "position": "centerline",
        "per_bend": True,
        "source": f"行业参考推荐（{canonical_mat} / V{used_v:g} / K≈{k_typ:.2f}，待车间试折确认）",
        "confirmed": False,
        "ba_crosscheck_mm": round(result.bend_allowance_mm, 3),
        "k_crosscheck_approx": round(k_typ, 3),
    }

    return {
        "material": canonical_mat,
        "thickness_mm": round(t_mm, 4),
        "radius_mm": round(eff_r, 4),
        "angle_degrees": round(ang, 3),
        "v_die_mm": round(used_v, 3),
        "recommended_v_die_mm": round(rec_v, 3),
        "natural_radius_mm": natural_r,
        "r_over_t": round(r_over_t, 3),
        "k_min": round(k_min, 4),
        "k_max": round(k_max, 4),
        "k_typical": round(k_typ, 4),
        "bend_deduction_mm": round(result.bend_deduction_mm, 3),
        "bend_allowance_mm": round(result.bend_allowance_mm, 3),
        "outside_setback_mm": round(result.outside_setback_mm, 3),
        "deduction_factor": round(result.deduction_factor, 3),
        "basis_note": basis_note,
        "warnings": warnings,
        "reference_only": True,
        "confirmed": False,
        "production_approved": False,
        "suggested_rule": suggested_rule,
    }


def list_reference_presets(
    *,
    material: str = "碳钢板 (Q235B)",
    thicknesses: tuple[float, ...] | list[float] = (1.0, 1.2, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0),
    radius_mm: float = 1.0,
    angle_degrees: float = 90.0,
) -> list[dict[str, Any]]:
    """批量生成常用板厚的行业参考草稿规则（每条强制 confirmed=False，供操作员逐条核对确认）。"""

    presets: list[dict[str, Any]] = []
    for t_val in thicknesses:
        rec = recommend_bend_parameters(
            float(t_val),
            material=material,
            radius_mm=radius_mm,
            angle_degrees=angle_degrees,
        )
        rule = dict(rec["suggested_rule"])
        rule["confirmed"] = False
        presets.append(rule)
    return presets
