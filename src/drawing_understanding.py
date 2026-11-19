"""Read-only DXF evidence -> hypotheses -> proposed feature tree.

Retain open entities, block ancestry and unsupported records. A hypothesis is
never an engineering confirmation or authority to execute native CAD.
"""
from collections import Counter
import hashlib
import json
import math
from pathlib import Path


def inspect_drawing(path, *, max_entities=5000, max_depth=8):
    import ezdxf
    from dxf_extract.geometry import UNITS_TO_MM, Entity, GeometryDoc
    from dxf_extract.relations import infer_relations
    from dxf_extract.planner import plan_features
    from feature_tree.plan_convert import convert_plan
    from drawing_styles import resolve_color

    path=Path(path).expanduser().resolve(strict=True)
    if not path.is_file() or path.suffix.lower()!='.dxf' or path.stat().st_size>50*1024*1024:
        raise ValueError('read-only evidence requires a DXF file no larger than 50 MB')
    if type(max_entities) is not int or not 1<=max_entities<=20000 or type(max_depth) is not int or not 1<=max_depth<=16:
        raise ValueError('bounded entity and block depth budgets required')
    before=hashlib.sha256(path.read_bytes()).hexdigest();doc=ezdxf.readfile(path)
    unit=UNITS_TO_MM.get(doc.units);factor=unit[0] if unit else 1.0
    rows=[];issues=[];layout_entities={};truncated=False

    def vector(value):
        v=[float(x) for x in value]
        if len(v)!=3 or not all(math.isfinite(x) for x in v):raise ValueError('finite XYZ required')
        return [x*factor for x in v]

    def geometry(entity):
        kind=entity.dxftype()
        normal=list(entity.dxf.get('normal_vector' if kind=='LEADER' else 'extrusion',(0,0,1)))
        planar=all(abs(a-b)<1e-9 for a,b in zip(normal,(0,0,1)))
        if kind=='LINE':
            start,end=vector(entity.dxf.start),vector(entity.dxf.end)
            dx,dy=end[0]-start[0],end[1]-start[1]
            direction='horizontal' if abs(dy)<1e-7 else 'vertical' if abs(dx)<1e-7 else 'oblique'
            return {'start':start,'end':end,'closed':False,'direction':direction},all(abs(p[2])<1e-7 for p in (start,end))
        if kind in {'ARC','CIRCLE'}:
            center=vector(entity.ocs().to_wcs(entity.dxf.center));radius=float(entity.dxf.radius)*factor
            if not math.isfinite(radius) or radius<=0:raise ValueError('positive finite radius required')
            result={'center':center,'radius':radius,'extrusion':normal,'closed':kind=='CIRCLE'}
            if kind=='ARC':result.update(start=vector(entity.start_point),end=vector(entity.end_point),
                start_angle_deg=float(entity.dxf.start_angle),end_angle_deg=float(entity.dxf.end_angle),ccw=True)
            return result,planar and abs(center[2])<1e-7
        if kind in {'LWPOLYLINE','POLYLINE'}:
            if kind=='POLYLINE' and not entity.is_2d_polyline:raise ValueError('3D polyline/mesh needs dedicated interpretation')
            segments=[]
            for child in entity.virtual_entities():
                item,exact=geometry(child)
                if not exact:raise ValueError('non-XY polyline is inventory-only')
                segments.append({'kind':'arc' if child.dxftype()=='ARC' else 'line',**item})
                if len(segments)>2000:raise ValueError('polyline segment budget exceeded')
            closed=bool(entity.closed if kind=='LWPOLYLINE' else entity.is_closed)
            if kind=='LWPOLYLINE':
                vertices=list(entity.get_points('xyb'));elevation=float(entity.dxf.get('elevation',0))
                points=[vector(entity.ocs().to_wcs((x,y,elevation))) for x,y,_ in vertices]
                bulges=[float(b) for _,_,b in vertices]
            else:
                points=[vector(entity.ocs().to_wcs(v.dxf.location)) for v in entity.vertices]
                bulges=[float(v.dxf.get('bulge',0)) for v in entity.vertices]
            if closed and points and points[-1]!=points[0]:points.append(points[0])
            return {'points':points,'bulges':bulges,'closed':closed,'segments':segments},planar
        if kind in {'TEXT','MTEXT','ATTRIB'}:
            text=entity.plain_text() if kind=='MTEXT' else str(entity.dxf.get('text',''))
            height=float(entity.dxf.get('char_height' if kind=='MTEXT' else 'height',0))*factor
            rotation=entity.get_rotation() if kind=='MTEXT' else float(entity.dxf.get('rotation',0))
            return {'text':text[:2000],'text_truncated':len(text)>2000,
                    'height':height,'rotation_degrees':float(rotation),'insert':vector(entity.dxf.insert)},False
        if kind=='DIMENSION':
            # Preserve stored annotations; never treat overrides as measured geometry.
            return {'dimension_type':int(entity.dxf.dimtype),'text':str(entity.dxf.get('text',''))[:2000],
                'stored_measurement':entity.dxf.get('actual_measurement',None),
                'measurement_verified':False},False
        if kind=='LEADER':
            if not 2<=len(entity.vertices)<=2000:raise ValueError('leader vertex budget requires 2..2000 vertices')
            points=[vector(v) for v in entity.vertices]
            return {'points':points,'annotation_handle':str(entity.dxf.get('annotation_handle','0')),
                    'has_arrowhead':bool(entity.dxf.get('has_arrowhead',1)),
                    'path_type':int(entity.dxf.get('path_type',0))},False
        raise ValueError('unsupported entity retained as evidence')

    def visit(entity,layout,parents=(),names=(),inherited_layer='0',uncertain=False,inherited_linetype='CONTINUOUS',inherited_rgb=None,inherited_visible=True,annotation_parent=None):
        nonlocal truncated
        if len(rows)>=max_entities:truncated=True;return
        kind=entity.dxftype();origin=getattr(entity,'origin_of_copy',None)
        source=origin if origin is not None else entity
        handle=str(source.dxf.get('handle',''));raw_layer=str(entity.dxf.get('layer','0'))
        layer=inherited_layer if raw_layer=='0' and parents else raw_layer
        raw_linetype=str(entity.dxf.get('linetype','BYLAYER'))
        effective_linetype=raw_linetype
        if raw_linetype.upper()=='BYBLOCK':effective_linetype=inherited_linetype
        elif raw_linetype.upper()=='BYLAYER':
            effective_linetype=str(doc.layers.get(layer).dxf.linetype) if doc.layers.has_entry(layer) else 'UNRESOLVED'
        effective_rgb,color_source=resolve_color(doc,entity,layer,inherited_rgb)
        visible=inherited_visible and not bool(entity.dxf.get('invisible',0))
        if doc.layers.has_entry(layer):
            visible=visible and not (doc.layers.get(layer).is_off() or doc.layers.get(layer).is_frozen())
        row={'id':f'e{len(rows)+1:06d}','type':kind,'layout':layout,'source_handle':handle,
             'block_ancestry':list(parents),'layer':raw_layer,'effective_layer':layer,
             'color_index':int(entity.dxf.get('color',256)),
             'effective_rgb':effective_rgb,'color_source':color_source,'style_visible':visible,
             'linetype':raw_linetype,'effective_linetype':effective_linetype,'flags':[],
             'role':'unconfirmed','geometry':None}
        if annotation_parent is not None:row['annotation_parent_id']=annotation_parent
        rows.append(row)
        if uncertain:row['flags'].append('ancestor_transform_requires_review')
        if kind=='INSERT':
            name=str(entity.dxf.name);row['geometry']={'block_name':name,'insert':vector(entity.dxf.insert),
                'scale':[float(entity.dxf.get(k,1)) for k in ('xscale','yscale','zscale')],
                'rotation_degrees':float(entity.dxf.get('rotation',0))}
            if name.casefold() in names or len(names)>=max_depth:
                row['flags'].append('cyclic_or_deep_block');return
            block=doc.blocks.get(name)
            if block is None:row['flags'].append('missing_block');return
            if int(block.block.dxf.get('flags',0)) & (4|8|16):
                row['flags'].append('external_reference_not_loaded');return
            if entity.has_extension_dict and 'ACAD_FILTER' in entity.get_extension_dict():
                row['flags'].append('block_clipping_not_applied');return
            nonuniform=not entity.has_uniform_scaling
            if nonuniform:row['flags'].append('nonuniform_block_transform')
            if entity.mcount>1 and entity.attribs:row['flags'].append('array_attributes_not_fully_expanded')
            ancestry=(*parents,{'handle':handle,'name':name,'instance_id':row['id']})
            for attr in entity.attribs:visit(attr,layout,ancestry,names,layer,uncertain or nonuniform,effective_linetype,effective_rgb,visible,annotation_parent)
            def skipped(child,reason):
                # Retain the original entity and explain that its geometry was not transformed.
                if len(rows)<max_entities:
                    visit(child,layout,ancestry,(*names,name.casefold()),layer,True,effective_linetype,effective_rgb,visible,annotation_parent)
                    rows[-1]['flags'].append('block_transform_skipped:'+str(reason)[:300])
                else:
                    nonlocal truncated
                    truncated=True
            instances=entity.multi_insert() if entity.mcount>1 else (entity,)
            try:
                for instance_index,instance in enumerate(instances):
                    if len(rows)>=max_entities:truncated=True;break
                    instance_path=(*parents,{'handle':handle,'name':name,'instance_id':row['id'],'array_index':instance_index})
                    for child in instance.virtual_entities(skipped_entity_callback=skipped):
                        visit(child,layout,instance_path,(*names,name.casefold()),layer,uncertain or nonuniform,effective_linetype,effective_rgb,visible,annotation_parent)
                        if len(rows)>=max_entities:truncated=True;break
            except (ValueError,ezdxf.DXFError) as error:row['flags'].append('block_expansion_failed:'+str(error)[:300])
            return
        try:
            data,exact=geometry(entity);json.dumps(data,allow_nan=False);row['geometry']=data
            if not exact and kind not in {'TEXT','MTEXT','ATTRIB','DIMENSION','LEADER'}:row['flags'].append('geometry_not_supported_by_2d_planner')
            if exact and not row['flags'] and annotation_parent is None:
                g=dict(data)
                for key in ('start','end','center'):
                    if key in g:g[key]=g[key][:2]
                if 'points' in g:g['points']=[p[:2] for p in g['points']]
                if 'segments' in g:
                    g['segments']=[{**s,**{key:s[key][:2] for key in ('start','end','center') if key in s}} for s in g['segments']]
                layout_entities.setdefault(layout,[]).append(Entity(row['id'],kind,layer,g))
            if kind=='DIMENSION' and annotation_parent is None:
                if not entity.dxf.get('geometry',None) or entity.dxf.get('text_midpoint',None) is None:
                    row['flags'].append('dimension_rendering_missing')
                else:
                    try:
                        for child in entity.virtual_entities():
                            visit(child,layout,parents,names,layer,uncertain,effective_linetype,effective_rgb,visible,row['id'])
                            if len(rows)>=max_entities:truncated=True;break
                    except (ValueError,TypeError,ezdxf.DXFError) as error:
                        row['flags'].append('dimension_rendering_unavailable:'+str(error)[:200])
        except (ValueError,TypeError,OverflowError,ezdxf.DXFError) as error:
            row['flags'].append('unsupported_or_invalid:'+str(error)[:300])

    for layout in doc.layouts:
        for entity in layout:
            visit(entity,layout.name)
            if truncated:break
        if truncated:break
    if not unit:issues.append('units_unconfirmed')
    if truncated:issues.append('entity_budget_exceeded')
    flagged=[r for r in rows if r['flags']]
    if flagged:issues.append('entities_require_review')
    if any(r['layout'].casefold()!='model' and r['type'] in {'LINE','ARC','CIRCLE','INSERT','DIMENSION'} for r in rows):
        issues.append('paper_views_not_associated_with_model')
    from drawing_callouts import associate_mark_callouts
    callouts=associate_mark_callouts(rows,units_confirmed=bool(unit),inventory_complete=not truncated)
    from drawing_annotations import inspect_annotations
    annotations=inspect_annotations(rows,units_confirmed=bool(unit))
    non_bend_targets={target['entity_id'] for entry in callouts['entries']
                      if entry['status']=='linked_candidate' and entry['intent']=='non_bend_mark'
                      for target in entry['targets']}
    weld_targets={target['entity_id'] for entry in callouts['entries']
                  if entry['status']=='linked_candidate' and entry['intent']=='weld_instruction'
                  for target in entry['targets']}
    reverse_targets={target['entity_id'] for entry in callouts['entries']
                     if entry['status']=='linked_candidate' and entry['intent']=='reverse_bend' for target in entry['targets']}
    ambiguous_hit_targets={target['entity_id'] for entry in callouts['entries']
                           if entry['status']=='ambiguous' for target in entry['targets']}
    def propose_layout_plan(entities,layout_name):
        arcs=any(e.type=='ARC' or any(s['kind']=='arc' for s in e.geometry.get('segments',[])) for e in entities)
        ir=GeometryDoc(str(path),'mm',factor,entities,list(issues))
        relations=infer_relations(ir);proposal=plan_features(ir,relations=relations)
        for feature in proposal['features']:
            feature['status']='pending_confirmation'
            feature['pending_reasons'].append('part_classification_and_view_mapping_required')
            if arcs and feature['type']=='contour':feature['pending_reasons'].append('analytic_arcs_require_native_sketch_mapping')
            if feature['type']=='bend_line_candidate':
                feature['status']='pending_confirmation';feature['pending_reasons'].append('open_line_role_unconfirmed')
            if layout_name.casefold()!='model':feature['pending_reasons'].append('layout_scale_and_view_mapping_unconfirmed')
            if non_bend_targets.intersection(feature['sources']):
                feature['pending_reasons'].append('non_bend_callout_evidence_requires_review')
            if weld_targets.intersection(feature['sources']):
                feature['pending_reasons'].append('weld_callout_evidence_requires_review')
            if reverse_targets.intersection(feature['sources']):feature['pending_reasons'].append('reverse_bend_direction_reference_required')
            if ambiguous_hit_targets.intersection(feature['sources']):
                feature['pending_reasons'].append('ambiguous_callout_requires_review')
        proposal['pending']=list(dict.fromkeys([*proposal.get('pending',[]),*issues,'part_classification_and_view_mapping_required','operator_review_required']))
        from hole_patterns import patterns_from_plan
        proposal['hole_patterns']=patterns_from_plan(proposal,entities,layout_name)
        return proposal
    layout_plans={};layout_scopes=[]
    for layout in doc.layouts:
        entities=layout_entities.get(layout.name,[])
        if unit and len(entities)<=150:
            layout_plans[layout.name]=propose_layout_plan(entities,layout.name)
        elif len(entities)>150:
            if 'relation_budget_exceeded' not in issues:issues.append('relation_budget_exceeded')
        layout_scopes.append({'layout':layout.name,'usable_geometry_count':len(entities),
            'plan_available':layout.name in layout_plans,'units_code_known':bool(unit),'model_scale_confirmed':False})
    plan=next((value for name,value in layout_plans.items() if name.casefold()=='model'),None)
    tree=convert_plan(plan).to_dict() if plan is not None else None
    counts=Counter(r['type'] for r in rows)
    open_lines=[r['id'] for r in rows if r['type'] in {'LINE','ARC'} or (r['geometry'] and r['type'] in {'LWPOLYLINE','POLYLINE'} and not r['geometry'].get('closed'))]
    hypotheses=[]
    contours=[f for f in (plan or {}).get('features',[]) if f['type']=='contour']
    if contours:hypotheses.append({'family':'plate_or_sheet_candidate','evidence':[s for f in contours for s in f['sources']],
        'pending':['thickness_source','feature_roles','manufacturing_process']})
    axes=[r for r in rows if r['type']=='LINE' and r['geometry'] and not r['flags'] and not r.get('annotation_parent_id') and r['layout'].casefold()=='model'
          and ('CENTER' in r['effective_linetype'].upper() or any(x in r['effective_layer'] for x in ('中心','轴线')))]
    axis_evidence=[]
    for axis in axes:
        a,b=axis['geometry']['start'],axis['geometry']['end'];delta=[b[i]-a[i] for i in range(3)];length2=sum(v*v for v in delta)
        if length2<=1e-12:continue
        for circle in rows:
            if circle['type']!='CIRCLE' or not circle['geometry'] or circle['flags'] or circle.get('annotation_parent_id') or circle['layout'].casefold()!='model':continue
            c=circle['geometry']['center'];t=sum((c[i]-a[i])*delta[i] for i in range(3))/length2
            if 0<=t<=1 and math.dist(c,[a[i]+t*delta[i] for i in range(3)])<1e-4 and math.sqrt(length2)>=2*circle['geometry']['radius']:
                axis_evidence.extend([axis['id'],circle['id']])
    if axis_evidence:
        hypotheses.append({'family':'rotational_candidate','evidence':list(dict.fromkeys(axis_evidence)),
            'pending':['axis_and_views_must_agree','outer_profile','bore_vs_external_diameter']})
    from square_tube_part import _TUBE_SECTION_RE
    tube_text_ids=[r['id'] for r in rows if r['type'] in {'TEXT','MTEXT','ATTRIB'} and r['geometry'] and _TUBE_SECTION_RE.search(r['geometry'].get('text',''))]
    if tube_text_ids:
        hypotheses.append({'family':'square_tube_candidate','evidence':tube_text_ids,
            'pending':['section_and_wall_thickness','overall_length','miter_and_hole_face_mapping']})
    if not hypotheses:hypotheses.append({'family':'unknown','evidence':[],'pending':['insufficient_geometry_evidence']})
    from drawing_regions import propose_regions
    analyses=[propose_regions(rows,layout_plans.get(layout.name),units_confirmed=bool(unit),layout_name=layout.name,callouts=callouts)
              for layout in doc.layouts]
    region_analysis={'status':'review_required','regions':[r for a in analyses for r in a['regions']],
        'roles':[r for a in analyses for r in a['roles']], 'view_links':[r for a in analyses for r in a['view_links']],
        'region_count':sum(a['region_count'] for a in analyses),'confirmed':False,'native_write_allowed':False}
    role_counts=Counter()
    for a in analyses:role_counts.update(a['role_counts'])
    region_analysis['role_counts']=dict(role_counts)
    text_evidence_audit=build_text_evidence_audit(rows,callouts,region_analysis)
    patterns=[pattern for proposal in layout_plans.values() for pattern in proposal['hole_patterns']['patterns']]
    if hashlib.sha256(path.read_bytes()).hexdigest()!=before:raise ValueError('DXF changed during evidence extraction')
    result={'schema_version':1,'status':'review_required','source_name':path.name,'source_sha256':before,
        'backend':'ezdxf '+ezdxf.__version__,'units_code':doc.units,'coordinate_unit':'mm' if unit else 'unconfirmed_drawing_units',
        'entity_count':len(rows),'entity_types':dict(counts),'open_entity_ids':open_lines,'flagged_count':len(flagged),
        'issues':issues,'entities':rows,'hypotheses':hypotheses,'proposed_plan':plan,'proposed_tree':tree,
        'region_analysis':region_analysis,'layout_scopes':layout_scopes,'callout_analysis':callouts,
        'text_evidence_audit':text_evidence_audit,
        'annotation_analysis':annotations,'hole_pattern_analysis':{'patterns':patterns,
            'issues':list(dict.fromkeys(issue for proposal in layout_plans.values() for issue in proposal['hole_patterns']['issues'])),
            'confirmed':False,'native_write_allowed':False},
        'classification_confirmed':False,'cad_executed':False,'native_write_allowed':False,'manufacturing_approved':False}
    result['evidence_sha256']=hashlib.sha256(json.dumps(result,ensure_ascii=False,sort_keys=True,allow_nan=False).encode()).hexdigest()
    return result


