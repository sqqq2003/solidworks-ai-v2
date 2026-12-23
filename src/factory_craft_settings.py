# -*- coding: utf-8 -*-
"""本厂工艺参数配置中心：折弯扣除规则、材料密度与批量导出默认设置（只读基底 + 用户偏好持久化）。"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path
from typing import Any

from factory_bend_rules import invalidate_shop_table_cache, load_factory_bend_rules
from sheet_nesting_cost import DEFAULT_COST_RATES
import user_settings

CRAFT_SETTINGS_KEY = 'factory_craft'
DEFAULT_RULES_JSON = Path(__file__).resolve().parents[1] / 'config' / 'factory_bend_rules.json'

DEFAULT_MATERIALS: list[dict[str, Any]] = [
    {'name': '碳钢板 (Q235B)', 'density_g_cm3': 7.85, 'default': True},
    {'name': '304不锈钢', 'density_g_cm3': 7.93, 'default': False},
    {'name': '6061铝合金', 'density_g_cm3': 2.70, 'default': False},
]

def _detect_initial_chutu_template_dir() -> str:
    import os
    for raw in (
        os.environ.get('SW_AI_CHUTU_TEMPLATE_DIR') or '',
        str(Path(__file__).resolve().parents[1] / 'templates' / 'chutu'),
        r'D:\工程\出图自动化',
    ):
        txt = str(raw).strip()
        if not txt:
            continue
        try:
            p = Path(txt).expanduser()
            if p.is_dir():
                return str(p)
        except OSError:
            continue
    return ''


DEFAULT_EXPORT_PREFS: dict[str, Any] = {
    'group_by_thickness': True,
    'export_bend_reference': True,
    'filename_pattern': '{thickness}T-{name}-x{qty}.dxf',
    'bar_stock_length_mm': 6000.0,
    'default_chutu_template_dir': '',
    'default_drawing_prefix': '',
    'default_tolerance_note': '未注公差按 GB/T 1804-m（待工程确认）',
}


def _read_builtin_bend_rules() -> list[dict[str, Any]]:
    if DEFAULT_RULES_JSON.is_file():
        loaded = load_factory_bend_rules(DEFAULT_RULES_JSON)
        rules = (loaded.get('table') or {}).get('rules') or []
        return [copy.deepcopy(dict(row)) for row in rules if isinstance(row, dict)]
    return []


def default_craft_config() -> dict[str, Any]:
    """Build the default Factory Craft Settings config from read-only confirmed rules."""
    prefs = copy.deepcopy(DEFAULT_EXPORT_PREFS)
    prefs['default_chutu_template_dir'] = _detect_initial_chutu_template_dir()
    return {
        'schema_version': 1,
        'bend_rules': _read_builtin_bend_rules(),
        'materials': copy.deepcopy(DEFAULT_MATERIALS),
        'export_prefs': prefs,
        'cost_rates': copy.deepcopy(DEFAULT_COST_RATES),
    }


def validate_craft_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a Factory Craft Settings mapping; raises ValueError on invalid values."""
    if not isinstance(cfg, dict):
        raise ValueError('工艺配置必须是字典对象')

    raw_rules = cfg.get('bend_rules')
    if not isinstance(raw_rules, list):
        raise ValueError('bend_rules 必须是规则列表')

    norm_rules: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for row in raw_rules:
        if not isinstance(row, dict):
            raise ValueError('每条折弯扣除规则必须是对象')
        rid = str(row.get('id') or '').strip()
        if not rid or rid in seen_ids:
            raise ValueError(f'折弯扣除规则 ID 缺失或重复：{rid!r}')
        seen_ids.add(rid)

        if any(isinstance(row.get(k), bool) for k in ('thickness_mm', 'radius_mm', 'angle_degrees', 'deduction_mm')):
            raise ValueError(f'规则 {rid} 数值参数不能为布尔值')
        try:
            t_val = float(row.get('thickness_mm'))
            r_val = float(row.get('radius_mm'))
            a_val = float(row.get('angle_degrees'))
            bd_val = float(row.get('deduction_mm'))
        except (TypeError, ValueError) as exc:
            raise ValueError(f'规则 {rid} 缺少合法数值参数') from exc

        if not (math.isfinite(t_val) and t_val > 0):
            raise ValueError(f'规则 {rid} 板厚必须 > 0 mm')
        if not (math.isfinite(r_val) and r_val > 0):
            raise ValueError(f'规则 {rid} 折弯内R 必须 > 0 mm')
        if not (math.isfinite(a_val) and 0 < a_val < 180):
            raise ValueError(f'规则 {rid} 折弯角度必须在 (0, 180) 度之间')
        if not (math.isfinite(bd_val) and bd_val >= 0):
            raise ValueError(f'规则 {rid} 扣除量必须 >= 0 mm')

        position = str(row.get('position') or 'centerline').strip()
        if position != 'centerline':
            raise ValueError(f'规则 {rid} 折弯线位置仅支持 centerline（中心折弯线）')
        per_bend = row.get('per_bend', True)
        if per_bend is not True:
            raise ValueError(f'规则 {rid} 必须采用 per_bend=True（每弯扣除）')
        confirmed = row.get('confirmed')
        if type(confirmed) is not bool:
            raise ValueError(f'规则 {rid} 的 confirmed 字段必须为布尔值')

        source = str(row.get('source') or '').strip() or '工艺参数页自定义规则'
        material = str(row.get('material') or '本厂固定工艺（材料牌号待确认）').strip()
        process = str(row.get('process') or '本厂-R1-90度-每弯扣除').strip()
        direction = str(row.get('direction') or 'both').strip()
        if direction not in {'normal', 'reverse', 'both'}:
            raise ValueError(f'规则 {rid} 方向无效：{direction}')

        clean_rule: dict[str, Any] = {
            'id': rid,
            'material': material,
            'process': process,
            'thickness_mm': t_val,
            'radius_mm': r_val,
            'angle_degrees': a_val,
            'deduction_mm': bd_val,
            'direction': direction,
            'position': 'centerline',
            'per_bend': True,
            'source': source,
            'confirmed': confirmed,
        }
        for opt_k in ('ba_crosscheck_mm', 'k_crosscheck_approx'):
            if opt_k in row and row[opt_k] is not None:
                clean_rule[opt_k] = row[opt_k]
        norm_rules.append(clean_rule)

    raw_mats = cfg.get('materials')
    if raw_mats is None:
        norm_mats = copy.deepcopy(DEFAULT_MATERIALS)
    elif isinstance(raw_mats, list) and raw_mats:
        norm_mats = []
        seen_mats: set[str] = set()
        for m in raw_mats:
            if not isinstance(m, dict):
                raise ValueError('材料条目必须是对象')
            mname = str(m.get('name') or '').strip()
            if not mname or mname in seen_mats:
                raise ValueError(f'材料名称无效或重复：{mname!r}')
            seen_mats.add(mname)
            try:
                dens = float(m.get('density_g_cm3'))
            except (TypeError, ValueError) as exc:
                raise ValueError(f'材料 {mname} 密度必须是数字') from exc
            if not (math.isfinite(dens) and dens > 0):
                raise ValueError(f'材料 {mname} 密度必须 > 0 g/cm³')
            norm_mats.append({
                'name': mname,
                'density_g_cm3': round(dens, 4),
                'default': bool(m.get('default', False)),
            })
        if not any(m['default'] for m in norm_mats):
            norm_mats[0]['default'] = True
    else:
        raise ValueError('materials 必须是非空列表')

    raw_prefs = cfg.get('export_prefs') if isinstance(cfg.get('export_prefs'), dict) else {}
    prefs = copy.deepcopy(DEFAULT_EXPORT_PREFS)
    if 'default_chutu_template_dir' not in raw_prefs:
        prefs['default_chutu_template_dir'] = _detect_initial_chutu_template_dir()
    prefs.update({k: raw_prefs[k] for k in raw_prefs if k in prefs})
    prefs['group_by_thickness'] = bool(prefs.get('group_by_thickness', True))
    prefs['export_bend_reference'] = bool(prefs.get('export_bend_reference', True))
    pattern = str(prefs.get('filename_pattern') or '').strip()
    if '{name}' not in pattern:
        raise ValueError('文件名模板必须包含 {name} 占位符')
    if not pattern.lower().endswith('.dxf'):
        pattern = pattern + '.dxf'
    prefs['filename_pattern'] = pattern
    try:
        bar_len = float(prefs.get('bar_stock_length_mm', 6000.0))
    except (TypeError, ValueError) as exc:
        raise ValueError('定尺型材长度必须是数字') from exc
    if not (math.isfinite(bar_len) and bar_len > 0):
        raise ValueError('定尺型材长度必须 > 0 mm')
    prefs['bar_stock_length_mm'] = bar_len
    prefs['default_chutu_template_dir'] = str(prefs.get('default_chutu_template_dir') or '').strip()
    prefs['default_drawing_prefix'] = str(prefs.get('default_drawing_prefix') or '').strip()
    prefs['default_tolerance_note'] = str(prefs.get('default_tolerance_note') or '').strip()

    raw_cost = cfg.get('cost_rates') if isinstance(cfg.get('cost_rates'), dict) else {}
    cost = copy.deepcopy(DEFAULT_COST_RATES)
    for k in (
        'stock_sheet_width_mm',
        'stock_sheet_length_mm',
        'kerf_mm',
        'sheet_margin_mm',
        'default_material_rmb_per_kg',
        'default_laser_rmb_per_meter',
        'pierce_rmb_each',
        'bend_rmb_per_hit',
    ):
        if k in raw_cost and raw_cost[k] is not None:
            if isinstance(raw_cost[k], bool):
                raise ValueError(f'cost_rates.{k} 不能为布尔值')
            try:
                val = float(raw_cost[k])
            except (TypeError, ValueError) as exc:
                raise ValueError(f'cost_rates.{k} 必须是数字') from exc
            min_ok = (val > 0) if k in {'stock_sheet_width_mm', 'stock_sheet_length_mm'} else (val >= 0)
            if not (math.isfinite(val) and min_ok):
                raise ValueError(f'cost_rates.{k} 数值范围无效：{val}')
            cost[k] = round(val, 4)
    for map_k in ('material_rmb_per_kg', 'laser_rmb_per_meter_by_thickness'):
        if isinstance(raw_cost.get(map_k), dict):
            merged_map = dict(cost[map_k])
            for mk, mv in raw_cost[map_k].items():
                if isinstance(mv, bool):
                    raise ValueError(f'cost_rates.{map_k}[{mk}] 不能为布尔值')
                fv = float(mv)
                if not (math.isfinite(fv) and fv >= 0):
                    raise ValueError(f'cost_rates.{map_k}[{mk}] 必须 >= 0')
                merged_map[str(mk)] = round(fv, 4)
            cost[map_k] = merged_map
    cost['rate_source'] = str(raw_cost.get('rate_source') or cost['rate_source']).strip()

    return {
        'schema_version': 1,
        'bend_rules': norm_rules,
        'materials': norm_mats,
        'export_prefs': prefs,
        'cost_rates': cost,
    }


