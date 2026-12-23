"""Read DXF evidence and propose reviewed-only features; never connect to CAD."""
import argparse
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]
from drawing_understanding import inspect_drawing,summary


def main(argv=None):
    parser=argparse.ArgumentParser(description='只读提取DXF图元、零件候选和待确认特征树，不执行建模')
    parser.add_argument('--input',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True,help='新建报告目录，拒绝覆盖')
    args=parser.parse_args(argv)
    try:
        if args.output.exists():raise ValueError('报告目录已存在，请指定新目录')
        result=inspect_drawing(args.input)
        payloads={'evidence.json':result,'summary.json':summary(result),
                  'regions-and-roles.json':result['region_analysis'],
                  'callouts.json':result['callout_analysis'],'annotations.json':result['annotation_analysis'],
                  'hole-patterns.json':result['hole_pattern_analysis']}
        if result['proposed_plan'] is not None:payloads['proposed-plan.json']=result['proposed_plan']
        if result['proposed_tree'] is not None:payloads['proposed-tree.json']=result['proposed_tree']
        encoded={k:json.dumps(v,ensure_ascii=False,indent=2,allow_nan=False) for k,v in payloads.items()}
        args.output.mkdir(parents=True,exist_ok=False)
        for name,data in encoded.items():
            with (args.output/name).open('x',encoding='utf-8') as stream:stream.write(data)
        print(json.dumps(summary(result),ensure_ascii=False));return 0
    except (OSError,ValueError) as error:
        print(json.dumps({'status':'failed','error':str(error),'cad_executed':False},ensure_ascii=False));return 2


if __name__=='__main__':raise SystemExit(main())
