"""Read-only flat-pattern dimensional comparison; never approves production."""
import hashlib,math
from pathlib import Path


def flat_dimensions(path):
    import ezdxf
    from ezdxf import bbox
    path=Path(path);doc=ezdxf.readfile(path)
    if doc.units!=4:raise ValueError('explicit millimetre DXF units required')
    entities=list(doc.modelspace())
    if any(e.dxftype() in ('INSERT','SPLINE','ELLIPSE') for e in entities):
        raise ValueError('complex DXF requires geometry-specific comparison')
    geometry=[e for e in entities if e.dxftype() in ('LINE','ARC','CIRCLE','LWPOLYLINE','POLYLINE')]
    ext=bbox.extents(geometry)
    if not ext.has_data:raise ValueError('no DXF geometry')
    lo,hi=ext.extmin,ext.extmax
    return {'path':str(path.resolve()),'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
        'units':'mm','size':[hi.x-lo.x,hi.y-lo.y],
        'holes':[{'x':e.dxf.center.x-lo.x,'y':e.dxf.center.y-lo.y,'diameter':2*e.dxf.radius} for e in entities if e.dxftype()=='CIRCLE']}


def compare_flat(reference,actual,*,numerical_tolerance_mm):
    tolerance=float(numerical_tolerance_mm)
    if not math.isfinite(tolerance) or tolerance<=0:raise ValueError('explicit positive numerical tolerance required')
    ref=flat_dimensions(reference);got=flat_dimensions(actual)
    size_ok=all(abs(a-b)<=tolerance for a,b in zip(ref['size'],got['size']))
    width,height=ref['size'];matches=[]
    if size_ok and len(ref['holes'])==len(got['holes']):
        for label,flipx,flipy in [('translation',False,False),('face_flip_x',True,False),('face_flip_y',False,True),('rotation_180',True,True)]:
            remaining=list(got['holes'])
            for h in ref['holes']:
                x=width-h['x'] if flipx else h['x'];y=height-h['y'] if flipy else h['y']
                candidates=[i for i,g in enumerate(remaining) if max(abs(x-g['x']),abs(y-g['y']),abs(h['diameter']-g['diameter']))<=tolerance]
                if not candidates:break
                remaining.pop(candidates[0])
            else:
                if not remaining:matches.append(label)
    return {'scope':'flat_envelope_and_circular_holes_only','reference':ref,'actual':got,
        'numerical_tolerance_mm':tolerance,'manufacturing_tolerance_confirmed':False,
        'envelope_delta_mm':[a-b for a,b in zip(got['size'],ref['size'])],
        'size_matches':size_ok,'hole_count_matches':len(ref['holes'])==len(got['holes']),
        'matching_coordinate_transforms':matches,
        'status':'dimensions_match_datum_review_required' if matches else 'dimension_mismatch',
        'mechanical_acceptance':'unverified','manufacturing_approved':False,
        'not_checked':['arcs_and_full_contour_equivalence','noncircular_holes','bending_direction','material','production_tolerances','engineering_signoff']}


