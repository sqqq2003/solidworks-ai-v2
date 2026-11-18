"""Run an exact reviewed tube request in the existing owned SolidWorks STA."""
import argparse
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request-json',required=True)
    parser.add_argument('--live',action='store_true')
    parser.add_argument('--sw-exe',type=Path)
    parser.add_argument('--out',type=Path)
    args=parser.parse_args()
    from app_logging import bootstrap
    journal=bootstrap(ROOT,'parametric_tube_cli')
    try:
        from tube_workflow import validate_request,execute_request
        request=validate_request(json.loads(args.request_json))
        if not args.live:
            result={'event':'plan','kind':'tube_parametric','request':request,'cad_executed':False}
        else:
            if args.sw_exe is None or args.out is None:raise ValueError('实机执行需要 --sw-exe 和新的 --out 目录')
            if args.out.exists():raise FileExistsError('方管输出目录已存在')
            from sw_session import run_on_task_sta
            from sw_owned_launch import owned_solidworks
            def job():
                with owned_solidworks(args.sw_exe) as session:
                    result=execute_request(request,args.out)
                result['session']=session.evidence()
                if (result['session'].get('cleanup_status') not in ('left_open_keepalive','process_exited_cleanly')
                        or result['session'].get('cleanup_error')):
                    raise RuntimeError('方管已保存，但会话收尾未核实，需复核回执')
                return result
            receipt=run_on_task_sta(job,timeout=300,task_name='parametric-tube-cli')
            result={'event':'done','kind':'tube_parametric','status':receipt['status'],
                    'output_dir':str(args.out.resolve()),'request_sha256':request['request_sha256'],
                    'session':receipt['session'],'production_approved':False}
        journal.record('parametric_tube_completed',status=result.get('status'),request_sha256=request['request_sha256'])
        print(json.dumps(result,ensure_ascii=False));return 0
    except Exception as exc:
        journal.exception('parametric_tube_failed',exc)
        print(json.dumps({'event':'error','message':str(exc),'detail':type(exc).__name__},ensure_ascii=False));return 1


if __name__=='__main__':raise SystemExit(main())