def build_text_evidence_audit(rows, callouts, region_analysis):
    """汇总焊接线与反刀折弯的文字依据状态，并将仅样式提示/冲突/未绑定注记保留为显式歧义。"""
    welding_candidates = []
    reverse_bend_candidates = []
    style_only = []
    explicit_ambiguities = []

    for role_row in (region_analysis or {}).get('roles', []):
        entity_id = role_row.get('entity_id')
        candidates = role_row.get('candidates', [])
        pending = list(role_row.get('pending', []))
        leader_cands = [c for c in candidates if c.get('basis') == 'leader_annotation']
        weld_cands = [c for c in leader_cands if c.get('role') in {'weld_or_stamp_mark', 'weld_instruction_target'}]
        rev_cands = [c for c in leader_cands if c.get('role') == 'reverse_bend']
        if weld_cands:
            welding_candidates.append({
                'entity_id': entity_id,
                'roles': [c['role'] for c in weld_cands],
                'leader_ids': [c.get('leader_id') for c in weld_cands],
                'source_texts': [t for c in weld_cands for t in c.get('source_texts', ())],
                'has_text_evidence': True,
                'pending': pending,
                'confirmed': False,
            })
        if rev_cands:
            reverse_bend_candidates.append({
                'entity_id': entity_id,
                'leader_ids': [c.get('leader_id') for c in rev_cands],
                'source_texts': [t for c in rev_cands for t in c.get('source_texts', ())],
                'has_text_evidence': True,
                'pending': pending,
                'confirmed': False,
            })
        if role_row.get('text_evidence_status') == 'style_only_no_text_evidence':
            style_only.append({
                'entity_id': entity_id,
                'style_roles': [c.get('role') for c in candidates if c.get('basis') in {'style_hint_only', 'red_color_hint_only'}],
                'has_text_evidence': False,
                'reason': 'style_hint_without_text_evidence',
                'confirmed': False,
            })
        if 'role_conflict' in pending or 'conflicting_text_callouts' in pending:
            explicit_ambiguities.append({
                'kind': 'entity_role_or_callout_conflict',
                'entity_ids': [entity_id],
                'note_ids': [nid for c in leader_cands for nid in c.get('note_ids', ())],
                'source_texts': [t for c in leader_cands for t in c.get('source_texts', ())],
                'reasons': [r for r in pending if r in {'role_conflict', 'conflicting_text_callouts'}],
                'resolution_required': True,
            })

    for entry in (callouts or {}).get('entries', []):
        if entry.get('status') != 'linked_candidate':
            explicit_ambiguities.append({
                'kind': 'callout_' + str(entry.get('status', 'unresolved')),
                'entity_ids': [t['entity_id'] for t in entry.get('targets', ())],
                'note_ids': list(entry.get('note_ids', ())),
                'source_texts': list(entry.get('source_texts', ())),
                'intent': entry.get('intent'),
                'reasons': list(entry.get('ambiguity_reasons') or entry.get('pending') or ()),
                'resolution_required': True,
            })

    return {
        'schema_version': 1,
        'welding_line_candidates': welding_candidates,
        'reverse_bend_candidates': reverse_bend_candidates,
        'style_only_without_text_evidence': style_only,
        'explicit_ambiguities': explicit_ambiguities,
        'has_unresolved_ambiguity': bool(explicit_ambiguities or style_only),
        'confirmed': False,
        'native_write_allowed': False,
    }


