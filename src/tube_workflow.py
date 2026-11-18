"""Reviewed parametric tube requests shared by the desktop queue and CLI.

No COM import during preview. Native work requires the existing owned STA lease.
Models and their binding receipts stay together; every resize creates a new copy.
"""
from copy import deepcopy
from dataclasses import asdict
import hashlib
import json
from pathlib import Path

from square_tube_parametric import (ParametricSquareTubeSpec, SquareTubeHolePatternSpec,
    compute_resized_parametric_tube_spec, expand_parametric_tube_spec)

ROOT = Path(__file__).resolve().parents[1]
CHANGE_KEYS = {'outer_width_mm','outer_height_mm','wall_thickness_mm','length_mm',
               'hole_count','hole_pitch_mm','miter_start_deg','miter_end_deg'}


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,allow_nan=False).encode()).hexdigest()


def file_hash(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def code_hash():
    files = ('src/tube_workflow.py','src/square_tube_parametric.py','src/square_tube_part.py',
             'src/native_hole_patterns.py','src/solidworks_generator.py','src/sw_session.py',
             'src/sw_owned_launch.py','work/tube_parametric.py')
    return digest({name:file_hash(ROOT/name) for name in files})


def parse_spec(raw):
    if not isinstance(raw,dict):raise ValueError('方管规格必须是对象')
    value=deepcopy(raw);hp=value.pop('hole_pattern',None)
    if hp is not None:
        if not isinstance(hp,dict) or type(hp.get('through_both_walls',True)) is not bool:
            raise ValueError('孔阵列必须明确孔面和贯穿壁数')
        hp=SquareTubeHolePatternSpec(**hp)
        if type(hp.count) is not int or not 2<=hp.count<=256:raise ValueError('孔阵列数量须为 2–256 的整数')
    try:spec=ParametricSquareTubeSpec(**value,hole_pattern=hp)
    except TypeError as exc:raise ValueError('方管规格字段不完整或包含未知字段') from exc
    expand_parametric_tube_spec(spec)
    if spec.configuration_name is not None and (not isinstance(spec.configuration_name,str) or not spec.configuration_name.strip()):
        raise ValueError('配置名称不能为空')
    return spec


def read_model_receipt(path):
    path=Path(path).expanduser().resolve(strict=True)
    if path.stat().st_size>1024*1024:raise ValueError('方管绑定记录过大')
    data=json.loads(path.read_text(encoding='utf-8-sig'))
    if (data.get('schema_version')!=1 or data.get('kind')!='parametric_tube_model'
            or data.get('status')!='reopen_geometry_verified' or data.get('production_approved') is not False):
        raise ValueError('请选择本入口生成并重开核验的 tube-model.json')
    name=data.get('model_file')
    if not isinstance(name,str) or Path(name).name!=name or Path(name).suffix.lower()!='.sldprt':
        raise ValueError('绑定模型必须与记录位于同一目录')
    model=(path.parent/name).resolve(strict=True)
    if model.parent!=path.parent:raise ValueError('绑定模型越出交付目录')
    if file_hash(model)!=data.get('model_sha256'):raise ValueError('方管模型已变化，请重新核验，不能使用旧记录')
    binding=data.get('binding') or {}
    if binding.get('schema_version')!=1 or binding.get('model_sha256')!=data['model_sha256']:
        raise ValueError('方管模型绑定缺失或不匹配')
    if not isinstance(binding.get('configuration'),str) or not binding['configuration'].strip():
        raise ValueError('方管绑定缺少配置名称')
    parse_spec(binding.get('baseline_spec'))
    return data,model


def prepare_request(*,spec=None,receipt_path=None,changes=None):
    if receipt_path is None:
        if changes is not None:raise ValueError('新建方管请填写完整规格')
        target=parse_spec(spec)
        data={'action':'create','spec':asdict(target)}
    else:
        if spec is not None:raise ValueError('改型只能使用绑定基线与变更参数')
        path=Path(receipt_path).expanduser().resolve(strict=True)
        receipt,model=read_model_receipt(path)
        if not isinstance(changes,dict) or not changes or set(changes)-CHANGE_KEYS:
            raise ValueError('请填写支持的方管变更参数')
        if any(value is None for value in changes.values()):raise ValueError('变更参数不能是空值')
        base=parse_spec(receipt['binding']['baseline_spec'])
        target=compute_resized_parametric_tube_spec(base,**changes)
        parse_spec(asdict(target))
        for b,t in ((base.miter_start_deg,target.miter_start_deg),(base.miter_end_deg,target.miter_end_deg)):
            if (abs(b)<1e-6)!=(abs(t)<1e-6) or b*t<0:
                raise ValueError('当前改型保留端部特征，不能新增/删除斜切或翻转朝向')
        data={'action':'modify','receipt_path':str(path),'receipt_sha256':file_hash(path),
              'source':str(model),'source_sha256':receipt['model_sha256'],
              'changes':deepcopy(changes),'baseline_spec':asdict(base),'spec':asdict(target)}
    data.update(schema_version=1,code_sha256=code_hash(),production_approved=False)
    data['request_sha256']=digest(data)
    return data


def validate_request(request):
    if not isinstance(request,dict):raise ValueError('缺少方管参数预览')
    if request.get('action')=='create':expected=prepare_request(spec=request.get('spec'))
    elif request.get('action')=='modify':expected=prepare_request(receipt_path=request.get('receipt_path'),changes=request.get('changes'))
    else:raise ValueError('不支持的方管任务')
    if request!=expected:raise ValueError('方管模型、绑定、参数或代码已变化，请重新预览并确认')
    return expected


def execute_request(request,output):
    validate_request(request)
    from sw_session import require_model_write
    require_model_write()
    from square_tube_parametric import (create_parametric_square_tube_native,
        modify_square_tube_part_native,inspect_saved_square_tube_native)
    folder=Path(output).expanduser().resolve()
    folder.mkdir(parents=True,exist_ok=False)
    model=folder/'方管.SLDPRT';spec=parse_spec(request['spec'])
    if request['action']=='create':
        native=create_parametric_square_tube_native(spec,model)
        binding=native['binding']
        reopened=inspect_saved_square_tube_native(model,expand_parametric_tube_spec(spec),expected_configuration=binding['configuration'])
    else:
        receipt,source=read_model_receipt(request['receipt_path'])
        if (file_hash(request['receipt_path'])!=request['receipt_sha256']
                or receipt['model_sha256']!=request['source_sha256']):
            raise ValueError('执行前模型绑定已变化，请重新预览')
        binding=deepcopy(receipt['binding'])
        native=modify_square_tube_part_native(source,model,binding,**request['changes'])
        if native.get('source_unchanged') is not True or native.get('in_place_feature_tree_preserved') is not True:
            raise RuntimeError('方管改型缺少源文件与特征树保护证据')
        reopened=native['reopened']
    if (reopened.get('comparison') or {}).get('matched') is not True:
        raise RuntimeError('方管缺少保存重开几何核验证据')
    constraints=reopened['observed']['sketch_constraints']
    if not constraints or any(v!=3 for v in constraints.values()):raise RuntimeError('方管草图未完全定义')
    binding.update(baseline_spec=asdict(spec),model_sha256=file_hash(model),
                   initial_equations=reopened['observed']['equations'])
    result={'schema_version':1,'kind':'parametric_tube_model','status':'reopen_geometry_verified',
        'model_file':model.name,'model_sha256':file_hash(model),'binding':binding,'request':request,
        'reopened':reopened,'feature_tree_preserved':native.get('in_place_feature_tree_preserved'),
        'source_unchanged':native.get('source_unchanged'),'production_approved':False}
    with (folder/'tube-model.json').open('x',encoding='utf-8') as stream:
        json.dump(result,stream,ensure_ascii=False,indent=2,allow_nan=False)
    return result


def validate_job_result(request,folder):
    receipt,model=read_model_receipt(Path(folder)/'tube-model.json')
    if receipt.get('request')!=request:raise ValueError('方管回执不属于当前审核任务')
    reopened=receipt.get('reopened') or {}
    if (reopened.get('comparison') or {}).get('matched') is not True:
        raise ValueError('方管缺少实际重开核验记录')
    binding=receipt['binding']
    if binding['baseline_spec']!=request['spec'] or reopened.get('configuration')!=binding['configuration']:
        raise ValueError('方管回执规格或配置不一致')
    constraints=(reopened.get('observed') or {}).get('sketch_constraints',{})
    if not constraints or any(v!=3 for v in constraints.values()):raise ValueError('方管草图约束核验缺失')
    if request['action']=='modify' and (receipt.get('source_unchanged') is not True or receipt.get('feature_tree_preserved') is not True):
        raise ValueError('方管改型缺少保护证据')
    if request['action']=='modify' and file_hash(request['source'])!=request['source_sha256']:
        raise ValueError('方管源模型已变化')
    return {'path':str(model),'sha256':receipt['model_sha256']}
