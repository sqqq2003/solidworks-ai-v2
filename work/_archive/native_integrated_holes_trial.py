"""Exercise the shared sheet generator on isolated synthetic full-hole drawings."""
import argparse
import hashlib
import json
import logging
import math
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]


def signature(centers, radii, bounds):
    x0,y0,x1,y1=bounds
    corners=[(x0,y0),(x1,y0),(x0,y1),(x1,y1)]
    return sorted((round(r,4),*[round(d,4) for d in sorted(math.dist(p,c) for c in corners)]) for p,r in zip(centers,radii))


def case(root, kind):
    import ezdxf
    from cad_analyzer import analyze_dxf
    from sheet_metal_pipeline import build_plan,run_plan
    from sheet_metal_windows import WindowsSheetMetalPort
    from factory_bend_rules import shop_bend_spec
    from sheet_cad_delivery import audit_cutting_dxf
    from shop_notes import write_shop_notes
    folder=root/kind;folder.mkdir()
    width,height=(100.,60.) if kind=='mixed-grid' else ((60.,100.) if kind=='vertical-row' else (80.,60.))
    if kind=='mixed-grid':
        centers=[(10,10),(90,10),(10,50),(90,50),(50,30)];radii=[2.,2.,2.,2.,3.]
    elif kind=='vertical-row':centers=[(30,10),(30,50),(30,90)];radii=[2.]*3
    else:centers=[(10,10),(70,10),(10,50),(70,50)];radii=[2.]*4
    doc=ezdxf.new();doc.units=4;s=doc.modelspace()
    s.add_lwpolyline([(0,0),(width,0),(width,height),(0,height)],close=True)
    for point,radius in zip(centers,radii):s.add_circle(point,radius)
    if kind=='mixed-grid':s.add_lwpolyline([(44,15),(56,15),(56,20),(44,20)],close=True)
    if kind=='bent-grid':
        doc.layers.new('BEND',dxfattribs={'color':1});s.add_line((40,0),(40,height),dxfattribs={'layer':'BEND'})
    source=folder/'synthetic-all-holes.dxf';doc.saveas(source)
    before=hashlib.sha256(source.read_bytes()).hexdigest()
    analysis=analyze_dxf(source)
    selection=shop_bend_spec(2,1,90)[1] if kind=='bent-grid' else None
    plan=build_plan(analysis,thickness_mm=2,radius_mm=1,angle_degrees=90,flip_direction=False,
        bends_confirmed=True,factory_rule=selection)
    if len(plan['bend_indices'])!=(1 if kind=='bent-grid' else 0):raise RuntimeError('synthetic bend classification does not match requested case')
    if plan['pending']:raise RuntimeError('synthetic plan unexpectedly pending: '+str(plan['pending']))
    result=run_plan(analysis,plan,folder,WindowsSheetMetalPort(allow_relief_retries=False))
    if result['status']!='native_features_verified':raise RuntimeError('native pipeline did not verify: '+str(result['status']))
    generated=result['generation'];reopen=result['reopen']
    if len(generated.get('native_hole_patterns',[]))!=1 or len(reopen.get('native_hole_patterns',[]))!=1:
        raise RuntimeError('expected one actual native pattern from full source holes')
    cutting=Path(result['output_dir'])/'flat.DXF'
    audit=audit_cutting_dxf(cutting,expected_size_mm=[width,height])
    if not audit['numeric_scale_verified']:raise RuntimeError('export dimensions are not 1:1')
    drawing=ezdxf.readfile(cutting);actual=list(drawing.modelspace().query('CIRCLE'))
    if len(actual)!=len(centers):raise RuntimeError('full source circle count changed')
    from ezdxf import bbox
    extents=bbox.extents(drawing.modelspace())
    bounds=[extents.extmin.x,extents.extmin.y,extents.extmax.x,extents.extmax.y]
    actual_signature=signature([tuple(h.dxf.center)[:2] for h in actual],[h.dxf.radius for h in actual],bounds)
    expected_signature=signature(centers,radii,[0,0,width,height])
    if actual_signature!=expected_signature:raise RuntimeError('DXF hole radius or edge-distance geometry changed')
    if hashlib.sha256(source.read_bytes()).hexdigest()!=before:raise RuntimeError('source changed')
    notes=folder/'尺寸与工艺说明.txt'
    write_shop_notes(notes,cutting_dxf=cutting,expected_size_mm=[width,height],thickness_mm=2,
        bend_count=len(plan['bend_indices']),factory_selection=selection)
    return {'status':'passed','source_unchanged':True,'native':result,'cutting_audit':audit,
        'circle_count':len(actual),'hole_edge_distances_verified':True,'notes':str(notes)}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--sw-exe',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
    p.add_argument('--cases',nargs='+',choices=('mixed-grid','vertical-row','bent-grid'),default=['mixed-grid','vertical-row','bent-grid'])
    args=p.parse_args();args.out.mkdir(parents=True,exist_ok=False)
    logging.basicConfig(level=logging.INFO,handlers=[logging.FileHandler(args.out/'native.log',encoding='utf-8'),logging.StreamHandler()],force=True)
    report={'scope':'synthetic_shared_generator_native','production_approved':False,'cases':{}}
    from sw_session import run_on_task_sta
    from sw_owned_launch import owned_solidworks
    def job():
        with owned_solidworks(args.sw_exe) as binding:
            try:
                for kind in args.cases:
                    report['cases'][kind]=case(args.out,kind)
                    (args.out/'results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
            finally:report['session']=binding.evidence()
        report['session']=binding.evidence()
    try:
        run_on_task_sta(job,timeout=420,task_name='integrated-hole-pattern-trial');report['status']='passed';code=0
    except Exception as error:
        logging.exception('integrated native hole trial failed');report.update(status='failed',error=str(error));code=1
    (args.out/'results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    print(json.dumps({'status':report['status'],'cases':list(report['cases']),'out':str(args.out)},ensure_ascii=False));return code


if __name__=='__main__':raise SystemExit(main())
