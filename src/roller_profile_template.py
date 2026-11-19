"""Rebuild reviewed, centered roller profiles while preserving end geometry."""
import math

from cad_checkpoint import digest_file


def resize_profiles(profiles, baseline_mm, target_mm):
    """Translate each end profile, stretching only straight axial spans."""
    if any(type(n) not in (int,float) or not math.isfinite(n) or n<=0 for n in (baseline_mm,target_mm)):
        raise ValueError('请输入有效的滚筒总长')
    if not profiles or any(not profile for profile in profiles):
        raise ValueError('缺少经核对的滚筒基准轮廓')
    offset = (target_mm-baseline_mm)/2
    half = baseline_mm/2

    def move(point):
        x,y,z = point
        if abs(z)>1e-6 or abs(x)<half/2 or abs(x)>half+2:
            raise ValueError('草图点不属于已核对的中心对称端部分区')
        moved=x+math.copysign(1,x)*offset
        if moved*x<=0:
            raise ValueError('目标长度不足以容纳原端部')
        return (moved,y,z)

    result=[]
    for profile in profiles:
        resize=[]
        for row in profile:
            kind=row['kind']
            start,end=row['start'],row['end']
            crossed=start[0]*end[0]<0
            if crossed and (kind!='line' or not math.isclose(start[1],end[1],abs_tol=1e-6)):
                raise ValueError('跨越筒段中部的非轴向直线需工程复核')
            updated={**row,'start':move(start),'end':move(end)}
            if kind=='arc':
                center=row['center']
                if center[0]*start[0]<=0 or row['direction'] not in (-1,1):
                    raise ValueError('圆弧不在同一端部或未识别圆弧方向')
                updated['center']=move(center)
            elif kind!='line':
                raise ValueError('此滚筒母版只接受直线和圆弧')
            resize.append(updated)
        result.append(resize)
    return result


def capture_profiles(model, source, names, sw, module):
    from assembly_mapping_binder import _iter_features_with_subs

    read=sw._com_read
    features={str(read(f,'Name')):f for f in _iter_features_with_subs(model,sw,module)
              if str(read(f,'GetTypeName2'))=='ProfileFeature'}
    profiles=[]
    for name in names:
        feature=features.get(name)
        if feature is None:
            raise ValueError('无法定位已核对的滚筒草图：'+name)
        sketch=sw._as_interface(module,feature.GetSpecificFeature2(),'ISketch')
        segments=[]
        for raw in read(sketch,'GetSketchSegments') or ():
            segment=sw._as_interface(module,raw,'ISketchSegment')
            if read(segment,'ConstructionGeometry'):
                continue
            code=int(read(segment,'GetType'))
            if code not in (0,1):
                raise ValueError(f'{name} 含不受支持的草图实体类型：{code}')
            curve=sw._as_interface(module,raw,'ISketchLine' if code==0 else 'ISketchArc')

            def point(member):
                typed=sw._as_interface(module,read(curve,member),'ISketchPoint')
                return tuple(float(read(typed,axis))*1000 for axis in 'XYZ')

            row=dict(kind='line' if code==0 else 'arc',
                     start=point('GetStartPoint2'),end=point('GetEndPoint2'))
            if code==1:
                row.update(center=point('GetCenterPoint2'),direction=int(read(curve,'GetRotationDir')))
            segments.append(row)
        profiles.append(segments)
    return {'source':str(source),'source_sha256':digest_file(source),'sketch_names':list(names),'profiles':profiles}


def build_profile_roller(driver, profiles, target_mm, output_path):
    """Generate a fresh native part; the Python template supplies the single length input."""
    from pathlib import Path
    import solidworks_generator as sw
    from existing_part_resize import _geometry
    from ql5050px.native_machine import retarget_saved_title
    from src.a01_next.native_production import feature_error
    from sw_session import require_model_write
    from turned_part import _front_plane, _model_volume, _require_closed_contour, _select_revolve_axis

    module=sw.ensure_solidworks_typelib()
    app=driver.guard()
    output=driver.owned_path(output_path)
    template=Path(app.GetUserPreferenceStringValue(sw.SW_DEFAULT_TEMPLATE_PART) or '.')
    if not template.is_file() or output.exists() or output.suffix.casefold()!='.sldprt':
        raise ValueError('请选择可用零件模板和新的 SLDPRT 输出路径')
    require_model_write(driver.lease)
    raw=app.NewDocument(str(template),0,0.0,0.0)
    if raw is None:
        raise RuntimeError('无法生成新的滚筒零件')
    model=sw._as_interface(module,raw,'IModelDoc2')
    title=str(sw._com_read(model,'GetTitle'))
    driver.lease.note_owned_document(title,handle_id=id(raw))
    try:
        plane=_front_plane([f for f in sw._features(model,module) if f.GetTypeName2()=='RefPlane'])
        manager=sw._as_interface(module,model.SketchManager,'ISketchManager')
        features=sw._as_interface(module,model.FeatureManager,'IFeatureManager')

        def meters(point):
            return tuple(v/1000 for v in point)

        for index,contour in enumerate(profiles):
            known={f.Name for f in sw._features(model,module) if f.GetTypeName2()=='ProfileFeature'}
            model.ClearSelection2(True)
            if not sw._as_interface(module,plane,'IEntity').Select4(False,None):
                raise RuntimeError('无法选择旋转草图基准面')
            manager.InsertSketch(True)
            previous=manager.AddToDB
            manager.AddToDB=True
            try:
                half=target_mm/2000
                if manager.CreateCenterLine(-half,0,0,half,0,0) is None:
                    raise RuntimeError('无法建立滚筒轴线')
                for row in contour:
                    start,end=meters(row['start']),meters(row['end'])
                    if row['kind']=='arc':
                        made=manager.CreateArc(*meters(row['center']),*start,*end,row['direction'])
                    else:
                        made=manager.CreateLine(*start,*end)
                    if made is None:
                        raise RuntimeError(f'无法重建第 {index+1} 个轮廓段')
            finally:
                manager.AddToDB=previous
                model.ClearSelection2(True)
                manager.InsertSketch(True)
            sketch=sw._latest_profile_sketch(model,module,known)
            if sketch is None:
                raise RuntimeError('SolidWorks 未返回新草图')
            _require_closed_contour(module,sketch,f'滚筒旋转轮廓 {index+1}')
            _select_revolve_axis(model,module,sketch,16)
            if index==0:
                built=features.FeatureRevolve2(True,True,False,False,False,False,0,0,2*math.pi,0.0,
                                               False,False,0.0,0.0,0,0.0,0.0,True,True,True)
            else:
                built=features.FeatureRevolveCut(2*math.pi,False,0.0,0,0,True,True)
            model.ClearSelection2(True)
            if built is None or not sw._com_read(model,'EditRebuild3'):
                raise RuntimeError(f'滚筒第 {index+1} 个旋转特征重建失败')
            built=sw._as_interface(module,built,'IFeature')
            if feature_error(built)!=0:
                raise RuntimeError(f'滚筒第 {index+1} 个旋转特征有错误')

        geometry=_geometry(model,sw,module)
        volume=_model_volume(model)
        require_model_write(driver.lease)
        if int(model.SaveAs3(str(output),0,1))!=0 or not output.is_file():
            raise RuntimeError('滚筒工作副本保存失败')
        retarget_saved_title(driver.lease,title,model)
        return geometry,volume
    finally:
        driver.close_document(model)
