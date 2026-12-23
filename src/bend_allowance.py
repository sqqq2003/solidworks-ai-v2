from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal


# SolidWorks swBendAllowanceTypes_e
SW_BEND_ALLOWANCE_BEND_TABLE = 1
SW_BEND_ALLOWANCE_K_FACTOR = 2
SW_BEND_ALLOWANCE_DIRECT = 3
SW_BEND_ALLOWANCE_DEDUCTION = 4

BendMode = Literal["k_factor", "bend_deduction", "bend_allowance"]

# 注意：这里故意没有任何材料通用 K 因子表。
# K 因子不是常量：每单的材料、板厚、下模 V 口、内半径、工艺都不同，
# K 必须由该单的实测展开数反推或工艺表显式给出。缺 K 时调用方必须
# 走 pending_confirmation，绝不许用通用值顶替（2026-10-24 用户纠正；
# 本模块此前自带的通用材料 K 因子表已删除）。


@dataclass(frozen=True)
class BendAllowanceResult:
    """一次折弯的补偿 / 扣除结果（单位 mm，角度为折弯角）。"""

    thickness_mm: float
    radius_mm: float
    angle_degrees: float
    k_factor: float
    bend_allowance_mm: float
    bend_deduction_mm: float
    outside_setback_mm: float
    # 90° 时常说的「扣除倍数」≈ BD / T
    deduction_factor: float

    @property
    def angle_radians(self) -> float:
        return math.radians(self.angle_degrees)


@dataclass(frozen=True)
class BendAllowanceSpec:
    """写入 SolidWorks CustomBendAllowance 的规格。

    k_factor 无默认值：构造时必须显式传入每单的 K，不传即报 TypeError。
    material_name 仅是显示标签，永不用于推导 K（通用材料 K 表已删除）。
    """

    mode: BendMode
    k_factor: float
    bend_deduction_mm: float | None = None
    bend_allowance_mm: float | None = None
    material_name: str = "软钢/冷轧"

    @property
    def sw_type(self) -> int:
        if self.mode == "k_factor":
            return SW_BEND_ALLOWANCE_K_FACTOR
        if self.mode == "bend_deduction":
            return SW_BEND_ALLOWANCE_DEDUCTION
        return SW_BEND_ALLOWANCE_DIRECT


def _validate_inputs(
    thickness_mm: float,
    radius_mm: float,
    angle_degrees: float,
    k_factor: float | None = None,
) -> None:
    # k_factor=None 表示本次校验不涉及 K（如 OSSB 只用 t/R/角度），而不是用某个
    # 占位数充数：之前这里传过 0.5 做占位，已改为显式的 None。
    if not math.isfinite(thickness_mm) or thickness_mm <= 0:
        raise ValueError("板厚必须大于 0。")
    if not math.isfinite(radius_mm) or radius_mm < 0:
        raise ValueError("折弯内半径不能为负。")
    if not math.isfinite(angle_degrees) or not 0 < angle_degrees < 180:
        raise ValueError("折弯角度必须在 0°~180° 之间（不含端点）。")
    if k_factor is not None and (not math.isfinite(k_factor) or not 0.0 <= k_factor <= 1.0):
        raise ValueError("K 因子必须在 0~1 之间。")


def bend_allowance_mm(
    thickness_mm: float,
    radius_mm: float,
    angle_degrees: float,
    k_factor: float,
) -> float:
    """折弯补偿 BA = θ(R + K·T)，θ 为弧度。

    展开料长（两外缘直角边量到尖角）常用：L = Leg1 + Leg2 − BD，
    其中 BD 由 ``bend_deduction_mm`` 给出；等价于在折弯区用 BA 代替两段尖角直线。
    """

    _validate_inputs(thickness_mm, radius_mm, angle_degrees, k_factor)
    return math.radians(angle_degrees) * (radius_mm + k_factor * thickness_mm)


def outside_setback_mm(
    thickness_mm: float,
    radius_mm: float,
    angle_degrees: float,
) -> float:
    """外侧回退 OSSB = (R + T)·tan(θ/2)。"""

    _validate_inputs(thickness_mm, radius_mm, angle_degrees)
    half = math.radians(angle_degrees) / 2.0
    return (radius_mm + thickness_mm) * math.tan(half)


