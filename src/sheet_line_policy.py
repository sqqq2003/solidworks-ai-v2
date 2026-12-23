"""One source-bound line selection policy for single, batch and P0 routes."""
from drawing_notes import line_instruction_intent
from line_role_review import candidate_indices,resolve_line_role_review


def instruction_intents(analysis):
    texts=list(getattr(analysis,'texts',()) or ())
    texts.extend(getattr(t,'text','') for t in (getattr(analysis,'text_entities',()) or ()))
    return {line_instruction_intent(str(text)) for text in texts}-{None}


def select_sheet_lines(analysis,profile_index,review=None):
    candidates=candidate_indices(analysis,profile_index)
    special=bool(instruction_intents(analysis))
    if review is None:
        return {'bend_indices':candidates,'excluded_indices':(), 'reverse_bend_indices':(),
                'pending':('special_line_text_requires_scope_review',) if special and candidates else (),
                'review_sha256':None,'confirmed':False}
    resolved=resolve_line_role_review(analysis,profile_index,review,require_confirmed=False)
    return {**resolved,'bend_indices':resolved['bend_indices'] if resolved['confirmed'] else candidates,
            'pending':(('reverse_bend_reference_requires_native_validation',) if resolved.get('reverse_bend_indices')
                       else ()) if resolved['confirmed'] else ('line_role_review',)}