def summary(result):
    output={key:result[key] for key in ('status','source_name','source_sha256','evidence_sha256','coordinate_unit',
        'entity_count','entity_types','flagged_count','issues','hypotheses','classification_confirmed',
        'cad_executed','native_write_allowed','manufacturing_approved')}
    regions=result['region_analysis']
    output['region_summary']={'region_count':regions['region_count'],'view_link_count':len(regions['view_links']),
        'role_counts':regions['role_counts'],
        'thickness_candidate_count':sum(len(r['parameters']) for r in regions['regions']),
        'thickness_conflict_count':sum('conflicting_thickness_sources' in r['pending'] for r in regions['regions']),
        'confirmed':False}
    output['callout_summary']={'note_count':result['callout_analysis']['note_count'],
        'status_counts':result['callout_analysis']['status_counts'],'confirmed':False}
    text_audit = result.get('text_evidence_audit') or {}
    output['text_evidence_summary']={
        'welding_line_candidate_count':len(text_audit.get('welding_line_candidates',[])),
        'reverse_bend_candidate_count':len(text_audit.get('reverse_bend_candidates',[])),
        'style_only_without_text_evidence_count':len(text_audit.get('style_only_without_text_evidence',[])),
        'explicit_ambiguity_count':len(text_audit.get('explicit_ambiguities',[])),
        'has_unresolved_ambiguity':bool(text_audit.get('has_unresolved_ambiguity',False)),
        'confirmed':False,
    }
    output['annotation_summary']={'dimension_component_count':len(result['annotation_analysis']['dimension_component_ids']),
        'numeric_line_candidate_count':len(result['annotation_analysis']['numeric_line_candidates']),
        'budget_exceeded':result['annotation_analysis']['budget_exceeded']}
    output['hole_pattern_summary']={'count':len(result['hole_pattern_analysis']['patterns']),
        'types':dict(Counter(p['type'] for p in result['hole_pattern_analysis']['patterns'])),
        'issues':result['hole_pattern_analysis']['issues'],'native_feature_created':False}
    return output
