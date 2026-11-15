"""Read-only source versus cutting-DXF inspection; no CAD launch or approval."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from sheet_hole_compare import compare_sheet_holes,AXIS_MAPS

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',required=True);p.add_argument('--cutting',required=True)
    p.add_argument('--profile',required=True,type=int);p.add_argument('--axis-map',choices=tuple(AXIS_MAPS))
    p.add_argument('--scale',type=float);p.add_argument('--preserve-holes',action='store_true')
    p.add_argument('--output',type=Path)
    a=p.parse_args()
    try:
        result=compare_sheet_holes(a.source,a.cutting,profile=a.profile,axis_map=a.axis_map,scale=a.scale,preserve_holes=a.preserve_holes)
        if a.output:
            with a.output.open('x',encoding='utf-8') as stream:json.dump(result,stream,ensure_ascii=False,indent=2,allow_nan=False)
        print(json.dumps(result,ensure_ascii=False,allow_nan=False))
        return 0 if result['geometry_matches_declared_frame'] else 3 if result['status']=='alignment_required' else 2
    except (OSError,ValueError,IndexError) as error:
        print(json.dumps({'status':'review_required','error':str(error),'production_approved':False},ensure_ascii=False));return 2

if __name__=='__main__':raise SystemExit(main())