def load_craft_config() -> dict[str, Any]:
    """Load persisted Factory Craft Settings merged over read-only confirmed defaults."""
    base = default_craft_config()
    stored = user_settings.load_settings()
    raw = stored.get(CRAFT_SETTINGS_KEY) if isinstance(stored, dict) else None
    if not isinstance(raw, dict):
        return base
    merged = {
        'schema_version': 1,
        'bend_rules': raw.get('bend_rules') if isinstance(raw.get('bend_rules'), list) else base['bend_rules'],
        'materials': raw.get('materials') if isinstance(raw.get('materials'), list) and raw.get('materials') else base['materials'],
        'export_prefs': {
            **base['export_prefs'],
            **(raw.get('export_prefs') if isinstance(raw.get('export_prefs'), dict) else {}),
        },
        'cost_rates': {
            **base['cost_rates'],
            **(raw.get('cost_rates') if isinstance(raw.get('cost_rates'), dict) else {}),
        },
    }
    try:
        return validate_craft_config(merged)
    except ValueError:
        return base


def save_craft_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Validate and persist craft settings under ``settings.json['factory_craft']``."""
    clean = validate_craft_config(cfg)
    stored = user_settings.load_settings()
    if not isinstance(stored, dict):
        stored = {}
    stored = dict(stored)
    stored[CRAFT_SETTINGS_KEY] = clean
    if not user_settings.save_settings(stored):
        raise OSError('无法写入工艺参数配置到 settings.json')
    invalidate_shop_table_cache()
    return clean


def reset_craft_config() -> dict[str, Any]:
    """Restore default craft settings (removing user overrides) and persist."""
    clean = default_craft_config()
    stored = user_settings.load_settings()
    if isinstance(stored, dict):
        stored = dict(stored)
        stored.pop(CRAFT_SETTINGS_KEY, None)
        if not user_settings.save_settings(stored):
            raise OSError('无法重置工艺参数配置')
    invalidate_shop_table_cache()
    return clean


def match_craft_bend_rule(
    thickness_mm: float,
    radius_mm: float = 1.0,
    angle_degrees: float = 90.0,
    *,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Exact match on (thickness_mm, radius_mm, angle_degrees); never interpolates."""
    if any(not isinstance(v, (int, float)) or not math.isfinite(float(v)) for v in (thickness_mm, radius_mm, angle_degrees)):
        raise ValueError('折弯匹配参数必须为有限数值')
    active_cfg = validate_craft_config(cfg) if cfg is not None else load_craft_config()
    t_q, r_q, a_q = float(thickness_mm), float(radius_mm), float(angle_degrees)
    hits = [
        row for row in active_cfg.get('bend_rules') or ()
        if math.isclose(float(row['thickness_mm']), t_q, rel_tol=0.0, abs_tol=1e-3)
        and math.isclose(float(row['radius_mm']), r_q, rel_tol=0.0, abs_tol=1e-3)
        and math.isclose(float(row['angle_degrees']), a_q, rel_tol=0.0, abs_tol=1e-3)
    ]
    if len(hits) > 1:
        return {
            'matched': False,
            'confirmed': False,
            'status': 'ambiguous_rules',
            'label': '命中多条折弯扣除规则（请先去重确认）',
        }
    if not hits:
        return {
            'matched': False,
            'confirmed': False,
            'status': 'pending_confirmation',
            'label': f'本厂扣除表未覆盖 ({t_q:g}mm / R{r_q:g} / {a_q:g}°，待确认)',
        }
    row = dict(hits[0])
    bd = float(row['deduction_mm'])
    conf = bool(row['confirmed'])
    return {
        'matched': True,
        'confirmed': conf,
        'status': 'ready' if conf else 'pending_confirmation',
        'rule_id': row['id'],
        'deduction_mm': bd,
        'label': f"R{r_q:g}/{a_q:g}° BD={bd:g}mm ({'已确认' if conf else '待确认'})",
        'rule': row,
    }


