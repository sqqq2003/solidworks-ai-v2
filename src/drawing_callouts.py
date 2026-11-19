"""Associate explicit marking notes with LEADER arrows, without CAD writes."""
from collections import Counter
import math

from drawing_notes import line_instruction_intent


def _intent(text):
    return line_instruction_intent(text)


def _context(row):
    return (row['layout'], tuple((p['instance_id'], p.get('array_index', 0))
                                for p in row['block_ancestry']))


def _line_distance(point, start, end):
    delta = [end[i]-start[i] for i in range(3)]
    length2 = sum(v*v for v in delta)
    factor = max(0, min(1, sum((point[i]-start[i])*delta[i] for i in range(3))/length2)) if length2 else 0
    return math.dist(point, [start[i]+factor*delta[i] for i in range(3)])


def _distance(point, segment, kind):
    if kind == 'LINE':
        return _line_distance(point, segment['start'], segment['end'])
    center, radius = segment['center'], segment['radius']
    radial = math.hypot(point[0]-center[0], point[1]-center[1])
    if kind == 'CIRCLE':
        return math.hypot(radial-radius, point[2]-center[2])
    start = math.radians(segment['start_angle_deg'])
    span = math.radians((segment['end_angle_deg']-segment['start_angle_deg']) % 360)
    angle = math.atan2(point[1]-center[1], point[0]-center[0])
    if (angle-start) % math.tau <= span+1e-12:
        return math.hypot(radial-radius, point[2]-center[2])
    return min(math.dist(point, segment['start']), math.dist(point, segment['end']))


def _segments(row):
    geometry = row['geometry']
    if row['type'] in {'LINE', 'ARC', 'CIRCLE'}:
        yield None, row['type'], geometry
    elif row['type'] in {'LWPOLYLINE', 'POLYLINE'}:
        for index, segment in enumerate(geometry.get('segments', [])):
            yield index, 'ARC' if segment['kind'] == 'arc' else 'LINE', segment


_AMBIGUITY_PENDING_REASONS = frozenset({
    'annotation_ambiguous',
    'note_semantics_ambiguous',
    'arrow_hits_multiple_features',
    'explicit_leader_association_missing',
    'leader_direction_or_geometry_unconfirmed',
    'units_unconfirmed',
    'callout_comparison_budget_exceeded',
    'arrow_target_not_found',
    'source_inventory_incomplete',
})