def compare_closed_contours(reference, actual, *, reference_indices, numerical_tolerance_mm):
    """Compare explicit source loops with all closed loops in an isolated flat DXF.

    Lines and circular arcs are compared analytically, including arc midpoint
    and sweep. Equal endpoints/radius alone cannot distinguish opposite arcs.
    Split/merged edges conservatively require review. This is not a tolerance
    specification, bend-direction check, or a manufacturing approval.
    """
    from cad_analyzer import analyze_dxf, primitive_bounds
    import ezdxf
    tolerance=float(numerical_tolerance_mm)
    if not math.isfinite(tolerance) or not 0<tolerance<=.1:
        raise ValueError('bounded explicit numerical tolerance (0, 0.1] mm required')
    if (not isinstance(reference_indices,list) or not reference_indices or len(reference_indices)>128 or
            any(type(i) is not int or i<0 for i in reference_indices) or len(set(reference_indices))!=len(reference_indices)):
        raise ValueError('explicit unique bounded source contour indices required')
    before={str(Path(p).resolve()):hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in (reference,actual)}
    for path in (reference,actual):
        if ezdxf.readfile(path).units!=4:raise ValueError('explicit millimetre DXF units required')
    ref=analyze_dxf(reference);got=analyze_dxf(actual)
    if any(i>=len(ref.profiles) or not ref.profiles[i].closed or ref.profiles[i].is_bend for i in reference_indices):
        raise ValueError('selected source contours must be closed geometry, not bend lines')
    expected=[ref.profiles[i] for i in reference_indices]
    actual_loops=[p for p in got.profiles if p.closed and not p.is_bend]
    if not actual_loops or len(actual_loops)>128:raise ValueError('bounded nonempty actual closed contour set required')

    def normalise(profiles):
        bounds=[primitive_bounds(p) for p in profiles]
        x0=min(b[0] for b in bounds);y0=min(b[1] for b in bounds)
        size=[max(b[2] for b in bounds)-x0,max(b[3] for b in bounds)-y0]
        def point(p):return [float(p[0])-x0,float(p[1])-y0]
        records=[]
        for profile in profiles:
            if profile.kind=='CIRCLE':
                records.append({'circle':point(profile.circle_center),'radius':float(profile.circle_radius)})
                continue
            if not profile.curve_segments:raise ValueError('analytic line/arc source segments required')
            segments=[]
            for s in profile.curve_segments:
                item={'start':point(s.start),'end':point(s.end)}
                if s.center is not None:
                    radius=math.dist(s.start,s.center);angle=math.atan2(s.start[1]-s.center[1],s.start[0]-s.center[0])+s.sweep_angle/2
                    item.update(center=point(s.center),radius=radius,sweep=abs(s.sweep_angle),
                        mid=point([s.center[0]+radius*math.cos(angle),s.center[1]+radius*math.sin(angle)]))
                segments.append(item)
            records.append({'segments':segments})
        return size,records
    ref_size,ref_records=normalise(expected);got_size,got_records=normalise(actual_loops)
    size_ok=all(abs(a-b)<=tolerance for a,b in zip(ref_size,got_size));matches=[]
    def near(a,b):return math.dist(a,b)<=tolerance
    for label,flipx,flipy in [('translation',False,False),('face_flip_x',True,False),('face_flip_y',False,True),('rotation_180',True,True)]:
        def transform(p):return [ref_size[0]-p[0] if flipx else p[0],ref_size[1]-p[1] if flipy else p[1]]
        def same_segment(a,b):
            if ('center' in a)!=('center' in b):return False
            start,end=transform(a['start']),transform(a['end'])
            if not ((near(start,b['start']) and near(end,b['end'])) or (near(start,b['end']) and near(end,b['start']))):return False
            return ('center' not in a or (near(transform(a['center']),b['center']) and near(transform(a['mid']),b['mid'])
                and abs(a['radius']-b['radius'])<=tolerance and a['radius']*abs(a['sweep']-b['sweep'])<=tolerance))
        def same_loop(a,b):
            if ('circle' in a)!=('circle' in b):return False
            if 'circle' in a:return near(transform(a['circle']),b['circle']) and abs(a['radius']-b['radius'])<=tolerance
            if len(a['segments'])!=len(b['segments']):return False
            remaining=list(b['segments'])
            for edge in a['segments']:
                candidates=[i for i,target in enumerate(remaining) if same_segment(edge,target)]
                if len(candidates)!=1:return False
                remaining.pop(candidates[0])
            return not remaining
        remaining=list(got_records)
        if not size_ok or len(ref_records)!=len(remaining):continue
        for loop in ref_records:
            candidates=[i for i,target in enumerate(remaining) if same_loop(loop,target)]
            if len(candidates)!=1:break
            remaining.pop(candidates[0])
        else:
            if not remaining:matches.append(label)
    if any(hashlib.sha256(Path(p).read_bytes()).hexdigest()!=h for p,h in before.items()):
        raise RuntimeError('DXF source changed during contour comparison')
    return {'scope':'analytic_closed_contours_and_holes','source_sha256':before,
        'reference_indices':reference_indices,'reference_contours':len(ref_records),'actual_contours':len(got_records),
        'reference_size_mm':ref_size,'actual_size_mm':got_size,'numerical_tolerance_mm':tolerance,
        'matching_coordinate_transforms':matches,
        'status':'contours_match_datum_review_required' if matches else 'contour_mismatch',
        'manufacturing_approved':False,'manufacturing_tolerance_confirmed':False,
        'not_checked':['open_linework_and_bend_direction','material','production_tolerances','engineering_signoff'],
        'limitation':'analytic edge segmentation must match; arbitrary rotations and spline contours unsupported'}


def main(argv=None):
    """Read-only CLI; profile numbers match the desktop's one-based numbering."""
    import argparse,json
    parser=argparse.ArgumentParser(description='核对源 DXF 所选轮廓与 SW 展开 DXF 的闭环、孔槽和圆弧；不批准投产。')
    parser.add_argument('--reference',required=True,type=Path)
    parser.add_argument('--actual',required=True,type=Path)
    parser.add_argument('--profiles',nargs='+',required=True,type=int,help='源图轮廓编号，从1开始，包含外轮廓和所有内孔槽')
    parser.add_argument('--numerical-tolerance-mm',required=True,type=float,help='数值比较阈值，不是制造公差')
    parser.add_argument('--output',type=Path,help='新建JSON记录，拒绝覆盖已有文件')
    args=parser.parse_args(argv)
    try:
        if any(i<=0 for i in args.profiles):raise ValueError('轮廓编号必须从1开始')
        result=compare_closed_contours(args.reference,args.actual,reference_indices=[i-1 for i in args.profiles],numerical_tolerance_mm=args.numerical_tolerance_mm)
        if args.output:
            with args.output.open('x',encoding='utf-8') as stream:json.dump(result,stream,ensure_ascii=False,indent=2)
        print(json.dumps(result,ensure_ascii=False))
        return 0 if result['matching_coordinate_transforms'] else 2
    except (OSError,ValueError,RuntimeError) as error:
        print(json.dumps({'status':'comparison_failed','error':str(error),'manufacturing_approved':False},ensure_ascii=False))
        return 1


if __name__=='__main__':raise SystemExit(main())
