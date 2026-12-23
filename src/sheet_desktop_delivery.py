"""Optional single-sheet exports; publish a receipt only after every file passes."""
import hashlib
import json
import math
from pathlib import Path


def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def delivery_directory(part):
    part=Path(part).expanduser().resolve()
    if part.suffix.casefold()!='.sldprt':raise ValueError('sheet delivery requires a SLDPRT model')
    return part.parent/(part.stem+'-下料资料')


def resize_metadata(scale=None, preserve_circle_holes=False, *, part_resize=None):
    if part_resize is not None:
        if scale is not None or preserve_circle_holes:
            raise ValueError('逐件改尺寸不能与统一缩放比例同时存在')
        from sheet_part_resize import normalize_part_resize_spec
        norm = normalize_part_resize_spec(part_resize)
        return {
            'uniform_scale': None,
            'preserve_circle_holes': bool(norm['preserve_hole_size']),
            'part_resize': norm,
            'thickness_scaled': False,
        }
    if type(preserve_circle_holes) is not bool:raise ValueError('explicit circle-hole policy required')
    if scale is not None and (type(scale) not in (int,float) or not math.isfinite(scale) or scale<=0):raise ValueError('finite positive scale required')
    if scale is None and preserve_circle_holes:raise ValueError('保持孔径需要显式缩放倍数')
    return {'uniform_scale':float(scale) if scale is not None else None,
        'preserve_circle_holes':preserve_circle_holes,'thickness_scaled':False}


def _validate_resize_metadata(resize):
    if not isinstance(resize, dict):
        raise ValueError('尺寸处理记录无效，板厚不能随平面缩放')
    if resize.get('part_resize') is not None:
        expected = resize_metadata(part_resize=resize['part_resize'])
    else:
        expected = resize_metadata(resize.get('uniform_scale'), resize.get('preserve_circle_holes', False))
    if resize != expected:
        raise ValueError('尺寸处理记录无效，板厚不能随平面缩放')


def delivery_rule(thickness,radius,angle,*,flat_only=False,k_factor=None,deduction=None,reverse=False):
    if flat_only:return None
    if k_factor is not None:raise ValueError('下料资料入口目前要求本厂固定BD表；K模式请取消同时导出选项。')
    from factory_bend_rules import shop_bend_spec
    spec,selection=shop_bend_spec(thickness,radius,angle,reverse=reverse)
    if deduction is not None and not math.isclose(deduction,spec.bend_deduction_mm,rel_tol=0,abs_tol=1e-6):
        raise ValueError('下料资料扣除值与本厂已确认表不一致')
    return selection


def export_sheet_delivery(part,*,source,source_sha256,expected_size_mm,thickness_mm,bend_count,selection,reopen,resize=None,source_profile=None):
    from solidworks_generator import export_flat_pattern_dxf
    from sheet_cad_delivery import audit_cutting_dxf
    from shop_notes import write_shop_notes
    if reopen.get('sheet_parameters_verified') is not True:raise ValueError('导出下料资料前必须完成保存重开参数验证')
    if resize is None:resize=resize_metadata()
    _validate_resize_metadata(resize)
    part=Path(part).resolve(strict=True);source=Path(source).resolve(strict=True)
    if sha(source)!=source_sha256:raise ValueError('来源已变化，不能导出下料资料')
    before=sha(part);folder=delivery_directory(part);folder.mkdir(exist_ok=False)
    def write(name,data):
        with (folder/name).open('x',encoding='utf-8') as stream:json.dump(data,stream,ensure_ascii=False,indent=2,allow_nan=False)
    write('started.json',{'model_sha256':before,'production_approved':False})
    try:
        cutting=folder/'下料.DXF';export_flat_pattern_dxf(part,cutting,purpose='cutting')
        audit=audit_cutting_dxf(cutting,expected_size_mm=expected_size_mm)
        if audit['issues'] or not audit['numeric_scale_verified']:raise ValueError('下料DXF单位/外形/实体检查未通过：'+str(audit['issues']))
        hole_check=None
        if source_profile is not None:
            from sheet_export_frame import check_export_holes
            has_part_resize = resize.get('part_resize') is not None
            hole_check=check_export_holes(
                source,
                cutting,
                source_profile,
                scale=None if has_part_resize else resize['uniform_scale'],
                preserve_holes=False if has_part_resize else resize['preserve_circle_holes'],
                part_resize=resize.get('part_resize'),
            )
            if hole_check['status']=='mismatch':raise ValueError('下料轮廓或孔槽与来源不一致，不能交付下料资料')
        products=[cutting]
        if bend_count:
            reference=folder/'折弯参考.DXF';export_flat_pattern_dxf(part,reference,purpose='bend_reference');products.append(reference)
        notes=folder/'尺寸与工艺说明.txt'
        write_shop_notes(notes,cutting_dxf=cutting,expected_size_mm=expected_size_mm,thickness_mm=thickness_mm,
            bend_count=bend_count,factory_selection=selection);products.append(notes)
        with notes.open('a',encoding='utf-8') as stream:
            if resize.get('part_resize') is not None:
                from sheet_part_resize import format_part_resize_note
                stream.write(format_part_resize_note(resize['part_resize'], thickness_mm, target_size_mm=expected_size_mm))
            elif resize['uniform_scale'] is None:stream.write('本次尺寸处理：不缩放原图轮廓和孔槽。\n')
            elif resize['preserve_circle_holes']:
                stream.write(f"本次平面等比例：{resize['uniform_scale']:g} 倍；圆孔孔径保持不变，已支持长圆孔的槽宽/槽长也保持不变；孔/槽中心随比例变化；其他孔型需复核；板厚保持 {thickness_mm:g} mm。\n")
            else:
                stream.write(f"本次平面等比例：{resize['uniform_scale']:g} 倍；圆孔孔径随比例缩放；孔心和非圆孔槽按比例变化；板厚保持 {thickness_mm:g} mm。\n")
        if sha(part)!=before or sha(source)!=source_sha256:raise ValueError('导出期间模型或来源发生变化')
        manifest={'schema_version':1,'status':'exported_pending_engineering_review','production_approved':False,
            'model_path':str(part),'model_sha256':before,'source_sha256':source_sha256,'bend_count':bend_count,
            'thickness_mm':thickness_mm,'factory_selection':selection,
            'resize':resize,
            'source_path':str(source),'source_profile':source_profile,'hole_check':hole_check,
            'cutting_audit':audit,'verification_scope':'native_flat_extent_units_entity_types_only',
            'artifacts':{p.name:sha(p) for p in products}}
        write('manifest.json',manifest)
        return {'directory':str(folder),'manifest_sha256':sha(folder/'manifest.json'),
            'hole_check_status':(hole_check or {}).get('status','not_requested')}
    except Exception as error:
        write('failure.json',{'status':'incomplete','error':str(error),'model_preserved':True,'production_approved':False})
        raise


