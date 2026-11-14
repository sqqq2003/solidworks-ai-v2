"""Source-backed hole pattern intent and executable neutral parameter solver."""
import itertools
import math


def _clusters(values,tolerance=.05):
    result=[]
    for value in sorted(values):
        if not result or value-result[-1][0]>tolerance:result.append([value])
        else:result[-1].append(value)
    return [sum(group)/len(group) for group in result]


def _even(values,tolerance=.05):
    if len(values)<2:return False
    pitch=(values[-1]-values[0])/(len(values)-1)
    return pitch>tolerance and all(abs(value-(values[0]+i*pitch))<=tolerance for i,value in enumerate(values))


def detect_hole_patterns(holes,*,scope):
    """holes carry id, center, radius; scope must represent one owning contour."""
    if len(holes)>256:return {'patterns':[],'issues':['hole_pattern_budget_exceeded']}
    groups=[]
    for hole in holes:
        for group in groups:
            if abs(group[0]['radius']-hole['radius'])<=1e-4:
                group.append(hole);break
        else:groups.append([hole])
    patterns=[];issues=[]
    for group in groups:
        if len(group)<3:continue
        points=[h['center'][:2] for h in group];radius=group[0]['radius']
        if any(math.dist(a,b)<=2*radius+.05 for a,b in itertools.combinations(points,2)):
            issues.append('overlapping_or_duplicate_holes');continue
        xs=_clusters([p[0] for p in points]);ys=_clusters([p[1] for p in points])
        base={'scope':scope,'sources':[h['id'] for h in group],'radius_mm':radius,
              'fit_tolerance_mm':.05,'radius_tolerance_mm':1e-4,
              'status':'pending_confirmation','confirmed':False,'native_feature_created':False,
              'pending':['same_part_and_hole_purpose','pattern_edit_policy','native_pattern_feature_mapping']}
        cells={(min(range(len(xs)),key=lambda i:abs(xs[i]-p[0])),min(range(len(ys)),key=lambda i:abs(ys[i]-p[1]))) for p in points}
        if len(xs)>1 and len(ys)>1 and len(xs)*len(ys)==len(points) and len(cells)==len(points) and _even(xs) and _even(ys):
            pattern={**base,'type':'rectangular','origin_xy_mm':[xs[0],ys[0]],
                     'counts':[len(xs),len(ys)],'pitch_xy_mm':[(xs[-1]-xs[0])/(len(xs)-1),(ys[-1]-ys[0])/(len(ys)-1)],
                     'feature_strategy':'seed_cut_and_two_direction_linear_pattern'}
        else:
            dominant=0 if max(p[0] for p in points)-min(p[0] for p in points)>=max(p[1] for p in points)-min(p[1] for p in points) else 1
            ordered=sorted(points,key=lambda p:p[dominant]);start,end=ordered[0],ordered[-1]
            length=math.dist(start,end);direction=[(end[i]-start[i])/length for i in range(2)]
            projections=[sum((p[i]-start[i])*direction[i] for i in range(2)) for p in ordered]
            residual=max(abs((p[0]-start[0])*direction[1]-(p[1]-start[1])*direction[0]) for p in points)
            if residual<=.05 and _even(projections):
                pattern={**base,'type':'linear','origin_xy_mm':list(start),'direction_xy':direction,
                         'count':len(points),'pitch_mm':length/(len(points)-1),
                         'feature_strategy':'seed_cut_and_linear_pattern'}
            elif len(points)==4:
                origin=min(points)
                pattern={**base,'type':'sketch_driven','origin_xy_mm':list(origin),
                         'offsets_xy_mm':[[p[i]-origin[i] for i in range(2)] for p in sorted(points)],
                         'feature_strategy':'seed_cut_and_sketch_driven_pattern'}
            else:continue
        generated=solve_hole_pattern(pattern)['centers_xy_mm']
        if any(min(math.dist(p,q) for q in generated)>.05 for p in points):
            issues.append('pattern_fit_failed');continue
        seed=min(group,key=lambda h:math.dist(h['center'][:2],pattern['origin_xy_mm']))
        pattern['seed_source']=seed['id']
        pattern['dependencies']={'instances':'count and pitch from seed','diameter':'2 * radius_mm',
                                 'position':'origin_xy_mm and owning plate reference'}
        patterns.append(pattern)
    return {'patterns':patterns,'issues':list(dict.fromkeys(issues))}


