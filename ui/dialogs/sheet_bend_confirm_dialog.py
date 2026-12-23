# -*- coding: utf-8 -*-
"""钣金折弯工艺参数待确认引导弹窗（Apple macOS Sheet × Liquid Glass 风格；顶层严禁导入 tkinter / PIL / COM）。

用途：
- 当批量预检发现零件因「本厂扣除表未覆盖 / 规则未确认」被拦截时，替代死胡同红叉报错；
- 清晰列出每个缺失件的精确 `(生效板厚, 板厚来源, 内R / 角度, 折弯数, 状态)`，支持就地修正图面误识别板厚；
- 双栏对称 Apple Bento 工作区：左主卡（分段胶囊切换 BD / K / BA + 焦点蓝环大号数值框 + 4 枚等宽实时 KPI 互算胶囊 + 语义风险胶囊），
  右辅卡（行业工程参考计算器，明确标注「参考值 · 请按本厂折弯模具核对」，仅在操作员主动点击时填入）；
- 操作员显式勾选确认后支持：
  1. 「写入本厂扣除表并继续」(`saved_to_shop_table`)
  2. 「仅本次显式应用并继续」(`explicit_once`)
"""

from __future__ import annotations

import math
from typing import Any, Callable, Sequence


_PARAM_MODE_CHOICES: tuple[tuple[str, str], ...] = (
    ('每弯扣除 BD (mm)', 'bend_deduction'),
    ('K 因子 (0~1)', 'k_factor'),
    ('折弯补偿 BA (mm)', 'bend_allowance'),
)
_PARAM_KEY_BY_LABEL: dict[str, str] = {lbl: key for lbl, key in _PARAM_MODE_CHOICES}
_PARAM_LABEL_BY_KEY: dict[str, str] = {key: lbl for lbl, key in _PARAM_MODE_CHOICES}

_PARAM_SEGMENTS: tuple[tuple[str, str], ...] = (
    ('每弯扣除 BD', 'bend_deduction'),
    ('K 因子', 'k_factor'),
    ('折弯补偿 BA', 'bend_allowance'),
)
_PARAM_ALIASES: dict[str, str] = {
    '每弯扣除 BD (mm)': 'bend_deduction',
    '每弯扣除 BD': 'bend_deduction',
    'bend_deduction': 'bend_deduction',
    'K 因子 (0~1)': 'k_factor',
    'K 因子': 'k_factor',
    'k_factor': 'k_factor',
    '折弯补偿 BA (mm)': 'bend_allowance',
    '折弯补偿 BA': 'bend_allowance',
    'bend_allowance': 'bend_allowance',
}
_PARAM_META: dict[str, dict[str, str]] = {
    'bend_deduction': {
        'unit': 'mm',
        'hint': '每弯扣除量 · 由实测试折或工艺表核对',
        'placeholder': '输入 BD 数值，或从右侧填入参考值',
    },
    'k_factor': {
        'unit': 'K',
        'hint': '中性层系数 · 范围 0 ~ 1',
        'placeholder': '输入 K 因子 (0~1)，或从右侧填入',
    },
    'bend_allowance': {
        'unit': 'mm',
        'hint': '中性层折弯展开弧长 · 须 > 0',
        'placeholder': '输入 BA 数值，或从右侧填入参考值',
    },
}

_VDIE_CHOICES: tuple[str, ...] = ('自动推荐', '6T', '8T', '10T', '12T')

_FALLBACK_REFERENCE_MATERIALS: tuple[str, ...] = (
    '碳钢板 (Q235B)',
    '304不锈钢',
    '5052铝合金',
    '6061铝合金',
)


def _resolve_mode_key(raw: str | None) -> str:
    text = str(raw or '').strip()
    return _PARAM_ALIASES.get(text, _PARAM_KEY_BY_LABEL.get(text, 'bend_deduction'))


def safe_reference_materials() -> tuple[str, ...]:
    """读取行业参考计算器支持的材料列表（并行开发期平滑降级）。"""
    try:
        from bend_reference_calc import REFERENCE_MATERIALS

        mats = tuple(str(m) for m in REFERENCE_MATERIALS if str(m).strip())
        if mats:
            return mats
    except Exception:
        pass
    return _FALLBACK_REFERENCE_MATERIALS


def safe_convert_bend_parameters(
    *,
    thickness_mm: float,
    radius_mm: float,
    angle_degrees: float,
    k_factor: float | None = None,
    bend_deduction_mm: float | None = None,
    bend_allowance_mm: float | None = None,
    deduction_factor: float | None = None,
) -> dict[str, Any]:
    """统一 BD ↔ K ↔ BA ↔ BD/T 双向互算（优先走后端 `convert_bend_parameters`）。"""
    try:
        from bend_allowance import convert_bend_parameters

        return convert_bend_parameters(
            thickness_mm=thickness_mm,
            radius_mm=radius_mm,
            angle_degrees=angle_degrees,
            k_factor=k_factor,
            bend_deduction_mm=bend_deduction_mm,
            bend_allowance_mm=bend_allowance_mm,
            deduction_factor=deduction_factor,
        )
    except ImportError:
        pass

    from bend_allowance import (
        compute_bend_allowance,
        k_factor_from_bend_deduction,
        outside_setback_mm,
    )

    t = float(thickness_mm)
    r = float(radius_mm)
    ang = float(angle_degrees)
    if not (math.isfinite(t) and t > 0 and math.isfinite(r) and r >= 0 and math.isfinite(ang) and 0 < ang < 180):
        raise ValueError('板厚必须 > 0、内R 必须 >= 0、折弯角必须在 (0°, 180°) 之间。')

    supplied = [
        ('k_factor', k_factor),
        ('bend_deduction', bend_deduction_mm),
        ('bend_allowance', bend_allowance_mm),
        ('deduction_factor', deduction_factor),
    ]
    active = [(name, val) for name, val in supplied if val is not None]
    if len(active) != 1:
        raise ValueError('请恰传入 K / BD / BA / BD÷T 四者之一。')

    input_mode, raw_val = active[0]
    val = float(raw_val)
    if not math.isfinite(val):
        raise ValueError('折弯参数必须为有限数值。')

    ossb = outside_setback_mm(t, r, ang)
    rad = math.radians(ang)
    warnings: list[str] = []

    if input_mode == 'k_factor':
        if not (0.0 <= val <= 1.0):
            raise ValueError('K 因子必须在 0~1 之间。')
        comp = compute_bend_allowance(t, r, ang, val)
        bd = comp.bend_deduction_mm
        ba = comp.bend_allowance_mm
        k_val = comp.k_factor
    elif input_mode in {'bend_deduction', 'deduction_factor'}:
        bd = val if input_mode == 'bend_deduction' else val * t
        ba = 2.0 * ossb - bd
        k_val = k_factor_from_bend_deduction(t, r, ang, bd)
    else:
        ba = val
        bd = 2.0 * ossb - ba
        k_val = (ba / rad - r) / t

    if bd < 0:
        warnings.append(f'每弯扣除 BD={bd:.3f} mm < 0，请核对内R/角度是否合理。')
    if ba <= 0:
        warnings.append(f'折弯补偿 BA={ba:.3f} mm <= 0，物理上不成立，请复核扣除值。')
    if not (0.0 <= k_val <= 1.0):
        warnings.append(f'等效 K={k_val:.3f} 超出常规中性层范围 [0, 1]，请复核参数。')
    if r > 0 and (r / t) < 0.2:
        warnings.append(f'内R/板厚={r / t:.2f} 偏小（<0.2），请注意折弯裂纹与实测回弹偏差。')

    return {
        'thickness_mm': round(t, 4),
        'radius_mm': round(r, 4),
        'angle_degrees': round(ang, 4),
        'k_factor': round(k_val, 4),
        'bend_deduction_mm': round(bd, 4),
        'bend_allowance_mm': round(ba, 4),
        'outside_setback_mm': round(ossb, 4),
        'deduction_factor': round(bd / t, 4),
        'input_mode': input_mode,
        'physical_warnings': warnings,
    }


def safe_recommend_bend_parameters(
    thickness_mm: float,
    *,
    material: str = '碳钢板 (Q235B)',
    radius_mm: float | None = None,
    angle_degrees: float = 90.0,
    v_die_mm: float | None = None,
) -> dict[str, Any]:
    """调用行业工程参考计算器（强制 reference_only=True, confirmed=False）。"""
    try:
        from bend_reference_calc import recommend_bend_parameters

        return recommend_bend_parameters(
            thickness_mm,
            material=material,
            radius_mm=radius_mm,
            angle_degrees=angle_degrees,
            v_die_mm=v_die_mm,
        )
    except Exception:
        pass

    # 若后端独立模块尚未就绪时的只读参考降级（显式标注参考估算，绝不自动套用）
    t = float(thickness_mm)
    rec_v = round(t * (6.0 if t <= 2.0 else (8.0 if t <= 6.0 else 10.0)), 1)
    v_used = float(v_die_mm) if (v_die_mm is not None and v_die_mm > 0) else rec_v
    nat_r = round(0.16 * v_used, 2)
    r_used = float(radius_mm) if (radius_mm is not None and radius_mm > 0) else nat_r
    ratio = r_used / t
    if '铝' in material:
        k_lo, k_hi = (0.32, 0.40) if ratio < 1.0 else (0.38, 0.45)
    elif '不锈钢' in material or '304' in material:
        k_lo, k_hi = (0.35, 0.42) if ratio < 1.0 else (0.40, 0.46)
    else:
        k_lo, k_hi = (0.28, 0.36) if ratio < 1.0 else (0.36, 0.44)
    k_typ = round((k_lo + k_hi) / 2.0, 3)
    conv = safe_convert_bend_parameters(
        thickness_mm=t,
        radius_mm=r_used,
        angle_degrees=angle_degrees,
        k_factor=k_typ,
    )
    rid = f"ref_t{t:g}_r{r_used:g}_a{float(angle_degrees):g}".replace('.', 'p')
    return {
        'material': material,
        'thickness_mm': t,
        'radius_mm': r_used,
        'angle_degrees': float(angle_degrees),
        'v_die_mm': v_used,
        'recommended_v_die_mm': rec_v,
        'natural_radius_mm': nat_r,
        'r_over_t': round(ratio, 3),
        'k_min': k_lo,
        'k_max': k_hi,
        'k_typical': k_typ,
        'bend_deduction_mm': conv['bend_deduction_mm'],
        'bend_allowance_mm': conv['bend_allowance_mm'],
        'outside_setback_mm': conv['outside_setback_mm'],
        'deduction_factor': conv['deduction_factor'],
        'basis_note': f'按 {material}、V{v_used:g} 空弯与 R/t={ratio:.2f} 估算（行业参考区间，非实测值）',
        'warnings': list(conv.get('physical_warnings') or ()),
        'reference_only': True,
        'confirmed': False,
        'production_approved': False,
        'suggested_rule': {
            'id': rid,
            'material': material,
            'process': f'参考工艺-R{r_used:g}-{float(angle_degrees):g}度-每弯扣除',
            'thickness_mm': t,
            'radius_mm': r_used,
            'angle_degrees': float(angle_degrees),
            'deduction_mm': round(conv['bend_deduction_mm'], 2),
            'direction': 'both',
            'position': 'centerline',
            'per_bend': True,
            'source': f'行业参考估算 ({material}, V{v_used:g}，待车间试折确认)',
            'confirmed': False,
        },
    }


def _infer_thickness_origin(row: dict[str, Any]) -> str:
    origin = str(row.get('thickness_origin') or '').strip()
    src = str(row.get('thickness_source') or '').strip()
    if origin == 'explicit_part_override' or src == 'explicit_part_override':
        return '本件指定'
    if origin == 'explicit_operator_default' or src == 'explicit_operator_default':
        return '底部默认'
    if origin == 'drawing_note':
        return f'图面识别: {src}' if src else '图面识别'
    if origin:
        if src and src not in origin and src not in {'explicit_part_override', 'explicit_operator_default'}:
            return f'{origin}: {src}'
        return origin
    if src:
        return f'图面识别: {src}'
    return '底部默认'


def _format_rule_status_label(row: dict[str, Any], *, overridden: bool = False) -> str:
    if overridden:
        return '● 已改写 · 待重检'
    status = str(row.get('rule_status') or '').strip()
    if status == 'unconfirmed_rule':
        return '● 规则待确认'
    if status == 'ambiguous_rules':
        return '● 规则冲突'
    return '● 未命中扣除表'


def format_sheet_bend_error(exc: Exception | str) -> str:
    """将底层折弯参数异常补充为操作员易懂的中文提示（不破坏底层英文异常本身）。"""
    msg = str(exc)
    if 'deduction leaves no positive bend allowance' in msg and '2×外侧回退' not in msg:
        return (
            f'{msg}\n\n'
            '原因说明：折弯扣除量 (BD) 大于等于 2×外侧回退 (2×OSSB)，导致折弯补偿 BA ≤ 0。'
            '请核对各件实际板厚、内R、折弯角度与每弯扣除值；多板厚图纸请按板厚分别确认，切勿将厚板扣除值套用到薄板零件。'
        )
    return msg


