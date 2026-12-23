"""Create a source-bound line-role draft or explicit operator confirmation; no CAD."""
import argparse
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]
from cad_analyzer import analyze_dxf
from line_role_review import make_line_role_review
from sheet_metal_pipeline import file_hash


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('--profile',type=int,default=0,help='zero-based profile index')
    parser.add_argument('--roles',help='explicit JSON object, e.g. {"0":"mark","1":"bend"}')
    parser.add_argument('--confirm',action='store_true',help='only after the operator inspected every selected line')
    parser.add_argument('--confirmed-by',default='')
    parser.add_argument('--output',type=Path,required=True,help='new JSON file, never overwrite')
    args=parser.parse_args(argv)
    try:
        if args.source.suffix.lower()!='.dxf':raise ValueError('read-only review preparation accepts DXF only')
        if not args.source.is_file() or args.source.stat().st_size>50*1024*1024:raise ValueError('DXF must be at most 50 MB')
        if args.output.exists():raise ValueError('review output already exists')
        if args.confirm and args.roles is None:raise ValueError('confirmation requires explicit roles for every candidate')
        if args.roles is not None and len(args.roles)>32000:raise ValueError('bounded role input required')
        roles=json.loads(args.roles) if args.roles is not None else None
        before=file_hash(args.source)
        analysis=analyze_dxf(args.source)
        review=make_line_role_review(analysis,args.profile,roles,confirmed=args.confirm,confirmed_by=args.confirmed_by)
        if before!=review['source_sha256'] or before!=file_hash(args.source):raise ValueError('source changed during review preparation')
        args.output.parent.mkdir(parents=True,exist_ok=True)
        with args.output.open('x',encoding='utf-8') as stream:json.dump(review,stream,ensure_ascii=False,indent=2,allow_nan=False)
        print(json.dumps({'status':'confirmed_review' if review['confirmed'] else 'review_required',
            'output':str(args.output),'line_count':len(review['lines']),'cad_executed':False},ensure_ascii=False))
        return 0
    except (OSError,ValueError,IndexError) as error:
        print(json.dumps({'status':'failed','error':str(error),'cad_executed':False},ensure_ascii=False))
        return 2


if __name__=='__main__':raise SystemExit(main())