def patterns_from_plan(plan,entities,layout):
    by_id={entity.id:entity for entity in entities}
    features=(plan or {}).get('features',[]);result=[];issues=[]
    for contour in features:
        if contour['type']!='contour':continue
        holes=[];seen=set()
        for feature in features:
            if feature['type']!='hole' or feature['params'].get('inside_contour')!=contour['id']:continue
            for source in feature['sources']:
                entity=by_id.get(source)
                if entity and entity.type=='CIRCLE' and source not in seen:
                    seen.add(source);holes.append({'id':source,'center':entity.geometry['center'],'radius':entity.geometry['radius']})
        detected=detect_hole_patterns(holes,scope=layout+'/'+contour['id'])
        issues.extend(detected['issues']);points=contour['params']['points']
        for pattern in detected['patterns']:
            pattern['id']=layout+'/pattern-'+str(len(result)+1)
            pattern['layout']=layout
            pattern['plate_bounds']=[min(p[0] for p in points),min(p[1] for p in points),max(p[0] for p in points),max(p[1] for p in points)]
            pattern['plate_bounds_basis']='contour_vertex_envelope_unconfirmed'
            result.append(pattern)
    return {'patterns':result,'issues':list(dict.fromkeys(issues))}


def pattern_briefs(patterns):
    keys=('id','scope','layout','type','origin_xy_mm','radius_mm','count','counts','pitch_mm','pitch_xy_mm',
          'direction_xy','offsets_xy_mm','seed_source','status','native_feature_created')
    return [{key:pattern[key] for key in keys if key in pattern} for pattern in patterns[:10]]


def _finite(value,name,positive=False):
    if type(value) not in (int,float) or not math.isfinite(value) or (positive and value<=0):
        raise ValueError(name+' must be finite'+(' and positive' if positive else ''))
    return float(value)


def _vector(value,name):
    if not isinstance(value,(list,tuple)) or len(value)!=2:raise ValueError(name+' must contain two values')
    return [_finite(x,name) for x in value]


def _count(value):
    if type(value) is not int or not 1<=value<=1000:raise ValueError('pattern count must be 1..1000')
    return value


def solve_hole_pattern(pattern,parameters=None):
    allowed={'origin_xy_mm','radius_mm','counts','pitch_xy_mm','count','pitch_mm','direction_xy','offsets_xy_mm'}
    if parameters is not None and (not isinstance(parameters,dict) or set(parameters)-allowed):raise ValueError('unsupported pattern parameters')
    p={**pattern,**(parameters or {})};origin=_vector(p['origin_xy_mm'],'origin');radius=_finite(p['radius_mm'],'radius',True)
    if p['type']=='linear':
        count=_count(p['count']);pitch=_finite(p['pitch_mm'],'pitch',True);direction=_vector(p['direction_xy'],'direction')
        length=math.hypot(*direction)
        if abs(length-1)>1e-6:raise ValueError('pattern direction must be a unit vector')
        centers=[[origin[k]+i*pitch*direction[k] for k in range(2)] for i in range(count)]
    elif p['type']=='rectangular':
        if not isinstance(p['counts'],(list,tuple)) or len(p['counts'])!=2:raise ValueError('two grid counts required')
        nx,ny=map(_count,p['counts']);dx,dy=_vector(p['pitch_xy_mm'],'pitch')
        if nx*ny>10000 or min(dx,dy)<=0:raise ValueError('invalid grid extent or pitch')
        centers=[[origin[0]+i*dx,origin[1]+j*dy] for j in range(ny) for i in range(nx)]
    elif p['type']=='sketch_driven':
        offsets=p['offsets_xy_mm']
        if not isinstance(offsets,(list,tuple)) or not 1<=len(offsets)<=1000:raise ValueError('bounded pattern offsets required')
        centers=[[origin[k]+offset[k] for k in range(2)] for offset in (_vector(v,'offset') for v in offsets)]
    else:raise ValueError('unsupported pattern type')
    if any(not all(math.isfinite(v) for v in c) for c in centers):raise ValueError('pattern coordinates overflow')
    # Sorted spatial bins avoid quadratic work when parameters create many instances.
    occupied={};cell=2*radius
    if not math.isfinite(cell):raise ValueError('pattern radius overflow')
    for point in centers:
        ratios=[v/cell for v in point]
        if not all(math.isfinite(v) for v in ratios):raise ValueError('pattern extent overflow')
        key=tuple(math.floor(v) for v in ratios)
        for dx,dy in itertools.product((-1,0,1),repeat=2):
            if any(math.dist(point,q)<2*radius-1e-7 for q in occupied.get((key[0]+dx,key[1]+dy),())):
                raise ValueError('pattern holes overlap')
        occupied.setdefault(key,[]).append(point)
    return {'centers_xy_mm':centers,'radius_mm':radius,'instance_count':len(centers),
            'cad_executed':False,'manufacturing_approved':False}


