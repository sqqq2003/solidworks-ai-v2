"""Real desktop -> serial CLI -> native flat model/export; isolated test copies only."""
import argparse
import hashlib
import json
import math
import os
import shutil
from pathlib import Path
import sys
import time
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]


def flat_fixture(path,*,factor=1,circle_diameter=4,circles_only=False,obround=False,keep_slot=False,parallel_obrounds=False,edge_circle=False):
    import ezdxf
    doc=ezdxf.new();doc.units=4;s=doc.modelspace()
    s.add_lwpolyline([(x*factor,y*factor) for x,y in [(0,0),(80,0),(80,50),(0,50)]],close=True)
    if edge_circle:
        s.add_circle((10.02*factor,25*factor),circle_diameter/2)
    elif parallel_obrounds:
        size=1 if keep_slot else factor
        for x,y in [(30,30),(40,20)]:
            def p(dx,dy):
                return (x*factor+(dx-dy)*size/math.sqrt(2),y*factor+(dx+dy)*size/math.sqrt(2))
            left,right=p(-5,0),p(5,0)
            s.add_line(p(-5,-3),p(5,-3));s.add_line(p(5,3),p(-5,3))
            s.add_arc(left,3*size,135,315);s.add_arc(right,3*size,315,135)
    else:
        for x,y in [(10,10),(70,10),(10,40),(70,40)]:s.add_circle((x*factor,y*factor),circle_diameter/2)
    if obround and not parallel_obrounds and not edge_circle:
        cx,cy=40*factor,25*factor
        size=1 if keep_slot else factor
        left,right=cx-5*size,cx+5*size;r=3*size
        s.add_line((left,cy-r),(right,cy-r));s.add_line((right,cy+r),(left,cy+r))
        s.add_arc((left,cy),r,90,270);s.add_arc((right,cy),r,270,90)
    elif not circles_only and not parallel_obrounds and not edge_circle:s.add_lwpolyline([(x*factor,y*factor) for x,y in [(32,22),(48,22),(48,28),(32,28)]],close=True)
    doc.saveas(path)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sw-exe',type=Path,required=True);parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--scale',type=float)
    parser.add_argument('--input',type=Path,help='existing DXF; copied into new test directory, original unchanged')
    parser.add_argument('--expected-dxf',type=Path,help='independently prepared expected single-part cutting drawing')
    parser.add_argument('--expected-size',type=float,nargs=2,metavar=('WIDTH','HEIGHT'))
    parser.add_argument('--profile',type=int,default=1,help='one-based source profile index')
    parser.add_argument('--thickness',type=float,default=1.5,help='test thickness; not a production approval')
    parser.add_argument('--preserve-circle-holes',action='store_true')
    parser.add_argument('--circles-only',action='store_true',help='omit rectangular slot to exercise supported hole-preservation route')
    parser.add_argument('--obround',action='store_true',help='use a literal 16 by 6 mm obround slot')
    parser.add_argument('--parallel-obrounds',action='store_true',help='two separated diagonal slots whose bounding boxes overlap after shrinking')
    parser.add_argument('--edge-circle',action='store_true',help='single diameter 10 circle: after half-size shrink, nominal edge gap is 0.01 mm (geometry test only)')
    args=parser.parse_args(argv)
    if os.name!='nt':raise RuntimeError('Windows desktop and installed SolidWorks required')
    if not args.sw_exe.is_file():raise ValueError('installed SolidWorks executable required')
    if args.scale is not None and (not math.isfinite(args.scale) or args.scale<=0):parser.error('finite positive scale required')
    if args.preserve_circle_holes and args.scale is None:parser.error('hole policy requires --scale')
    if args.profile<1 or not math.isfinite(args.thickness) or args.thickness<=0:parser.error('positive profile and thickness required')
    if args.input:
        if not args.input.is_file() or args.input.suffix.lower()!='.dxf':parser.error('existing DXF required')
        if not args.expected_dxf or not args.expected_dxf.is_file() or not args.expected_size:parser.error('external source requires independent --expected-dxf and --expected-size')
        if any((args.circles_only,args.obround,args.parallel_obrounds,args.edge_circle)):parser.error('external source cannot use synthetic fixture flags')
        if not all(math.isfinite(v) and v>0 for v in args.expected_size):parser.error('finite positive expected dimensions required')
    elif args.expected_dxf or args.expected_size or args.profile!=1:parser.error('external comparison options require --input')
    import ctypes
    ctypes.windll.user32.SetProcessDPIAware()
    import tkinter as tk
    import ezdxf
    from app_logging import bootstrap
    bootstrap(ROOT,'flat-desktop-delivery-trial')
    from desktop_ui import Workbench
    import project_workbench
    from work.native_factory_bend_trial import cutting_signature
    args.out=args.out.resolve();args.out.mkdir(parents=True,exist_ok=False)
    source=args.out/('isolated-source.dxf' if args.input else 'synthetic-flat-holes.dxf')
    original_sha=hashlib.sha256(args.input.read_bytes()).hexdigest() if args.input else None
    if args.input:shutil.copyfile(args.input,source)
    else:flat_fixture(source,circle_diameter=10 if args.edge_circle else 4,circles_only=args.circles_only,obround=args.obround,parallel_obrounds=args.parallel_obrounds,edge_circle=args.edge_circle)
    factor=args.scale if args.scale is not None else 1
    original_diameter=10 if args.edge_circle else 4
    diameter=original_diameter if args.preserve_circle_holes else original_diameter*factor
    expected=args.out/'expected-cutting.dxf'
    if args.input:shutil.copyfile(args.expected_dxf,expected)
    else:flat_fixture(expected,factor=factor,circle_diameter=diameter,circles_only=args.circles_only,obround=args.obround,keep_slot=args.preserve_circle_holes,parallel_obrounds=args.parallel_obrounds,edge_circle=args.edge_circle)
    expected_size=args.expected_size if args.input else [80*factor,50*factor]
    before=hashlib.sha256(source.read_bytes()).hexdigest();(args.out/'生成结果').mkdir()
    root=tk.Tk();view=Workbench(root);root.geometry('1240x840+20+20')
    report={'scope':'external_copy_actual_desktop_queue_native_export' if args.input else 'synthetic_flat_actual_desktop_queue_native_export','production_approved':False,'screenshot_errors':[]};captured={}
    if args.input:report.update(original_source=str(args.input.resolve()),original_source_sha256=original_sha,profile=args.profile,test_thickness_mm=args.thickness)
    original_write=project_workbench.write_report
    def record(result,folder):
        path=original_write(result,folder);captured.update(result)
        (args.out/'实际队列报告.json').write_bytes(Path(path).read_bytes());return path
    def capture(name):
        from PIL import ImageGrab
        root.lift();root.update();time.sleep(.15)
        try:
            ImageGrab.grab(window=ctypes.windll.user32.GetAncestor(root.winfo_id(),2)).save(args.out/name)
        except OSError as error:
            report['screenshot_errors'].append({'file':name,'error':str(error)})
    try:
        with patch('project_workbench.write_report',side_effect=record):
            view.switch_mode('sheet')
            values={'source':str(source),'output':str(args.out/'生成结果/平板样件.SLDPRT'),'profile':str(args.profile),
                'thickness':str(args.thickness),'radius':'','angle':'','k_factor':'','sw_exe':str(args.sw_exe),
                'uniform_scale':str(args.scale) if args.scale is not None else ''}
            for key,value in values.items():view.values[key].set(value)
            view.flat_check.invoke()
            view.preserve_circle_holes.set(args.preserve_circle_holes)
            if not view.flat_only.get():raise RuntimeError('flat control did not activate')
            view.action.set('原生生成');view.sheet_delivery.set(True)
            if view.confirmed.get():raise RuntimeError('delivery option must invalidate task approval')
            view.confirmed.set(True);root.update();capture('界面-平板参数.png')
            view.run_current_button.invoke();deadline=time.monotonic()+240
            while view.state['busy'] and time.monotonic()<deadline:root.update();time.sleep(.08)
            if view.state['busy']:raise RuntimeError('queue active; preserve worker, do not force close CAD')
            root.update();states=[view.table.set(row,'state') for row in view.table.get_children()]
            if states!=['已重开 · 参数通过']:raise RuntimeError(str(states)+' '+view.report_text[-2000:])
            result=captured['results'][0]
            if not result.get('native_parameters_verified') or not result.get('sheet_delivery_verified'):raise RuntimeError('missing verified receipts')
            done=next(e for e in reversed(result['events']) if e.get('event')=='done');native=done['reopen']['sheet_native']
            if (not done['flat_only'] or done['bend_count']!=0 or native['bend_feature_count']!=0 or
                native['sketched_bend_parameters'] or abs(native['thickness_mm']-args.thickness)>1e-6):raise RuntimeError('unexpected bend or thickness in flat model')
            if any(abs(a-b)>1e-5 for a,b in zip(sorted(done['reopen']['dimensions_mm']),sorted([*expected_size,args.thickness]))):raise RuntimeError('saved model envelope differs from independent dimensions')
            folder=Path(result['output_dir']);manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
            if (manifest['factory_selection'] is not None or manifest['bend_count']!=0 or
                set(manifest['artifacts'])!={'下料.DXF','尺寸与工艺说明.txt'} or (folder/'折弯参考.DXF').exists()):raise RuntimeError('flat delivery contains bend data')
            if cutting_signature(expected)!=cutting_signature(folder/'下料.DXF'):raise RuntimeError('scaled flat holes/slot geometry differs from expected fixture')
            if '未应用折弯扣除' not in (folder/'尺寸与工艺说明.txt').read_text(encoding='utf-8-sig'):raise RuntimeError('missing no-deduction note')
            from sheet_desktop_delivery import resize_metadata
            if manifest.get('resize')!=resize_metadata(args.scale,args.preserve_circle_holes):raise RuntimeError('resize intent was not recorded')
            if hashlib.sha256(source.read_bytes()).hexdigest()!=before:raise RuntimeError('source changed during trial')
            if args.input:
                if before!=original_sha or hashlib.sha256(args.input.read_bytes()).hexdigest()!=original_sha:raise RuntimeError('original source or isolated copy changed')
                report['original_source_unchanged']=True
            capture('界面-平板导出完成.png')
            report.update(status='passed',source_unchanged=True,
                queue_states=states,reopen=done['reopen'],artifact=result['artifact'],output_dir=result['output_dir'],
                native_parameters_verified=True,sheet_delivery_verified=True,cad_verified=False,cutting_geometry_matches_expected=True,
                expected_size_mm=expected_size,expected_hole_diameter_mm=None if args.input or args.parallel_obrounds else diameter,resize=manifest['resize'])
    except Exception as error:report.update(status='failed',error=str(error))
    finally:
        (args.out/'ui-flow-results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        if not view.state['busy']:view.close()
    print(json.dumps({'status':report['status'],'output':report.get('output_dir')},ensure_ascii=False))
    return 0 if report['status']=='passed' else 1


if __name__=='__main__':raise SystemExit(main())
