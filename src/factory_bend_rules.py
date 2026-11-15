"""Exact, confirmed factory deduction selection. No built-in production values."""
import hashlib
import json
import math
from pathlib import Path
from bend_allowance import resolve_fixed_bend_deduction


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


def select_factory_bend_rule(table,*,material,process,thickness_mm,radius_mm,angle_degrees,direction):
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
    result={'status':'pending_confirmation','table_sha256':_digest(table),'material':material.strip(),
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


def shop_bend_table_sha256():
    return load_factory_bend_rules(Path(__file__).resolve().parents[1]/'config'/'factory_bend_rules.json')['file_sha256']


def shop_bend_spec(thickness_mm,radius_mm,angle_degrees,*,reverse=False):
    """Application default only; no interpolation or material-grade assignment."""
    path=Path(__file__).resolve().parents[1]/'config'/'factory_bend_rules.json'
    loaded=load_factory_bend_rules(path);table=loaded['table']
    selection=select_factory_bend_rule(table,material=table['selection_material'],process=table['selection_process'],
        thickness_mm=thickness_mm,radius_mm=radius_mm,angle_degrees=angle_degrees,direction='reverse' if reverse else 'normal')
    if selection['status']!='ready':raise ValueError('本厂扣除表未覆盖该板厚/半径/角度，请确认新工艺参数；不能套用 K 默认值')
    selection['table_file_sha256']=loaded['file_sha256']
    spec,_=resolve_fixed_bend_deduction(thickness_mm=thickness_mm,radius_mm=radius_mm,angle_degrees=angle_degrees,
        deduction_mm=selection['deduction_mm'],material_name=selection['material'])
    return spec,selection
