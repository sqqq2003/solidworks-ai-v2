"""Owned-session native seed-cut patterns, independent of desktop UI.

Direction references are semantic parallel straight edges, never Edge1 or screen
coordinates. The host must supply a seed-cut feature and model-space directions.
"""
import math
from hole_patterns import solve_hole_pattern


def _select_direction(model,module,catalog,direction,mark):
    from solidworks_generator import _as_interface,_com_read
    candidates=[]
    for edge,curve,kind,params,circle in catalog:
        if kind!='line' or not params or len(params)<6:continue
        vector=[params[i+3]-params[i] for i in range(3)];length=math.sqrt(sum(v*v for v in vector))
        if length<=1e-10:continue
        dot=sum(vector[i]/length*direction[i] for i in range(3))
        if abs(dot)>=1-1e-7:candidates.append((length,tuple(params[:6]),edge,dot))
    for _,_,edge,dot in sorted(candidates,key=lambda c:(-c[0],c[1])):
        manager=_as_interface(module,_com_read(model,'SelectionManager'),'ISelectionMgr')
        data=_as_interface(module,_com_read(manager,'CreateSelectData'),'ISelectData');data.Mark=mark
        if _as_interface(module,edge,'IEntity').Select4(True,data):return dot<0
    raise ValueError('no semantic straight edge supports requested pattern direction')


def _definition(feature,model,module):
    from solidworks_generator import _as_interface
    data=_as_interface(module,feature.GetDefinition(),'ILinearPatternFeatureData')
    if not data.AccessSelections(model,None):raise RuntimeError('native pattern definition access failed')
    return data


def read_pattern(feature,model,module):
    data=_definition(feature,model,module)
    try:return {'counts':[int(data.D1TotalInstances),int(data.D2TotalInstances)],
                'pitch_xy_mm':[float(data.D1Spacing)*1000,float(data.D2Spacing)*1000],
                'feature_type':str(feature.GetTypeName2())}
    finally:data.ReleaseSelectionAccess()


def create_seed_cut_pattern(model,module,seed_feature,pattern,*,model_xy_confirmed=False):
    from sw_session import require_model_write
    from ql5050px.drawing_details import edge_catalog
    from solidworks_generator import _com_read
    if model_xy_confirmed is not True:raise ValueError('explicit drawing-to-model XY frame confirmation required')
    solve_hole_pattern(pattern)
    if pattern['type']=='linear':
        first=(*pattern['direction_xy'],0);nx=pattern['count'];ny=1;dx=pattern['pitch_mm'];dy=0
    elif pattern['type']=='rectangular':
        first=(1,0,0);nx,ny=pattern['counts'];dx,dy=pattern['pitch_xy_mm']
    else:raise ValueError('native sketch-driven pattern is not implemented')
    if nx<2:raise ValueError('native array needs at least two instances in first direction')
    require_model_write();model.ClearSelection2(True)
    catalog=edge_catalog(model)
    try:
        require_model_write()
        if not seed_feature.Select2(False,4):raise RuntimeError('cannot select the explicit seed-cut feature')
        flip1=_select_direction(model,module,catalog,first,1)
        flip2=_select_direction(model,module,catalog,(0,1,0),2) if ny>1 else False
        require_model_write()
        feature=model.FeatureManager.FeatureLinearPattern4(int(nx),float(dx)/1000,int(ny),float(dy)/1000,
            bool(flip1),bool(flip2),'','',False,False,False,False,False,False,False,False,False,False,0.0,0.0)
        if feature is None or not _com_read(model,'EditRebuild3'):raise RuntimeError('native seed-cut array or rebuild failed')
        observed=read_pattern(feature,model,module)
        if observed['counts']!=[nx,ny] or not math.isclose(observed['pitch_xy_mm'][0],dx,abs_tol=1e-6) or (ny>1 and not math.isclose(observed['pitch_xy_mm'][1],dy,abs_tol=1e-6)):
            raise RuntimeError('native pattern readback differs from request')
        return feature,observed
    finally:
        require_model_write();model.ClearSelection2(True)


