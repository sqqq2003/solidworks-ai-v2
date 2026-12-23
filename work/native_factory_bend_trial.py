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


def verify_bend_arcs(arcs,thickness,bend_count):
    counts={'inner':0,'outer':0}
    for radius,chord in arcs:
        if not math.isclose(chord,math.sqrt(2)*radius,rel_tol=0,abs_tol=1e-4):continue
        if math.isclose(radius,1,rel_tol=0,abs_tol=1e-4):counts['inner']+=1
        elif math.isclose(radius,1+thickness,rel_tol=0,abs_tol=1e-4):counts['outer']+=1
    if counts!={'inner':2*bend_count,'outer':2*bend_count}:raise RuntimeError('saved folded topology does not prove every 90-degree bend: '+str(counts))
    return counts


def cutting_signature(path,*,source=False):
    import ezdxf
    from ezdxf import bbox
    entities=[]
    for entity in ezdxf.readfile(path).modelspace():
        if source and entity.dxf.layer=='BEND':continue
        entities.extend(list(entity.virtual_entities()) if entity.dxftype()=='LWPOLYLINE' else [entity])
    bounds=bbox.extents(entities)
    corners=[(x,y) for x in (bounds.extmin.x,bounds.extmax.x) for y in (bounds.extmin.y,bounds.extmax.y)]
    def distances(p):return tuple(sorted(round(math.dist((p[0],p[1]),c),5) for c in corners))
    lines=[];circles=[];arcs=[]
    for entity in entities:
        if entity.dxftype()=='LINE':
            a,b=entity.dxf.start,entity.dxf.end
            lines.append((round(math.dist(a,b),5),*sorted((distances(a),distances(b)))))
        elif entity.dxftype()=='CIRCLE':circles.append((round(entity.dxf.radius,5),distances(entity.dxf.center)))
        elif entity.dxftype()=='ARC':
            sweep=(entity.dxf.end_angle-entity.dxf.start_angle)%360
            mid=math.radians(entity.dxf.start_angle+sweep/2)
            center=entity.dxf.center;r=entity.dxf.radius
            midpoint=(center.x+r*math.cos(mid),center.y+r*math.sin(mid))
            arcs.append((round(r,5),round(sweep,5),distances(center),
                         *sorted((distances(entity.start_point),distances(entity.end_point))),distances(midpoint)))
        else:raise RuntimeError('fixture cutting geometry contains unsupported entity')
    result={'line_edges':sorted(lines),'circles':sorted(circles)}
    if arcs:result['arcs']=sorted(arcs)
    return result


def preview(part,path,binding,*,expected_bends=None,thickness=None):
    from sw_session import require_model_write,close_owned_document
    from solidworks_generator import ensure_solidworks_typelib,_as_interface,_com_read
    lease=require_model_write();module=ensure_solidworks_typelib()
    app=_as_interface(module,binding.app,'ISldWorks');lease.note_bound_application(app)
    title=None;model=None;raw=None
    before=file_sha(part);topology=None
    try:
        require_model_write(lease);raw=app.OpenDoc6(str(part),1,1,'',0,0)
        raw=raw[0] if isinstance(raw,tuple) else raw
        if raw is None:raise RuntimeError('preview could not reopen owned part')
        model=_as_interface(module,raw,'IModelDoc2');title=str(_com_read(model,'GetTitle'))
        if title in lease.foreign_titles:raise RuntimeError('preview title is not owned')
        lease.note_owned_document(title,handle_id=id(raw))
        require_model_write(lease)
        if expected_bends is not None:
            from ql5050px.drawing_details import edge_catalog
            arcs=[]
            for _,_,kind,params,circle in edge_catalog(model):
                if kind=='circle' and circle:
                    arcs.append((circle[6]*1000,math.dist(params[:3],params[3:6])*1000))
            topology=verify_bend_arcs(arcs,thickness,expected_bends)
        if model.ShowNamedView2('*Isometric',-1) is False:raise RuntimeError('isometric view unavailable')
        model.ViewZoomtofit2()
        # SaveBMP's requested aspect can crop a wide work viewport. Leave a
        # margin using the native document zoom; never save this camera change.
        for _ in range(3):model.ViewZoomout()
        model.GraphicsRedraw2()
        if Path(path).exists():raise FileExistsError(path)
        if model.SaveBMP(str(path),1200,900) is not True:raise RuntimeError('native bitmap export failed')
        if not Path(path).is_file() or Path(path).stat().st_size==0:raise RuntimeError('empty native bitmap')
    finally:
        model=raw=None
        if title:close_owned_document(lease,app,title)
    if file_sha(part)!=before:raise RuntimeError('read-only preview changed saved model')
    return topology