def associate_mark_callouts(rows, *, units_confirmed, max_comparisons=100000, inventory_complete=True):
    """Never substitute nearest whole part for a missing/ambiguous leader.

    Annotation handles are scoped to their block instance. Targets may be in a
    different block, but must be in the same layout. Every arrow hit is retained;
    an intersection with multiple entities is ambiguous, not resolved by distance.
    """
    if type(max_comparisons) is not int or not 1 <= max_comparisons <= 1000000:
        raise ValueError('bounded comparison budget required')
    valid = [row for row in rows if row['geometry'] and not row['flags'] and row.get('style_visible', True)
             and not row.get('annotation_parent_id')]
    notes = [row for row in valid if row['type'] in {'TEXT', 'MTEXT', 'ATTRIB'} and _intent(row['geometry']['text'])]
    leaders = [row for row in valid if row['type'] == 'LEADER']
    from drawing_exploded_leaders import derive_leaders
    exploded,topology_issues=derive_leaders(valid,notes) if units_confirmed and inventory_complete else ([],[])
    leaders.extend(exploded)
    targets = [row for row in valid if row['type'] in {'LINE', 'ARC', 'CIRCLE', 'LWPOLYLINE', 'POLYLINE'}]
    output, seen = [], set()
    comparisons = 0
    for leader in leaders:
        geometry = leader['geometry']
        reference = geometry['annotation_handle'].upper()
        same_context = [note for note in notes if _context(note) == _context(leader)]
        if reference not in {'', '0'}:
            linked = [note for note in same_context if note['source_handle'].upper() == reference]
            basis = 'annotation_handle'
        elif units_confirmed:
            linked = [note for note in same_context if math.dist(note['geometry']['insert'], geometry['points'][-1])
                      <= max(1.0, min(note['geometry'].get('height', 0)*2, 25.0))]
            basis = 'annotation_endpoint_proximity'
        else:
            linked = []
            basis = 'units_unconfirmed'
        if not linked:
            continue
        seen.update(note['id'] for note in linked)
        source_texts = [note['geometry']['text'] for note in linked]
        entry = {'leader_id': leader['id'], 'layout': leader['layout'],
                 'leader_origin':leader.get('leader_origin','native_LEADER'),
                 'leader_sources':geometry.get('exploded_source_entities',[]),
                 'note_ids': [note['id'] for note in linked], 'source_texts': source_texts,
                 'has_text_evidence': bool(source_texts), 'annotation_basis': basis,
                 'intent': _intent(linked[0]['geometry']['text']) if len(linked) == 1 else 'ambiguous_mark_note',
                 'targets': [], 'target_count': 0, 'status': 'unresolved', 'confirmed': False,
                 'pending': ['operator_role_confirmation'], 'ambiguity_reasons': []}
        output.append(entry)
        if not inventory_complete:
            entry['pending'].append('source_inventory_incomplete')
            entry['ambiguity_reasons'] = [r for r in entry['pending'] if r in _AMBIGUITY_PENDING_REASONS]
            continue
        if len(linked) != 1:
            entry['pending'].append('annotation_ambiguous')
            entry['ambiguity_reasons'] = [r for r in entry['pending'] if r in _AMBIGUITY_PENDING_REASONS]
            continue
        if not units_confirmed:
            entry['pending'].append('units_unconfirmed')
            entry['ambiguity_reasons'] = [r for r in entry['pending'] if r in _AMBIGUITY_PENDING_REASONS]
            continue
        if (not geometry['has_arrowhead'] or geometry['path_type'] != 0
                or math.dist(geometry['points'][0],geometry['points'][1])<1e-9
                or any(abs(p[2])>1e-7 for p in geometry['points'])):
            entry['pending'].append('leader_direction_or_geometry_unconfirmed')
            entry['ambiguity_reasons'] = [r for r in entry['pending'] if r in _AMBIGUITY_PENDING_REASONS]
            continue
        if entry['intent'] == 'ambiguous_mark_note':
            entry['pending'].append('note_semantics_ambiguous')
            entry['ambiguity_reasons'] = [r for r in entry['pending'] if r in _AMBIGUITY_PENDING_REASONS]
            continue
        arrow = geometry['points'][0]
        budget_exceeded = False
        for target in targets:
            if target['layout'] != leader['layout'] or target['id'] in geometry.get('exploded_source_entities',[]):
                continue
            for index, kind, segment in _segments(target):
                if comparisons >= max_comparisons:
                    budget_exceeded = True
                    break
                comparisons += 1
                distance = _distance(arrow, segment, kind)
                if distance <= 0.05:
                    entry['target_count'] += 1
                    if len(entry['targets']) < 32:
                        entry['targets'].append({'entity_id': target['id'], 'segment_index': index,
                                                 'distance_mm': distance})
            if budget_exceeded:
                break
        if budget_exceeded:
            entry['pending'].append('callout_comparison_budget_exceeded')
        elif entry['target_count'] == 1:
            entry['status'] = 'linked_candidate'
        elif entry['target_count'] > 1:
            entry['status'] = 'ambiguous'
            entry['pending'].append('arrow_hits_multiple_features')
        else:
            entry['pending'].append('arrow_target_not_found')
        entry['ambiguity_reasons'] = [r for r in entry['pending'] if r in _AMBIGUITY_PENDING_REASONS]
    for note in notes:
        if note['id'] not in seen:
            pending = ['explicit_leader_association_missing', 'operator_role_confirmation']
            output.append({'leader_id': None, 'layout': note['layout'], 'note_ids': [note['id']],
                           'source_texts': [note['geometry']['text']], 'has_text_evidence': True,
                           'note_insert_mm': list(note['geometry'].get('insert', ())),
                           'intent': _intent(note['geometry']['text']), 'targets': [], 'target_count': 0,
                           'status': 'unresolved', 'confirmed': False,
                           'pending': pending,
                           'ambiguity_reasons': [r for r in pending if r in _AMBIGUITY_PENDING_REASONS]})
    return {'entries': output, 'status_counts': dict(Counter(e['status'] for e in output)),
            'topology_issues':topology_issues,
            'note_count': len(notes), 'comparisons': comparisons, 'confirmed': False,
            'native_write_allowed': False}


def callout_briefs(analysis):
    return [{key: entry[key] for key in ('leader_id','layout','note_ids','intent','target_count','status','pending','confirmed')}
            | {'targets':entry['targets'][:4],'leader_origin':entry.get('leader_origin','unresolved'),
               'leader_sources':entry.get('leader_sources',[])[:16],
               'source_texts':entry.get('source_texts',[])[:4],
               'ambiguity_reasons':entry.get('ambiguity_reasons',[])} for entry in analysis['entries'][:20]]
