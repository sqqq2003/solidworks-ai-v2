"""Owned-session synthetic native arrays; never opens customer models."""
import argparse
from dataclasses import asdict
import hashlib
import json
import logging
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]


def _hash(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _case(app,module,lease,root,kind):
    import ezdxf
    from cad_analyzer import analyze_dxf
    from solidworks_generator import generate_sheet_metal,_as_interface,_features,_com_read
    from sw_session import require_model_write,close_owned_document
    from native_hole_patterns import create_seed_cut_pattern,read_pattern,edit_pattern_parameters
    from ql5050px.drawing_details import edge_catalog
    from hole_patterns import solve_hole_pattern
    from sheet_cad_delivery import audit_cutting_dxf
    from solidworks_generator import export_flat_pattern_dxf
    folder=root/kind;folder.mkdir()
    width,height,seed,radius=(100.,60.,[10.,10.],2.) if kind=='grid' else (1000.,140.,[50.,70.],4.5)
    pattern={'type':'rectangular','origin_xy_mm':seed,'radius_mm':radius,'counts':[2,2],'pitch_xy_mm':[80.,40.]} if kind=='grid' else {
        'type':'linear','origin_xy_mm':seed,'radius_mm':radius,'count':10,'pitch_mm':100.,'direction_xy':[1.,0.]}
    edited={**pattern,**({'counts':[3,2],'pitch_xy_mm':[30.,40.]} if kind=='grid' else {'count':9,'pitch_mm':110.})}
    doc=ezdxf.new();doc.units=4;s=doc.modelspace()
    s.add_lwpolyline([(0,0),(width,0),(width,height),(0,height)],close=True);s.add_circle(seed,radius)
    source=folder/'synthetic-seed.dxf';doc.saveas(source)
    analysis=analyze_dxf(source);original=folder/'seed.SLDPRT'
    generate_sheet_metal(analysis,0,(),2.,1.,90.,original,cad_import=False,close_saved_document=True)
    source_hash=_hash(original)
    raw=model=feature=seed_feature=None;title=None
    def open_owned(path):
        lease.note_bound_application(app)
        require_model_write(lease);opened=app.OpenDoc6(str(path),1,1,'',0,0)
        raw=opened[0] if isinstance(opened,tuple) else opened
        if raw is None:raise RuntimeError('cannot open owned synthetic part')
        model=_as_interface(module,raw,'IModelDoc2');title=str(_com_read(model,'GetTitle'))
        if title in lease.foreign_titles:raise RuntimeError('synthetic title collides with foreign document')
        lease.note_owned_document(title,handle_id=id(raw));return raw,model,title
    def circles(model):
        centers=set()
        for edge,curve,shape,params,circle in edge_catalog(model):
            if shape=='circle' and circle and abs(float(circle[6])*1000-radius)<1e-5:
                centers.add((round(circle[0]*1000,5),round(circle[1]*1000,5)))
        return sorted(centers)
    try:
        raw,model,title=open_owned(original)
        inventory=[(f,str(_com_read(f,'GetTypeName2')),str(_com_read(f,'GetTypeName'))) for f in _features(model,module)]
        logging.info('seed feature inventory: %s',[(str(f.Name),a,b) for f,a,b in inventory])
        seeds=[f for f,a,b in inventory if (b if a=='ICE' else a) in {'Cut','HoleWzd','SMNormalCut','CutThin'}]
        inventory=[]
        if len(seeds)!=1:raise RuntimeError('expected exactly one synthetic seed cut')
        seed_feature=seeds[0];seeds=[]
        before=circles(model)
        if len(before)!=1:raise RuntimeError('seed part must have exactly one circular hole')
        feature,created=create_seed_cut_pattern(model,module,seed_feature,pattern,model_xy_confirmed=True)
        changed=edit_pattern_parameters(model,module,feature,edited)
        name=str(feature.Name)
        target=folder/'native-array.SLDPRT';require_model_write(lease)
        status=model.SaveAs3(str(target),0,1)
        if not target.is_file() or target.stat().st_size==0:raise RuntimeError('native array SaveAs failed: '+str(status))
        new_title=str(_com_read(model,'GetTitle'))
        lease.rename_owned(title,new_title);title=new_title
        feature=seed_feature=model=raw=None
        close_owned_document(lease,app,title);title=None
        raw,model,title=open_owned(target)
        require_model_write(lease)
        if not _com_read(model,'EditRebuild3'):raise RuntimeError('reopened array failed rebuild')
        matches=[f for f in _features(model,module) if str(f.Name)==name]
        feature=matches[0] if len(matches)==1 else None
        if feature is None:raise RuntimeError('saved native array feature missing')
        reopened=read_pattern(feature,model,module)
        if reopened['counts']!=changed['counts'] or any(abs(a-b)>1e-6 for a,b in zip(reopened['pitch_xy_mm'],changed['pitch_xy_mm'])):
            raise RuntimeError('saved native array parameters changed')
        actual=circles(model);expected=solve_hole_pattern(edited)['centers_xy_mm']
        expected=[(round(before[0][0]+p[0]-seed[0],5),round(before[0][1]+p[1]-seed[1],5)) for p in expected]
        if actual!=sorted(expected):raise RuntimeError('reopened native hole centers differ from edited pattern')
        feature=seed_feature=model=raw=None
        close_owned_document(lease,app,title);title=None
        cutting=folder/'cutting.DXF';reference=folder/'bend-reference.DXF'
        export_flat_pattern_dxf(target,cutting,purpose='cutting')
        export_flat_pattern_dxf(target,reference,purpose='bend_reference')
        audit=audit_cutting_dxf(cutting,expected_size_mm=[width,height])
        if not audit['numeric_scale_verified']:raise RuntimeError('DXF extents are not native 1:1 dimensions')
        dxf=ezdxf.readfile(cutting);holes=list(dxf.modelspace().query('CIRCLE'))
        if len(holes)!=len(expected):raise RuntimeError('DXF circular-hole count differs from native pattern')
        if _hash(original)!=source_hash:raise RuntimeError('synthetic seed source was changed by SaveAs')
        return {'status':'passed','scope':'synthetic_native_array_only','created':created,'edited':changed,
            'reopened':reopened,'hole_centers_model_mm':actual,'dxf_circle_count':len(holes),'cutting_dxf':audit,
            'seed_original_unchanged':True,'part':str(target),'cutting':str(cutting),'reference':str(reference),
            'production_approved':False}
    finally:
        feature=seed_feature=model=raw=None
        if title:close_owned_document(lease,app,title)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--sw-exe',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
    args=p.parse_args();args.out.mkdir(parents=True,exist_ok=False)
    logging.basicConfig(level=logging.INFO,handlers=[logging.FileHandler(args.out/'native.log',encoding='utf-8'),logging.StreamHandler(sys.stderr)],force=True)
    report={'scope':'synthetic_native_arrays','production_approved':False,'cases':{}}
    from sw_session import run_on_task_sta,require_model_write
    from sw_owned_launch import owned_solidworks
    def job():
        from solidworks_generator import ensure_solidworks_typelib,_as_interface
        with owned_solidworks(args.sw_exe) as binding:
            lease=require_model_write();module=ensure_solidworks_typelib()
            try:
                for kind in ('grid','row'):
                    report['cases'][kind]=_case(_as_interface(module,binding.app,'ISldWorks'),module,lease,args.out,kind)
                    (args.out/'results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            finally:report['session']=binding.evidence()
        report['session']=binding.evidence()
    try:
        run_on_task_sta(job,timeout=300,task_name='synthetic-native-hole-arrays')
        report['status']='passed';returncode=0
    except Exception as error:
        logging.exception('native array trial failed');report.update(status='failed',error=str(error));returncode=1
    (args.out/'results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'status':report['status'],'cases':list(report['cases']),'output':str(args.out)},ensure_ascii=False));return returncode


if __name__=='__main__':raise SystemExit(main())
