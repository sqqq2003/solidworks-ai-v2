"""Explicit single-variant native probe; never loops after COM faults."""
import argparse
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]
from export_alignment_probe import VARIANTS,run_single_probe

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source-model',required=True,type=Path);p.add_argument('--out-dir',required=True,type=Path)
    p.add_argument('--sw-exe',required=True,type=Path);p.add_argument('--variant',required=True,choices=tuple(VARIANTS))
    a=p.parse_args()
    if sys.platform!='win32':p.error('native probe requires Windows')
    from sw_session import run_on_task_sta
    try:r=run_on_task_sta(lambda:run_single_probe(a.source_model,a.out_dir,a.variant,a.sw_exe),timeout=180,task_name='single_alignment_probe')
    except Exception as error:
        print(json.dumps({'status':'probe_controller_failed','error':str(error),'worker_may_still_be_running':True,'production_approved':False},ensure_ascii=False));return 2
    print(json.dumps(r,ensure_ascii=False))
    return 0 if r['status']=='api_returned_true' and r['output_exists'] and 'output_readonly' in r else 2

if __name__=='__main__':raise SystemExit(main())
