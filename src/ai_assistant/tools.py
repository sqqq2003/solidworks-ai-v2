"""Whitelisted pure queries/calculations. No file reader, shell or native writer."""
import json
from design_platform.calculations import compute
from engineering_intelligence.proposals import instruction_request
from project_workbench import capabilities

CALCULATIONS=('conveyor','ratio','motor','shaft','bearing','belt','chain','shaft_load','shaft_deflection','guide')


def _function(name,description,properties):
    return {'type':'function','name':name,'description':description,'strict':True,
            'parameters':{'type':'object','properties':properties,'required':list(properties),'additionalProperties':False}}


def tool_definitions():
    return [
        _function('preview_parametric_functions','Compute unit-aware formulas from explicit user rules. Preview only; never writes CAD or approves production.',
                  {'spec_json':{'type':'string','description':'parametric_functions schema_version=1 object with source, inputs and parameters'},
                   'inputs_json':{'type':'string','description':'JSON object of explicitly supplied input values'}}),
        _function('prepare_selected_dxf_task','Prepare a workbench draft for the selected DXF; the operator must review parameters and start the task.',{'kind':{'type':'string','enum':['sheet','roller','turned','tube']}}),
        _function('get_workbench_context','Get current workbench task type, action, selected file name and entered parameters; not execution evidence.',{}),
        _function('analyze_selected_dxf','Analyze the DXF explicitly selected by the operator in the workbench. Read only; returns geometry summary, no native CAD execution.',{}),
        _function('inspect_selected_dxf_evidence','Read selected DXF evidence including open lines, block contents and unsupported entities. Return unconfirmed part hypotheses and a proposed feature tree; never executes CAD.',{}),
        _function('preview_selected_hole_pattern','Preview a detected rectangular hole pattern after explicit plate resizing. Read only, bounds checks only, never writes CAD.',
                  {'pattern_id':{'type':'string'},'target_width_mm':{'type':'number'},'target_height_mm':{'type':'number'},
                   'policy':{'type':'string','enum':['preserve_edge_margins','fixed_pitch']}}),
        _function('get_project_capabilities','Return implemented project capabilities, not native acceptance.',{}),
        _function('calculate_mechanics','Preliminary calculation from user-provided values/units/sources. Never invent missing loads or ratings.',
                  {'kind':{'type':'string','enum':list(CALCULATIONS)},'inputs_json':{'type':'string','description':'JSON object; each input has value, unit, source'}}),
        _function('review_roller_instruction','Prepare a read-only review request from an explicit roller overall-length instruction; never executes CAD.',
                  {'text':{'type':'string'}}),
        _function('get_factory_craft_config','Read active factory sheet-metal bend deduction rules, default laser/material settings, and active rule table SHA256. Read only; never modifies config or executes CAD.',{}),
        _function('recommend_drawing_layout','Recommend ISO sheet size and standard drawing scale from model outer bounding dimensions (L, W, H in mm). Read only; never writes CAD or approves production.',
                  {'length_mm':{'type':'number'},'width_mm':{'type':'number'},'height_mm':{'type':'number'},
                   'preferred_sheet':{'type':'string','enum':['A4','A3','A2','A1','A0']}}),
        _function('inspect_selected_dxf_dfm','Run read-only sheet-metal DFM preflight (hole/slot edge distance, bend relief, minimum flange) on the operator-selected DXF. Never executes CAD or approves production.',
                  {'thickness_mm':{'type':'number'},'radius_mm':{'type':'number'}}),
        _function('inspect_selected_dxf_layout_collisions','Run read-only annotation/text collision audit on the operator-selected DXF. Never modifies the file or executes CAD.',{})]