def validate_fixture_geometry(observed,*,width,thickness,bd,bend_count):
    """Check this symmetric L/U fixture only, using saved/reopened geometry."""
    if bend_count not in (1,2,3):raise ValueError('fixture supports one to three bends')
    if observed.get('completed_bend_count')!=bend_count:raise RuntimeError('not all fixture bends completed')
    positions=observed.get('sketched_bend_position_types',[])
    if not positions or any(p!=4 for p in positions):raise RuntimeError('centerline position not verified')
    states=observed['geometry_states']
    def spans(key):
        b=states[key]
        if len(b)!=6 or any(type(v) not in (float,int) or not math.isfinite(v) for v in b):raise RuntimeError('invalid measured bounds')
        sizes=[b[i+3]-b[i] for i in range(3)]
        if any(v<=0 for v in sizes):raise RuntimeError('invalid measured extent')
        return sizes
    flat=spans('flat_bounds');folded=spans('folded_bounds')
    expected_flat=[width,40,thickness]
    if any(not math.isclose(a,b,rel_tol=0,abs_tol=1e-4) for a,b in zip(flat,expected_flat)):raise RuntimeError('fixture flat size or thickness mismatch')
    if bend_count==3:
        return {'scope':'three_bend_flat_size_only_topology_verified_separately','folded_extents_mm':folded,
            'flat_extents_mm':flat,'bend_count':3,'expected_cumulative_bd_mm':3*bd,
            'outside_dimension_chain_verified':False}
    expected_folded=[40+bd/2,40,40+bd/2] if bend_count==1 else [60+bd,40,30+bd/2]
    if any(not math.isclose(a,b,rel_tol=0,abs_tol=1e-4) for a,b in zip(folded,expected_folded)):raise RuntimeError('fixture L/U folded size mismatch; incomplete or wrong-direction bend')
    reconstructed=folded[0]+folded[2]-bd if bend_count==1 else folded[0]+2*folded[2]-2*bd
    if not math.isclose(reconstructed,width,rel_tol=0,abs_tol=1e-4):raise RuntimeError('cumulative deduction does not reconstruct fixture blank')
    return {'scope':'symmetric_fixture_model_axes_only','folded_extents_mm':folded,'flat_extents_mm':flat,
        'bend_count':bend_count,'cumulative_bd_mm':bend_count*bd,'blank_reconstructed_from_folded_mm':reconstructed}


