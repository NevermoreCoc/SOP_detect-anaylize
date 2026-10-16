"""Evaluate reviewed step-6 evidence without certifying earlier tightening."""
from sop_requirements import check_requirements, validate_requirements

TARGETS = ['coupling_A', 'coupling_B', 'indicator']


def review_step6(events, start_s, end_s):
    if start_s >= end_s:
        raise ValueError('Invalid review range')
    if len({e.source_video for e in events}) > 1:
        raise ValueError('不能混合不同视频的动作证据')
    # Only fully contained, explicitly completed manual annotations establish
    # this reference. Model boxes or action predictions are not confirmations.
    accepted = [e for e in events if e.start_s >= start_s and e.end_s <= end_s
                and e.status == 'manual' and e.completed is True]
    for e in accepted:
        if e.label == 11 and e.target_id not in TARGETS[:2]:
            raise ValueError('接头标记必须绑定正确接头身份')
        if e.label == 12 and e.target_id != 'indicator':
            raise ValueError('指示器标记必须绑定指示器身份')
    local = {
        'order_mode':'dependencies',
        'labels':{'14':'蘸漆至少一次','11':'两个接头作标记','12':'油位指示器作标记'},
        'steps':[
            {'label':14,'requires_completion':True,'required_units':1},
            {'label':11,'requires_completion':True,'required_targets':TARGETS[:2],
             'prerequisites':[{'label':14,'scope':'all'}]},
            {'label':12,'requires_completion':True,'required_targets':['indicator'],
             'prerequisites':[{'label':14,'scope':'all'}]},
        ],
    }
    validate_requirements(local)
    issues, uncertain, requirements = check_requirements(accepted,local,start_s,end_s)
    complete = all(r['completed'] for r in requirements) and not issues and not uncertain
    marked = sorted({e.target_id for e in accepted if e.label in (11,12)})
    return {'role':'manual_reference_evidence_check',
            'review_status':'CONFIRMED_BY_REVIEW' if complete else 'NEEDS_REVIEW',
            'marking_conditions_confirmed':complete,'marked_targets':marked,
            'requirements':requirements,'issues':issues,'uncertain':uncertain,
            'completion_time_s':max(r['completed_at_s'] for r in requirements) if complete else None,
            'automatic_action_recognition':False,
            'tightening_prerequisites':'not_verified_in_this_step6_review',
            'full_cycle_status':'NOT_EVALUATED'}
