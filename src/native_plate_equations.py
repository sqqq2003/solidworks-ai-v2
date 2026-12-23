"""Opt-in rectangular flat-plate dimensions and native equation binding.

No customer-template dimension names are guessed. References are captured on
new owned geometry and checked against the source values before equations.
"""
import math


def _api():
    from solidworks_generator import _as_interface,_com_read
    from sw_session import require_model_write
    return _as_interface,_com_read,_guard_model


def _guard_model(model):
    from sw_session import require_model_write,SessionOwnershipError
    from solidworks_generator import _com_read
    lease=require_model_write()
    title=str(_com_read(model,'GetTitle'))
    if not lease.is_owned_title(title):raise SessionOwnershipError('equation writes require an explicitly owned document')
    return lease


def dimension_rows(feature,module):
    cast,read,_=_api();rows=[];seen=set()
    display=feature.GetFirstDisplayDimension()
    while display is not None:
        display=cast(module,display,'IDisplayDimension')
        dim=cast(module,display.GetDimension2(0),'IDimension')
        full=str(dim.FullName);name='@'.join(full.split('@')[:2])
        if name in seen:raise RuntimeError('dimension enumeration cycle')
        seen.add(name)
        rows.append({'name':name,'value_mm':float(dim.SystemValue)*1000,'type':int(dim.GetType())})
        display=feature.GetNextDisplayDimension(display)
    return rows


def _origin(model,module,append=False,mark=6):
    cast,read,guard=_api()
    from solidworks_generator import _features
    names=[str(feature.Name) for feature in _features(model,module)
           if str(read(feature,'GetTypeName2'))=='OriginProfileFeature']
    for name in names:
        for point in ('Point1','点1'):
            if model.Extension.SelectByID2(point+'@'+name,'EXTSKETCHPOINT',0,0,0,append,mark,None,0):return
    raise RuntimeError('native sketch origin reference unavailable')


def fully_define_owned_sketch(model,module):
    cast,read,guard=_api();guard(model)
    sketch=cast(module,model.SketchManager.ActiveSketch,'ISketch')
    if sketch is None:raise RuntimeError('active sketch required')
    model.ClearSelection2(True);_origin(model,module)
    try:
        returned=model.SketchManager.FullyDefineSketch(True,True,1023,True,1,None,1,None,1,1)
        status=int(read(sketch,'GetConstrainedStatus'))
        if status!=3:raise RuntimeError('sketch is not fully defined: '+str(status))
        return {'constrained_status':status,'fully_define_return':returned,'fix_requested':False}
    finally:model.ClearSelection2(True)


def constrain_rectangle(model,module,width_mm,height_mm):
    cast,read,guard=_api();guard(model)
    sketch=cast(module,model.SketchManager.ActiveSketch,'ISketch')
    segments=list(read(sketch,'GetSketchSegments') or [])
    lines=[]
    for raw in segments:
        line=cast(module,raw,'ISketchLine')
        a=cast(module,read(line,'GetStartPoint2'),'ISketchPoint')
        b=cast(module,read(line,'GetEndPoint2'),'ISketchPoint')
        lines.append((raw,a,b,tuple(float(getattr(a,key)) for key in ('X','Y','Z')),tuple(float(getattr(b,key)) for key in ('X','Y','Z'))))
    if len(lines)!=4:raise ValueError('four exact rectangular sketch lines required')
    horizontal=[row for row in lines if abs(row[3][1]-row[4][1])<1e-9]
    vertical=[row for row in lines if abs(row[3][0]-row[4][0])<1e-9]
    if len(horizontal)!=2 or len(vertical)!=2:raise ValueError('axis aligned rectangle required')
    captured={}
    for key,row,value in [('width',horizontal[0],width_mm),('height',vertical[0],height_mm)]:
        model.ClearSelection2(True)
        if not cast(module,row[0],'ISketchSegment').Select4(False,None):raise RuntimeError('rectangle edge selection failed')
        display=model.AddDimension2(0,0,0)
        if display is None:raise RuntimeError('rectangle driving dimension creation failed')
        dim=cast(module,cast(module,display,'IDisplayDimension').GetDimension2(0),'IDimension')
        if not math.isclose(float(dim.SystemValue)*1000,value,abs_tol=1e-6):raise RuntimeError('rectangle dimension differs from source')
        captured[key]='@'.join(str(dim.FullName).split('@')[:2])
    # Fix the lower-left datum with driving distances, never a Fix relation.
    # Otherwise FullyDefineSketch may anchor the opposite corner and width
    # changes can grow the plate away from the intended pattern direction.
    endpoints=[(row[1],row[3]) for row in lines]+[(row[2],row[4]) for row in lines]
    from solidworks_generator import _transform_to_sketch
    transform=cast(module,sketch.ModelToSketchTransform,'IMathTransform').ArrayData
    datum=_transform_to_sketch(transform,(-width_mm/2000,-height_mm/2000,0.0))
    point,coords=min(endpoints,key=lambda item:math.dist(item[1][:2],datum))
    if math.dist(coords[:2],datum)>1e-8:raise ValueError('model XY lower-left does not map to the rectangle sketch')
    for method in ('AddHorizontalDimension2','AddVerticalDimension2'):
        model.ClearSelection2(True)
        if not point.Select4(False,None):raise RuntimeError('lower-left datum selection failed')
        _origin(model,module,append=True,mark=0)
        if getattr(model,method)(coords[0]*.5,coords[1]*.5,0) is None:
            raise RuntimeError('rectangle datum dimension creation failed')
    quality=fully_define_owned_sketch(model,module)
    return {'dimensions':captured,'quality':quality,'source_size_mm':[width_mm,height_mm]}


