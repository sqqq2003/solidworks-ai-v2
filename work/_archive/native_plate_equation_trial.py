"""Isolated source rectangle -> native dimension/equation -> edit/save/reopen."""
import argparse
from dataclasses import asdict
import hashlib
import json
import logging
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT),str(ROOT/'src')]


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--sw-exe',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
    p.add_argument('--policy',choices=('preserve_edge_margins','fixed_pitch'),required=True)
    args=p.parse_args();args.out.mkdir(parents=True,exist_ok=False)
    logging.basicConfig(level=logging.INFO,handlers=[logging.FileHandler(args.out/'native.log',encoding='utf-8'),logging.StreamHandler()],force=True)
    report={'scope':'synthetic_native_plate_equations','production_approved':False,'policy':args.policy}
    from sw_session import run_on_task_sta,require_model_write,close_owned_document
    from sw_owned_launch import owned_solidworks
    def job():
        import ezdxf
        from cad_analyzer import analyze_dxf
        from solidworks_generator import generate_sheet_metal,ensure_solidworks_typelib,_as_interface,_com_read,export_flat_pattern_dxf
        from native_plate_equations import resize_bound_plate
        from ql5050px.drawing_details import edge_catalog
        from sheet_cad_delivery import audit_cutting_dxf
        from hole_patterns import solve_hole_pattern
        with owned_solidworks(args.sw_exe) as owned:
            doc=ezdxf.new();doc.units=4;s=doc.modelspace()
            s.add_lwpolyline([(0,0),(100,0),(100,60),(0,60)],close=True)
            for point in [(10,10),(90,10),(10,50),(90,50)]:s.add_circle(point,2)
            source=args.out/'synthetic-grid.dxf';doc.saveas(source);before=hashlib.sha256(source.read_bytes()).hexdigest()
            generated=generate_sheet_metal(analyze_dxf(source),0,(),2,1,90,args.out/'source.SLDPRT',
                cad_import=False,close_saved_document=True,plate_equation_policy=args.policy)
            report['generation']=asdict(generated)
            module=ensure_solidworks_typelib();app=_as_interface(module,owned.app,'ISldWorks')
            lease=require_model_write();lease.note_bound_application(app)
            title=None;model=None
            def open_owned(path):
                require_model_write(lease);raw=app.OpenDoc6(str(path),1,1,'',0,0)
                raw=raw[0] if isinstance(raw,tuple) else raw
                model=_as_interface(module,raw,'IModelDoc2');title=str(_com_read(model,'GetTitle'))
                if title in lease.foreign_titles:raise RuntimeError('owned synthetic title collision')
                lease.note_owned_document(title,handle_id=id(raw));return model,title
            try:
                model,title=open_owned(generated.path)
                binding=generated.plate_equations
                report['resized']=resize_bound_plate(model,module,binding,160.,80.)
                target=args.out/'resized.SLDPRT';require_model_write(lease);model.SaveAs3(str(target),0,1)
                renamed=str(_com_read(model,'GetTitle'));lease.rename_owned(title,renamed);title=renamed
                model=None;close_owned_document(lease,app,title);title=None
                model,title=open_owned(target)
                require_model_write(lease)
                if not _com_read(model,'EditRebuild3'):raise RuntimeError('saved equation model rebuild failed')
                actual=set()
                for edge,curve,kind,params,circle in edge_catalog(model):
                    if kind=='circle' and circle and abs(circle[6]*1000-2)<1e-5:
                        actual.add((round(circle[0]*1000,5),round(circle[1]*1000,5)))
                expected=sorted(tuple(round(v,5) for v in c) for c in report['resized']['neutral_solution']['centers_xy_mm'])
                if sorted(actual)!=expected:raise RuntimeError('native hole centers do not match equation policy: '+str(sorted(actual))+' expected '+str(expected))
                report['reopened_hole_centers_mm']=sorted(actual)
                model=None;close_owned_document(lease,app,title);title=None
                dxf=args.out/'resized-cutting.DXF';export_flat_pattern_dxf(target,dxf)
                audit=audit_cutting_dxf(dxf,expected_size_mm=[160,80])
                if not audit['numeric_scale_verified']:raise RuntimeError('resized DXF dimensions differ')
                if hashlib.sha256(source.read_bytes()).hexdigest()!=before:raise RuntimeError('source drawing changed')
                report['cutting_audit']=audit;report['source_unchanged']=True
            finally:
                model=None
                if title:close_owned_document(lease,app,title)
                report['session']=owned.evidence()
        report['session']=owned.evidence()
    try:
        run_on_task_sta(job,timeout=300,task_name='native-plate-equation-trial');report['status']='passed';code=0
    except Exception as error:
        logging.exception('native plate equation trial failed');report.update(status='failed',error=str(error));code=1
    (args.out/'results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    print(json.dumps({'status':report['status'],'error':report.get('error'),'out':str(args.out)},ensure_ascii=False));return code


if __name__=='__main__':raise SystemExit(main())
