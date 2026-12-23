"""Read-only text evidence for a selected candidate; proximity is not scope."""
import math


def point_segment_distance(point,start,end):
    dx=end[0]-start[0];dy=end[1]-start[1];length2=dx*dx+dy*dy
    if length2==0:return math.dist(point,start)
    along=max(0.0,min(1.0,((point[0]-start[0])*dx+(point[1]-start[1])*dy)/length2))
    return math.dist(point,(start[0]+along*dx,start[1]+along*dy))


def build_line_note_context(analysis,snapshot,line_index,*,limit=5):
    from line_role_review import resolve_line_role_review
    from cad_analyzer import primitive_bounds
    from drawing_notes import line_instruction_intent
    resolve_line_role_review(analysis,snapshot['profile_index'],snapshot,require_confirmed=False)
    if type(limit) is not int or not 1<=limit<=10:raise ValueError('note limit must be 1..10')
    lines={line['bend_index']:line for line in snapshot['lines']}
    if type(line_index) is not int or line_index not in lines:raise ValueError('select a candidate of this profile')
    line=lines[line_index];x0,y0,x1,y1=primitive_bounds(analysis.profiles[snapshot['profile_index']])
    positioned=[];special={}
    def collect_special(text,position=None):
        intent=line_instruction_intent(text)
        if intent:
            entry=special.setdefault(text,{'text':text,'instruction_hint':intent,'positions_mm':[]})
            if position is not None and position not in entry['positions_mm']:entry['positions_mm'].append(position)
        return intent
    for text in getattr(analysis,'texts',()):
        if isinstance(text,str) and text.strip():collect_special(text)
    for note in getattr(analysis,'text_entities',()):
        text=note.text
        if not isinstance(text,str) or not text.strip():continue
        valid=all(type(v) in (int,float) and math.isfinite(v) for v in (note.x,note.y))
        point=[note.x,note.y] if valid else None
        intent=collect_special(text,point)
        if not valid:continue
        positioned.append({'text':text,'position_mm':point,'relative_position_mm':[note.x-x0,note.y-y0],
            'distance_to_line_mm':point_segment_distance(point,line['start'],line['end']),'instruction_hint':intent})
    positioned.sort(key=lambda note:(note['distance_to_line_mm'],note['text'],note['position_mm']))
    nearest=positioned[:limit]
    return {'source_sha256':snapshot['source_sha256'],'analysis_sha256':snapshot['analysis_sha256'],
        'profile_index':snapshot['profile_index'],'bend_index':line_index,'line_start_mm':line['start'],
        'line_end_mm':line['end'],'nearest_notes':nearest,'positioned_note_count':len(positioned),
        'plot_note_numbers':[i for i,n in enumerate(nearest,1) if n['distance_to_line_mm']<=2*max(x1-x0,y1-y0)],
        'special_notes':list(special.values()),'scope_confirmed':False,'native_write_allowed':False}


def format_line_note_context(context):
    rows=[f"轮廓 #{context['profile_index']+1} / L{context['bend_index']+1}",
        '距离按文字插入点到有限线段计算，不是引线终点，也不证明文字属于该线。',
        '最近文字可能属于其他零件；图中N编号仅用于对照，不是用途判定。',
        '整张图的焊接/打码/反刀等说明（适用线段仍未确认）：']
    for note in context['special_notes']:
        rows.append(note['text']+('' if note['positions_mm'] else '【无有效位置，仅全图文字】'))
    if not context['special_notes']:rows.append('未检出特殊说明；不能据此自动确认用途。')
    rows.append(f"最近 {len(context['nearest_notes'])} / {context['positioned_note_count']} 条有位置的文字（远处注记仅列文字，不缩小局部示意图）：")
    for number,note in enumerate(context['nearest_notes'],1):
        x,y=note['relative_position_mm']
        rows.append(f"N{number}  距离 {note['distance_to_line_mm']:.2f} mm，插入点（相对）({x:.2f}, {y:.2f}) mm\n{note['text']}")
    if not context['nearest_notes']:rows.append('未找到带有效坐标的文字，不能推断附近没有说明。')
    rows.append('\n本窗口只读，不填写用途、不确认审核、不执行CAD。')
    return '\n\n'.join(rows)