def bend_deduction_mm(
    thickness_mm: float,
    radius_mm: float,
    angle_degrees: float,
    k_factor: float,
) -> float:
    """折弯扣除 BD = 2·OSSB − BA。

    展开长：``flat = leg1 + leg2 - BD``（leg 量到模具尖角 / 外模线交点）。
    """

    ba = bend_allowance_mm(thickness_mm, radius_mm, angle_degrees, k_factor)
    ossb = outside_setback_mm(thickness_mm, radius_mm, angle_degrees)
    return 2.0 * ossb - ba


def compute_bend_allowance(
    thickness_mm: float,
    radius_mm: float,
    angle_degrees: float,
    k_factor: float,
) -> BendAllowanceResult:
    """由板厚、内半径、折弯角、K 因子算出 BA / BD / OSSB。"""

    _validate_inputs(thickness_mm, radius_mm, angle_degrees, k_factor)
    ba = bend_allowance_mm(thickness_mm, radius_mm, angle_degrees, k_factor)
    ossb = outside_setback_mm(thickness_mm, radius_mm, angle_degrees)
    bd = 2.0 * ossb - ba
    factor = bd / thickness_mm if thickness_mm > 1e-12 else 0.0
    return BendAllowanceResult(
        thickness_mm=thickness_mm,
        radius_mm=radius_mm,
        angle_degrees=angle_degrees,
        k_factor=k_factor,
        bend_allowance_mm=ba,
        bend_deduction_mm=bd,
        outside_setback_mm=ossb,
        deduction_factor=factor,
    )


def k_factor_from_bend_deduction(
    thickness_mm: float,
    radius_mm: float,
    angle_degrees: float,
    bend_deduction: float,
) -> float:
    """由已知折弯扣除反推 K 因子（车间扣数表 → K）。"""

    _validate_inputs(thickness_mm, radius_mm, angle_degrees)
    if not math.isfinite(bend_deduction):
        raise ValueError("折弯扣除必须是有限数值。")
    theta = math.radians(angle_degrees)
    if abs(theta) <= 1e-12:
        raise ValueError("折弯角度过小，无法反推 K 因子。")
    ossb = outside_setback_mm(thickness_mm, radius_mm, angle_degrees)
    # BD = 2·OSSB − θ(R + K·T)  ⇒  K = ((2·OSSB − BD)/θ − R) / T
    ba = 2.0 * ossb - bend_deduction
    k_factor = (ba / theta - radius_mm) / thickness_mm
    if not math.isfinite(k_factor):
        raise ValueError("无法由该折弯扣除反推 K 因子。")
    return k_factor


def flat_length_mm(leg1_mm: float, leg2_mm: float, deduction_mm: float) -> float:
    """两直角边（量到尖角）的展开长：L = Leg1 + Leg2 − BD。"""

    if not math.isfinite(leg1_mm) or leg1_mm < 0:
        raise ValueError("边长 1 无效。")
    if not math.isfinite(leg2_mm) or leg2_mm < 0:
        raise ValueError("边长 2 无效。")
    if not math.isfinite(deduction_mm):
        raise ValueError("折弯扣除无效。")
    return leg1_mm + leg2_mm - deduction_mm