def _unique_dimension(rows,value):
    matches=[row['name'] for row in rows if math.isclose(row['value_mm'],value,abs_tol=1e-6,rel_tol=0)]
    if len(matches)!=1:raise ValueError('native dimension mapping is ambiguous: '+str(value))
    return matches[0]


def bind_plate_equations(model,module,base_mapping,pattern_feature,pattern,source_bounds,*,policy):
    from hole_patterns import resize_pattern_for_plate
    cast,read,guard=_api();guard(model)
    x0,y0,x1,y1=source_bounds;width=x1-x0;height=y1-y0
    resize_pattern_for_plate(pattern,source_bounds,width,height,policy=policy)
    linear=pattern['type']=='linear'
    if linear:nx,ny,dx,dy=pattern['count'],1,pattern['pitch_mm'],0.0
    elif pattern['type']=='rectangular':nx,ny=pattern['counts'];dx,dy=pattern['pitch_xy_mm']
    else:raise ValueError('rectangular grid or X-axis linear row required')
    ox,oy=pattern['origin_xy_mm']
    left,bottom=ox-x0,oy-y0;right=x1-(ox+(nx-1)*dx);top=y1-(oy+(ny-1)*dy)
    rows=dimension_rows(pattern_feature,module)
    dimensions={**base_mapping['dimensions'],'pitch_x':_unique_dimension(rows,dx)}
    if not linear:dimensions['pitch_y']=_unique_dimension(rows,dy)
    manager=cast(module,read(model,'GetEquationMgr'),'IEquationMgr')
    if int(read(manager,'GetCount'))!=0:raise ValueError('fresh template must not have existing equations')
    variables={'PlateWidth':width,'PlateHeight':height,'LeftMargin':left,'RightMargin':right,
               'BottomMargin':bottom,'TopMargin':top}
    equations=[f'"{key}" = {value:.12g}mm' for key,value in variables.items()]
    equations.extend([f'"{dimensions["width"]}" = "PlateWidth"',f'"{dimensions["height"]}" = "PlateHeight"'])
    rhs_x=f'("PlateWidth" - "LeftMargin" - "RightMargin") / {nx-1}' if policy=='preserve_edge_margins' else f'{dx:.12g}mm'
    equations.append(f'"{dimensions["pitch_x"]}" = {rhs_x}')
    if not linear:
        rhs_y=f'("PlateHeight" - "BottomMargin" - "TopMargin") / {ny-1}' if policy=='preserve_edge_margins' else f'{dy:.12g}mm'
        equations.append(f'"{dimensions["pitch_y"]}" = {rhs_y}')
    for equation in equations:
        if int(manager.Add2(-1,equation,True))<0:raise RuntimeError('native equation rejected: '+equation)
    manager.EvaluateAll()
    if not model.ForceRebuild3(False):raise RuntimeError('equation model full rebuild failed')
    return {'dimensions':dimensions,'equations':[str(manager.Equation(i)) for i in range(int(read(manager,'GetCount')))],'source_bounds_mm':list(source_bounds),
            'pattern':pattern,'policy':policy,'native_equations_created':True,'manufacturing_approved':False}


def canonical_equation(equation):
    if not isinstance(equation,str):raise ValueError('equation text required')
    quoted=False;result=[]
    for character in equation:
        if character=='"':quoted=not quoted
        if quoted or not character.isspace():result.append(character)
    if quoted:raise ValueError('unbalanced equation reference quotes')
    return ''.join(result)


