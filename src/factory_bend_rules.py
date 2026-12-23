"""Exact, confirmed factory deduction selection. No built-in production values."""
import hashlib
import json
import math
import os
from pathlib import Path
import threading
from bend_allowance import resolve_fixed_bend_deduction

_SHOP_TABLE_LOCK = threading.RLock()
_SHOP_TABLE_CACHE = {'key': None, 'value': None}


def invalidate_shop_table_cache():
    """Clear the in-process active shop bend table cache (e.g. after saving craft settings)."""
    with _SHOP_TABLE_LOCK:
        _SHOP_TABLE_CACHE['key'] = None
        _SHOP_TABLE_CACHE['value'] = None


def _digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()


def load_factory_bend_rules(path):
    path=Path(path).resolve(strict=True)
    with path.open('rb') as stream:data=stream.read(1024*1024+1)
    if len(data)>1024*1024:raise ValueError('factory bend table exceeds 1 MB')
    table=json.loads(data.decode('utf-8-sig'))
    if not isinstance(table,dict) or table.get('schema_version')!=1 or table.get('units')!='mm':raise ValueError('factory table schema/units must be confirmed millimetres')
    if not isinstance(table.get('rules'),list) or len(table['rules'])>10000:raise ValueError('bounded factory rule list required')
    return {'table':table,'file_sha256':hashlib.sha256(data).hexdigest()}


_ORIG_LOAD_FACTORY_BEND_RULES = load_factory_bend_rules


def select_factory_bend_rule(table,*,material,process,thickness_mm,radius_mm,angle_degrees,direction,_table_sha256=None):
    if table.get('schema_version')!=1 or table.get('units')!='mm' or not isinstance(table.get('rules'),list):raise ValueError('invalid factory table')
    if not isinstance(material,str) or not material.strip() or not isinstance(process,str) or not process.strip():raise ValueError('explicit material and process required')
    if direction not in {'normal','reverse'}:raise ValueError('explicit bend direction required')
    wanted={'thickness_mm':thickness_mm,'radius_mm':radius_mm,'angle_degrees':angle_degrees}
    for name,value in wanted.items():
        if type(value) not in (int,float) or not math.isfinite(value):raise ValueError(name+' must be finite')
    matches=[];ids=set()
    for row in table['rules']:
        if not isinstance(row,dict) or not isinstance(row.get('id'),str) or not row['id'] or row['id'] in ids:raise ValueError('factory rows require unique IDs')
        ids.add(row['id'])
        if row.get('material')!=material.strip() or row.get('process')!=process.strip():continue
        for key in wanted:
            if type(row.get(key)) not in (int,float) or not math.isfinite(row[key]):raise ValueError('invalid factory '+key)
        if row.get('direction') not in {direction,'both'}:continue
        if all(math.isclose(float(row[k]),float(v),rel_tol=0,abs_tol=1e-6) for k,v in wanted.items()):matches.append(row)
    if len(matches)>1:raise ValueError('multiple factory rules match; do not choose the first')
    table_sha = _table_sha256 if isinstance(_table_sha256, str) and _table_sha256 else _digest(table)
    result={'status':'pending_confirmation','table_sha256':table_sha,'material':material.strip(),
            'process':process.strip(),'direction':direction,**wanted,'pending':[],'native_write_allowed':False}
    if not matches:
        result['pending']=['factory_bend_rule_missing'];return result
    row=matches[0]
    if (row.get('position')!='centerline' or row.get('per_bend') is not True
            or not isinstance(row.get('source'),str) or not row['source'].strip()
            or type(row.get('confirmed')) is not bool):raise ValueError('factory rule needs centerline, per-bend basis, source and confirmation')
    spec,preview=resolve_fixed_bend_deduction(thickness_mm=thickness_mm,radius_mm=radius_mm,
        angle_degrees=angle_degrees,deduction_mm=row.get('deduction_mm'),material_name=material)
    result.update(rule=dict(row),rule_sha256=_digest(row),deduction_mm=spec.bend_deduction_mm,
                  equivalent_k_preview_only=preview.k_factor)
    if not row['confirmed']:result['pending']=['factory_bend_rule_unconfirmed']
    else:result['status']='ready'
    return result


def verify_factory_selection(selection,*,thickness_mm,radius_mm,angle_degrees,flip_direction):
    if not isinstance(selection,dict) or selection.get('status')!='ready' or selection.get('pending'):
        raise ValueError('factory selection is not confirmed')
    row=selection.get('rule',{})
    if selection.get('rule_sha256')!=_digest(row):raise ValueError('factory row changed')
    expected=select_factory_bend_rule({'schema_version':1,'units':'mm','rules':[row]},material=selection['material'],
        process=selection['process'],thickness_mm=thickness_mm,radius_mm=radius_mm,angle_degrees=angle_degrees,
        direction='reverse' if flip_direction else 'normal')
    if expected['status']!='ready' or expected.get('rule_sha256')!=selection['rule_sha256'] or expected.get('deduction_mm')!=selection.get('deduction_mm'):
        raise ValueError('factory rule does not match this material/process/geometry/direction')
    return row