def is_bend_rule_pending_row(row: dict[str, Any]) -> bool:
    """判断 `batch_process_plan` 的待确认行是否属于折弯规则未覆盖/未确认问题。"""
    if not isinstance(row, dict) or row.get('status') == 'ready':
        return False
    rule_status = str(row.get('rule_status') or '').strip()
    if rule_status in {'missing_rule', 'unconfirmed_rule', 'ambiguous_rules'}:
        return True
    err = str(row.get('error') or '')
    return ('扣除表' in err) or ('本厂' in err and '折弯' in err) or ('不能套用 K 默认值' in err)


def extract_bend_pending_rows(
    plan_rows: Sequence[dict[str, Any]],
    *,
    candidates_by_label: dict[str, dict[str, Any]] | None = None,
    thickness_overrides: dict[str, float] | None = None,
    fallback_thickness_mm: float | None = None,
    fallback_radius_mm: float = 1.0,
    fallback_angle_degrees: float = 90.0,
    fallback_direction: str = 'normal',
) -> list[dict[str, Any]]:
    """把 `batch_process_plan` 报错行整理为弹窗展示所需的完整诊断记录。"""
    out: list[dict[str, Any]] = []
    cand_map = candidates_by_label or {}
    ov_map = thickness_overrides or {}

    for row in plan_rows or ():
        if not is_bend_rule_pending_row(row):
            continue
        label = str(row.get('label') or '')
        cand = cand_map.get(label) or {}
        t_val = row.get('thickness_mm')
        t_src = str(row.get('thickness_source') or '')
        if t_val is None:
            if label in ov_map:
                t_val = float(ov_map[label])
                t_src = 'explicit_part_override'
            elif cand.get('thickness_mm') is not None:
                t_val = float(cand['thickness_mm'])
                t_src = str(cand.get('thickness_source') or '图面标注')
            elif fallback_thickness_mm is not None:
                t_val = float(fallback_thickness_mm)
                t_src = 'explicit_operator_default'
        if t_val is None:
            continue
        r_val = float(row.get('radius_mm') if row.get('radius_mm') is not None else fallback_radius_mm)
        a_val = float(row.get('angle_degrees') if row.get('angle_degrees') is not None else fallback_angle_degrees)
        b_cnt = int(row.get('bend_count') if row.get('bend_count') is not None else len(cand.get('bend_indices') or ()))
        direction = str(row.get('direction') or fallback_direction or 'normal')
        enriched = {
            'label': label,
            'profile': int(row.get('profile') or cand.get('profile') or 0),
            'part_no': str(cand.get('part_no') or label),
            'thickness_mm': float(t_val),
            'thickness_source': t_src,
            'thickness_origin': _infer_thickness_origin({
                'thickness_origin': row.get('thickness_origin'),
                'thickness_source': t_src,
            }),
            'radius_mm': r_val,
            'angle_degrees': a_val,
            'direction': direction,
            'bend_count': b_cnt,
            'rule_status': str(row.get('rule_status') or 'missing_rule'),
            'error': str(row.get('error') or '本厂扣除表未覆盖该板厚/半径/角度'),
        }
        out.append(enriched)
    return out