def resolve_bend_allowance_spec(
    *,
    thickness_mm: float,
    radius_mm: float,
    angle_degrees: float,
    mode: BendMode,
    k_factor: float,
    bend_deduction_mm: float | None = None,
    bend_allowance_mm_value: float | None = None,
    material_name: str = "软钢/冷轧",
) -> tuple[BendAllowanceSpec, BendAllowanceResult]:
    """根据界面模式得到写入 SolidWorks 的规格，以及完整计算结果（便于预览）。"""

    computed = compute_bend_allowance(
        thickness_mm, radius_mm, angle_degrees, k_factor
    )
    if mode == "k_factor":
        spec = BendAllowanceSpec(
            mode="k_factor",
            k_factor=k_factor,
            bend_deduction_mm=computed.bend_deduction_mm,
            bend_allowance_mm=computed.bend_allowance_mm,
            material_name=material_name,
        )
        return spec, computed

    if mode == "bend_deduction":
        deduction = (
            computed.bend_deduction_mm
            if bend_deduction_mm is None
            else float(bend_deduction_mm)
        )
        if not math.isfinite(deduction):
            raise ValueError("折弯扣除必须是有限数值。")
        # 用用户扣数反推等效 K，刷新预览数字。
        try:
            derived_k = k_factor_from_bend_deduction(
                thickness_mm, radius_mm, angle_degrees, deduction
            )
        except ValueError:
            derived_k = k_factor
        preview = BendAllowanceResult(
            thickness_mm=thickness_mm,
            radius_mm=radius_mm,
            angle_degrees=angle_degrees,
            k_factor=derived_k,
            bend_allowance_mm=2.0
            * outside_setback_mm(thickness_mm, radius_mm, angle_degrees)
            - deduction,
            bend_deduction_mm=deduction,
            outside_setback_mm=outside_setback_mm(
                thickness_mm, radius_mm, angle_degrees
            ),
            deduction_factor=deduction / thickness_mm if thickness_mm else 0.0,
        )
        spec = BendAllowanceSpec(
            mode="bend_deduction",
            k_factor=derived_k,
            bend_deduction_mm=deduction,
            bend_allowance_mm=preview.bend_allowance_mm,
            material_name=material_name,
        )
        return spec, preview

    allowance = (
        computed.bend_allowance_mm
        if bend_allowance_mm_value is None
        else float(bend_allowance_mm_value)
    )
    if not math.isfinite(allowance) or allowance < 0:
        raise ValueError("折弯补偿必须是非负有限数值。")
    ossb = outside_setback_mm(thickness_mm, radius_mm, angle_degrees)
    deduction = 2.0 * ossb - allowance
    preview = BendAllowanceResult(
        thickness_mm=thickness_mm,
        radius_mm=radius_mm,
        angle_degrees=angle_degrees,
        k_factor=k_factor,
        bend_allowance_mm=allowance,
        bend_deduction_mm=deduction,
        outside_setback_mm=ossb,
        deduction_factor=deduction / thickness_mm if thickness_mm else 0.0,
    )
    spec = BendAllowanceSpec(
        mode="bend_allowance",
        k_factor=k_factor,
        bend_deduction_mm=deduction,
        bend_allowance_mm=allowance,
        material_name=material_name,
    )
    return spec, preview


def format_bend_summary(result: BendAllowanceResult) -> str:
    """界面上一行摘要。"""

    return (
        f"BD {result.bend_deduction_mm:.2f} mm（{result.deduction_factor:.2f}×t）"
        f"  BA {result.bend_allowance_mm:.2f}  K {result.k_factor:.2f}"
    )


def resolve_fixed_bend_deduction(*,thickness_mm,radius_mm,angle_degrees,deduction_mm,material_name):
    """Explicit per-bend factory deduction; derived K is informational only.

    Native writes must use Type=4 and BendDeduction, never replace this value
    with a guessed K or subtract it again from an existing DXF blank outline.
    """
    for name,value in (('thickness',thickness_mm),('radius',radius_mm),('angle',angle_degrees),('deduction',deduction_mm)):
        if type(value) not in (int,float) or not math.isfinite(value):raise ValueError(name+' must be finite numeric')
    _validate_inputs(thickness_mm,radius_mm,angle_degrees)
    if deduction_mm<0:raise ValueError('fixed deduction must be nonnegative')
    if not isinstance(material_name,str) or not material_name.strip():raise ValueError('material source required')
    setback=outside_setback_mm(thickness_mm,radius_mm,angle_degrees)
    allowance=2*setback-deduction_mm
    if allowance<=0:raise ValueError('deduction leaves no positive bend allowance; verify radius/angle/dimension basis')
    derived=k_factor_from_bend_deduction(thickness_mm,radius_mm,angle_degrees,deduction_mm)
    spec=BendAllowanceSpec(mode='bend_deduction',k_factor=derived,bend_deduction_mm=float(deduction_mm),
                           bend_allowance_mm=allowance,material_name=material_name.strip())
    preview=BendAllowanceResult(thickness_mm,radius_mm,angle_degrees,derived,allowance,float(deduction_mm),setback,deduction_mm/thickness_mm)
    return spec,preview


def k_factor_from_bend_allowance(
    thickness_mm: float,
    radius_mm: float,
    angle_degrees: float,
    bend_allowance: float,
) -> float:
    """由已知折弯补偿 BA 反推等效 K 因子：BA = θ(R + K·T) ⇒ K = (BA/θ − R) / T。"""

    for name, value in (
        ("thickness", thickness_mm),
        ("radius", radius_mm),
        ("angle", angle_degrees),
        ("bend_allowance", bend_allowance),
    ):
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f"{name} 必须是有限数值。")
    _validate_inputs(thickness_mm, radius_mm, angle_degrees)
    if bend_allowance < 0:
        raise ValueError("折弯补偿 BA 不能为负数。")
    theta = math.radians(angle_degrees)
    if abs(theta) <= 1e-12:
        raise ValueError("折弯角度过小，无法反推 K 因子。")
    k_val = (float(bend_allowance) / theta - float(radius_mm)) / float(thickness_mm)
    if not math.isfinite(k_val):
        raise ValueError("无法由该折弯补偿反推 K 因子。")
    return k_val


