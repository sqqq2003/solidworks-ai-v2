"""Bounded proposals for exploded open-V arrows and unbranched LINE leaders."""
import math
from collections import defaultdict


def derive_leaders(rows, notes, *, max_lines=2000, max_proposals=64):
    from drawing_callouts import _context
    groups=defaultdict(list)
    for row in rows:
        if row['type']=='LINE' and row['geometry'] and not row['flags'] and row.get('style_visible',True):
            points=[row['geometry']['start'],row['geometry']['end']]
            if all(abs(p[2])<1e-7 for p in points) and math.dist(*points)>1e-7:
                groups[_context(row)].append(row)
    proposals=[];issues=[]
    def key(point):
        # This joins matching endpoints for annotation topology only; never moves geometry.
        return tuple(round(x,4) for x in point)
    for context,lines in groups.items():
        relevant=[n for n in notes if _context(n)==context]
        if not relevant:
            continue
        if len(lines)>max_lines:
            issues.append('exploded_line_budget_exceeded');continue
        adjacency=defaultdict(list)
        by_id={r['id']:r for r in lines}
        for row in lines:
            for end in ('start','end'):adjacency[key(row['geometry'][end])].append(row['id'])
        def other(edge,node):
            g=by_id[edge]['geometry']
            return g['end'] if key(g['start'])==node else g['start']
        for tip_node,edges in adjacency.items():
            # An exploded open-V arrow has two short free wings and a longer shaft.
            if len(edges)!=3:continue
            tip=list(tip_node)
            for shaft in edges:
                wings=[edge for edge in edges if edge!=shaft]
                ends=[other(edge,tip_node) for edge in wings]
                if any(len(adjacency[key(end)])!=1 for end in ends):continue
                lengths=[math.dist(tip,end) for end in ends]
                back=other(shaft,tip_node);shaft_length=math.dist(tip,back)
                if min(lengths)<=1e-6 or max(lengths)>shaft_length*.5 or not .5<=lengths[0]/lengths[1]<=2:continue
                direction=[(back[i]-tip[i])/shaft_length for i in range(2)]
                along=[sum((end[i]-tip[i])*direction[i] for i in range(2)) for end in ends]
                across=[(end[0]-tip[0])*direction[1]-(end[1]-tip[1])*direction[0] for end in ends]
                if min(along)<=0 or across[0]*across[1]>=0:continue
                angles=[math.degrees(math.atan2(abs(cross),dot)) for cross,dot in zip(across,along)]
                if not all(10<=angle<=45 for angle in angles):continue
                chain=[shaft];points=[tip,back];visited={tip_node};current=key(back)
                complete=False
                for _ in range(12):
                    if current in visited:break
                    visited.add(current)
                    continuations=[edge for edge in adjacency[current] if edge!=chain[-1]]
                    if not continuations:complete=True;break
                    if len(continuations)!=1:break
                    edge=continuations[0]
                    if edge in chain:break
                    end=other(edge,current);chain.append(edge);points.append(end);current=key(end)
                if not complete:continue
                nearby=[n for n in relevant if math.dist(n['geometry']['insert'],points[-1])
                        <=max(1,min(n['geometry'].get('height',0)*2,25))]
                if not nearby:continue
                if len(proposals)>=max_proposals:
                    issues.append('exploded_proposal_budget_exceeded')
                    return [],list(dict.fromkeys(issues))
                source=by_id[shaft]
                proposals.append({'id':'exploded:'+shaft,'type':'LEADER','layout':source['layout'],
                    'source_handle':'','block_ancestry':source['block_ancestry'],'flags':[],
                    'style_visible':True,'leader_origin':'exploded_open_v_candidate',
                    'geometry':{'points':points,'annotation_handle':'0','has_arrowhead':True,'path_type':0,
                                'exploded_source_entities':[*wings,*chain]}})
    return proposals,list(dict.fromkeys(issues))
