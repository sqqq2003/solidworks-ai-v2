"""Create a new native flat-grid plate variant; originals are read-only."""
import argparse
import json
import logging
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT),str(ROOT/'src')]


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('source',type=Path);p.add_argument('--profile',type=int,default=1,help='1-based outer profile')
    p.add_argument('--thickness',type=float,required=True);p.add_argument('--width',type=float,required=True);p.add_argument('--height',type=float,required=True)
    p.add_argument('--policy',choices=('preserve_edge_margins','fixed_pitch'),required=True)
    p.add_argument('--confirm-unitless-mm',action='store_true');p.add_argument('--sw-exe',type=Path)
    p.add_argument('--reviewed-request-json',help='exact reviewed request supplied by the desktop queue')
    p.add_argument('--out',type=Path);p.add_argument('--live',action='store_true')
    args=p.parse_args();logging.basicConfig(level=logging.INFO,stream=sys.stderr)
    from app_logging import bootstrap
    journal=bootstrap(ROOT,'plate_variant_cli')
    journal.record('plate_variant_requested',source=str(args.source),policy=args.policy,target_size_mm=[args.width,args.height],live=args.live)
    try:
        from cad_analyzer import analyze_cad_file
        from plate_variant import prepare_plate_variant,generate_plate_variant
        analysis=analyze_cad_file(args.source)
        request=prepare_plate_variant(analysis,args.profile-1,args.thickness,args.width,args.height,args.policy,units_confirmed=args.confirm_unitless_mm)
        if args.reviewed_request_json is not None:
            from sheet_metal_pipeline import digest
            if len(args.reviewed_request_json)>10000 or digest(json.loads(args.reviewed_request_json))!=digest(request):
                raise ValueError('reviewed plate request changed; preview again before native execution')
        if not args.live:result={'status':'ready_for_native_review','request':request,'cad_executed':False}
        else:
            if args.sw_exe is None or args.out is None:raise ValueError('--live requires --sw-exe and a new --out directory')
            from sw_session import run_on_task_sta
            from sw_owned_launch import owned_solidworks
            def job():
                with owned_solidworks(args.sw_exe) as session:
                    result=generate_plate_variant(analysis,request,args.out)
                result['session']=session.evidence();return result
            result=run_on_task_sta(job,timeout=300,task_name='native-plate-variant')
        journal.record('plate_variant_completed',status=result['status'],output=str(args.out) if args.out else None)
        print(json.dumps(result,ensure_ascii=False,indent=2,default=str));return 0
    except Exception as error:
        journal.exception('plate_variant_failed',error)
        logging.exception('plate variant failed');print(json.dumps({'status':'failed','error':str(error),'production_approved':False},ensure_ascii=False));return 1


if __name__=='__main__':raise SystemExit(main())