def export_craft_config_file(path: str | Path, cfg: dict[str, Any] | None = None) -> Path:
    """Export validated craft settings to a standalone JSON file for team sharing."""
    clean = validate_craft_config(cfg) if cfg is not None else load_craft_config()
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding='utf-8')
    return target


def import_craft_config_file(path: str | Path) -> dict[str, Any]:
    """Read, validate, and save a craft settings JSON file."""
    src = Path(path).expanduser().resolve(strict=True)
    raw = json.loads(src.read_text(encoding='utf-8-sig'))
    return save_craft_config(raw)


def upsert_craft_bend_rule(rule_dict: dict[str, Any], *, confirm: bool = False) -> dict[str, Any]:
    """按几何键 (t, R, angle, direction) 去重更新或追加折弯扣除规则并原子保存。

    confirm 默认为 False：必须由调用方显式传入 confirm=True 才会落盘为已确认规则。
    """
    if not isinstance(rule_dict, dict):
        raise ValueError('折弯扣除规则必须是字典对象')
    if type(confirm) is not bool:
        raise ValueError('confirm 必须为布尔值')
    for k in ('thickness_mm', 'radius_mm', 'angle_degrees', 'deduction_mm'):
        if isinstance(rule_dict.get(k), bool):
            raise ValueError(f'折弯规则参数 {k} 不能为布尔值')
    try:
        t_val = float(rule_dict.get('thickness_mm'))
        r_val = float(rule_dict.get('radius_mm'))
        a_val = float(rule_dict.get('angle_degrees'))
        bd_val = float(rule_dict.get('deduction_mm'))
    except (TypeError, ValueError) as exc:
        raise ValueError('折弯规则缺少合法数值参数 (thickness_mm/radius_mm/angle_degrees/deduction_mm)') from exc

    from bend_allowance import resolve_fixed_bend_deduction
    from factory_bend_rules import shop_bend_table_sha256

    direction = str(rule_dict.get('direction') or 'both').strip()
    if direction not in {'normal', 'reverse', 'both'}:
        raise ValueError(f'折弯方向无效：{direction}')
    material = str(rule_dict.get('material') or '本厂固定工艺（材料牌号待确认）').strip()
    process = str(rule_dict.get('process') or f'本厂-R{r_val:g}-{a_val:g}度-每弯扣除').strip()
    source = str(rule_dict.get('source') or '').strip() or (
        '操作员确认写入本厂扣除表' if confirm else '工艺参数草稿（待车间确认）'
    )

    # 校验扣除量在几何/物理上有效（BA > 0），同时算出校验预览值
    _, preview = resolve_fixed_bend_deduction(
        thickness_mm=t_val,
        radius_mm=r_val,
        angle_degrees=a_val,
        deduction_mm=bd_val,
        material_name=material,
    )

    cfg = copy.deepcopy(load_craft_config())
    rules: list[dict[str, Any]] = list(cfg.get('bend_rules') or [])

    requested_id = str(rule_dict.get('id') or '').strip()
    auto_id = f"custom-t{t_val:g}-r{r_val:g}-a{a_val:g}".replace('.', 'p')
    if direction != 'both':
        auto_id = f"{auto_id}-{direction}"

    def _same_geom(row: dict[str, Any]) -> bool:
        row_dir = str(row.get('direction') or 'both').strip()
        dir_match = (row_dir == direction) or (direction == 'both') or (row_dir == 'both')
        return (
            dir_match
            and math.isclose(float(row['thickness_mm']), t_val, rel_tol=0.0, abs_tol=1e-6)
            and math.isclose(float(row['radius_mm']), r_val, rel_tol=0.0, abs_tol=1e-6)
            and math.isclose(float(row['angle_degrees']), a_val, rel_tol=0.0, abs_tol=1e-6)
        )

    matched_indices = [i for i, row in enumerate(rules) if _same_geom(row)]
    if matched_indices:
        keep_idx = matched_indices[0]
        final_id = requested_id or str(rules[keep_idx].get('id') or auto_id)
    else:
        keep_idx = None
        final_id = requested_id or auto_id

    # 若 requested_id 命中了其他不同几何行，需避免重复 ID
    if any(
        str(row.get('id') or '') == final_id and i not in matched_indices
        for i, row in enumerate(rules)
    ):
        suffix = 2
        candidate_id = f"{final_id}-{suffix}"
        existing_ids = {str(r.get('id') or '') for r in rules}
        while candidate_id in existing_ids:
            suffix += 1
            candidate_id = f"{final_id}-{suffix}"
        final_id = candidate_id

    new_rule: dict[str, Any] = {
        'id': final_id,
        'material': material,
        'process': process,
        'thickness_mm': round(t_val, 4),
        'radius_mm': round(r_val, 4),
        'angle_degrees': round(a_val, 3),
        'deduction_mm': round(bd_val, 4),
        'direction': direction,
        'position': 'centerline',
        'per_bend': True,
        'source': source,
        'confirmed': confirm,
        'ba_crosscheck_mm': round(preview.bend_allowance_mm, 3),
        'k_crosscheck_approx': round(preview.k_factor, 3),
    }

    if keep_idx is not None:
        rules[keep_idx] = new_rule
        for dup_idx in reversed(matched_indices[1:]):
            rules.pop(dup_idx)
    else:
        rules.append(new_rule)

    cfg['bend_rules'] = rules
    saved_cfg = save_craft_config(cfg)
    saved_rule = next(r for r in saved_cfg['bend_rules'] if r['id'] == final_id)
    return {
        'rule': dict(saved_rule),
        'config': saved_cfg,
        'table_sha256': shop_bend_table_sha256(),
    }