def group_pending_bend_specs(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """按唯一 `(板厚, 内R, 角度, 方向)` 分组，合并相同规格的缺失件。"""
    groups: dict[tuple[float, float, float, str], dict[str, Any]] = {}
    for row in rows:
        key = (
            round(float(row['thickness_mm']), 4),
            round(float(row['radius_mm']), 4),
            round(float(row['angle_degrees']), 4),
            str(row.get('direction') or 'normal'),
        )
        grp = groups.get(key)
        if grp is None:
            grp = {
                'key': key,
                'thickness_mm': float(row['thickness_mm']),
                'radius_mm': float(row['radius_mm']),
                'angle_degrees': float(row['angle_degrees']),
                'direction': str(row.get('direction') or 'normal'),
                'labels': [],
                'rule_status': str(row.get('rule_status') or 'missing_rule'),
            }
            groups[key] = grp
        grp['labels'].append(str(row['label']))
    return list(groups.values())


def _save_rule_to_shop_table(rule_dict: dict[str, Any], *, confirm: bool = True) -> dict[str, Any]:
    """调用 `factory_craft_settings.upsert_craft_bend_rule` 写入本厂扣除表（带兼容降级）。"""
    try:
        from factory_craft_settings import upsert_craft_bend_rule

        return upsert_craft_bend_rule(rule_dict, confirm=confirm)
    except ImportError:
        pass

    from factory_bend_rules import shop_bend_table_sha256
    from factory_craft_settings import load_craft_config, save_craft_config

    cfg = load_craft_config()
    rules = [dict(r) for r in (cfg.get('bend_rules') or ())]
    base_mat = rules[0].get('material', '本厂固定工艺（材料牌号待确认）') if rules else '本厂固定工艺（材料牌号待确认）'
    base_proc = rules[0].get('process', '本厂-R1-90度-每弯扣除') if rules else '本厂-R1-90度-每弯扣除'
    t_val = float(rule_dict['thickness_mm'])
    r_val = float(rule_dict['radius_mm'])
    a_val = float(rule_dict['angle_degrees'])
    bd_val = float(rule_dict['deduction_mm'])
    conv = safe_convert_bend_parameters(
        thickness_mm=t_val,
        radius_mm=r_val,
        angle_degrees=a_val,
        bend_deduction_mm=bd_val,
    )
    rid = str(rule_dict.get('id') or f"factory-t{t_val:g}-r{r_val:g}-a{a_val:g}").strip()
    clean_rule = {
        'id': rid,
        'material': str(rule_dict.get('material') or base_mat),
        'process': str(rule_dict.get('process') or base_proc),
        'thickness_mm': t_val,
        'radius_mm': r_val,
        'angle_degrees': a_val,
        'deduction_mm': round(bd_val, 4),
        'direction': str(rule_dict.get('direction') or 'both'),
        'position': 'centerline',
        'per_bend': True,
        'source': str(rule_dict.get('source') or '操作员在生成确认窗核对录入').strip(),
        'confirmed': bool(confirm),
        'ba_crosscheck_mm': round(conv['bend_allowance_mm'], 4),
        'k_crosscheck_approx': round(conv['k_factor'], 4),
    }
    replaced = False
    for idx, row in enumerate(rules):
        same_geom = (
            math.isclose(float(row['thickness_mm']), t_val, rel_tol=0.0, abs_tol=1e-4)
            and math.isclose(float(row['radius_mm']), r_val, rel_tol=0.0, abs_tol=1e-4)
            and math.isclose(float(row['angle_degrees']), a_val, rel_tol=0.0, abs_tol=1e-4)
        )
        if row.get('id') == rid or same_geom:
            clean_rule['id'] = str(row.get('id') or rid)
            rules[idx] = clean_rule
            replaced = True
            break
    if not replaced:
        rules.append(clean_rule)
    cfg['bend_rules'] = rules
    saved = save_craft_config(cfg)
    return {'rule': clean_rule, 'config': saved, 'table_sha256': shop_bend_table_sha256()}


class SheetBendConfirmDialog:
    """Apple macOS Sheet × Liquid Glass 风格「确认折弯工艺参数」弹窗控制器。"""

    def __init__(
        self,
        parent: Any,
        *,
        pending_rows: Sequence[dict[str, Any]],
        tokens: dict[str, str],
        ctx: Any = None,
        family: str = 'Microsoft YaHei UI',
        mono_family: str = 'Cascadia Mono',
        default_thickness_hint: float | None = None,
        delivery_enabled: bool = False,
        modal: bool = True,
    ) -> None:
        import tkinter as tk
        from tkinter import ttk
        from ui.apple_ui import apply_dwm_chrome, is_dark_hex, present_modal_dialog, resolve_toplevel

        self.tk = tk
        self.ttk = ttk
        self.parent = parent
        self.tokens = dict(tokens)
        self.ctx = ctx
        self.family = family
        self.mono_family = mono_family
        self.delivery_enabled = bool(delivery_enabled)
        self.pending_rows: list[dict[str, Any]] = [dict(r) for r in pending_rows]
        self.spec_groups: list[dict[str, Any]] = group_pending_bend_specs(self.pending_rows)
        self.spec_entries: dict[tuple[float, float, float, str], dict[str, Any]] = {}
        self.staged_thickness_overrides: dict[str, float] = {}
        self.last_reference: dict[str, Any] | None = None
        self.result: dict[str, Any] | None = None
        self._syncing_spec = False
        self._in_mode_change = False
        self._hero_state = 'missing'
        self._hero_focused = False
        self._status_ready = False
        self._warn_tone = 'warn'
        self._tree_programmatic_sel: str | None = None

        dark_mode = is_dark_hex(self._c('BG'))
        self._dark_mode = dark_mode
        self._modal_parent = parent
        self._style_prefix = 'BendSheetDark' if dark_mode else 'BendSheetLight'

        self.window = tk.Toplevel(parent)
        self.window.title('确认折弯工艺参数')
        self.window.configure(bg=self._c('BG'))

        top = resolve_toplevel(parent)
        if top is not None:
            try:
                self.window.transient(top)
            except Exception:
                pass
        self.window._controller = self  # type: ignore[attr-defined]

        self._setup_scoped_ttk_styles()

        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(2, weight=1)

        # ---- 0. 克制干净的 Apple Sheet 顶部页头 ----
        self._build_header()

        # ---- 1. 区域①：紧凑清晰的缺失零件摘要卡 ----
        self._build_missing_parts_card(default_thickness_hint=default_thickness_hint)

        # ---- 2. 区域②：双栏对称 Apple Bento 主工作区 ----
        self._build_bento_workspace()

        # ---- 3. 区域③：精致磨砂玻璃底部确认栏 ----
        self._build_footer()

        self.window.protocol('WM_DELETE_WINDOW', self.cancel)
        self.window.bind('<Escape>', lambda _e: self.cancel())

        self._populate_missing_tree()
        self._sync_spec_pills()
        self._sync_mode_ui()
        self._refresh_reference_calc()
        self._on_param_value_changed()

        self._fit_window_geometry(reserve_dynamic_px=44)

        if modal:
            present_modal_dialog(
                self.window,
                parent,
                focus_widget=self.param_value_entry,
                modal=True,
                theme_name='dark' if dark_mode else 'light',
                palette=self.tokens,
            )
        else:
            apply_dwm_chrome(self.window, 'dark' if dark_mode else 'light', self.tokens)

    def _fit_window_geometry(self, *, reserve_dynamic_px: int = 0) -> None:
        """按内容实际高度与屏幕尺寸自适应设定弹窗尺寸，确保 100%/高分屏均无裁剪、无滚动条。"""
        try:
            self.window.update_idletasks()
            sw = int(self.window.winfo_screenwidth())
            sh = int(self.window.winfo_screenheight())
            req_w = int(self.window.winfo_reqwidth())
            req_h = int(self.window.winfo_reqheight())
            max_w = max(880, sw - 60)
            max_h = max(640, sh - 70)
            base_w = max(960, req_w + 16)
            base_h = max(740 if len(self.spec_groups) <= 1 else 768, req_h + reserve_dynamic_px)
            init_w = min(base_w, max_w)
            init_h = min(base_h, max_h)
            self.window.geometry(f'{init_w}x{init_h}')
            self.window.minsize(min(880, max_w), min(max(620, req_h), max_h))
        except Exception:
            self.window.geometry('960x740')
            self.window.minsize(880, 620)

    def _ensure_no_vertical_clip(self) -> None:
        """动态告警/提示展开时，如窗口当前高度不足则平滑微调，绝不裁切底栏或 KPI 卡。"""
        try:
            if not self.window.winfo_exists() or not self.window.winfo_ismapped():
                return
            self.window.update_idletasks()
            cur_w = int(self.window.winfo_width())
            cur_h = int(self.window.winfo_height())
            req_h = int(self.window.winfo_reqheight())
            sh = int(self.window.winfo_screenheight())
            max_h = max(640, sh - 70)
            if cur_h > 50 and req_h > cur_h and cur_h < max_h:
                new_h = min(req_h + 10, max_h)
                self.window.geometry(f'{max(cur_w, 880)}x{new_h}')
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 色彩、样式与 Apple Liquid Glass 控件辅助
    # ------------------------------------------------------------------
    def _c(self, key: str) -> str:
        if key in self.tokens:
            return self.tokens[key]
        if key == 'STRIPE':
            return self.tokens.get('SURFACE2', '#F5F5F7')
        if key == 'NAV_TRACK':
            return '#232327' if self._dark_mode else '#E8E8EE'
        if key == 'NAV_ACTIVE':
            return '#333338' if self._dark_mode else '#FDFDFF'
        if key == 'NAV_HOVER':
            return '#2A2A2F' if self._dark_mode else '#ECECF2'
        return self.tokens.get('SURFACE', '#FFFFFF')

    def _blend(self, c1_hex: str, c2_hex: str, ratio: float) -> str:
        from ui.apple_ui import blend_rgb, hex_to_rgb, rgb_to_hex

        return rgb_to_hex(blend_rgb(hex_to_rgb(c1_hex), hex_to_rgb(c2_hex), ratio))

    def _setup_scoped_ttk_styles(self) -> None:
        style = self.ttk.Style(self.window)
        pfx = self._style_prefix
        surface = self._c('SURFACE')
        surface2 = self._c('SURFACE2')
        surface3 = self._c('SURFACE3')
        line = self._c('LINE')
        line_strong = self._c('LINE_STRONG')
        ink = self._c('INK')
        ink2 = self._c('INK2')
        ink3 = self._c('INK3')
        accent = self._c('ACCENT')
        accent_soft = self._c('ACCENT_SOFT')
        btn_ink = self._c('BTN_INK')

        style.configure(
            f'{pfx}.Treeview',
            rowheight=24,
            background=surface,
            fieldbackground=surface,
            foreground=ink,
            borderwidth=0,
            bordercolor=line,
            lightcolor=line,
            darkcolor=line,
            relief='flat',
            font=(self.family, 9),
        )
        style.configure(
            f'{pfx}.Treeview.Heading',
            font=(self.family, 8, 'bold'),
            background=surface2,
            foreground=ink2,
            bordercolor=line,
            lightcolor=surface2,
            darkcolor=surface2,
            relief='flat',
            padding=(8, 4),
        )
        style.map(
            f'{pfx}.Treeview',
            background=[('selected', accent_soft)],
            foreground=[('selected', ink)],
        )
        style.map(
            f'{pfx}.Treeview.Heading',
            background=[('active', surface2)],
            foreground=[('active', ink)],
        )

        style.configure(
            f'{pfx}.TCombobox',
            fieldbackground=surface2,
            background=surface2,
            foreground=ink,
            bordercolor=line_strong,
            lightcolor=line,
            darkcolor=line,
            arrowcolor=ink2,
            padding=(9, 5),
            arrowsize=15,
            font=(self.family, 9),
        )
        style.map(
            f'{pfx}.TCombobox',
            fieldbackground=[('readonly', surface2), ('focus', surface)],
            foreground=[('readonly', ink)],
            selectbackground=[('readonly', surface2)],
            selectforeground=[('readonly', ink)],
            bordercolor=[('focus', accent)],
            arrowcolor=[('active', ink), ('focus', accent)],
        )

        style.configure(
            f'{pfx}.TCheckbutton',
            background=surface,
            foreground=ink,
            font=(self.family, 9),
            padding=(2, 2),
        )
        try:
            style.configure(
                f'{pfx}.TCheckbutton',
                indicatorbackground=surface2,
                indicatorforeground=btn_ink,
                focuscolor=surface,
            )
            style.map(
                f'{pfx}.TCheckbutton',
                background=[('active', surface)],
                foreground=[('active', ink)],
                indicatorbackground=[('selected', accent), ('active', surface3)],
                indicatorforeground=[('selected', btn_ink)],
            )
        except Exception:
            style.map(
                f'{pfx}.TCheckbutton',
                background=[('active', surface)],
                foreground=[('active', ink)],
            )

        style.configure(
            f'{pfx}.Vertical.TScrollbar',
            background=line_strong,
            troughcolor=surface,
            borderwidth=0,
            arrowsize=9,
        )
        style.map(f'{pfx}.Vertical.TScrollbar', background=[('active', ink3)])

        # 为深色/浅色弹窗单独设定 Combobox 下拉菜单配色，防止 Windows 下拉白底串色
        try:
            wname = self.window.winfo_name()
            self.window.option_add(f'*{wname}*TCombobox*Listbox.background', surface)
            self.window.option_add(f'*{wname}*TCombobox*Listbox.foreground', ink)
            self.window.option_add(f'*{wname}*TCombobox*Listbox.selectBackground', accent_soft)
            self.window.option_add(f'*{wname}*TCombobox*Listbox.selectForeground', ink)
            self.window.option_add(f'*{wname}*TCombobox*Listbox.font', (self.family, 9))
        except Exception:
            pass

    def _glass_card(self, parent: Any, *, padx: int = 16, pady: int = 12, radius: int = 14) -> Any:
        from ui.apple_ui import attach_glass_bg, is_dark_hex

        box = self.tk.Frame(parent, bg=self._c('BG'), highlightthickness=0, bd=0, padx=padx, pady=pady)
        attach_glass_bg(
            box,
            radius=radius,
            fill_getter=lambda: self._c('SURFACE'),
            border_getter=lambda: self._c('LINE'),
            parent_bg_getter=lambda: self._c('BG'),
            dark_getter=lambda: is_dark_hex(self._c('BG')),
            shadow=True,
            top_highlight=True,
            shadow_pad=3,
        )
        return box

    def _rounded_panel(
        self,
        parent: Any,
        *,
        fill_getter: Callable[[], str],
        border_getter: Callable[[], str],
        parent_bg_getter: Callable[[], str],
        radius: int = 10,
        padx: int = 10,
        pady: int = 8,
        shadow: bool = False,
        top_highlight: bool = True,
        shadow_pad: int = 1,
    ) -> Any:
        from ui.apple_ui import attach_glass_bg, is_dark_hex

        box = self.tk.Frame(
            parent,
            bg=parent_bg_getter(),
            highlightthickness=0,
            bd=0,
            padx=padx,
            pady=pady,
        )
        attach_glass_bg(
            box,
            radius=radius,
            fill_getter=fill_getter,
            border_getter=border_getter,
            parent_bg_getter=parent_bg_getter,
            dark_getter=lambda: is_dark_hex(self._c('BG')),
            shadow=shadow,
            top_highlight=top_highlight,
            shadow_pad=shadow_pad,
        )
        return box

    def _pill_btn(
        self,
        parent: Any,
        text: str,
        command: Callable[[], Any],
        *,
        variant: str = 'chip',
        padx: int = 12,
        pady: int = 5,
        size: int = 9,
        radius: float | None = None,
        bold: bool | None = None,
    ) -> Any:
        from ui.pill_button import PillButton

        t = self.tokens
        accent_rim = self._blend(t['ACCENT'], t['SURFACE'], 0.45)
        soft_accent_hover = self._blend(t['ACCENT_SOFT'], t['ACCENT'], 0.14)
        soft_accent_press = self._blend(t['ACCENT_SOFT'], t['ACCENT'], 0.24)
        glass_style: str | None = None
        quiet = False

        if variant == 'primary':
            bg, fg, hover, pressed, border = t['BTN_BG'], t['BTN_INK'], t['BTN_HOVER'], t['BTN_PRESSED'], t['BTN_BG']
            glass_style = 'primary'
            is_bold = True if bold is None else bold
        elif variant == 'outline_accent':
            bg, fg, hover, pressed, border = t['SURFACE'], t['ACCENT'], t['ACCENT_SOFT'], t['SURFACE3'], accent_rim
            glass_style = 'clear'
            is_bold = True if bold is None else bold
        elif variant in {'accent', 'soft_accent'}:
            bg, fg, hover, pressed, border = t['ACCENT_SOFT'], t['ACCENT'], soft_accent_hover, soft_accent_press, accent_rim
            glass_style = 'clear'
            is_bold = True if bold is None else bold
        elif variant == 'quiet_chip':
            bg, fg, hover, pressed, border = t['SURFACE2'], t['INK2'], t['SURFACE3'], t['LINE'], t['LINE']
            glass_style = 'clear'
            is_bold = False if bold is None else bold
        else:
            bg, fg, hover, pressed, border = t['SURFACE2'], t['INK'], t['ACCENT_SOFT'], t['SURFACE3'], t['LINE_STRONG']
            glass_style = 'clear'
            is_bold = False if bold is None else bold

        btn = PillButton(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=hover,
            activeforeground=fg,
            disabledforeground=t['INK3'],
            relief='flat',
            bd=0,
            highlightthickness=0,
            highlightbackground=border,
            highlightcolor=t['ACCENT'],
            padx=padx,
            pady=pady,
            cursor='hand2',
            font=(self.family, size, 'bold' if is_bold else 'normal'),
            takefocus=True,
            theme_getter=lambda k, _t=t: _t.get(k, self._c(k)),
        )
        btn._sw_border = border
        btn._sw_glass_style = glass_style
        btn._sw_quiet = quiet
        if radius is not None:
            btn._sw_radius = radius
        btn._idle_bg = bg
        btn._hover_bg = hover
        btn._pressed_bg = pressed
        btn._inside = False

        def enabled() -> bool:
            try:
                return bool(btn.winfo_exists()) and str(btn.cget('state')) != 'disabled'
            except Exception:
                return False

        def set_bg(color: str) -> None:
            try:
                if btn.winfo_exists() and str(btn.cget('bg')) != str(color):
                    btn.configure(bg=color)
            except Exception:
                pass

        btn.bind('<Enter>', lambda _e: (setattr(btn, '_inside', True), enabled() and set_bg(btn._hover_bg)))
        btn.bind('<Leave>', lambda _e: (setattr(btn, '_inside', False), enabled() and set_bg(btn._idle_bg)))
        btn.bind('<ButtonPress-1>', lambda _e: enabled() and set_bg(btn._pressed_bg))
        btn.bind('<ButtonRelease-1>', lambda _e: enabled() and set_bg(btn._hover_bg if btn._inside else btn._idle_bg))
        return btn

    def _set_pill_state(self, btn: Any, enabled: bool) -> None:
        """状态变更守卫：避免对同态 PillButton 重复 configure 触发 Windows 原生 Button 覆盖自绘圆角层。"""
        target = 'normal' if enabled else 'disabled'
        try:
            if btn.winfo_exists() and str(btn.cget('state')) != target:
                btn.configure(state=target)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 区域构建：0 页头 / ① 缺失件摘要 / ② 双栏 Bento / ③ 玻璃底栏
    # ------------------------------------------------------------------
    def _build_header(self) -> None:
        tk = self.tk
        bg = self._c('BG')

        header = tk.Frame(self.window, bg=bg)
        header.grid(row=0, column=0, sticky='ew', padx=20, pady=(12, 8))
        header.columnconfigure(0, weight=1)

        title_col = tk.Frame(header, bg=bg)
        title_col.grid(row=0, column=0, sticky='w')

        tk.Label(
            title_col,
            text='确认折弯工艺参数',
            bg=bg,
            fg=self._c('INK'),
            font=(self.family, 14, 'bold'),
            anchor='w',
        ).pack(anchor='w')

        n_parts = len(self.pending_rows)
        n_groups = len(self.spec_groups)
        group_suffix = f'（共 {n_groups} 组规格）' if n_groups > 1 else ''
        tk.Label(
            title_col,
            text=f'以下 {n_parts} 个折弯件的板厚在本厂默认表里暂无记录{group_suffix} · 填入「每弯扣除 (mm)」或直接采用右侧参考值',
            bg=bg,
            fg=self._c('INK2'),
            font=(self.family, 9),
            anchor='w',
        ).pack(anchor='w', pady=(1, 0))

        # 右侧精致状态胶囊（已填规格 0/1 → 苹果绿 ✓ 已填 1/1）
        self.spec_progress_var = tk.StringVar(value=f'已填规格 0/{n_groups}')

        def _status_fill() -> str:
            return self._c('OK_SOFT') if self._status_ready else self._c('WARN_SOFT')

        def _status_border() -> str:
            if self._status_ready:
                return self._blend(self._c('OK'), self._c('BG'), 0.45)
            return self._blend(self._c('WARN_BORDER'), self._c('BG'), 0.35)

        self._status_pill = self._rounded_panel(
            header,
            fill_getter=_status_fill,
            border_getter=_status_border,
            parent_bg_getter=lambda: self._c('BG'),
            radius=12,
            padx=12,
            pady=4,
            shadow=False,
            top_highlight=True,
            shadow_pad=1,
        )
        self._status_pill.grid(row=0, column=1, sticky='e', padx=(12, 0))
        self._status_lbl = tk.Label(
            self._status_pill,
            textvariable=self.spec_progress_var,
            bg=_status_fill(),
            fg=self._c('WARN'),
            font=(self.family, 9, 'bold'),
        )
        self._status_lbl.pack()

    def _build_missing_parts_card(self, *, default_thickness_hint: float | None) -> None:
        tk = self.tk
        ttk = self.ttk
        surface = self._c('SURFACE')
        pfx = self._style_prefix

        card1 = self._glass_card(self.window, padx=16, pady=8, radius=14)
        card1.grid(row=1, column=0, sticky='ew', padx=20, pady=(0, 8))
        card1.columnconfigure(0, weight=1)

        c1_hdr = tk.Frame(card1, bg=surface)
        c1_hdr.grid(row=0, column=0, sticky='ew', pady=(0, 4))
        tk.Label(
            c1_hdr,
            text='待确认折弯零件',
            bg=surface,
            fg=self._c('INK'),
            font=(self.family, 10, 'bold'),
        ).pack(side='left')
        tk.Label(
            c1_hdr,
            text=f'  {len(self.pending_rows)} 件',
            bg=surface,
            fg=self._c('INK3'),
            font=(self.family, 9),
        ).pack(side='left')

        self.fix_status_var = tk.StringVar(value='')
        tk.Label(
            c1_hdr,
            textvariable=self.fix_status_var,
            bg=surface,
            fg=self._c('ACCENT'),
            font=(self.family, 8, 'bold'),
        ).pack(side='right')

        # 紧凑自适应表格（高度 2~3 行，6 列充裕宽幅，无截断）
        t_frame = tk.Frame(
            card1,
            bg=surface,
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            bd=0,
        )
        t_frame.grid(row=1, column=0, sticky='ew')
        t_frame.columnconfigure(0, weight=1)

        cols = ('label', 'thickness', 'source', 'geom', 'bends', 'status')
        row_h_cnt = min(max(len(self.pending_rows), 2), 3)
        self.missing_tree = ttk.Treeview(
            t_frame,
            columns=cols,
            show='headings',
            height=row_h_cnt,
            selectmode='browse',
            style=f'{pfx}.Treeview',
        )
        for ck, ch, cw, anc in (
            ('label', '零件', 88, 'w'),
            ('thickness', '板厚', 78, 'w'),
            ('source', '板厚来源', 416, 'w'),
            ('geom', '内R / 角度', 88, 'center'),
            ('bends', '折弯数', 58, 'center'),
            ('status', '状态', 132, 'w'),
        ):
            self.missing_tree.heading(ck, text=ch, anchor=anc)
            self.missing_tree.column(ck, width=cw, minwidth=max(52, cw - 18), anchor=anc, stretch=(ck == 'source'))
        self.missing_tree.grid(row=0, column=0, sticky='ew')

        if len(self.pending_rows) > 3:
            ts = ttk.Scrollbar(
                t_frame,
                orient='vertical',
                command=self.missing_tree.yview,
                style=f'{pfx}.Vertical.TScrollbar',
            )
            ts.grid(row=0, column=1, sticky='ns')
            self.missing_tree.configure(yscrollcommand=ts.set)

        self.missing_tree.tag_configure('stripe', background=self._c('STRIPE'))
        self.missing_tree.tag_configure('overridden', foreground=self._c('ACCENT'))
        self.missing_tree.tag_configure('missing', foreground=self._c('INK'))
        self.missing_tree.bind('<<TreeviewSelect>>', self._on_missing_row_selected)

        # 轻量弱化的辅助改写板厚工具行
        tk.Frame(card1, bg=self._c('LINE'), height=1).grid(row=2, column=0, sticky='ew', pady=(6, 5))

        fix_row = tk.Frame(card1, bg=surface)
        fix_row.grid(row=3, column=0, sticky='ew')
        tk.Label(
            fix_row,
            text='若图面识别板厚有误，可改写为',
            bg=surface,
            fg=self._c('INK3'),
            font=(self.family, 8),
        ).pack(side='left')

        init_thk = f'{float(default_thickness_hint):g}' if (default_thickness_hint and default_thickness_hint > 0) else ''
        self.fix_thk_var = tk.StringVar(value=init_thk)
        fix_in_shell = self._rounded_panel(
            fix_row,
            fill_getter=lambda: self._c('SURFACE2'),
            border_getter=lambda: self._c('LINE_STRONG'),
            parent_bg_getter=lambda: self._c('SURFACE'),
            radius=7,
            padx=6,
            pady=2,
            shadow=False,
            top_highlight=False,
            shadow_pad=0,
        )
        fix_in_shell.pack(side='left', padx=(6, 4))
        self.fix_thk_entry = tk.Entry(
            fix_in_shell,
            textvariable=self.fix_thk_var,
            width=5,
            justify='right',
            bd=0,
            highlightthickness=0,
            relief='flat',
            bg=self._c('SURFACE2'),
            fg=self._c('INK'),
            insertbackground=self._c('ACCENT'),
            selectbackground=self._c('ACCENT_SOFT'),
            selectforeground=self._c('INK'),
            font=(self.mono_family, 9, 'bold'),
        )
        self.fix_thk_entry.pack(side='left')

        tk.Label(
            fix_row,
            text='mm',
            bg=surface,
            fg=self._c('INK3'),
            font=(self.mono_family, 8),
        ).pack(side='left', padx=(0, 8))

        self._pill_btn(
            fix_row,
            '仅改选中',
            self.stage_fix_selected_thickness,
            variant='quiet_chip',
            padx=9,
            pady=2,
            size=8,
            radius=8,
        ).pack(side='left', padx=(0, 6))
        self._pill_btn(
            fix_row,
            '全部缺失件',
            self.stage_fix_all_thickness,
            variant='quiet_chip',
            padx=9,
            pady=2,
            size=8,
            radius=8,
        ).pack(side='left')

        self.apply_thk_fix_btn = self._pill_btn(
            fix_row,
            '重新预检',
            self.submit_thickness_fixes_only,
            variant='soft_accent',
            padx=11,
            pady=2,
            size=8,
            radius=8,
        )
        self.apply_thk_fix_btn.configure(state='disabled')
        self.apply_thk_fix_btn.pack(side='right')

    def _build_bento_workspace(self) -> None:
        tk = self.tk
        bg = self._c('BG')

        ws = tk.Frame(self.window, bg=bg)
        ws.grid(row=2, column=0, sticky='nsew', padx=20, pady=(0, 8))
        ws.columnconfigure(0, weight=1)
        ws.rowconfigure(1, weight=1)

        # 规格数据与兼容变量（单组或多组始终初始化 spec_var）
        self.spec_labels = [
            f"t={g['thickness_mm']:g}mm / R{g['radius_mm']:g} / {g['angle_degrees']:g}°（{len(g['labels'])}件）"
            for g in self.spec_groups
        ]
        self.spec_var = tk.StringVar(value=self.spec_labels[0] if self.spec_labels else '')
        self._spec_pill_btns: list[Any] = []

        # 仅当多组缺失规格时展示 Apple 规格切换胶囊条
        if len(self.spec_groups) > 1:
            spec_bar = tk.Frame(ws, bg=bg)
            spec_bar.grid(row=0, column=0, sticky='ew', pady=(0, 6))
            tk.Label(
                spec_bar,
                text='切换规格组',
                bg=bg,
                fg=self._c('INK2'),
                font=(self.family, 9, 'bold'),
            ).pack(side='left', padx=(2, 10))

            track = self._rounded_panel(
                spec_bar,
                fill_getter=lambda: self._c('NAV_TRACK'),
                border_getter=lambda: self._c('LINE'),
                parent_bg_getter=lambda: self._c('BG'),
                radius=11,
                padx=4,
                pady=3,
                shadow=False,
                top_highlight=False,
                shadow_pad=0,
            )
            track.pack(side='left')
            track_inner = tk.Frame(track, bg=self._c('NAV_TRACK'))
            track_inner.pack(side='left')

            for idx, grp in enumerate(self.spec_groups):
                short_txt = f"t={grp['thickness_mm']:g}mm · R{grp['radius_mm']:g} · {grp['angle_degrees']:g}° ({len(grp['labels'])}件)"
                btn = self._pill_btn(
                    track_inner,
                    short_txt,
                    lambda i=idx: self._select_spec_index(i),
                    variant='chip',
                    padx=11,
                    pady=3,
                    size=8,
                    radius=8,
                )
                btn.pack(side='left', padx=(0 if idx == 0 else 4, 0))
                self._spec_pill_btns.append(btn)

        # 双栏对称 Apple Bento 主区：左主卡 ~58% + 右辅卡 ~42%
        bento = tk.Frame(ws, bg=bg)
        bento.grid(row=1, column=0, sticky='nsew')
        bento.columnconfigure(0, weight=58, uniform='bento_col')
        bento.columnconfigure(1, weight=42, uniform='bento_col')
        bento.rowconfigure(0, weight=1)

        self._build_left_primary_card(bento)
        self._build_right_reference_card(bento)

    def _build_left_primary_card(self, bento: Any) -> None:
        tk = self.tk
        surface = self._c('SURFACE')

        left = self._glass_card(bento, padx=16, pady=10, radius=14)
        left.grid(row=0, column=0, sticky='nsew', padx=(0, 6))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(5, weight=1)

        # 标题行 + 右侧当前规格标签胶囊
        hdr = tk.Frame(left, bg=surface)
        hdr.grid(row=0, column=0, sticky='ew', pady=(0, 7))
        tk.Label(
            hdr,
            text='本次折弯参数确认',
            bg=surface,
            fg=self._c('INK'),
            font=(self.family, 11, 'bold'),
        ).pack(side='left')

        self._active_spec_tag_var = tk.StringVar(value='')
        spec_tag_box = self._rounded_panel(
            hdr,
            fill_getter=lambda: self._c('SURFACE2'),
            border_getter=lambda: self._c('LINE'),
            parent_bg_getter=lambda: self._c('SURFACE'),
            radius=9,
            padx=9,
            pady=2,
            shadow=False,
            top_highlight=False,
            shadow_pad=0,
        )
        spec_tag_box.pack(side='right')
        tk.Label(
            spec_tag_box,
            textvariable=self._active_spec_tag_var,
            bg=self._c('SURFACE2'),
            fg=self._c('INK2'),
            font=(self.mono_family, 8, 'bold'),
        ).pack()

        # Apple 分段胶囊控件（每弯扣除 BD | K 因子 | 折弯补偿 BA）
        self.param_mode_var = tk.StringVar(value=_PARAM_MODE_CHOICES[0][0])
        self.mode_var = self.param_mode_var  # 兼容别名
        self.param_value_var = tk.StringVar(value='')
        self.rule_source_var = tk.StringVar(value='操作员在生成确认窗核对录入')

        seg_track = self._rounded_panel(
            left,
            fill_getter=lambda: self._c('NAV_TRACK'),
            border_getter=lambda: self._c('LINE'),
            parent_bg_getter=lambda: self._c('SURFACE'),
            radius=11,
            padx=4,
            pady=3,
            shadow=False,
            top_highlight=False,
            shadow_pad=0,
        )
        seg_track.grid(row=1, column=0, sticky='ew', pady=(0, 8))
        seg_track.columnconfigure(0, weight=1)

        seg_inner = tk.Frame(seg_track, bg=self._c('NAV_TRACK'))
        seg_inner.grid(row=0, column=0, sticky='ew')
        self._mode_seg_btns: dict[str, Any] = {}
        for idx, (short_lbl, mode_key) in enumerate(_PARAM_SEGMENTS):
            seg_inner.columnconfigure(idx, weight=1, uniform='mode_seg')
            btn = self._pill_btn(
                seg_inner,
                short_lbl,
                lambda k=mode_key: self._select_mode_key(k),
                variant='chip',
                padx=8,
                pady=4,
                size=9,
                radius=8,
            )
            btn.grid(row=0, column=idx, sticky='ew', padx=(0 if idx == 0 else 3, 0))
            self._mode_seg_btns[mode_key] = btn

        # 大号清晰主数值输入框（13pt 等宽加粗 + 焦点苹果蓝环 + 右侧单位标签）
        val_block = tk.Frame(left, bg=surface)
        val_block.grid(row=2, column=0, sticky='ew', pady=(0, 7))
        val_block.columnconfigure(0, weight=1)

        val_lbl_row = tk.Frame(val_block, bg=surface)
        val_lbl_row.grid(row=0, column=0, sticky='ew', pady=(0, 3))
        tk.Label(
            val_lbl_row,
            text='确认数值',
            bg=surface,
            fg=self._c('INK'),
            font=(self.family, 9, 'bold'),
        ).pack(side='left')
        self._mode_hint_var = tk.StringVar(value=_PARAM_META['bend_deduction']['hint'])
        tk.Label(
            val_lbl_row,
            textvariable=self._mode_hint_var,
            bg=surface,
            fg=self._c('INK3'),
            font=(self.family, 8),
        ).pack(side='right')

        def _hero_fill() -> str:
            if self._hero_focused:
                return self._c('SURFACE')
            if self._hero_state == 'error':
                return self._c('DANGER_SOFT')
            if self._hero_state == 'missing':
                return self._c('WARN_SOFT')
            return self._c('SURFACE')

        def _hero_border() -> str:
            if self._hero_focused:
                return self._c('ACCENT')
            if self._hero_state == 'error':
                return self._c('DANGER_BORDER')
            if self._hero_state == 'missing':
                return self._c('WARN_BORDER')
            return self._c('LINE_STRONG')

        self._hero_shell = self._rounded_panel(
            val_block,
            fill_getter=_hero_fill,
            border_getter=_hero_border,
            parent_bg_getter=lambda: self._c('SURFACE'),
            radius=10,
            padx=12,
            pady=6,
            shadow=False,
            top_highlight=False,
            shadow_pad=0,
        )
        self._hero_shell.grid(row=1, column=0, sticky='ew')
        self._hero_shell.columnconfigure(0, weight=1)

        self._hero_inner = tk.Frame(self._hero_shell, bg=_hero_fill())
        self._hero_inner.grid(row=0, column=0, sticky='ew')
        self._hero_inner.columnconfigure(0, weight=1)

        self.param_value_entry = tk.Entry(
            self._hero_inner,
            textvariable=self.param_value_var,
            bd=0,
            highlightthickness=0,
            relief='flat',
            bg=_hero_fill(),
            fg=self._c('INK'),
            insertbackground=self._c('ACCENT'),
            insertwidth=2,
            selectbackground=self._c('ACCENT_SOFT'),
            selectforeground=self._c('INK'),
            font=(self.mono_family, 13, 'bold'),
        )
        self.param_value_entry.grid(row=0, column=0, sticky='ew')

        self._hero_placeholder_var = tk.StringVar(value=_PARAM_META['bend_deduction']['placeholder'])
        self._hero_placeholder = tk.Label(
            self._hero_inner,
            textvariable=self._hero_placeholder_var,
            bg=_hero_fill(),
            fg=self._c('INK3'),
            font=(self.family, 9),
            anchor='w',
            cursor='xterm',
        )
        self._hero_placeholder.place(relx=0.0, rely=0.5, anchor='w', x=1)
        self._hero_placeholder.bind('<Button-1>', lambda _e: self.param_value_entry.focus_set())

        self._unit_var = tk.StringVar(value='mm')
        self._hero_unit_lbl = tk.Label(
            self._hero_inner,
            textvariable=self._unit_var,
            bg=_hero_fill(),
            fg=self._c('INK2'),
            font=(self.mono_family, 10, 'bold'),
            padx=4,
        )
        self._hero_unit_lbl.grid(row=0, column=1, sticky='e', padx=(8, 0))

        self.param_value_entry.bind('<FocusIn>', self._on_hero_focus_in, add='+')
        self.param_value_entry.bind('<FocusOut>', self._on_hero_focus_out, add='+')

        # 工艺来源备注简洁单行框
        src_row = tk.Frame(left, bg=surface)
        src_row.grid(row=3, column=0, sticky='ew', pady=(0, 8))
        src_row.columnconfigure(1, weight=1)
        tk.Label(
            src_row,
            text='工艺来源备注',
            bg=surface,
            fg=self._c('INK2'),
            font=(self.family, 8),
        ).grid(row=0, column=0, sticky='w', padx=(0, 8))

        self._src_focused = False
        self._src_shell = self._rounded_panel(
            src_row,
            fill_getter=lambda: self._c('SURFACE2'),
            border_getter=lambda: self._c('ACCENT') if self._src_focused else self._c('LINE'),
            parent_bg_getter=lambda: self._c('SURFACE'),
            radius=8,
            padx=9,
            pady=4,
            shadow=False,
            top_highlight=False,
            shadow_pad=0,
        )
        self._src_shell.grid(row=0, column=1, sticky='ew')
        self._src_shell.columnconfigure(0, weight=1)
        self.rule_source_entry = tk.Entry(
            self._src_shell,
            textvariable=self.rule_source_var,
            bd=0,
            highlightthickness=0,
            relief='flat',
            bg=self._c('SURFACE2'),
            fg=self._c('INK'),
            insertbackground=self._c('ACCENT'),
            selectbackground=self._c('ACCENT_SOFT'),
            selectforeground=self._c('INK'),
            font=(self.family, 9),
        )
        self.rule_source_entry.grid(row=0, column=0, sticky='ew')
        self.rule_source_entry.bind('<FocusIn>', lambda _e: self._set_src_focus(True), add='+')
        self.rule_source_entry.bind('<FocusOut>', lambda _e: self._set_src_focus(False), add='+')

        # 4 枚等宽 Apple KPI 数值胶囊卡（实时互算，告别丑陋文字折行）
        kpi_section = tk.Frame(left, bg=surface)
        kpi_section.grid(row=4, column=0, sticky='ew')
        kpi_section.columnconfigure(0, weight=1)

        kpi_hdr = tk.Frame(kpi_section, bg=surface)
        kpi_hdr.grid(row=0, column=0, sticky='ew', pady=(0, 4))
        tk.Label(
            kpi_hdr,
            text='实时互算预览',
            bg=surface,
            fg=self._c('INK2'),
            font=(self.family, 8, 'bold'),
        ).pack(side='left')
        self._ossb_inline_var = tk.StringVar(value='')
        tk.Label(
            kpi_hdr,
            textvariable=self._ossb_inline_var,
            bg=surface,
            fg=self._c('INK3'),
            font=(self.mono_family, 8),
        ).pack(side='right')

        kpi_grid = tk.Frame(kpi_section, bg=surface)
        kpi_grid.grid(row=1, column=0, sticky='ew')
        self._kpi_cards: dict[str, dict[str, Any]] = {}
        kpi_specs = (
            ('bd', '每弯扣除 BD', '每弯扣减', 'bend_deduction'),
            ('ba', '折弯补偿 BA', 'OSSB —', 'bend_allowance'),
            ('k', '等效 K 因子', '中性层系数', 'k_factor'),
            ('ratio', '扣除倍数 BD/T', 'R/t —', ''),
        )
        for idx, (k_id, title_txt, sub_txt, linked_mode) in enumerate(kpi_specs):
            kpi_grid.columnconfigure(idx, weight=1, uniform='kpi_tile')
            state = {'active': False, 'danger': False}

            def _make_fill(st: dict[str, bool] = state) -> str:
                if st['danger']:
                    return self._c('DANGER_SOFT')
                if st['active']:
                    return self._c('ACCENT_SOFT')
                return self._c('SURFACE2')

            def _make_border(st: dict[str, bool] = state) -> str:
                if st['danger']:
                    return self._c('DANGER_BORDER')
                if st['active']:
                    return self._blend(self._c('ACCENT'), self._c('SURFACE'), 0.45)
                return self._c('LINE')

            tile = self._rounded_panel(
                kpi_grid,
                fill_getter=_make_fill,
                border_getter=_make_border,
                parent_bg_getter=lambda: self._c('SURFACE'),
                radius=10,
                padx=8,
                pady=5,
                shadow=False,
                top_highlight=True,
                shadow_pad=1,
            )
            tile.grid(row=0, column=idx, sticky='nsew', padx=(0 if idx == 0 else 6, 0))
            title_lbl = tk.Label(
                tile,
                text=title_txt,
                bg=_make_fill(),
                fg=self._c('INK2'),
                font=(self.family, 8),
                anchor='w',
            )
            title_lbl.pack(anchor='w')
            val_var = tk.StringVar(value='—')
            val_lbl = tk.Label(
                tile,
                textvariable=val_var,
                bg=_make_fill(),
                fg=self._c('INK'),
                font=(self.mono_family, 10, 'bold'),
                anchor='w',
            )
            val_lbl.pack(anchor='w', pady=(2, 0))
            sub_var = tk.StringVar(value=sub_txt)
            sub_lbl = tk.Label(
                tile,
                textvariable=sub_var,
                bg=_make_fill(),
                fg=self._c('INK3'),
                font=(self.mono_family if k_id in {'ba', 'ratio'} else self.family, 7),
                anchor='w',
            )
            sub_lbl.pack(anchor='w')
            self._kpi_cards[k_id] = {
                'tile': tile,
                'state': state,
                'title_lbl': title_lbl,
                'val_var': val_var,
                'val_lbl': val_lbl,
                'sub_var': sub_var,
                'sub_lbl': sub_lbl,
                'linked_mode': linked_mode,
                'fill_fn': _make_fill,
            }

        # 保持 live_conv_var 与 physical_warn_var 100% 兼容
        self.live_conv_var = tk.StringVar(value='请输入每弯扣除值（或点右侧「← 采用此参考扣除值」后再按实测微调）。')
        self.physical_warn_var = tk.StringVar(value='')

        # 条件语义风险告警胶囊（无风险时完全隐藏）
        def _warn_fill() -> str:
            return self._c('DANGER_SOFT') if self._warn_tone == 'danger' else self._c('WARN_SOFT')

        def _warn_border() -> str:
            if self._warn_tone == 'danger':
                return self._blend(self._c('DANGER_BORDER'), self._c('SURFACE'), 0.35)
            return self._blend(self._c('WARN_BORDER'), self._c('SURFACE'), 0.35)

        self._warn_pill = self._rounded_panel(
            left,
            fill_getter=_warn_fill,
            border_getter=_warn_border,
            parent_bg_getter=lambda: self._c('SURFACE'),
            radius=9,
            padx=10,
            pady=4,
            shadow=False,
            top_highlight=False,
            shadow_pad=0,
        )
        self._warn_pill.grid(row=5, column=0, sticky='sew', pady=(7, 0))
        self._warn_pill_lbl = tk.Label(
            self._warn_pill,
            textvariable=self.physical_warn_var,
            bg=_warn_fill(),
            fg=self._c('WARN'),
            font=(self.family, 8, 'bold'),
            anchor='w',
            justify='left',
            wraplength=462,
        )
        self._warn_pill_lbl.pack(fill='x', anchor='w')
        self._warn_pill.grid_remove()

        self.param_mode_var.trace_add('write', self._on_param_mode_var_written)
        self.param_value_var.trace_add('write', self._on_param_value_changed)

    def _build_right_reference_card(self, bento: Any) -> None:
        tk = self.tk
        ttk = self.ttk
        surface = self._c('SURFACE')
        surface2 = self._c('SURFACE2')
        pfx = self._style_prefix

        right = self._glass_card(bento, padx=16, pady=10, radius=14)
        right.grid(row=0, column=1, sticky='nsew', padx=(6, 0))
        right.columnconfigure(0, weight=1)
        right.rowconfigure(3, weight=1)

        # 标题行（比左侧主卡更克制，突出主次层级）
        hdr = tk.Frame(right, bg=surface)
        hdr.grid(row=0, column=0, sticky='ew', pady=(0, 7))
        tk.Label(
            hdr,
            text='行业参考计算器',
            bg=surface,
            fg=self._c('INK'),
            font=(self.family, 10, 'bold'),
        ).pack(side='left')
        tk.Label(
            hdr,
            text='辅助估算',
            bg=surface,
            fg=self._c('INK3'),
            font=(self.family, 8),
        ).pack(side='right')

        # 简洁两行选单：材料族 + 下模 V 口
        form = tk.Frame(right, bg=surface)
        form.grid(row=1, column=0, sticky='ew', pady=(0, 7))
        form.columnconfigure(1, weight=1)

        mats = safe_reference_materials()
        self.ref_material_var = tk.StringVar(value=mats[0])
        self.ref_vdie_var = tk.StringVar(value='自动推荐')

        tk.Label(
            form,
            text='材料族',
            bg=surface,
            fg=self._c('INK2'),
            font=(self.family, 8),
            width=8,
            anchor='w',
        ).grid(row=0, column=0, sticky='w', pady=(0, 5))
        ref_mat_cb = ttk.Combobox(
            form,
            textvariable=self.ref_material_var,
            values=mats,
            state='readonly',
            style=f'{pfx}.TCombobox',
        )
        ref_mat_cb.grid(row=0, column=1, sticky='ew', pady=(0, 5))

        tk.Label(
            form,
            text='下模 V 口',
            bg=surface,
            fg=self._c('INK2'),
            font=(self.family, 8),
            width=8,
            anchor='w',
        ).grid(row=1, column=0, sticky='w')
        ref_v_cb = ttk.Combobox(
            form,
            textvariable=self.ref_vdie_var,
            values=_VDIE_CHOICES,
            state='readonly',
            style=f'{pfx}.TCombobox',
        )
        ref_v_cb.grid(row=1, column=1, sticky='ew')

        ref_mat_cb.bind('<<ComboboxSelected>>', lambda _e: self._refresh_reference_calc())
        ref_v_cb.bind('<<ComboboxSelected>>', lambda _e: self._refresh_reference_calc())

        # 醒目清晰的参考数值卡片
        ref_box = self._rounded_panel(
            right,
            fill_getter=lambda: self._c('SURFACE2'),
            border_getter=lambda: self._c('LINE'),
            parent_bg_getter=lambda: self._c('SURFACE'),
            radius=12,
            padx=12,
            pady=8,
            shadow=False,
            top_highlight=True,
            shadow_pad=1,
        )
        ref_box.grid(row=2, column=0, sticky='ew', pady=(0, 7))
        ref_box.columnconfigure(0, weight=1)

        ref_top = tk.Frame(ref_box, bg=surface2)
        ref_top.grid(row=0, column=0, sticky='ew')
        tk.Label(
            ref_top,
            text='参考每弯扣除',
            bg=surface2,
            fg=self._c('INK2'),
            font=(self.family, 8),
        ).pack(side='left')
        self._ref_v_badge_var = tk.StringVar(value='推荐 V—')
        ref_v_pill = self._rounded_panel(
            ref_top,
            fill_getter=lambda: self._c('ACCENT_SOFT'),
            border_getter=lambda: self._blend(self._c('ACCENT'), self._c('SURFACE2'), 0.55),
            parent_bg_getter=lambda: self._c('SURFACE2'),
            radius=8,
            padx=7,
            pady=1,
            shadow=False,
            top_highlight=False,
            shadow_pad=0,
        )
        ref_v_pill.pack(side='right')
        tk.Label(
            ref_v_pill,
            textvariable=self._ref_v_badge_var,
            bg=self._c('ACCENT_SOFT'),
            fg=self._c('ACCENT'),
            font=(self.mono_family, 8, 'bold'),
        ).pack()

        hero_ref_row = tk.Frame(ref_box, bg=surface2)
        hero_ref_row.grid(row=1, column=0, sticky='ew', pady=(3, 4))
        tk.Label(
            hero_ref_row,
            text='参考 BD',
            bg=surface2,
            fg=self._c('INK2'),
            font=(self.family, 9, 'bold'),
        ).pack(side='left', anchor='s', pady=(0, 2))
        self._ref_bd_hero_var = tk.StringVar(value='—')
        tk.Label(
            hero_ref_row,
            textvariable=self._ref_bd_hero_var,
            bg=surface2,
            fg=self._c('INK'),
            font=(self.mono_family, 14, 'bold'),
        ).pack(side='left', padx=(8, 0), anchor='s')

        tk.Frame(ref_box, bg=self._c('LINE'), height=1).grid(row=2, column=0, sticky='ew', pady=(0, 5))

        self._ref_k_line_var = tk.StringVar(value='')
        tk.Label(
            ref_box,
            textvariable=self._ref_k_line_var,
            bg=surface2,
            fg=self._c('INK'),
            font=(self.mono_family, 8),
            anchor='w',
        ).grid(row=3, column=0, sticky='ew')

        self._ref_ba_line_var = tk.StringVar(value='')
        tk.Label(
            ref_box,
            textvariable=self._ref_ba_line_var,
            bg=surface2,
            fg=self._c('INK2'),
            font=(self.mono_family, 8),
            anchor='w',
        ).grid(row=4, column=0, sticky='ew', pady=(2, 0))

        # 保留 ref_summary_var 属性兼容
        self.ref_summary_var = tk.StringVar(value='')

        # 柔和琥珀提示胶囊（顶部对齐，底部留出干净弹性呼吸空间）
        amber_box = self._rounded_panel(
            right,
            fill_getter=lambda: self._c('WARN_SOFT'),
            border_getter=lambda: self._blend(self._c('WARN_BORDER'), self._c('SURFACE'), 0.45),
            parent_bg_getter=lambda: self._c('SURFACE'),
            radius=9,
            padx=10,
            pady=4,
            shadow=False,
            top_highlight=False,
            shadow_pad=0,
        )
        amber_box.grid(row=3, column=0, sticky='new', pady=(0, 7))
        tk.Label(
            amber_box,
            text='参考值 · 请按本厂折弯模具核对，绝不自动套用',
            bg=self._c('WARN_SOFT'),
            fg=self._c('WARN'),
            font=(self.family, 8),
            anchor='w',
        ).pack(fill='x')

        # 底部整宽柔和苹果蓝主参考填入胶囊
        btn_host = tk.Frame(right, bg=surface)
        btn_host.grid(row=4, column=0, sticky='ew')
        btn_host.columnconfigure(0, weight=1)
        self.fill_ref_btn = self._pill_btn(
            btn_host,
            '← 采用此参考扣除值',
            self.fill_reference_into_input,
            variant='soft_accent',
            padx=14,
            pady=6,
            size=9,
            radius=17,
            bold=True,
        )
        self.fill_ref_btn.grid(row=0, column=0, sticky='ew')

    def _build_footer(self) -> None:
        tk = self.tk
        ttk = self.ttk
        surface = self._c('SURFACE')
        pfx = self._style_prefix

        footer = self._glass_card(self.window, padx=16, pady=8, radius=14)
        footer.grid(row=3, column=0, sticky='ew', padx=20, pady=(0, 10))
        footer.columnconfigure(0, weight=1)

        self.ack_var = tk.BooleanVar(value=False)
        ack_row = tk.Frame(footer, bg=surface)
        ack_row.grid(row=0, column=0, sticky='ew')
        self.ack_chk = ttk.Checkbutton(
            ack_row,
            text='我已核对以上折弯扣除数值',
            variable=self.ack_var,
            command=self._sync_action_buttons,
            style=f'{pfx}.TCheckbutton',
        )
        self.ack_chk.pack(side='left')

        self.delivery_note_var = tk.StringVar(value='')
        self._delivery_note_lbl = tk.Label(
            footer,
            textvariable=self.delivery_note_var,
            bg=surface,
            fg=self._c('WARN'),
            font=(self.family, 8, 'bold'),
            anchor='w',
            justify='left',
            wraplength=880,
        )
        self._delivery_note_lbl.grid(row=1, column=0, sticky='ew', pady=(3, 0))
        self._delivery_note_lbl.grid_remove()

        btn_row = tk.Frame(footer, bg=surface)
        btn_row.grid(row=2, column=0, sticky='ew', pady=(6, 0))

        self.cancel_btn = self._pill_btn(
            btn_row,
            '取消并返回',
            self.cancel,
            variant='chip',
            padx=16,
            pady=5,
            size=9,
            radius=16,
        )
        self.cancel_btn.pack(side='left')

        self.save_shop_btn = self._pill_btn(
            btn_row,
            '保存到本厂默认表并生成',
            self.confirm_save_to_shop_table,
            variant='primary',
            padx=18,
            pady=5,
            size=9,
            radius=16,
            bold=True,
        )
        self.save_shop_btn.configure(state='disabled')
        self.save_shop_btn.pack(side='right')

        self.apply_once_btn = self._pill_btn(
            btn_row,
            '仅本次改用此值',
            self.confirm_explicit_once,
            variant='outline_accent',
            padx=16,
            pady=5,
            size=9,
            radius=16,
            bold=True,
        )
        self.apply_once_btn.configure(state='disabled')
        self.apply_once_btn.pack(side='right', padx=(0, 10))

    # ------------------------------------------------------------------
    # 交互状态同步与焦点反馈
    # ------------------------------------------------------------------
    def _on_hero_focus_in(self, _event: Any = None) -> None:
        self._hero_focused = True
        self._refresh_hero_shell()

    def _on_hero_focus_out(self, _event: Any = None) -> None:
        self._hero_focused = False
        self._refresh_hero_shell()

    def _set_src_focus(self, focused: bool) -> None:
        self._src_focused = focused
        if hasattr(self._src_shell, '_refresh_glass'):
            self._src_shell._refresh_glass()

    def _refresh_hero_shell(self) -> None:
        if self._hero_focused:
            fill = self._c('SURFACE')
        elif self._hero_state == 'error':
            fill = self._c('DANGER_SOFT')
        elif self._hero_state == 'missing':
            fill = self._c('WARN_SOFT')
        else:
            fill = self._c('SURFACE')

        try:
            self._hero_inner.configure(bg=fill)
            self.param_value_entry.configure(
                bg=fill,
                fg=self._c('DANGER') if self._hero_state == 'error' else self._c('INK'),
            )
            self._hero_unit_lbl.configure(bg=fill)
            self._hero_placeholder.configure(bg=fill)
            if self.param_value_var.get().strip():
                self._hero_placeholder.place_forget()
            else:
                self._hero_placeholder.place(relx=0.0, rely=0.5, anchor='w', x=1)
        except Exception:
            pass
        if hasattr(self._hero_shell, '_refresh_glass'):
            self._hero_shell._refresh_glass()

    def _select_spec_index(self, idx: int) -> None:
        if 0 <= idx < len(self.spec_labels):
            if self.spec_var.get() != self.spec_labels[idx]:
                self.spec_var.set(self.spec_labels[idx])
                self._on_spec_changed()

    def _sync_spec_pills(self) -> None:
        grp = self._active_spec_group()
        if grp is not None:
            self._active_spec_tag_var.set(
                f"t={grp['thickness_mm']:g}mm · R{grp['radius_mm']:g} · {grp['angle_degrees']:g}°"
            )
        else:
            self._active_spec_tag_var.set('')

        if not self._spec_pill_btns:
            return
        active_lbl = self.spec_var.get()
        active_idx = self.spec_labels.index(active_lbl) if active_lbl in self.spec_labels else 0
        for idx, (btn, g) in enumerate(zip(self._spec_pill_btns, self.spec_groups)):
            ent = self.spec_entries.get(g['key']) or {}
            done = bool(ent.get('valid_for_explicit', ent.get('valid_for_shop')))
            prefix = '✓ ' if done else ''
            txt = f"{prefix}t={g['thickness_mm']:g}mm · R{g['radius_mm']:g} · {g['angle_degrees']:g}° ({len(g['labels'])}件)"
            is_active = idx == active_idx
            if is_active:
                bg = self._c('NAV_ACTIVE')
                fg = self._c('ACCENT') if not done else self._c('OK')
                border = self._c('LINE')
                g_style = 'segment_active'
                quiet = False
                hover = bg
                pressed = bg
                font_spec = (self.family, 8, 'bold')
            else:
                bg = self._c('NAV_TRACK')
                fg = self._c('OK') if done else self._c('INK2')
                border = bg
                g_style = 'flat'
                quiet = True
                hover = self._c('NAV_HOVER')
                pressed = self._c('SURFACE3')
                font_spec = (self.family, 8, 'bold' if done else 'normal')
            sig = (txt, bg, fg, border, g_style, quiet, font_spec)
            if getattr(btn, '_last_sync_sig', None) == sig:
                continue
            btn._last_sync_sig = sig
            btn._sw_glass_style = g_style
            btn._sw_quiet = quiet
            btn._idle_bg = bg
            btn._hover_bg = hover
            btn._pressed_bg = pressed
            btn._sw_border = border
            btn.configure(text=txt, bg=bg, fg=fg, font=font_spec)

    def _select_mode_key(self, mode_key: str) -> None:
        target = _PARAM_LABEL_BY_KEY.get(mode_key, _PARAM_MODE_CHOICES[0][0])
        if self.param_mode_var.get() != target:
            self.param_mode_var.set(target)
        else:
            self._sync_mode_ui()
        try:
            self.param_value_entry.focus_set()
        except Exception:
            pass

    def _on_param_mode_var_written(self, *_args: Any) -> None:
        self._sync_mode_ui()
        if not self._syncing_spec and not self._in_mode_change:
            self._on_param_mode_changed()

    def _sync_mode_ui(self) -> None:
        mode = _resolve_mode_key(self.param_mode_var.get())
        meta = _PARAM_META.get(mode, _PARAM_META['bend_deduction'])
        self._unit_var.set(meta['unit'])
        self._mode_hint_var.set(meta['hint'])
        self._hero_placeholder_var.set(meta['placeholder'])

        for seg_key, btn in self._mode_seg_btns.items():
            is_active = seg_key == mode
            if is_active:
                bg = self._c('NAV_ACTIVE')
                fg = self._c('INK')
                border = self._c('LINE')
                g_style = 'segment_active'
                quiet = False
                hover = bg
                pressed = bg
                font_spec = (self.family, 9, 'bold')
            else:
                bg = self._c('NAV_TRACK')
                fg = self._c('INK2')
                border = bg
                g_style = 'flat'
                quiet = True
                hover = self._c('NAV_HOVER')
                pressed = self._c('SURFACE3')
                font_spec = (self.family, 9, 'normal')
            sig = (bg, fg, border, g_style, quiet, font_spec)
            if getattr(btn, '_last_sync_sig', None) == sig:
                continue
            btn._last_sync_sig = sig
            btn._sw_glass_style = g_style
            btn._sw_quiet = quiet
            btn._sw_border = border
            btn._idle_bg = bg
            btn._hover_bg = hover
            btn._pressed_bg = pressed
            btn.configure(bg=bg, fg=fg, font=font_spec)

        self._refresh_kpi_highlight(mode)

    def _refresh_kpi_highlight(self, mode: str, *, danger_keys: set[str] | None = None) -> None:
        dkeys = danger_keys or set()
        for k_id, info in self._kpi_cards.items():
            is_active = bool(info['linked_mode']) and info['linked_mode'] == mode
            is_danger = k_id in dkeys
            info['state']['active'] = is_active
            info['state']['danger'] = is_danger
            fill = info['fill_fn']()
            val_fg = self._c('DANGER') if is_danger else (self._c('ACCENT') if is_active else self._c('INK'))
            sub_fg = self._c('DANGER') if is_danger else self._c('INK3')
            try:
                info['title_lbl'].configure(bg=fill, fg=self._c('ACCENT') if (is_active and not is_danger) else self._c('INK2'))
                info['val_lbl'].configure(bg=fill, fg=val_fg)
                info['sub_lbl'].configure(bg=fill, fg=sub_fg)
            except Exception:
                pass
            tile = info['tile']
            if hasattr(tile, '_refresh_glass'):
                tile._refresh_glass()

    def _set_kpi_empty(self, grp: dict[str, Any] | None, mode: str) -> None:
        if grp is not None:
            t_val = float(grp['thickness_mm'])
            r_val = float(grp['radius_mm'])
            r_over_t = r_val / t_val if t_val > 0 else 0.0
            ratio_sub = f'R/t {r_over_t:.2f}'
        else:
            ratio_sub = 'R/t —'
        self._ossb_inline_var.set('')
        self._kpi_cards['bd']['val_var'].set('—')
        self._kpi_cards['bd']['sub_var'].set('输入基准' if mode == 'bend_deduction' else '每弯扣减')
        self._kpi_cards['ba']['val_var'].set('—')
        self._kpi_cards['ba']['sub_var'].set('OSSB —')
        self._kpi_cards['k']['val_var'].set('—')
        self._kpi_cards['k']['sub_var'].set('输入基准' if mode == 'k_factor' else '中性层系数')
        self._kpi_cards['ratio']['val_var'].set('—')
        self._kpi_cards['ratio']['sub_var'].set(ratio_sub)
        self._refresh_kpi_highlight(mode)

    def _set_warn_pill(self, message: str, *, tone: str = 'warn') -> None:
        text = str(message or '').strip()
        self.physical_warn_var.set(text)
        if not text:
            self._warn_pill.grid_remove()
            return
        self._warn_tone = 'danger' if tone == 'danger' else 'warn'
        fill = self._c('DANGER_SOFT') if self._warn_tone == 'danger' else self._c('WARN_SOFT')
        fg = self._c('DANGER') if self._warn_tone == 'danger' else self._c('WARN')
        try:
            self._warn_pill_lbl.configure(bg=fill, fg=fg)
        except Exception:
            pass
        if not self._warn_pill.winfo_manager():
            self._warn_pill.grid(row=5, column=0, sticky='sew', pady=(6, 0))
        if hasattr(self._warn_pill, '_refresh_glass'):
            self._warn_pill._refresh_glass()
        self._ensure_no_vertical_clip()

    # ------------------------------------------------------------------
    # 数据加载、双向互算与参考计算
    # ------------------------------------------------------------------
    def _populate_missing_tree(self) -> None:
        self.missing_tree.delete(*self.missing_tree.get_children())
        for idx, row in enumerate(self.pending_rows):
            label = str(row['label'])
            ov = self.staged_thickness_overrides.get(label)
            thk_str = f"{ov:g} mm (改写)" if ov is not None else f"{float(row['thickness_mm']):g} mm"
            src_str = '本件改写（待重检）' if ov is not None else str(row.get('thickness_origin') or '')
            geom_str = f"R{float(row['radius_mm']):g} / {float(row['angle_degrees']):g}°"
            bends_str = f"{int(row.get('bend_count', 0))} 弯"
            status_str = _format_rule_status_label(row, overridden=(ov is not None))
            tags: list[str] = []
            if idx % 2 == 1:
                tags.append('stripe')
            tags.append('overridden' if ov is not None else 'missing')
            self.missing_tree.insert(
                '',
                'end',
                iid=str(idx),
                values=(label, thk_str, src_str, geom_str, bends_str, status_str),
                tags=tuple(tags),
            )
        if self.pending_rows:
            self._tree_programmatic_sel = '0'
            self.missing_tree.selection_set('0')

    def _active_spec_group(self) -> dict[str, Any] | None:
        if not self.spec_groups:
            return None
        cur_lbl = self.spec_var.get()
        if cur_lbl in self.spec_labels:
            return self.spec_groups[self.spec_labels.index(cur_lbl)]
        return self.spec_groups[0]

    def _on_missing_row_selected(self, _event: Any = None) -> None:
        sel = self.missing_tree.selection()
        if not sel:
            return
        if self._tree_programmatic_sel is not None and sel[0] == self._tree_programmatic_sel:
            self._tree_programmatic_sel = None
            return
        self._tree_programmatic_sel = None
        idx = int(sel[0])
        if not (0 <= idx < len(self.pending_rows)):
            return
        row = self.pending_rows[idx]
        key = (
            round(float(row['thickness_mm']), 4),
            round(float(row['radius_mm']), 4),
            round(float(row['angle_degrees']), 4),
            str(row.get('direction') or 'normal'),
        )
        for g_idx, grp in enumerate(self.spec_groups):
            if grp['key'] == key:
                target_lbl = self.spec_labels[g_idx]
                if self.spec_var.get() != target_lbl:
                    self.spec_var.set(target_lbl)
                    self._on_spec_changed()
                break

    def _on_spec_changed(self, _event: Any = None) -> None:
        grp = self._active_spec_group()
        if grp is None:
            return
        self._syncing_spec = True
        try:
            saved = self.spec_entries.get(grp['key'])
            if saved:
                self.param_mode_var.set(_PARAM_LABEL_BY_KEY.get(saved['mode'], _PARAM_MODE_CHOICES[0][0]))
                self.param_value_var.set(str(saved['raw_value']))
            else:
                self.param_value_var.set('')
        finally:
            self._syncing_spec = False
        self._sync_spec_pills()
        self._sync_mode_ui()
        self._refresh_reference_calc()
        self._on_param_value_changed()

    def _parse_vdie_mm(self, thickness_mm: float) -> float | None:
        raw = self.ref_vdie_var.get().strip().upper()
        if not raw or raw == '自动推荐':
            return None
        if raw.endswith('T'):
            try:
                mult = float(raw[:-1])
                if mult > 0:
                    return round(thickness_mm * mult, 2)
            except ValueError:
                return None
        try:
            v = float(raw)
            return v if v > 0 else None
        except ValueError:
            return None

    def _refresh_reference_calc(self) -> None:
        grp = self._active_spec_group()
        if grp is None:
            self.ref_summary_var.set('')
            self._ref_bd_hero_var.set('—')
            self._ref_k_line_var.set('')
            self._ref_ba_line_var.set('')
            self._ref_v_badge_var.set('推荐 V—')
            self.last_reference = None
            return
        t = float(grp['thickness_mm'])
        r = float(grp['radius_mm'])
        ang = float(grp['angle_degrees'])
        v_mm = self._parse_vdie_mm(t)
        mat = self.ref_material_var.get().strip() or safe_reference_materials()[0]
        try:
            rec = safe_recommend_bend_parameters(
                t,
                material=mat,
                radius_mm=r,
                angle_degrees=ang,
                v_die_mm=v_mm,
            )
            self.last_reference = rec
            used_v = float(rec.get('v_die_mm') or rec['recommended_v_die_mm'])
            rec_v = float(rec['recommended_v_die_mm'])
            if v_mm is None or math.isclose(used_v, rec_v, abs_tol=1e-2):
                v_tag = f'推荐下模 V{rec_v:g}'
            else:
                v_tag = f'V{used_v:g} · 推荐 V{rec_v:g}'
            self._ref_v_badge_var.set(v_tag)
            self._ref_bd_hero_var.set(f"{float(rec['bend_deduction_mm']):.2f} mm")
            self._ref_k_line_var.set(
                f"典型 K {float(rec['k_typical']):.3f}  (区间 {float(rec['k_min']):.2f}~{float(rec['k_max']):.2f})"
            )
            self._ref_ba_line_var.set(
                f"BA {float(rec['bend_allowance_mm']):.2f} mm · 推荐下模 V{rec_v:g}"
            )
            self.ref_summary_var.set(
                f"推荐下模 V{rec_v:g}（自然内R≈{rec['natural_radius_mm']:g}mm，R/t={rec['r_over_t']:.2f}） · "
                f"参考 K [{rec['k_min']:.2f}~{rec['k_max']:.2f}] (典型 {rec['k_typical']:.3f}) · "
                f"参考 BD={rec['bend_deduction_mm']:.2f}mm ({rec['deduction_factor']:.2f}×t) · BA={rec['bend_allowance_mm']:.2f}mm\n"
                f"依据：{rec['basis_note']}"
            )
        except Exception as exc:
            self.last_reference = None
            self._ref_bd_hero_var.set('—')
            self._ref_k_line_var.set('参考计算异常')
            self._ref_ba_line_var.set(str(exc))
            self._ref_v_badge_var.set('—')
            self.ref_summary_var.set(f'参考计算失败：{exc}')

    def fill_reference_into_input(self) -> bool:
        """仅由操作员主动点击时把参考计算值填入确认输入框（并重置确认勾选）。"""
        rec = self.last_reference
        if not isinstance(rec, dict):
            return False
        mode = _resolve_mode_key(self.param_mode_var.get())
        if mode == 'k_factor':
            val = f"{float(rec['k_typical']):.3f}"
        elif mode == 'bend_allowance':
            val = f"{float(rec['bend_allowance_mm']):.2f}"
        else:
            val = f"{float(rec['bend_deduction_mm']):.2f}"
        self.ack_var.set(False)
        self.param_value_var.set(val)
        try:
            self.param_value_entry.focus_set()
            self.param_value_entry.icursor('end')
        except Exception:
            pass
        return True

    # 兼容别名
    apply_reference_to_inputs = fill_reference_into_input

    def _on_param_mode_changed(self, _event: Any = None) -> None:
        self._in_mode_change = True
        try:
            self._sync_mode_ui()
            self.ack_var.set(False)
            self._on_param_value_changed()
        finally:
            self._in_mode_change = False

    def _on_param_value_changed(self, *_args: Any) -> None:
        if not self._syncing_spec:
            self.ack_var.set(False)
        grp = self._active_spec_group()
        if grp is None:
            return
        mode = _resolve_mode_key(self.param_mode_var.get())
        raw = self.param_value_var.get().strip()
        if not raw:
            self.spec_entries.pop(grp['key'], None)
            self._hero_state = 'missing'
            self._refresh_hero_shell()
            self.live_conv_var.set('请输入每弯扣除值（或点右侧「← 采用此参考扣除值」后再按实测微调）。')
            self._set_kpi_empty(grp, mode)
            self._set_warn_pill('')
            self._sync_action_buttons()
            return
        try:
            num = float(raw)
            if not math.isfinite(num):
                raise ValueError('必须为有限数值')
            kw: dict[str, Any] = {
                'thickness_mm': grp['thickness_mm'],
                'radius_mm': grp['radius_mm'],
                'angle_degrees': grp['angle_degrees'],
            }
            if mode == 'k_factor':
                kw['k_factor'] = num
            elif mode == 'bend_allowance':
                kw['bend_allowance_mm'] = num
            else:
                kw['bend_deduction_mm'] = num
            conv = safe_convert_bend_parameters(**kw)
        except Exception as exc:
            self.spec_entries.pop(grp['key'], None)
            self._hero_state = 'error'
            self._refresh_hero_shell()
            self.live_conv_var.set(f'数值无效：{exc}')
            self._set_kpi_empty(grp, mode)
            self._set_warn_pill(f'数值无效：{exc}', tone='danger')
            self._sync_action_buttons()
            return

        bd = float(conv['bend_deduction_mm'])
        ba = float(conv['bend_allowance_mm'])
        k_val = float(conv['k_factor'])
        ossb = float(conv['outside_setback_mm'])
        df = float(conv['deduction_factor'])
        r_over_t = float(grp['radius_mm']) / float(grp['thickness_mm'])

        self.live_conv_var.set(
            f"实时互算：每弯扣除 BD = {bd:.3f} mm ({df:.2f}×t)  ·  "
            f"折弯补偿 BA = {ba:.3f} mm  ·  等效 K = {k_val:.3f}  ·  OSSB = {ossb:.3f} mm"
        )
        self._ossb_inline_var.set(f'OSSB {ossb:.2f} mm · 2×OSSB {2.0 * ossb:.2f} mm')

        # 更新 4 枚等宽 KPI 胶囊
        self._kpi_cards['bd']['val_var'].set(f'{bd:.2f} mm')
        self._kpi_cards['bd']['sub_var'].set('输入基准' if mode == 'bend_deduction' else '每弯扣减')
        self._kpi_cards['ba']['val_var'].set(f'{ba:.2f} mm')
        self._kpi_cards['ba']['sub_var'].set(f'OSSB {ossb:.2f}mm')
        self._kpi_cards['k']['val_var'].set(f'{k_val:.3f}')
        self._kpi_cards['k']['sub_var'].set('超 [0,1]' if not (0.0 <= k_val <= 1.0) else ('输入基准' if mode == 'k_factor' else '中性层系数'))
        self._kpi_cards['ratio']['val_var'].set(f'{df:.2f} ×t')
        self._kpi_cards['ratio']['sub_var'].set(f'R/t {r_over_t:.2f}')

        danger_keys: set[str] = set()
        if ba <= 0:
            danger_keys.add('ba')
        if bd < 0:
            danger_keys.add('bd')
        if not (0.0 <= k_val <= 1.0):
            danger_keys.add('k')

        warns = list(conv.get('physical_warnings') or ())
        if float(grp['radius_mm']) > 0 and r_over_t < 0.2 and not any('R/t' in w or '内R/板厚' in w for w in warns):
            warns.append(f'内R/板厚={r_over_t:.2f} 偏小（<0.2），请注意折弯裂纹与实测回弹偏差。')

        severe_error = (ba <= 0) or (bd < 0)
        self._hero_state = 'error' if severe_error else 'valid'
        self._refresh_hero_shell()
        self._refresh_kpi_highlight(mode, danger_keys=danger_keys)

        if warns:
            # 最多展示前两条关键物理告警，保持语义胶囊紧凑不溢出
            shown_warns = [w for w in warns if ('BA' in w or 'BD' in w)] if severe_error else warns
            if not shown_warns:
                shown_warns = warns
            self._set_warn_pill('⚠ ' + '；'.join(shown_warns[:2]), tone='danger' if severe_error else 'warn')
        else:
            self._set_warn_pill('')

        valid_for_shop = bool(bd >= 0 and ba > 0)
        valid_for_explicit = bool(
            (mode == 'k_factor' and 0.0 <= num <= 1.0 and ba > 0)
            or (mode == 'bend_deduction' and num >= 0.0 and ba > 0)
            or (mode == 'bend_allowance' and num > 0.0)
        )
        self.spec_entries[grp['key']] = {
            'mode': mode,
            'raw_value': raw,
            'value': num,
            'converted': conv,
            'valid_for_shop': valid_for_shop,
            'valid_for_explicit': valid_for_explicit,
        }
        self._sync_action_buttons()

    # ------------------------------------------------------------------
    # 板厚就地修正与动作按钮同步
    # ------------------------------------------------------------------
    def stage_fix_selected_thickness(self) -> bool:
        from tkinter import messagebox

        sel = self.missing_tree.selection()
        if not sel:
            messagebox.showinfo('未选中零件', '请先在上方明细表中选中一个零件。', parent=self.window)
            return False
        thk = self._parse_fix_thickness()
        if thk is None:
            return False
        idx = int(sel[0])
        label = str(self.pending_rows[idx]['label'])
        self.staged_thickness_overrides[label] = thk
        self._after_stage_thickness_fix()
        return True

    def stage_fix_all_thickness(self) -> bool:
        thk = self._parse_fix_thickness()
        if thk is None:
            return False
        for row in self.pending_rows:
            self.staged_thickness_overrides[str(row['label'])] = thk
        self._after_stage_thickness_fix()
        return True

    def _parse_fix_thickness(self) -> float | None:
        from tkinter import messagebox

        raw = self.fix_thk_var.get().strip()
        try:
            val = float(raw)
            if not math.isfinite(val) or val <= 0 or val > 50:
                raise ValueError
            return val
        except ValueError:
            messagebox.showwarning('板厚无效', '请输入大于 0 的有效板厚（mm，如 2 / 3 / 4）。', parent=self.window)
            return None

    def _after_stage_thickness_fix(self) -> None:
        self._populate_missing_tree()
        cnt = len(self.staged_thickness_overrides)
        self.fix_status_var.set(f'已暂存 {cnt} 件板厚改写' if cnt else '')
        self._set_pill_state(self.apply_thk_fix_btn, bool(cnt))

    def submit_thickness_fixes_only(self) -> None:
        if not self.staged_thickness_overrides:
            return
        self.result = {
            'action': 'thickness_overrides_updated',
            'thickness_overrides': dict(self.staged_thickness_overrides),
        }
        self._close()

    def _all_specs_ready(self) -> bool:
        if not self.spec_groups:
            return False
        for grp in self.spec_groups:
            ent = self.spec_entries.get(grp['key'])
            if not ent or not ent.get('valid_for_shop'):
                return False
        return True

    def _all_specs_ready_for_explicit(self) -> bool:
        if not self.spec_groups:
            return False
        for grp in self.spec_groups:
            ent = self.spec_entries.get(grp['key'])
            if not ent or not ent.get('valid_for_explicit', ent.get('valid_for_shop')):
                return False
        return True

    def _can_apply_explicit_once(self) -> bool:
        if not self._all_specs_ready_for_explicit():
            return False
        if self.delivery_enabled:
            if any(self.spec_entries[g['key']]['mode'] != 'bend_deduction' for g in self.spec_groups):
                return False
        return True

    def _sync_action_buttons(self) -> None:
        total = len(self.spec_groups)
        ready_cnt = sum(
            1
            for g in self.spec_groups
            if (self.spec_entries.get(g['key']) or {}).get(
                'valid_for_explicit',
                (self.spec_entries.get(g['key']) or {}).get('valid_for_shop'),
            )
        )
        all_filled = total > 0 and ready_cnt >= total
        self._status_ready = all_filled
        if all_filled:
            self.spec_progress_var.set(f'✓ 已填 {ready_cnt}/{total}')
            status_bg, status_fg = self._c('OK_SOFT'), self._c('OK')
        else:
            self.spec_progress_var.set(f'已填规格 {ready_cnt}/{total}')
            status_bg, status_fg = self._c('WARN_SOFT'), self._c('WARN')
        try:
            self._status_lbl.configure(bg=status_bg, fg=status_fg)
        except Exception:
            pass
        if hasattr(self._status_pill, '_refresh_glass'):
            self._status_pill._refresh_glass()

        self._sync_spec_pills()

        all_ready_shop = self._all_specs_ready()
        acked = bool(self.ack_var.get())
        can_save = all_ready_shop and acked
        can_once = self._can_apply_explicit_once() and acked

        self._set_pill_state(self.save_shop_btn, can_save)
        self._set_pill_state(self.apply_once_btn, can_once)

        active_mode = _resolve_mode_key(self.param_mode_var.get())
        has_non_bd = (
            active_mode != 'bend_deduction'
            or any(
                (self.spec_entries.get(g['key']) or {}).get('mode', 'bend_deduction') != 'bend_deduction'
                for g in self.spec_groups
            )
        )
        if self.delivery_enabled and has_non_bd:
            note = '提示：已勾选同时导出下料 DXF，仅允许每弯扣除 BD；请改填「每弯扣除 BD」、取消同时导出下料 DXF，或点击「写入本厂扣除表并继续」。'
        elif total > 1 and ready_cnt < total:
            note = f'请依次切换上方全部 {total} 组规格胶囊并补齐参数后再确认继续。'
        else:
            note = ''
        self.delivery_note_var.set(note)
        if note:
            if not self._delivery_note_lbl.winfo_manager():
                self._delivery_note_lbl.grid(row=1, column=0, sticky='ew', pady=(3, 0))
            self._ensure_no_vertical_clip()
        else:
            self._delivery_note_lbl.grid_remove()

    # ------------------------------------------------------------------
    # 提交与关闭
    # ------------------------------------------------------------------
    def confirm_save_to_shop_table(self) -> None:
        from tkinter import messagebox

        if not (self._all_specs_ready() and self.ack_var.get()):
            return
        src_note = self.rule_source_var.get().strip() or '操作员在生成确认窗核对录入'
        saved_rules: list[dict[str, Any]] = []
        last_sha: str | None = None
        try:
            for grp in self.spec_groups:
                ent = self.spec_entries[grp['key']]
                conv = ent['converted']
                rid = f"factory-t{grp['thickness_mm']:g}-r{grp['radius_mm']:g}-a{grp['angle_degrees']:g}"
                res = _save_rule_to_shop_table(
                    {
                        'id': rid,
                        'thickness_mm': grp['thickness_mm'],
                        'radius_mm': grp['radius_mm'],
                        'angle_degrees': grp['angle_degrees'],
                        'deduction_mm': round(float(conv['bend_deduction_mm']), 4),
                        'direction': 'both',
                        'source': src_note,
                    },
                    confirm=True,
                )
                saved_rules.append(res['rule'])
                last_sha = res.get('table_sha256')
            if self.ctx is not None and hasattr(self.ctx, 'notify_craft_updated'):
                self.ctx.notify_craft_updated()
        except Exception as exc:
            messagebox.showerror('写入本厂扣除表失败', str(exc), parent=self.window)
            return

        self.result = {
            'action': 'saved_to_shop_table',
            'saved_rules': saved_rules,
            'thickness_overrides': dict(self.staged_thickness_overrides),
            'table_sha256': last_sha,
        }
        self._close()

    def confirm_explicit_once(self) -> None:
        if not (self._can_apply_explicit_once() and self.ack_var.get()):
            return
        mode_field = {
            'bend_deduction': 'bend_deduction_mm',
            'k_factor': 'k_factor',
            'bend_allowance': 'bend_allowance_mm',
        }
        part_bend_overrides: dict[str, dict[str, Any]] = {}
        for grp in self.spec_groups:
            ent = self.spec_entries[grp['key']]
            g_mode = str(ent['mode'])
            g_val = float(ent['value'])
            field = mode_field[g_mode]
            for label in grp['labels']:
                part_bend_overrides[str(label)] = {
                    'mode': g_mode,
                    field: g_val,
                }
        first = self.spec_entries[self.spec_groups[0]['key']]
        mode = str(first['mode'])
        val = float(first['value'])
        single_group = len(self.spec_groups) == 1
        payload: dict[str, Any] = {
            'action': 'explicit_once',
            'part_bend_overrides': part_bend_overrides,
            'thickness_overrides': dict(self.staged_thickness_overrides),
        }
        if single_group:
            payload.update({
                'bend_mode': mode,
                'value': val,
                'k_factor': val if mode == 'k_factor' else None,
                'bend_deduction_mm': val if mode == 'bend_deduction' else None,
                'bend_allowance_mm': val if mode == 'bend_allowance' else None,
                'converted': dict(first['converted']),
            })
        else:
            payload.update({
                'bend_mode': 'per_part_overrides',
                'value': None,
                'k_factor': None,
                'bend_deduction_mm': None,
                'bend_allowance_mm': None,
                'converted': {
                    str(label): dict(self.spec_entries[grp['key']]['converted'])
                    for grp in self.spec_groups
                    for label in grp['labels']
                },
            })
        self.result = payload
        self._close()

    def cancel(self) -> None:
        self.result = None
        self._close()

    def _close(self) -> None:
        try:
            self.window.grab_release()
        except Exception:
            pass
        try:
            if self.window.winfo_exists():
                self.window.destroy()
        except Exception:
            pass


def open_sheet_bend_confirm_dialog(
    parent: Any,
    *,
    pending_rows: Sequence[dict[str, Any]],
    tokens: dict[str, str],
    ctx: Any = None,
    family: str = 'Microsoft YaHei UI',
    mono_family: str = 'Cascadia Mono',
    default_thickness_hint: float | None = None,
    delivery_enabled: bool = False,
) -> dict[str, Any] | None:
    """弹出「折弯工艺参数待确认」引导窗并阻塞等待操作员选择结果；取消返回 None。"""
    if not pending_rows:
        return None
    from ui.apple_ui import is_dark_hex, run_modal_wait

    ctrl = SheetBendConfirmDialog(
        parent,
        pending_rows=pending_rows,
        tokens=tokens,
        ctx=ctx,
        family=family,
        mono_family=mono_family,
        default_thickness_hint=default_thickness_hint,
        delivery_enabled=delivery_enabled,
        modal=False,
    )
    dark_mode = is_dark_hex(ctrl._c('BG'))
    run_modal_wait(
        ctrl.window,
        parent,
        focus_widget=ctrl.param_value_entry,
        theme_name='dark' if dark_mode else 'light',
        palette=ctrl.tokens,
    )
    return ctrl.result