def call_readonly_tool(name,args,*,selected_drawing=None,workbench_context=None):
    if not isinstance(args,dict):raise ValueError('tool arguments must be an object')
    if name=='get_workbench_context' and not args:
        return {'status':'review_required','task':workbench_context or {},'cad_executed':False,'native_write_allowed':False}
    if name=='prepare_selected_dxf_task' and set(args)=={'kind'}:
        if args['kind'] not in {'sheet','roller','turned','tube'} or not selected_drawing:raise ValueError('请选择图纸和支持的零件类型')
        from pathlib import Path
        import hashlib
        path=Path(selected_drawing).expanduser().resolve(strict=True)
        if not path.is_file() or path.suffix.casefold()!='.dxf' or path.stat().st_size>20*1024*1024:raise ValueError('请选择不超过 20 MB 的 DXF 图纸')
        return {'status':'review_required','kind':args['kind'],'source_name':path.name,'source_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
                'cad_executed':False,'native_write_allowed':False,'requires_operator_review':True}
    pattern_preview=name=='preview_selected_hole_pattern' and set(args)=={'pattern_id','target_width_mm','target_height_mm','policy'}
    if (name in {'analyze_selected_dxf','inspect_selected_dxf_evidence'} and not args) or pattern_preview:
        if not selected_drawing:raise ValueError('请先在工作台选择 DXF 图纸')
        from pathlib import Path
        import hashlib
        path=Path(selected_drawing).expanduser().resolve(strict=True)
        if not path.is_file() or path.suffix.casefold()!='.dxf' or path.stat().st_size>20*1024*1024:
            raise ValueError('请选择不超过 20 MB 的 DXF 图纸')
        before=hashlib.sha256(path.read_bytes()).hexdigest()
        if name=='inspect_selected_dxf_evidence' or pattern_preview:
            from drawing_understanding import inspect_drawing,summary
            from drawing_regions import region_briefs
            from drawing_callouts import callout_briefs
            from hole_patterns import pattern_briefs
            evidence=inspect_drawing(path)
            if evidence['source_sha256']!=before:raise ValueError('图纸读取期间发生变化，请重新选择')
            patterns=evidence['hole_pattern_analysis']['patterns']
            if pattern_preview:
                from hole_patterns import resize_pattern_for_plate
                if not isinstance(args['pattern_id'],str) or len(args['pattern_id'])>1000:raise ValueError('invalid pattern identifier')
                selected=next((p for p in patterns if p['id']==args['pattern_id']),None)
                if selected is None:raise ValueError('请先读取当前图纸的孔阵列候选')
                solution=resize_pattern_for_plate(selected,selected['plate_bounds'],args['target_width_mm'],args['target_height_mm'],policy=args['policy'])
                return {'status':'review_required','source_sha256':before,'pattern_id':selected['id'],'preview':solution,
                        'cad_executed':False,'native_write_allowed':False,'manufacturing_approved':False}
            return {**summary(evidence),'open_entity_count':len(evidence['open_entity_ids']),
                'region_candidates':region_briefs(evidence['region_analysis']),
                'callout_candidates':callout_briefs(evidence['callout_analysis']),
                'hole_pattern_candidates':pattern_briefs(patterns),
                'proposed_feature_count':len((evidence['proposed_plan'] or {}).get('features',[])),
                'plan_pending':(evidence['proposed_plan'] or {}).get('pending',evidence['issues'])}
        from cad_analyzer import analyze_dxf
        from part_detector_status import probe_part_detectors
        analysis=analyze_dxf(path)
        if hashlib.sha256(path.read_bytes()).hexdigest()!=before:raise ValueError('图纸读取期间发生变化，请重新选择')
        detector_probe=probe_part_detectors(analysis)
        detectors=detector_probe['detectors']
        return {'status':'review_required','source_name':path.name,'source_sha256':before,
                'units':analysis.units_name,'profile_count':len(analysis.profiles),
                'bend_line_count':len(analysis.bend_lines),'roller_variant_count':len(analysis.roller_variants),
                'turned_candidate_count':detectors['turned']['count'],
                'square_tube_candidate_count':detectors['tube']['count'],
                'detectors':detectors,
                'recognition_errors':detector_probe['recognition_errors'],
                'failure_reported':detector_probe['failure_reported'],
                'cad_executed':False,'native_write_allowed':False,'manufacturing_approved':False}
    if name == 'preview_parametric_functions' and set(args) == {'spec_json','inputs_json'}:
        for field in ('spec_json','inputs_json'):
            if not isinstance(args[field], str) or len(args[field]) > 24000:
                raise ValueError('bounded JSON inputs required')
        spec, inputs = json.loads(args['spec_json']), json.loads(args['inputs_json'])
        if not isinstance(spec, dict) or not isinstance(inputs, dict):
            raise ValueError('rules and inputs must be JSON objects')
        from parametric_functions import solve_functions
        return {'status':'review_required','plan':solve_functions(spec, inputs),
                'cad_executed':False,'native_write_allowed':False,'manufacturing_approved':False}
    if name=='get_project_capabilities' and not args:
        return {'status':'review_required','capabilities':capabilities(),'native_verified':False}
    if name=='calculate_mechanics' and set(args)=={'kind','inputs_json'}:
        if args['kind'] not in CALCULATIONS:raise ValueError('unsupported calculation')
        if not isinstance(args['inputs_json'],str) or len(args['inputs_json'])>12000:raise ValueError('bounded JSON inputs required')
        values=json.loads(args['inputs_json'])
        if not isinstance(values,dict):raise ValueError('calculation inputs must be an object')
        result=compute(args['kind'],values)
        return {'status':'review_required','calculation':result,'engineering_approved':False,
                'provenance':'model-requested calculation; inputs and applicability require human verification'}
    if name=='review_roller_instruction' and set(args)=={'text'}:
        if not isinstance(args['text'],str) or len(args['text'])>8000:raise ValueError('bounded instruction required')
        return instruction_request({'text':args['text']})
    if name=='get_factory_craft_config' and not args:
        from factory_craft_settings import load_craft_config
        from factory_bend_rules import shop_bend_table_sha256
        cfg=load_craft_config()
        return {'status':'review_required','config':cfg,'active_bend_table_sha256':shop_bend_table_sha256(),
                'cad_executed':False,'native_write_allowed':False,'production_approved':False}
    if name=='recommend_drawing_layout' and set(args)=={'length_mm','width_mm','height_mm','preferred_sheet'}:
        from drawing_smart_layout import recommend_sheet_and_scale
        rec=recommend_sheet_and_scale(
            [args['length_mm'],args['width_mm'],args['height_mm']],
            preferred_sheet=args['preferred_sheet'],
        )
        return {**rec,'status':'review_required','cad_executed':False,'native_write_allowed':False,'production_approved':False}
    if name=='inspect_selected_dxf_dfm' and set(args)=={'thickness_mm','radius_mm'}:
        if not selected_drawing:raise ValueError('请先在工作台选择 DXF 图纸')
        from pathlib import Path
        from sheetmetal_dfm_preflight import inspect_dxf_dfm
        path=Path(selected_drawing).expanduser().resolve(strict=True)
        if not path.is_file() or path.suffix.casefold()!='.dxf' or path.stat().st_size>20*1024*1024:
            raise ValueError('请选择不超过 20 MB 的 DXF 图纸')
        rep=inspect_dxf_dfm(path,thickness_mm=float(args['thickness_mm']),radius_mm=float(args['radius_mm']))
        return {**rep,'source_name':path.name,'cad_executed':False,'native_write_allowed':False,'production_approved':False}
    if name=='inspect_selected_dxf_layout_collisions' and not args:
        if not selected_drawing:raise ValueError('请先在工作台选择 DXF 图纸')
        from pathlib import Path
        from drawing_smart_layout import audit_dxf_annotation_collisions
        path=Path(selected_drawing).expanduser().resolve(strict=True)
        if not path.is_file() or path.suffix.casefold()!='.dxf' or path.stat().st_size>20*1024*1024:
            raise ValueError('请选择不超过 20 MB 的 DXF 图纸')
        rep=audit_dxf_annotation_collisions(path)
        rep.pop('dxf_path',None)
        return {**rep,'source_name':path.name,'cad_executed':False,'native_write_allowed':False,'production_approved':False}
    raise ValueError('tool_not_allowed_or_invalid_arguments')
