"""Reviewed flat-grid plate variants using the shared native generator."""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path


def _hash(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def prepare_plate_variant(analysis,profile_index,thickness_mm,width_mm,height_mm,policy,*,units_confirmed=False):
    if type(profile_index) is not int:raise ValueError('integer outer profile index required')
    from sheet_metal_pipeline import build_plan
    from solidworks_generator import axis_aligned_rect_bounds
    from profile_selection import contained_hole_indices
    from native_hole_patterns import plan_native_hole_cuts
    from hole_patterns import resize_pattern_for_plate
    plan=build_plan(analysis,profile_index=profile_index,thickness_mm=thickness_mm,units_confirmed=units_confirmed,bends_confirmed=True)
    if plan['pending'] or plan['bend_indices']:raise ValueError('flat-plate source requires completed classification/units/thickness review: '+str(plan['pending']))
    bounds=axis_aligned_rect_bounds(analysis.profiles[profile_index])
    if bounds is None:raise ValueError('exact axis-aligned rectangular blank required')
    profiles=[(analysis.profiles[i],()) for i in contained_hole_indices(analysis.profiles,profile_index)]
    jobs=plan_native_hole_cuts(profiles,rectangular_blank=True,origin_xy_mm=[0,0])['jobs']
    if len(jobs)!=1 or not jobs[0]['pattern'] or jobs[0]['pattern']['type']!='rectangular':
        raise ValueError('one exact circular-hole rectangular grid required; mixed cutouts use the ordinary workflow')
    pattern=jobs[0]['pattern']
    solution=resize_pattern_for_plate(pattern,bounds,width_mm,height_mm,policy=policy)
    return {'source_sha256':_hash(analysis.path),'source_plan':plan,'profile_index':profile_index,
            'thickness_mm':thickness_mm,'target_size_mm':[width_mm,height_mm],'policy':policy,
            'solution':solution,'units_confirmed':units_confirmed,'cad_executed':False,'manufacturing_approved':False}


def generate_plate_variant(analysis,request,output_dir):
    """Must run on the existing task STA and inside a proved owned session.

    Always saves a fresh variant, never the source drawing or baseline model.
    Failure preserves diagnostics and closes only this job's unsaved document.
    """
    from sw_session import require_model_write,close_owned_document
    from solidworks_generator import (generate_sheet_metal,ensure_solidworks_typelib,
        _connect_task_solidworks,_as_interface,_com_read,export_flat_pattern_dxf)
    from native_plate_equations import resize_bound_plate,verify_bound_plate_geometry,canonical_equation
    from sheet_cad_delivery import audit_cutting_dxf
    from shop_notes import write_shop_notes
    from sheet_metal_pipeline import digest
    checked=prepare_plate_variant(analysis,request['profile_index'],request['thickness_mm'],
        *request['target_size_mm'],request['policy'],units_confirmed=request.get('units_confirmed',False))
    if digest(checked)!=digest(request):raise ValueError('plate variant request changed or is stale')
    lease=require_model_write()
    root=Path(output_dir).resolve();root.mkdir(parents=True,exist_ok=False)
    report={'scope':'native_rectangular_flat_grid_variant','production_approved':False,'request':request}
    model=None;title=None;app=None
    try:
        import pythoncom,win32com.client
        module=ensure_solidworks_typelib();raw,_=_connect_task_solidworks(lease,win32com,pythoncom)
        app=_as_interface(module,raw,'ISldWorks');lease.note_bound_application(app)
        generated=generate_sheet_metal(analysis,request['profile_index'],(),request['thickness_mm'],request['thickness_mm'],90,
            root/'baseline.SLDPRT',cad_import=False,close_saved_document=True,plate_equation_policy=request['policy'])
        baseline_hash=_hash(generated.path);binding=generated.plate_equations
        def open_owned(path):
            require_model_write(lease);raw=app.OpenDoc6(str(path),1,1,'',0,0)
            raw=raw[0] if isinstance(raw,tuple) else raw
            if raw is None:raise RuntimeError('cannot reopen owned plate variant')
            opened=_as_interface(module,raw,'IModelDoc2');name=str(_com_read(opened,'GetTitle'))
            if name in lease.foreign_titles:raise RuntimeError('owned variant title collides with foreign document')
            lease.note_owned_document(name,handle_id=id(raw));return opened,name
        model,title=open_owned(generated.path)
        width,height=request['target_size_mm'];resized=resize_bound_plate(model,module,binding,width,height)
        target=root/'variant.SLDPRT';require_model_write(lease)
        model.SaveAs3(str(target),0,1)
        if not target.is_file() or target.stat().st_size==0:raise RuntimeError('variant native save failed')
        renamed=str(_com_read(model,'GetTitle'));lease.rename_owned(title,renamed);title=renamed
        model=None;close_owned_document(lease,app,title);title=None
        model,title=open_owned(target);require_model_write(lease)
        if not model.ForceRebuild3(False):raise RuntimeError('reopened variant full rebuild failed')
        geometry=verify_bound_plate_geometry(model,module,binding,width,height,resized['neutral_solution'])
        manager=_as_interface(module,_com_read(model,'GetEquationMgr'),'IEquationMgr')
        actual=[str(manager.Equation(i)) for i in range(int(_com_read(manager,'GetCount')))]
        if list(map(canonical_equation,actual))!=list(map(canonical_equation,resized['equations'])):
            raise RuntimeError('saved native equations differ from edited equations')
        manager=None;model=None;close_owned_document(lease,app,title);title=None
        cutting=root/'cutting.DXF';export_flat_pattern_dxf(target,cutting)
        audit=audit_cutting_dxf(cutting,expected_size_mm=[width,height])
        if not audit['numeric_scale_verified']:raise RuntimeError('variant DXF dimensions differ from target')
        if _hash(analysis.path)!=request['source_sha256'] or _hash(generated.path)!=baseline_hash:
            raise RuntimeError('source drawing or baseline native model changed')
        notes=root/'尺寸与工艺说明.txt'
        write_shop_notes(notes,cutting_dxf=cutting,expected_size_mm=[width,height],thickness_mm=request['thickness_mm'],bend_count=0)
        report.update(status='native_variant_verified',generation=asdict(generated),resized=resized,
            reopened_geometry=geometry,equations_persisted=True,cutting_audit=audit,source_and_baseline_unchanged=True,
            artifact_sha256={p.name:_hash(p) for p in (generated.path,target,cutting,notes)})
    except Exception as error:
        report.update(status='failed',error=str(error));raise
    finally:
        model=None
        if title and app is not None:close_owned_document(lease,app,title)
        (root/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    return report