def edit_pattern_parameters(model,module,feature,pattern):
    from sw_session import require_model_write
    from solidworks_generator import _com_read
    solve_hole_pattern(pattern)
    if pattern['type']=='linear':counts=[pattern['count'],1];pitch=[pattern['pitch_mm'],0.0]
    elif pattern['type']=='rectangular':counts=pattern['counts'];pitch=pattern['pitch_xy_mm']
    else:raise ValueError('unsupported native pattern edit')
    require_model_write();data=_definition(feature,model,module)
    try:
        data.D1TotalInstances=int(counts[0]);data.D1Spacing=float(pitch[0])/1000
        data.D2TotalInstances=int(counts[1])
        if counts[1]>1:data.D2Spacing=float(pitch[1])/1000
        require_model_write()
        if not feature.ModifyDefinition(data,model,None):raise RuntimeError('native pattern edit rejected')
    finally:data.ReleaseSelectionAccess()
    if not _com_read(model,'EditRebuild3'):raise RuntimeError('edited pattern failed rebuild')
    observed=read_pattern(feature,model,module)
    if observed['counts']!=list(counts) or any(not math.isclose(observed['pitch_xy_mm'][i],pitch[i],abs_tol=1e-6) for i in range(2) if counts[i]>1):
        raise RuntimeError('edited pattern readback differs from request')
    return observed


def plan_native_hole_cuts(hole_profiles, *, rectangular_blank, origin_xy_mm):
    """Group exact source circles without changing geometry or inferring edit policy.

    Only axis-aligned rectangular blanks have the semantic direction edges used
    by this backend. Approximate recognition stays an ordinary cut: fitting is
    never permission to snap customer holes onto a regular grid.
    """
    from hole_patterns import detect_hole_patterns
    circles=[]
    for index,(profile,_) in enumerate(hole_profiles):
        if profile.kind=='CIRCLE' and profile.circle_center is not None and profile.circle_radius is not None:
            circles.append({'id':str(index),'center':profile.circle_center,'radius':profile.circle_radius})
    detected=detect_hole_patterns(circles,scope='selected_blank')
    jobs=[];claimed=set();decisions=[]
    by_id={hole['id']:hole for hole in circles}
    for candidate in detected['patterns']:
        reason=None
        if not rectangular_blank:reason='blank_has_no_verified_xy_direction_edges'
        elif candidate['type'] not in {'linear','rectangular'}:reason='native_pattern_type_not_supported'
        elif candidate['type']=='linear' and not any(
                abs(abs(candidate['direction_xy'][axis])-1)<1e-10 and abs(candidate['direction_xy'][1-axis])<1e-10
                for axis in (0,1)):
            reason='pattern_direction_not_parallel_to_blank_edges'
        solved=solve_hole_pattern(candidate)['centers_xy_mm']
        if reason is None:
            unmatched=list(solved)
            for source in candidate['sources']:
                hole=by_id[source]
                matches=[i for i,point in enumerate(unmatched) if math.dist(point,hole['center'][:2])<=1e-6]
                if len(matches)!=1 or abs(hole['radius']-candidate['radius_mm'])>1e-8:
                    reason='approximate_fit_would_change_source_geometry';break
                unmatched.pop(matches[0])
            if unmatched:reason='approximate_fit_would_change_source_geometry'
        if reason is not None:
            decisions.append({'sources':candidate['sources'],'strategy':'ordinary_cut','reason':reason})
            continue
        indexes=[int(source) for source in candidate['sources']]
        pattern={**candidate,'origin_xy_mm':[
            candidate['origin_xy_mm'][axis]-origin_xy_mm[axis] for axis in (0,1)]}
        jobs.append({'indices':[int(candidate['seed_source'])],'pattern':pattern})
        claimed.update(indexes)
        decisions.append({'sources':candidate['sources'],'strategy':'native_seed_cut_pattern',
            'geometry_preserved':True,'engineering_edit_policy_confirmed':False})
    ordinary=[index for index in range(len(hole_profiles)) if index not in claimed]
    if ordinary:jobs.insert(0,{'indices':ordinary,'pattern':None})
    return {'jobs':jobs,'decisions':decisions,'issues':detected['issues']}


def validate_pattern_receipts(expected, reopened):
    """A creation receipt never counts as saved native feature evidence."""
    for item in expected:
        matches=[entry for entry in reopened if entry.get('feature_name')==item['feature_name']]
        if len(matches)!=1:raise RuntimeError('saved native hole pattern missing or ambiguous')
        actual=matches[0];wanted=item['created']
        if actual.get('feature_type')!='LPattern' or actual.get('counts')!=wanted['counts']:
            raise RuntimeError('saved native hole pattern type/count mismatch')
        pitch=actual.get('pitch_xy_mm',[])
        if len(pitch)!=2 or any(not math.isfinite(float(pitch[i])) or
                not math.isclose(float(pitch[i]),float(wanted['pitch_xy_mm'][i]),abs_tol=1e-6,rel_tol=0)
                for i in (0,1) if wanted['counts'][i]>1):
            raise RuntimeError('saved native hole pattern pitch mismatch')
    return True