def resize_bound_plate(model,module,binding,width_mm,height_mm):
    from hole_patterns import resize_pattern_for_plate
    cast,read,guard=_api()
    solution=resize_pattern_for_plate(binding['pattern'],binding['source_bounds_mm'],width_mm,height_mm,policy=binding['policy'])
    guard(model);manager=cast(module,read(model,'GetEquationMgr'),'IEquationMgr')
    equations=[str(manager.Equation(i)) for i in range(int(read(manager,'GetCount')))]
    if list(map(canonical_equation,equations))!=list(map(canonical_equation,binding['equations'])):
        raise ValueError('equation baseline changed; review again')
    try:
        for name,value in [('PlateWidth',width_mm),('PlateHeight',height_mm)]:
            indexes=[i for i,equation in enumerate(equations) if equation.split('=')[0].strip()=='"'+name+'"']
            if len(indexes)!=1:raise ValueError('global variable missing or ambiguous')
            manager.SetEquation(indexes[0],f'"{name}" = {value:.12g}mm')
        manager.EvaluateAll()
        if not model.ForceRebuild3(False):raise RuntimeError('resized equation model full rebuild failed')
        observed={}
        parameters=solution['parameters']
        expected={'width':width_mm,'height':height_mm}
        if 'pitch_mm' in parameters:expected['pitch_x']=parameters['pitch_mm']
        else:expected.update(pitch_x=parameters['pitch_xy_mm'][0],pitch_y=parameters['pitch_xy_mm'][1])
        for key,name in binding['dimensions'].items():
            dim=cast(module,model.Parameter(name),'IDimension')
            value=float(dim.SystemValue)*1000
            if not math.isclose(value,expected[key],abs_tol=1e-6,rel_tol=0):raise RuntimeError('equation dimension readback mismatch: '+key)
            observed[key]=value
        geometry=verify_bound_plate_geometry(model,module,binding,width_mm,height_mm,solution)
        return {'dimensions_mm':observed,'neutral_solution':solution,'geometry':geometry,
                'equations':[str(manager.Equation(i)) for i in range(int(read(manager,'GetCount')))],'manufacturing_approved':False}
    except Exception as original:
        try:
            guard(model)
            for index,equation in enumerate(equations):manager.SetEquation(index,equation)
            manager.EvaluateAll()
            if not model.ForceRebuild3(False):raise RuntimeError('rollback full rebuild failed')
            x0,y0,x1,y1=binding['source_bounds_mm']
            initial=resize_pattern_for_plate(binding['pattern'],binding['source_bounds_mm'],x1-x0,y1-y0,policy=binding['policy'])
            verify_bound_plate_geometry(model,module,binding,x1-x0,y1-y0,initial)
        except Exception as rollback:
            raise RuntimeError('native equation edit failed; rollback unverified: '+str(rollback)) from original
        raise


def verify_bound_plate_geometry(model,module,binding,width_mm,height_mm,solution):
    from ql5050px.drawing_details import edge_catalog
    from solidworks_generator import _body_bounds
    cast,read,guard=_api();guard(model)
    bounds=[v*1000 for v in _body_bounds(cast(module,model,'IPartDoc'),module)]
    x0,y0,_,_=binding['source_bounds_mm']
    actual_bounds=[bounds[i] for i in (0,1,3,4)]
    if any(not math.isclose(a,b,abs_tol=1e-4,rel_tol=0) for a,b in zip(actual_bounds,[x0,y0,x0+width_mm,y0+height_mm])):
        raise RuntimeError('resized native plate datum/bounds differ from requested geometry: '+str(actual_bounds))
    circles=set()
    for edge,curve,kind,params,circle in edge_catalog(model):
        if kind=='circle' and circle:
            circles.add(tuple(round(float(circle[i])*1000,6) for i in (0,1,6)))
    expected=solution['centers_xy_mm'];radius=solution['radius_mm']
    if len(circles)!=len(expected):raise RuntimeError('resized native hole count differs from plan')
    remaining=list(circles)
    for center in expected:
        matches=[i for i,item in enumerate(remaining) if math.dist(item[:2],center)<=1e-4 and abs(item[2]-radius)<=1e-6]
        if len(matches)!=1:raise RuntimeError('resized native hole center/radius differs from plan')
        remaining.pop(matches[0])
    return {'plate_bounds_xy_mm':actual_bounds,'hole_count':len(circles),'hole_centers_and_radius_verified':True}