def validate_delivery_receipt(receipt,part,source_sha256,*,bend_count,resize=None,source_profile=None):
    folder=delivery_directory(part)
    if not isinstance(receipt,dict) or receipt.get('directory')!=str(folder):raise ValueError('下料资料目录与模型不匹配')
    manifest=folder/'manifest.json'
    if folder.is_symlink() or manifest.is_symlink() or (folder/'failure.json').exists():raise ValueError('下料资料不完整或路径不安全')
    if not manifest.is_file() or manifest.stat().st_size>1024*1024 or sha(manifest)!=receipt.get('manifest_sha256'):raise ValueError('下料资料清单缺失或哈希不符')
    data=json.loads(manifest.read_text(encoding='utf-8'))
    if (data.get('schema_version')!=1 or data.get('status')!='exported_pending_engineering_review' or
        data.get('production_approved') is not False or data.get('model_path')!=str(Path(part).resolve()) or
        data.get('model_sha256')!=sha(part) or data.get('source_sha256')!=source_sha256 or data.get('bend_count')!=bend_count):
        raise ValueError('下料资料与当前模型/来源不一致')
    if source_profile is not None and data.get('source_profile')!=source_profile:
        raise ValueError('下料资料的来源轮廓编号与当前任务不一致')
    if resize is not None and data.get('resize')!=resize:raise ValueError('下料资料的缩放或孔径策略与当前任务不一致')
    expected={'下料.DXF','尺寸与工艺说明.txt'}|({'折弯参考.DXF'} if bend_count else set())
    if set(data.get('artifacts',{}))!=expected:raise ValueError('下料资料文件不完整')
    for name,expected_hash in data['artifacts'].items():
        path=folder/name
        if path.is_symlink() or not path.is_file() or sha(path)!=expected_hash:raise ValueError('下料资料文件缺失或已变化：'+name)
    from sheet_cad_delivery import audit_cutting_dxf
    audit=audit_cutting_dxf(folder/'下料.DXF',expected_size_mm=(data.get('cutting_audit') or {}).get('size_mm'))
    if audit['issues']:raise ValueError('下料资料切割路径复核未通过：'+str(audit['issues']))
    if data.get('source_profile') is not None:
        if not isinstance(data.get('hole_check'),dict):raise ValueError('孔槽对照回执缺失')
        from sheet_export_frame import check_export_holes
        source=Path(data['source_path']).resolve(strict=True)
        if sha(source)!=source_sha256:raise ValueError('孔槽来源已变化')
        policy=data.get('resize') or resize_metadata()
        has_part_resize = policy.get('part_resize') is not None
        current=check_export_holes(
            source,
            folder/'下料.DXF',
            data['source_profile'],
            scale=None if has_part_resize else policy['uniform_scale'],
            preserve_holes=False if has_part_resize else policy['preserve_circle_holes'],
            part_resize=policy.get('part_resize'),
        )
        if json.dumps(current,sort_keys=True,allow_nan=False)!=json.dumps(data.get('hole_check'),sort_keys=True,allow_nan=False) or current['status']=='mismatch':raise ValueError('孔槽对照回执失效')
        if 'hole_check_status' in receipt and receipt.get('hole_check_status')!=current['status']:
            raise ValueError('下料资料孔槽状态与清单不一致')
    else:
        if data.get('hole_check') is not None:raise ValueError('孔槽对照回执与来源轮廓不一致')
        if receipt.get('hole_check_status')=='matched':raise ValueError('旧版或无孔槽证据的回执不能标记为孔槽已核对')
    return str(folder)


def inspect_delivery_manifest(part):
    """Read verified manifest hole-check status and scope without trusting event strings."""
    manifest=delivery_directory(part)/'manifest.json'
    data=json.loads(manifest.read_text(encoding='utf-8'))
    if data.get('source_profile') is None or not isinstance(data.get('hole_check'),dict):
        return {'hole_check_status':'legacy_unverified','hole_check_reason':None,
            'verification_scope':data.get('verification_scope','native_flat_extent_units_entity_types_only'),
            'source_profile':data.get('source_profile')}
    hc=data['hole_check']
    return {'hole_check_status':hc.get('status','not_recorded'),'hole_check_reason':hc.get('reason'),
        'verification_scope':data.get('verification_scope','native_flat_extent_units_entity_types_only'),
        'source_profile':data.get('source_profile')}