_BASELINE_RULES_PATH = Path(__file__).resolve().parents[1] / 'config' / 'factory_bend_rules.json'


def _path_stat_sig(path: Path | str):
    key_str = str(path)
    try:
        st = os.stat(key_str)
        return (key_str, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    except OSError:
        return (key_str, None, None, None, None)


def _shop_table_cache_key(baseline_path: Path):
    if load_factory_bend_rules is not _ORIG_LOAD_FACTORY_BEND_RULES:
        return None
    try:
        import user_settings
        loader = getattr(user_settings, 'load_settings', None)
        if (
            loader is None
            or getattr(loader, '__module__', '') != 'user_settings'
            or getattr(loader, '__name__', '') != 'load_settings'
        ):
            return None
        settings_file = user_settings.settings_path()
    except Exception:
        return None
    return (
        _path_stat_sig(baseline_path),
        _path_stat_sig(settings_file),
        os.environ.get('LOCALAPPDATA'),
        os.environ.get('APPDATA'),
        os.environ.get('SW_AI_CHUTU_TEMPLATE_DIR'),
    )


def _load_active_shop_table_entry():
    """Load active shop bend table with mtime/size-validated in-process caching."""
    path = _BASELINE_RULES_PATH
    cache_key = _shop_table_cache_key(path)
    if cache_key is not None:
        with _SHOP_TABLE_LOCK:
            if _SHOP_TABLE_CACHE['key'] == cache_key and _SHOP_TABLE_CACHE['value'] is not None:
                return _SHOP_TABLE_CACHE['value']

    loaded=load_factory_bend_rules(path);baseline=loaded['table'];base_sha=loaded['file_sha256']
    active_table = baseline
    active_sha = base_sha
    is_custom = False
    try:
        import user_settings
        from factory_craft_settings import CRAFT_SETTINGS_KEY, validate_craft_config
        stored=user_settings.load_settings()
        raw=stored.get(CRAFT_SETTINGS_KEY) if isinstance(stored,dict) else None
        if isinstance(raw,dict) and isinstance(raw.get('bend_rules'),list):
            defaults={'schema_version':1,'bend_rules':baseline.get('rules') or [],'materials':[{'name':'碳钢板 (Q235B)','density_g_cm3':7.85,'default':True}]}
            raw_prefs = dict(raw.get('export_prefs')) if isinstance(raw.get('export_prefs'), dict) else {}
            raw_prefs.setdefault('default_chutu_template_dir', '')
            candidate={'schema_version':1,'bend_rules':raw.get('bend_rules'),
                       'materials':raw.get('materials') if isinstance(raw.get('materials'),list) and raw.get('materials') else defaults['materials'],
                       'export_prefs':raw_prefs}
            cfg=validate_craft_config(candidate)
            custom_rules=list(cfg.get('bend_rules') or ())
            if custom_rules!=(baseline.get('rules') or []):
                active_table={'schema_version':1,'units':'mm','selection_material':baseline['selection_material'],
                              'selection_process':baseline['selection_process'],'rules':custom_rules}
                active_sha=_digest(active_table)
                is_custom=True
    except Exception:
        active_table = baseline
        active_sha = base_sha
        is_custom = False

    entry = {
        'table': active_table,
        'table_file_sha256': active_sha,
        'table_sha256': active_sha if is_custom else _digest(active_table),
        'is_custom': is_custom,
        'covered_summary': _format_covered_summary(active_table),
    }
    if cache_key is not None:
        with _SHOP_TABLE_LOCK:
            _SHOP_TABLE_CACHE['key'] = cache_key
            _SHOP_TABLE_CACHE['value'] = entry
    return entry


def _load_active_shop_table():
    """Load active factory bend rules: user-saved Craft Settings over baseline JSON."""
    entry = _load_active_shop_table_entry()
    return entry['table'], entry['table_file_sha256'], entry['is_custom']


def get_active_shop_table_snapshot():
    """Return a read-only active shop bend table snapshot for batch UI coverage checks."""
    return dict(_load_active_shop_table_entry())


def shop_bend_table_sha256():
    return _load_active_shop_table_entry()['table_file_sha256']


def _format_covered_summary(table) -> str:
    items = []
    for row in table.get('rules') or ():
        if not isinstance(row, dict) or row.get('confirmed') is not True:
            continue
        t_v = row.get('thickness_mm')
        r_v = row.get('radius_mm')
        a_v = row.get('angle_degrees')
        bd_v = row.get('deduction_mm')
        if all(type(v) in (int, float) and math.isfinite(v) for v in (t_v, r_v, a_v, bd_v)):
            items.append(f"{float(t_v):g}T/R{float(r_v):g}/{float(a_v):g}°(BD={float(bd_v):g})")
    if not items:
        return '无已确认规则'
    if len(items) > 8:
        return '、'.join(items[:8]) + f' 等共{len(items)}条'
    return '、'.join(items)


def _select_active_shop_rule(table, is_custom, thickness_mm, radius_mm, angle_degrees, direction, *, table_sha256=None):
    selection = select_factory_bend_rule(
        table,
        material=table['selection_material'],
        process=table['selection_process'],
        thickness_mm=thickness_mm,
        radius_mm=radius_mm,
        angle_degrees=angle_degrees,
        direction=direction,
        _table_sha256=table_sha256,
    )
    if selection['status'] != 'ready' and is_custom and selection.get('pending') == ['factory_bend_rule_missing']:
        wanted = {'thickness_mm': thickness_mm, 'radius_mm': radius_mm, 'angle_degrees': angle_degrees}
        if all(type(wanted[k]) in (int, float) and math.isfinite(wanted[k]) for k in wanted):
            geom_matches = [
                row for row in table['rules']
                if isinstance(row, dict)
                and row.get('direction') in {direction, 'both'}
                and all(math.isclose(float(row[k]), float(wanted[k]), rel_tol=0, abs_tol=1e-6) for k in wanted)
            ]
            if len(geom_matches) > 1:
                return None, 'ambiguous_rules'
            if len(geom_matches) == 1:
                matched = geom_matches[0]
                selection = select_factory_bend_rule(
                    table,
                    material=str(matched.get('material') or ''),
                    process=str(matched.get('process') or ''),
                    thickness_mm=thickness_mm,
                    radius_mm=radius_mm,
                    angle_degrees=angle_degrees,
                    direction=direction,
                    _table_sha256=table_sha256,
                )
    if selection['status'] == 'ready':
        return selection, 'ready'
    if selection.get('pending') == ['factory_bend_rule_unconfirmed']:
        return selection, 'unconfirmed_rule'
    return selection, 'missing_rule'


def _unpack_active_table_snapshot(active_table):
    if active_table is None:
        return _load_active_shop_table_entry()
    if isinstance(active_table, dict) and 'table' in active_table and 'table_file_sha256' in active_table:
        tbl = active_table['table']
        return {
            'table': tbl,
            'table_file_sha256': active_table['table_file_sha256'],
            'table_sha256': active_table.get('table_sha256') or _digest(tbl),
            'is_custom': bool(active_table.get('is_custom', False)),
            'covered_summary': active_table.get('covered_summary') or _format_covered_summary(tbl),
        }
    if isinstance(active_table, tuple) and len(active_table) == 3:
        tbl, tsha, is_cust = active_table
        return {
            'table': tbl,
            'table_file_sha256': tsha,
            'table_sha256': tsha if is_cust else _digest(tbl),
            'is_custom': bool(is_cust),
            'covered_summary': _format_covered_summary(tbl),
        }
    if isinstance(active_table, dict) and 'rules' in active_table:
        dig = _digest(active_table)
        return {
            'table': active_table,
            'table_file_sha256': dig,
            'table_sha256': dig,
            'is_custom': True,
            'covered_summary': _format_covered_summary(active_table),
        }
    raise ValueError('invalid active_table snapshot')


def inspect_shop_bend_coverage(thickness_mm, radius_mm, angle_degrees, *, reverse=False, active_table=None):
    """Read-only exact coverage check against active Craft Settings / baseline table; no interpolation."""
    for name, val in (('thickness_mm', thickness_mm), ('radius_mm', radius_mm), ('angle_degrees', angle_degrees)):
        if type(val) not in (int, float) or not math.isfinite(val):
            raise ValueError(name + ' must be finite')
    t_val, r_val, a_val = float(thickness_mm), float(radius_mm), float(angle_degrees)
    direction = 'reverse' if reverse else 'normal'
    dir_cn = '反折' if reverse else '正折'
    entry = _unpack_active_table_snapshot(active_table)
    table = entry['table']
    table_sha = entry['table_file_sha256']
    is_custom = entry['is_custom']
    covered = entry['covered_summary']
    try:
        selection, status = _select_active_shop_rule(
            table, is_custom, t_val, r_val, a_val, direction, table_sha256=entry['table_sha256']
        )
    except ValueError as err:
        if 'multiple factory rules match' in str(err):
            selection, status = None, 'ambiguous_rules'
        else:
            raise

    base = {
        'status': status,
        'thickness_mm': t_val,
        'radius_mm': r_val,
        'angle_degrees': a_val,
        'direction': direction,
        'rule': None,
        'deduction_mm': None,
        'equivalent_k': None,
        'bend_allowance_mm': None,
        'deduction_factor': None,
        'covered_summary': covered,
        'table_file_sha256': table_sha,
        'message': '',
    }
    if status == 'ambiguous_rules':
        base['message'] = (
            f"本厂自定义扣除表在（板厚 {t_val:g}mm / 内R {r_val:g}mm / {a_val:g}° / {dir_cn}）"
            "命中多条重复规则，请先去重确认"
        )
        return base
    if status == 'missing_rule':
        base['message'] = (
            f"本厂扣除表未覆盖（板厚 {t_val:g}mm / 内R {r_val:g}mm / {a_val:g}° / {dir_cn}），"
            f"当前已确认表仅覆盖 [{covered}]；请确认新工艺参数，不能套用 K 默认值"
        )
        return base

    row = dict(selection['rule'])
    bd_val = float(selection['deduction_mm'])
    spec, preview = resolve_fixed_bend_deduction(
        thickness_mm=t_val,
        radius_mm=r_val,
        angle_degrees=a_val,
        deduction_mm=bd_val,
        material_name=selection['material'],
    )
    base.update(
        rule=row,
        deduction_mm=round(spec.bend_deduction_mm, 4),
        equivalent_k=round(preview.k_factor, 4),
        bend_allowance_mm=round(preview.bend_allowance_mm, 4),
        deduction_factor=round(preview.deduction_factor, 4),
    )
    if status == 'unconfirmed_rule':
        base['message'] = (
            f"本厂扣除表存在未确认规则 [{row.get('id')}]"
            f"（板厚 {t_val:g}mm / 内R {r_val:g}mm / {a_val:g}° / {dir_cn}，BD={bd_val:g}mm），"
            "请先勾选确认该规则后再生成；不能套用 K 默认值"
        )
    else:
        base['message'] = (
            f"命中本厂已确认规则 [{row.get('id')}]：{t_val:g}T / R{r_val:g} / {a_val:g}° "
            f"→ BD={bd_val:g}mm (等效K≈{preview.k_factor:.2f}, BA={preview.bend_allowance_mm:.2f}mm)"
        )
    return base


def shop_bend_spec(thickness_mm,radius_mm,angle_degrees,*,reverse=False):
    """Application default from Craft Settings merged over read-only baseline JSON; no interpolation."""
    entry=_load_active_shop_table_entry()
    table,table_sha,is_custom=entry['table'],entry['table_file_sha256'],entry['is_custom']
    direction='reverse' if reverse else 'normal'
    dir_cn='反折' if reverse else '正折'
    covered=entry['covered_summary']
    selection,status=_select_active_shop_rule(
        table,is_custom,thickness_mm,radius_mm,angle_degrees,direction,table_sha256=entry['table_sha256']
    )
    if status=='ambiguous_rules':
        raise ValueError(
            f"本厂自定义扣除表在（板厚 {float(thickness_mm):g}mm / 内R {float(radius_mm):g}mm / "
            f"{float(angle_degrees):g}° / {dir_cn}）命中多条重复规则，请先去重确认"
        )
    if status=='unconfirmed_rule':
        row=selection.get('rule') or {}
        raise ValueError(
            f"本厂扣除表存在未确认规则 [{row.get('id')}]"
            f"（板厚 {float(thickness_mm):g}mm / 内R {float(radius_mm):g}mm / {float(angle_degrees):g}° / {dir_cn}，"
            f"BD={selection.get('deduction_mm'):g}mm），请先勾选确认该规则后再生成；不能套用 K 默认值"
        )
    if status!='ready':
        raise ValueError(
            f"本厂扣除表未覆盖（板厚 {float(thickness_mm):g}mm / 内R {float(radius_mm):g}mm / "
            f"{float(angle_degrees):g}° / {dir_cn}），当前已确认表仅覆盖 [{covered}]；"
            "请确认新工艺参数，不能套用 K 默认值"
        )
    selection['table_file_sha256']=table_sha
    spec,_=resolve_fixed_bend_deduction(thickness_mm=thickness_mm,radius_mm=radius_mm,angle_degrees=angle_degrees,
        deduction_mm=selection['deduction_mm'],material_name=selection['material'])
    return spec,selection
