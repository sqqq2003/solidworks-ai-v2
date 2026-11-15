"""Read-only closure/duplicate checks. No repair or manufacturing approval."""
import math
from collections import Counter,defaultdict


def audit_cutting_topology(entities,unit_factor,*,join_mm=1e-5,max_primitives=40000):
    issues=set();keys=set();degrees=Counter();adj=defaultdict(set);cells=defaultdict(list);nodes=[]
    count=0;circles=0
    eps=join_mm/unit_factor
    def point(value):
        p=tuple(float(v) for v in value)
        if len(p)!=3 or not all(math.isfinite(v) for v in p) or abs(p[2])*unit_factor>join_mm:
            raise ValueError('non_planar_or_invalid_cutting_geometry')
        return p[:2]
    def node(p):
        cell=tuple(math.floor(v/eps) for v in p);matches=[]
        for dx in (-1,0,1):
            for dy in (-1,0,1):
                for i in cells[(cell[0]+dx,cell[1]+dy)]:
                    if math.dist(p,nodes[i])<=eps:matches.append(i)
        if len(matches)>1:issues.add('ambiguous_cutting_endpoint_join')
        if matches:return matches[0]
        i=len(nodes);nodes.append(p);cells[cell].append(i);return i
    def quant(p):return tuple(round(v/eps) for v in p)
    def add_key(key):
        if key in keys:issues.add('duplicate_cutting_primitive')
        keys.add(key)
    def visit(e):
        nonlocal count,circles
        count+=1
        if count>max_primitives:raise ValueError('cutting_primitive_budget_exceeded')
        kind=e.dxftype()
        if abs(float(e.dxf.get('thickness',0)))>eps:raise ValueError('non_planar_or_invalid_cutting_geometry')
        if kind in ('LWPOLYLINE','POLYLINE'):
            if (kind=='POLYLINE' and not e.is_2d_polyline) or e.has_width:
                raise ValueError('unsupported_cutting_polyline_width_or_dimension')
            for child in e.virtual_entities():visit(child)
            return
        if kind=='LINE':
            p,q=point(e.dxf.start),point(e.dxf.end)
            if math.dist(p,q)<=eps:raise ValueError('degenerate_cutting_primitive')
            key=('line',*sorted((quant(p),quant(q))))
        else:
            normal=tuple(float(v) for v in e.dxf.extrusion)
            if abs(normal[0])>1e-10 or abs(normal[1])>1e-10 or abs(abs(normal[2])-1)>1e-10:
                raise ValueError('non_planar_or_invalid_cutting_geometry')
            center=point(e.ocs().to_wcs(e.dxf.center));radius=float(e.dxf.radius)
            if not math.isfinite(radius) or radius<=eps:raise ValueError('degenerate_cutting_primitive')
            if kind=='CIRCLE':
                add_key(('circle',quant(center),round(radius/eps)));circles+=1;return
            start=float(e.dxf.start_angle);end=float(e.dxf.end_angle)
            if not math.isfinite(start) or not math.isfinite(end):raise ValueError('degenerate_cutting_primitive')
            span=(end-start)%360
            if span<1e-10:raise ValueError('degenerate_cutting_primitive')
            p,q=point(e.start_point),point(e.end_point)
            mid=point(e.vertices([start+span/2]).__next__())
            key=('arc',quant(center),round(radius/eps),*sorted((quant(p),quant(q))),quant(mid))
        add_key(key);a,b=node(p),node(q);degrees[a]+=1;degrees[b]+=1;adj[a].add(b);adj[b].add(a)
    for entity in entities:
        try:visit(entity)
        except (ValueError,TypeError,AttributeError,OverflowError) as error:
            issues.add(str(error) if isinstance(error,ValueError) else 'invalid_cutting_primitive')
            if count>max_primitives:break
    if any(degree!=2 for degree in degrees.values()):issues.add('open_or_branched_cutting_path')
    remaining=set(degrees);loops=circles
    while remaining:
        stack=[remaining.pop()]
        while stack:
            for neighbour in adj[stack.pop()]:
                if neighbour in remaining:remaining.remove(neighbour);stack.append(neighbour)
        loops+=1
    if not loops:issues.add('no_closed_cutting_path')
    return {'verified':not issues,'issues':sorted(issues),'closed_loop_count':loops if not issues else None,
            'primitive_count':count,'endpoint_tolerance_mm':join_mm,
            'scope':'XY_closure_and_quantized_primitive_duplicates_only',
            'self_intersections_verified':False,'hole_geometry_verified':False,'manufacturing_approved':False}