def _resize_linear_row_for_plate(pattern,source_bounds,target_width_mm,target_height_mm,*,policy):
    if len(source_bounds)!=4:raise ValueError('plate bounds required')
    x0,y0,x1,y1=[_finite(v,'plate bounds') for v in source_bounds]
    if x1<=x0 or y1<=y0:raise ValueError('positive source plate size required')
    width=_finite(target_width_mm,'width',True);height=_finite(target_height_mm,'height',True)
    source=solve_hole_pattern(pattern)
    direction=_vector(pattern['direction_xy'],'direction')
    if abs(direction[0]-1)>1e-10 or abs(direction[1])>1e-10:
        raise ValueError('单排孔目前只支持沿X方向改长度；竖向或斜向孔列需另行核对。')
    if not math.isclose(height,y1-y0,abs_tol=1e-6,rel_tol=0):
        raise ValueError(f'单排孔改长时请保持板宽Y为源图的 {y1-y0:g} mm。')
    origin=_vector(pattern['origin_xy_mm'],'origin');count=_count(pattern['count'])
    if count<2:raise ValueError('linear row requires at least two holes')
    radius=source['radius_mm'];left=origin[0]-x0;right=x1-source['centers_xy_mm'][-1][0]
    if min(left,right,origin[1]-y0,y1-origin[1])<radius:raise ValueError('source hole crosses plate bounds')
    if policy=='preserve_edge_margins':pitch=(width-left-right)/(count-1)
    elif policy=='fixed_pitch':pitch=_finite(pattern['pitch_mm'],'pitch',True)
    else:raise ValueError('choose preserve_edge_margins or fixed_pitch explicitly')
    parameters={'origin_xy_mm':origin,'pitch_mm':pitch}
    solution=solve_hole_pattern(pattern,parameters)
    if any(not (x0+radius<=point[0]<=x0+width-radius and y0+radius<=point[1]<=y0+height-radius)
           for point in solution['centers_xy_mm']):raise ValueError('resized hole pattern crosses plate bounds')
    return {**solution,'parameters':parameters,'constraint_policy':policy,
            'geometry_validation':'rectangle_bounds_only','single_row_width_unchanged':True}


def resize_pattern_for_plate(pattern,source_bounds,target_width_mm,target_height_mm,*,policy):
    """Resize a grid or an X-axis row with an explicit policy; never guess."""
    if pattern['type']=='linear':
        return _resize_linear_row_for_plate(pattern,source_bounds,target_width_mm,target_height_mm,policy=policy)
    if pattern['type']!='rectangular':raise ValueError('plate edge policy currently requires a rectangular grid')
    if len(source_bounds)!=4:raise ValueError('plate bounds required')
    x0,y0,x1,y1=[_finite(v,'plate bounds') for v in source_bounds]
    if x1<=x0 or y1<=y0:raise ValueError('positive source plate size required')
    width=_finite(target_width_mm,'width',True);height=_finite(target_height_mm,'height',True)
    origin=_vector(pattern['origin_xy_mm'],'origin');nx,ny=map(_count,pattern['counts'])
    dx,dy=_vector(pattern['pitch_xy_mm'],'pitch')
    if min(nx,ny)<2:raise ValueError('edge-constrained grid needs at least two rows and columns')
    left,bottom=origin[0]-x0,origin[1]-y0
    right,top=x1-(origin[0]+(nx-1)*dx),y1-(origin[1]+(ny-1)*dy)
    radius=_finite(pattern['radius_mm'],'radius',True)
    if min(left,bottom,right,top)<radius:raise ValueError('source hole crosses plate bounds')
    if policy=='preserve_edge_margins':
        pitch=[(width-left-right)/(nx-1),(height-bottom-top)/(ny-1)]
    elif policy=='fixed_pitch':pitch=[dx,dy]
    else:raise ValueError('choose preserve_edge_margins or fixed_pitch explicitly')
    params={'origin_xy_mm':[x0+left,y0+bottom],'pitch_xy_mm':pitch}
    solution=solve_hole_pattern(pattern,params)
    if any(not (x0+radius<=p[0]<=x0+width-radius and y0+radius<=p[1]<=y0+height-radius) for p in solution['centers_xy_mm']):
        raise ValueError('resized hole pattern crosses plate bounds')
    return {**solution,'parameters':params,'constraint_policy':policy,'geometry_validation':'rectangle_bounds_only'}
