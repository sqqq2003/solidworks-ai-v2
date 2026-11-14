"""Isolated factory-BD native matrix; never uses customer CAD or shared sessions."""
import argparse
import hashlib
import json
import logging
import math
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]


def file_sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def preview(part,path,binding):
    from sw_session import require_model_write,close_owned_document
    from solidworks_generator import ensure_solidworks_typelib,_as_interface,_com_read
    lease=require_model_write();module=ensure_solidworks_typelib()
    app=_as_interface(module,binding.app,'ISldWorks');lease.note_bound_application(app)
    title=None;model=None;raw=None
    before=file_sha(part)
    try:
        require_model_write(lease);raw=app.OpenDoc6(str(part),1,1,'',0,0)
        raw=raw[0] if isinstance(raw,tuple) else raw
        if raw is None:raise RuntimeError('preview could not reopen owned part')
        model=_as_interface(module,raw,'IModelDoc2');title=str(_com_read(model,'GetTitle'))
        if title in lease.foreign_titles:raise RuntimeError('preview title is not owned')
        lease.note_owned_document(title,handle_id=id(raw))
        require_model_write(lease)
        if model.ShowNamedView2('*Isometric',-1) is False:raise RuntimeError('isometric view unavailable')
        model.ViewZoomtofit2();model.GraphicsRedraw2()
        if Path(path).exists():raise FileExistsError(path)
        if model.SaveBMP(str(path),1200,900) is not True:raise RuntimeError('native bitmap export failed')
        if not Path(path).is_file() or Path(path).stat().st_size==0:raise RuntimeError('empty native bitmap')
    finally:
        model=raw=None
        if title:close_owned_document(lease,app,title)
    if file_sha(part)!=before:raise RuntimeError('read-only preview changed saved model')


def run_case(root,thickness,binding):
    import ezdxf
    from cad_analyzer import analyze_dxf
    from factory_bend_rules import shop_bend_spec
    from sheet_metal_pipeline import build_plan,run_plan
    from sheet_metal_windows import WindowsSheetMetalPort
    from sheet_cad_delivery import audit_cutting_dxf
    from solidworks_generator import export_flat_pattern_dxf
    from shop_notes import write_shop_notes
    folder=root/f'T{thickness:g}';folder.mkdir()
    source=folder/'synthetic-80x40-center-bend.dxf'
    doc=ezdxf.new();doc.units=4;doc.layers.new('BEND',dxfattribs={'color':1})
    space=doc.modelspace();space.add_lwpolyline([(0,0),(80,0),(80,40),(0,40)],close=True)
    space.add_line((40,0),(40,40),dxfattribs={'layer':'BEND'});doc.saveas(source)
    before=file_sha(source);analysis=analyze_dxf(source)
    spec,selection=shop_bend_spec(thickness,1,90)
    plan=build_plan(analysis,profile_index=0,thickness_mm=thickness,radius_mm=1,angle_degrees=90,
        flip_direction=False,bends_confirmed=True,factory_rule=selection)
    if plan['pending'] or len(plan['bend_indices'])!=1:raise RuntimeError('synthetic fixture did not produce one confirmed bend')
    (folder/'plan.json').write_text(json.dumps(plan,ensure_ascii=False,indent=2),encoding='utf-8')
    result=run_plan(analysis,plan,folder,WindowsSheetMetalPort(allow_relief_retries=False))
    (folder/'native-result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    if result['status']!='native_features_verified':raise RuntimeError('native feature acceptance failed')
    observed=result['reopen']
    if not math.isclose(observed['bend_deduction_mm'],spec.bend_deduction_mm,abs_tol=1e-6):raise RuntimeError('BD changed after reopen')
    if observed['sketched_bend_position_types']!=[4]:raise RuntimeError('centerline position not verified')
    output=Path(result['output_dir']);cutting=output/'flat.DXF';part=output/'part.SLDPRT'
    audit=audit_cutting_dxf(cutting,expected_size_mm=[80,40])
    if not audit['numeric_scale_verified']:raise RuntimeError('unfolded blank size changed or BD deducted twice')
    reference=folder/'折弯参考.DXF';export_flat_pattern_dxf(part,reference,purpose='bend_reference')
    notes=folder/'尺寸与工艺说明.txt'
    write_shop_notes(notes,cutting_dxf=cutting,expected_size_mm=[80,40],thickness_mm=thickness,bend_count=1,factory_selection=selection)
    image=folder/'等轴测.bmp';preview(part,image,binding)
    if file_sha(source)!=before:raise RuntimeError('synthetic input changed')
    return {'status':'passed','scope':'synthetic_single_90_degree_center_bend','thickness_mm':thickness,
        'radius_mm':1,'bend_deduction_mm':spec.bend_deduction_mm,'native':result,'cutting_audit':audit,
        'source_unchanged':True,'artifacts':{str(p):file_sha(p) for p in (source,part,cutting,reference,notes,image)},
        'production_approved':False,'mechanical_acceptance':'unverified'}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sw-exe',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--thickness',nargs='+',type=int,choices=(2,3,4),default=[3,4])
    args=parser.parse_args(argv)
    if len(set(args.thickness))!=len(args.thickness):parser.error('duplicate thickness case')
    args.out.mkdir(parents=True,exist_ok=False)
    logging.basicConfig(level=logging.INFO,handlers=[logging.FileHandler(args.out/'native.log',encoding='utf-8'),logging.StreamHandler()],force=True)
    report={'scope':'synthetic_factory_bd_native_matrix','production_approved':False,'cases':{}}
    def save():
        (args.out/'results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    from sw_session import run_on_task_sta,require_model_write
    from sw_owned_launch import owned_solidworks
    def job():
        with owned_solidworks(args.sw_exe) as binding:
            try:
                for thickness in args.thickness:
                    try:report['cases'][f'T{thickness}']=run_case(args.out,thickness,binding)
                    except Exception as error:
                        logging.exception('native factory BD case failed')
                        report['cases'][f'T{thickness}']={'status':'failed','error':str(error)}
                        require_model_write()  # Never continue a poisoned/disconnected writer.
                    finally:save()
            finally:report['session']=binding.evidence();save()
        report['session']=binding.evidence()
    try:
        run_on_task_sta(job,timeout=420,task_name='factory-bd-thickness-trial')
        report['status']='passed' if len(report['cases'])==len(args.thickness) and all(v['status']=='passed' for v in report['cases'].values()) else 'failed'
    except Exception as error:
        logging.exception('native factory matrix interrupted');report.update(status='failed',error=str(error))
    save();print(json.dumps({'status':report['status'],'cases':{k:v['status'] for k,v in report['cases'].items()},'out':str(args.out)},ensure_ascii=False))
    return 0 if report['status']=='passed' else 1


if __name__=='__main__':raise SystemExit(main())
