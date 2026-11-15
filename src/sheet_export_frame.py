"""Bind an orthogonal export frame from the outer boundary, never from holes."""
import math
from pathlib import Path


def check_export_holes(source,cutting,profile,*,scale=None,preserve_holes=False,tolerance_mm=.02):
    from cad_analyzer import analyze_cad_file,primitive_bounds
    from profile_edit import resize_profile_dimensions
    from profile_selection import outermost_containing_profile_index
    from sheet_hole_compare import AXIS_MAPS,compare_sheet_holes,_normalize_slots
    from sheet_cad_delivery import audit_cutting_dxf
    from sheet_desktop_delivery import sha
    hashes={str(Path(p).resolve()):sha(p) for p in (source,cutting)}
    result={'status':'frame_review_required','frame_basis':'outer_boundary_only_no_hole_fitting',
        'file_sha256':hashes,'source_profile':profile,'scale':scale,'preserve_holes':preserve_holes,
        'native_api_transform_verified':False,'production_approved':False}
    # Reuse the input/unit/parameter validation without claiming an alignment.
    compare_sheet_holes(source,cutting,profile=profile,scale=scale,preserve_holes=preserve_holes)
    a=_normalize_slots(analyze_cad_file(source));i=profile-1
    b=primitive_bounds(a.profiles[i]);w,h=b[2]-b[0],b[3]-b[1]
    if scale is not None:
        a=resize_profile_dimensions(a,i,width_mm=w*scale,height_mm=h*scale,preserve_circle_holes=preserve_holes)
    audit=audit_cutting_dxf(cutting,expected_size_mm=[w*(scale or 1),h*(scale or 1)])
    if audit['issues']:raise ValueError('下料切割路径未通过检查，不能定位坐标')
    observed=analyze_cad_file(cutting)
    outer=[j for j in range(len(observed.profiles)) if outermost_containing_profile_index(observed.profiles,j)==j]
    if len(outer)!=1:raise ValueError('下料文件应只有一个外轮廓')
    def ring(p):
        if not p.curve_segments or any(s.center is not None for s in p.curve_segments):return None
        points=list(p.points)
        if points and math.dist(points[0],points[-1])<1e-8:points.pop()
        return points if 3<=len(points)<=500 else None
    src=ring(a.profiles[i]);dst=ring(observed.profiles[outer[0]])
    if src is None or dst is None:return dict(result,reason='curved_or_complex_outer_frame_not_supported')
    def center(points):return tuple((min(p[k] for p in points)+max(p[k] for p in points))/2 for k in (0,1))
    sc,dc=center(src),center(dst)
    def segments(points):return list(zip(points,points[1:]+points[:1]))
    def distance(p,s,e):
        dx,dy=e[0]-s[0],e[1]-s[1];d=dx*dx+dy*dy
        t=max(0,min(1,((p[0]-s[0])*dx+(p[1]-s[1])*dy)/d)) if d else 0
        return math.dist(p,(s[0]+t*dx,s[1]+t*dy))
    def covered(points,boundary):
        edges=segments(boundary)
        for s,e in segments(points):
            for p in (s,((s[0]+e[0])/2,(s[1]+e[1])/2)):
                if min(distance(p,x,y) for x,y in edges)>tolerance_mm:return False
        return True
    matches=[]
    for name,(ix,iy,sx,sy) in AXIS_MAPS.items():
        mapped=[]
        for p in src:
            v=(p[0]-sc[0],p[1]-sc[1]);mapped.append((dc[0]+sx*v[ix],dc[1]+sy*v[iy]))
        if (abs(sum(math.dist(s,e) for s,e in segments(mapped))-sum(math.dist(s,e) for s,e in segments(dst)))<=tolerance_mm
                and covered(mapped,dst) and covered(dst,mapped)):matches.append(name)
    if any(sha(p)!=h for p,h in hashes.items()):raise ValueError('定位期间图纸变化')
    result['candidate_axis_maps']=matches
    if len(matches)!=1:return dict(result,status='frame_review_required' if matches else 'mismatch',reason='outer_frame_ambiguous' if matches else 'outer_frame_mismatch')
    comparison=compare_sheet_holes(source,cutting,profile=profile,axis_map=matches[0],scale=scale,
        preserve_holes=preserve_holes,tolerance_mm=tolerance_mm)
    if comparison['file_sha256']!=hashes:raise ValueError('孔槽检查期间图纸变化')
    return dict(result,status='matched' if comparison['geometry_matches_declared_frame'] else 'mismatch',
        axis_map=matches[0],outer_frame_verified=True,hole_comparison=comparison)