def resolve_fixed_bend_allowance(
    *,
    thickness_mm: float,
    radius_mm: float,
    angle_degrees: float,
    allowance_mm: float,
    material_name: str = "本厂折弯补偿",
) -> tuple[BendAllowanceSpec, BendAllowanceResult]:
    """显式每弯折弯补偿 BA（SolidWorks Type=3）；反推等效 K 仅作预览展示。"""

    for name, value in (
        ("thickness", thickness_mm),
        ("radius", radius_mm),
        ("angle", angle_degrees),
        ("allowance", allowance_mm),
    ):
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(name + " must be finite numeric")
    _validate_inputs(thickness_mm, radius_mm, angle_degrees)
    if allowance_mm <= 0:
        raise ValueError("fixed bend allowance must be positive")
    if not isinstance(material_name, str) or not material_name.strip():
        raise ValueError("material source required")
    setback = outside_setback_mm(thickness_mm, radius_mm, angle_degrees)
    deduction = 2.0 * setback - float(allowance_mm)
    derived = k_factor_from_bend_allowance(
        thickness_mm, radius_mm, angle_degrees, float(allowance_mm)
    )
    spec = BendAllowanceSpec(
        mode="bend_allowance",
        k_factor=derived,
        bend_deduction_mm=deduction,
        bend_allowance_mm=float(allowance_mm),
        material_name=material_name.strip(),
    )
    preview = BendAllowanceResult(
        thickness_mm=float(thickness_mm),
        radius_mm=float(radius_mm),
        angle_degrees=float(angle_degrees),
        k_factor=derived,
        bend_allowance_mm=float(allowance_mm),
        bend_deduction_mm=deduction,
        outside_setback_mm=setback,
        deduction_factor=deduction / float(thickness_mm),
    )
    return spec, preview


def convert_bend_parameters(
    *,
    thickness_mm: float,
    radius_mm: float,
    angle_degrees: float,
    k_factor: float | None = None,
    bend_deduction_mm: float | None = None,
    bend_allowance_mm: float | None = None,
    deduction_factor: float | None = None,
) -> dict[str, object]:
    """四选一双向精确互算：K ↔ BD ↔ BA ↔ 扣除倍数 (BD/T)，并给出物理合理性告警。"""

    for name, value in (
        ("thickness_mm", thickness_mm),
        ("radius_mm", radius_mm),
        ("angle_degrees", angle_degrees),
    ):
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f"{name} 必须是有限数值。")
    _validate_inputs(thickness_mm, radius_mm, angle_degrees)
    t_mm = float(thickness_mm)
    r_mm = float(radius_mm)
    ang = float(angle_degrees)

    supplied = [
        (mode_name, raw_val)
        for mode_name, raw_val in (
            ("k_factor", k_factor),
            ("bend_deduction", bend_deduction_mm),
            ("bend_allowance", bend_allowance_mm),
            ("deduction_factor", deduction_factor),
        )
        if raw_val is not None
    ]
    if len(supplied) != 1:
        raise ValueError("k_factor / bend_deduction_mm / bend_allowance_mm / deduction_factor 必须且只能传入其中一项。")
    input_mode, raw_val = supplied[0]
    if type(raw_val) not in (int, float) or not math.isfinite(raw_val):
        raise ValueError(f"{input_mode} 必须是有限数值。")
    val = float(raw_val)

    ossb = outside_setback_mm(t_mm, r_mm, ang)
    theta = math.radians(ang)
    if input_mode == "k_factor":
        _validate_inputs(t_mm, r_mm, ang, val)
        k_val = val
        ba_val = theta * (r_mm + k_val * t_mm)
        bd_val = 2.0 * ossb - ba_val
        df_val = bd_val / t_mm
    elif input_mode == "bend_deduction":
        bd_val = val
        ba_val = 2.0 * ossb - bd_val
        k_val = (ba_val / theta - r_mm) / t_mm
        df_val = bd_val / t_mm
    elif input_mode == "bend_allowance":
        ba_val = val
        bd_val = 2.0 * ossb - ba_val
        k_val = (ba_val / theta - r_mm) / t_mm
        df_val = bd_val / t_mm
    else:
        df_val = val
        bd_val = df_val * t_mm
        ba_val = 2.0 * ossb - bd_val
        k_val = (ba_val / theta - r_mm) / t_mm

    warnings: list[str] = []
    if ba_val <= 0:
        warnings.append(f"折弯补偿 BA={ba_val:.3f} mm <= 0，物理上不成立，请复核扣除量、内R与角度。")
    if bd_val < 0:
        warnings.append(f"折弯扣除 BD={bd_val:.3f} mm 为负值，请确认是否按外尖角尺寸计算。")
    if not (0.0 <= k_val <= 1.0):
        warnings.append(f"反推等效 K={k_val:.4f} 超出常规中性层区间 [0, 1]，建议以车间试折为准。")
    if r_mm > 0 and (r_mm / t_mm) < 0.2:
        warnings.append(f"内R/板厚={r_mm / t_mm:.2f} 偏小（<0.2），请注意折弯裂纹与实测回弹偏差。")

    return {
        "thickness_mm": round(t_mm, 4),
        "radius_mm": round(r_mm, 4),
        "angle_degrees": round(ang, 3),
        "k_factor": round(k_val, 4),
        "bend_deduction_mm": round(bd_val, 4),
        "bend_allowance_mm": round(ba_val, 4),
        "outside_setback_mm": round(ossb, 4),
        "deduction_factor": round(df_val, 4),
        "input_mode": input_mode,
        "physical_warnings": warnings,
    }


