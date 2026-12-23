"""Distinguish proven dimension components from numeric-text proximity hints."""
import math
import re

from drawing_callouts import _context,_line_distance

NUMBER=re.compile(r'^\s*[RrØ⌀Φφ]?\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)\s*(?:mm|毫米|°)?\s*$',re.I)


def inspect_annotations(rows,*,units_confirmed,max_comparisons=50000):
    proven=[row['id'] for row in rows if row.get('annotation_parent_id')]
    lines=[r for r in rows if r['type']=='LINE' and r['geometry'] and not r['flags']
           and not r.get('annotation_parent_id') and r.get('style_visible',True)]
    texts=[r for r in rows if r['type'] in {'TEXT','MTEXT','ATTRIB'} and r['geometry'] and not r['flags']
           and not r.get('annotation_parent_id') and NUMBER.fullmatch(r['geometry']['text'])]
    hints=[];comparisons=0;exhausted=False
    if units_confirmed:
        for text in texts:
            g=text['geometry'];height=g.get('height',0);point=g['insert']
            if height<=0 or abs(math.sin(math.radians(g.get('rotation_degrees',0))))>.001:continue
            if abs(point[2])>1e-7:continue
            for line in lines:
                if _context(line)!=_context(text):continue
                comparisons+=1
                if comparisons>max_comparisons:exhausted=True;break
                a,b=line['geometry']['start'],line['geometry']['end']
                if abs(a[2])>1e-7 or abs(b[2])>1e-7 or abs(a[1]-b[1])>.01:continue
                if abs(a[0]-b[0])<height*1.5 or not 0<point[1]-a[1]<=height*2:continue
                if not min(a[0],b[0])-height<=point[0]<=max(a[0],b[0])+height:continue
                supports=[]
                for endpoint in (a,b):
                    matching=[]
                    for other in lines:
                        if other is line or _context(other)!=_context(line):continue
                        comparisons+=1
                        if comparisons>max_comparisons:exhausted=True;break
                        c,d=other['geometry']['start'],other['geometry']['end']
                        if abs(c[0]-d[0])<=.01 and math.dist(c,d)>=height and _line_distance(endpoint,c,d)<=.05:
                            matching.append(other['id'])
                    supports.append(matching)
                    if exhausted:break
                if exhausted:break
                hints.append({'text_id':text['id'],'line_id':line['id'],'layout':line['layout'],
                    'basis':'numeric_text_above_line_with_extensions' if all(supports) else 'numeric_text_above_line_only',
                    'extension_ids':sorted({i for group in supports for i in group}),
                    'status':'candidate','automatic_exclusion':False,'confirmed':False})
                if len(hints)>=200:exhausted=True;break
            if exhausted:break
    return {'dimension_component_ids':proven,'numeric_line_candidates':hints,
            'budget_exceeded':exhausted,'confirmed':False,'native_write_allowed':False}
