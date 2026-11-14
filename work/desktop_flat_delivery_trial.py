"""Real desktop -> serial CLI -> native flat model/export on synthetic input."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sw-exe',type=Path,required=True);parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args(argv)
    if os.name!='nt':raise RuntimeError('Windows desktop and installed SolidWorks required')
    if not args.sw_exe.is_file():raise ValueError('installed SolidWorks executable required')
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
    source=args.out/'synthetic-flat-holes.dxf';doc=ezdxf.new();doc.units=4;s=doc.modelspace()
    s.add_lwpolyline([(0,0),(80,0),(80,50),(0,50)],close=True)
    for point in [(10,10),(70,10),(10,40),(70,40)]:s.add_circle(point,2)
    s.add_lwpolyline([(32,22),(48,22),(48,28),(32,28)],close=True);doc.saveas(source)
    before=hashlib.sha256(source.read_bytes()).hexdigest();(args.out/'生成结果').mkdir()
    root=tk.Tk();view=Workbench(root);root.geometry('1240x840+20+20')
    report={'scope':'synthetic_flat_actual_desktop_queue_native_export','production_approved':False};captured={}
    original_write=project_workbench.write_report
    def record(result,folder):
        path=original_write(result,folder);captured.update(result)
        (args.out/'实际队列报告.json').write_bytes(Path(path).read_bytes());return path
    def capture(name):
        from PIL import ImageGrab
        root.lift();root.update();time.sleep(.15)
        ImageGrab.grab(window=ctypes.windll.user32.GetAncestor(root.winfo_id(),2)).save(args.out/name)
    try:
        with patch('project_workbench.write_report',side_effect=record):
            view.switch_mode('sheet')
            values={'source':str(source),'output':str(args.out/'生成结果/平板样件.SLDPRT'),'profile':'1',
                'thickness':'1.5','radius':'','angle':'','k_factor':'','sw_exe':str(args.sw_exe)}
            for key,value in values.items():view.values[key].set(value)
            view.flat_check.invoke()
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
                native['sketched_bend_parameters'] or abs(native['thickness_mm']-1.5)>1e-6):raise RuntimeError('unexpected bend or thickness in flat model')
            folder=Path(result['output_dir']);manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
            if (manifest['factory_selection'] is not None or manifest['bend_count']!=0 or
                set(manifest['artifacts'])!={'下料.DXF','尺寸与工艺说明.txt'} or (folder/'折弯参考.DXF').exists()):raise RuntimeError('flat delivery contains bend data')
            if cutting_signature(source,source=True)!=cutting_signature(folder/'下料.DXF'):raise RuntimeError('flat holes/slot geometry changed')
            if '未应用折弯扣除' not in (folder/'尺寸与工艺说明.txt').read_text(encoding='utf-8-sig'):raise RuntimeError('missing no-deduction note')
            capture('界面-平板导出完成.png')
            report.update(status='passed',source_unchanged=hashlib.sha256(source.read_bytes()).hexdigest()==before,
                queue_states=states,reopen=done['reopen'],artifact=result['artifact'],output_dir=result['output_dir'],
                native_parameters_verified=True,sheet_delivery_verified=True,cad_verified=False,cutting_geometry_matches_source=True)
    except Exception as error:report.update(status='failed',error=str(error))
    finally:
        (args.out/'ui-flow-results.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        if not view.state['busy']:view.close()
    print(json.dumps({'status':report['status'],'output':report.get('output_dir')},ensure_ascii=False))
    return 0 if report['status']=='passed' else 1


if __name__=='__main__':raise SystemExit(main())