def convert_90deg_rule_to_angle(
    *,
    thickness_mm: float,
    radius_mm: float,
    bd_90_mm: float,
    target_angle_degrees: float,
) -> dict[str, object]:
    """由已确认的 90° 每弯扣除反推中性层等效 K90，再按几何公式换算至目标折弯角（仅参考，须确认）。"""

    for name, value in (
        ("thickness_mm", thickness_mm),
        ("radius_mm", radius_mm),
        ("bd_90_mm", bd_90_mm),
        ("target_angle_degrees", target_angle_degrees),
    ):
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f"{name} 必须是有限数值。")
    _validate_inputs(thickness_mm, radius_mm, target_angle_degrees)
    if bd_90_mm < 0:
        raise ValueError("90° 基准折弯扣除不能为负数。")

    t_mm = float(thickness_mm)
    r_mm = float(radius_mm)
    bd90 = float(bd_90_mm)
    ang = float(target_angle_degrees)

    ossb_90 = outside_setback_mm(t_mm, r_mm, 90.0)
    ba_90 = 2.0 * ossb_90 - bd90
    if ba_90 <= 0:
        raise ValueError("90° 基准扣除量使折弯补偿 BA <= 0，无法换算非 90° 角度。")
    derived_k_90 = k_factor_from_bend_deduction(t_mm, r_mm, 90.0, bd90)

    ossb = outside_setback_mm(t_mm, r_mm, ang)
    ba = math.radians(ang) * (r_mm + derived_k_90 * t_mm)
    bd = 2.0 * ossb - ba
    df = bd / t_mm

    warnings: list[str] = []
    if not (0.0 <= derived_k_90 <= 1.0):
        warnings.append(f"90° 基准反推等效 K={derived_k_90:.4f} 超出 [0, 1]，换算结果偏差可能较大。")
    if ba <= 0:
        warnings.append(f"目标角 {ang:g}° 下 BA={ba:.3f} mm <= 0，请核对角度与内R。")
    if ang < 30.0 or ang > 150.0:
        warnings.append(f"目标折弯角 {ang:g}° 属于大/小角度折弯，模具回弹与实际内R变化明显，务必车间试折确认。")

    return {
        "thickness_mm": round(t_mm, 4),
        "radius_mm": round(r_mm, 4),
        "bd_90_mm": round(bd90, 4),
        "target_angle_degrees": round(ang, 3),
        "derived_k_90": round(derived_k_90, 4),
        "bend_deduction_mm": round(bd, 4),
        "bend_allowance_mm": round(ba, 4),
        "outside_setback_mm": round(ossb, 4),
        "deduction_factor": round(df, 4),
        "warnings": warnings,
        "reference_only": True,
        "confirmed": False,
        "production_approved": False,
        "note": (
            f"由 90° 基准 BD={bd90:g}mm 反推等效 K90={derived_k_90:.3f} 换算至 {ang:g}° 折弯角"
            "（参考推荐值，须经车间试折或工艺确认后方可用于生产）。"
        ),
    }