def run_case(root,thickness,binding,*,bend_count=1,with_cutouts=False):
    import ezdxf
    from cad_analyzer import analyze_dxf
    from factory_bend_rules import shop_bend_spec
    from sheet_metal_pipeline import build_plan,run_plan
    from sheet_metal_windows import WindowsSheetMetalPort
    from sheet_cad_delivery import audit_cutting_dxf
    from solidworks_generator import export_flat_pattern_dxf
    from shop_notes import write_shop_notes
    folder=root/f'T{thickness:g}';folder.mkdir()
    if bend_count not in (1,2,3):raise ValueError('fixture supports one to three bends')
    if with_cutouts and bend_count!=3:raise ValueError('cutout fixture requires three bends')
    width={1:80,2:120,3:180}[bend_count]
    source=folder/f'synthetic-{width}x40-{bend_count}-center-bends.dxf'
    doc=ezdxf.new();doc.units=4;doc.layers.new('BEND',dxfattribs={'color':1})
    space=doc.modelspace();space.add_lwpolyline([(0,0),(width,0),(width,40),(0,40)],close=True)
    for x in {1:(40,),2:(30,90),3:(30,90,150)}[bend_count]:
        space.add_line((x,0),(x,40),dxfattribs={'layer':'BEND'})
    if with_cutouts:
        space.add_circle((60,12),2);space.add_circle((115,28),2)
        space.add_lwpolyline([(100,8),(116,8),(116,13),(100,13)],close=True)
    doc.saveas(source)
    before=file_sha(source);analysis=analyze_dxf(source)
    spec,selection=shop_bend_spec(thickness,1,90)
    plan=build_plan(analysis,profile_index=0,thickness_mm=thickness,radius_mm=1,angle_degrees=90,
        flip_direction=False,bends_confirmed=True,factory_rule=selection)
    if plan['pending'] or len(plan['bend_indices'])!=bend_count:raise RuntimeError('synthetic fixture bend selection mismatch')
    (folder/'plan.json').write_text(json.dumps(plan,ensure_ascii=False,indent=2),encoding='utf-8')
    result=run_plan(analysis,plan,folder,WindowsSheetMetalPort(allow_relief_retries=False))
    (folder/'native-result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    if result['status']!='native_features_verified':raise RuntimeError('native feature acceptance failed')
    observed=result['reopen']
    if not math.isclose(observed['bend_deduction_mm'],spec.bend_deduction_mm,abs_tol=1e-6):raise RuntimeError('BD changed after reopen')
    geometry=validate_fixture_geometry(observed,width=width,thickness=thickness,bd=spec.bend_deduction_mm,bend_count=bend_count)
    output=Path(result['output_dir']);cutting=output/'flat.DXF';part=output/'part.SLDPRT'
    audit=audit_cutting_dxf(cutting,expected_size_mm=[width,40])
    if not audit['numeric_scale_verified']:raise RuntimeError('unfolded blank size changed or BD deducted twice')
    source_geometry=cutting_signature(source,source=True);export_geometry=cutting_signature(cutting)
    if source_geometry!=export_geometry:raise RuntimeError('cutting contours, hole size/position or slot changed')
    reference=folder/'折弯参考.DXF';export_flat_pattern_dxf(part,reference,purpose='bend_reference')
    notes=folder/'尺寸与工艺说明.txt'
    write_shop_notes(notes,cutting_dxf=cutting,expected_size_mm=[width,40],thickness_mm=thickness,bend_count=bend_count,factory_selection=selection)
    image=folder/'等轴测.bmp';topology=preview(part,image,binding,expected_bends=bend_count,thickness=thickness)
    if file_sha(source)!=before:raise RuntimeError('synthetic input changed')
    return {'status':'passed','scope':'synthetic_symmetric_90_degree_center_bends','thickness_mm':thickness,
        'radius_mm':1,'bend_deduction_mm':spec.bend_deduction_mm,'native':result,'cutting_audit':audit,
        'geometry_check':geometry,'bend_arc_check':topology,'source_cutting_signature':source_geometry,
        'cutting_geometry_matches_source':True,'source_unchanged':True,'artifacts':{str(p):file_sha(p) for p in (source,part,cutting,reference,notes,image)},
        'production_approved':False,'mechanical_acceptance':'unverified'}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sw-exe',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--thickness',nargs='+',type=int,choices=(2,3,4),default=[3,4])
    parser.add_argument('--bend-count',type=int,choices=(1,2,3),default=1)
    parser.add_argument('--with-cutouts',action='store_true')
    args=parser.parse_args(argv)
    if len(set(args.thickness))!=len(args.thickness):parser.error('duplicate thickness case')
    if args.with_cutouts and args.bend_count!=3:parser.error('cutout fixture requires --bend-count 3')
    args.out.mkdir(parents=True,exist_ok=False)
    logging.basicConfig(level=logging.INFO,handlers=[logging.FileHandler(args.out/'native.log',encoding='utf-8'),logging.StreamHandler()],force=True)
    report={'scope':'synthetic_factory_bd_native_matrix','bend_count':args.bend_count,'production_approved':False,'cases':{}}
    def save():
        (args.out/'results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    from sw_session import run_on_task_sta,require_model_write
    from sw_owned_launch import owned_solidworks
    def job():
        with owned_solidworks(args.sw_exe) as binding:
            try:
                for thickness in args.thickness:
                    try:report['cases'][f'T{thickness}']=run_case(args.out,thickness,binding,bend_count=args.bend_count,with_cutouts=args.with_cutouts)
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
