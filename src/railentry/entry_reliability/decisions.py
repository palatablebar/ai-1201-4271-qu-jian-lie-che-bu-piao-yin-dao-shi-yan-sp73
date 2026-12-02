from ..schema import number
from .contracts import applicable


def evaluate_health(frame, policies):
    experiment = frame.fare_trace.get('experiment')
    if not experiment:
        return
    watched = (experiment['name'], experiment['variant'], experiment['epoch'])
    window = frame.feedback.get(watched)
    settings = applicable(frame, policies)
    active = experiment['arm'] == experiment['variant']
    if active and settings and window:
        cap = settings[0].values
        measured = window['measured']
        if measured >= cap['minimum'] and degraded(window, cap):
            experiment['arm'] = experiment['control']
            experiment['reason'] = 'rail_entry_circuit_open'
            frame.fare_exclusions['rail_entry_circuit_open'] += 1
        experiment['observed'] = measured
    arm = experiment['arm']
    for ref, entry in list(frame.eligible_entries.items()):
        if entry.journey_facts.get('arm') != arm:
            frame.reject(ref, 'other_experiment_arm')
        else:
            frame.eligible_entries[ref] = entry.vote('rail_status', 1., experiment_arm=arm)
    if frame.eligible_entries:
        frame.fare_trace['allocation'] = (experiment['name'], arm, experiment['epoch'])


def degraded(window, cap):
    return window['faults'] / window['measured'] >= cap['error_cap'] or window['elapsed'] >= window['measured'] * cap['max_elapsed']

def check_ping_ms(record, maximum):
    measured = record.journey_facts.get('ping_ms')
    if measured is None:
        return None
    maximum = number(maximum, 'max_ping_ms', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (90.0 + clearance)
    return 0.38 * ratio, {'units': 'ms', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_guaranteed_desks(record, minimum):
    measured = record.journey_facts.get('guaranteed_desks')
    if measured is None:
        return None
    minimum = number(minimum, 'min_guaranteed_desks', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (3.0 + clearance)
    return 0.3 * ratio, {'units': 'count', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_recent_failures(record, maximum):
    measured = record.journey_facts.get('recent_failures')
    if measured is None:
        return None
    maximum = number(maximum, 'max_recent_failures', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (2.0 + clearance)
    return 0.28 * ratio, {'units': 'count', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_wait_quantile(record, maximum):
    measured = record.journey_facts.get('wait_quantile')
    if measured is None:
        return None
    maximum = number(maximum, 'max_wait_quantile', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (20.0 + clearance)
    return 0.29 * ratio, {'units': 's', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}


def operational_constraints(frame):
    checks = (
        ('max_ping_ms', check_ping_ms, 'ping_ms'),
        ('min_guaranteed_desks', check_guaranteed_desks, 'guaranteed_desks'),
        ('max_recent_failures', check_recent_failures, 'recent_failures'),
        ('max_wait_quantile', check_wait_quantile, 'wait_quantile'),
    )
    filtered = [(field, evaluator, metric, frame.demand.journey_facts[field]) for field, evaluator, metric in checks
                if field in frame.demand.journey_facts]
    if not filtered:
        return
    for ref, entry in list(frame.eligible_entries.items()):
        explanations = dict(entry.journey_facts.get('criteria', {}))
        credibility = []
        for field, verify, metric, value in filtered:
            admissible = verify(entry, value)
            if admissible is None:
                frame.reject(ref, metric + '_constraint')
                break
            weight, proof = admissible
            explanations[field] = proof | {'field': metric, 'stage': 'entry_reliability'}
            credibility.append(weight)
        else:
            frame.eligible_entries[ref] = entry.vote('entry_reliability_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    when_crew_should_handle(frame, policies)
    operational_constraints(frame)
    evaluate_health(frame, policies)



def when_crew_should_handle(frame, sheets):
    signal = frame.fare_trace.get('experiment')
    if not signal:
        return
    intent = frame.demand.journey_facts.get('journey_type','seat')
    if intent == 'standing' and signal['arm'] != signal['control']:
        signal.update(arm=signal['control'],reason='crew_must_review_standing_fare')
        frame.fare_exclusions['crew_must_review_standing_fare'] += 1
    destinations = {row.journey_facts.get('arm') for row in frame.eligible_entries.values()}
    if signal['arm'] not in destinations and signal['control'] in destinations:
        signal.update(arm=signal['control'],reason='pilot_route_unavailable')
        frame.fare_exclusions['pilot_route_unavailable'] += 1
