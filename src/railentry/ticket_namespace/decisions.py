from ..schema import key, strings
from ..schema import number
from .contracts import applicable


def evaluate_mutex(frame, policies):
    assignment = frame.fare_trace.get('experiment')
    if not assignment:
        return
    rules = applicable(frame, policies)
    taken = set(strings(frame.demand.journey_facts.get('occupied_namespaces', []), 'occupied_namespaces', key))
    conflicts = []
    for lock in rules:
        ns = lock.values['namespace']
        external = lock.values['flag']
        reserved = lock.values['reserved']
        if ns in taken or external in taken or frame.demand.actor in reserved:
            conflicts.append(ns)
    if conflicts:
        assignment['arm'] = assignment['control']
        assignment['reason'] = 'parallel_experiment'
        frame.fare_trace['blocked_namespaces'] = sorted(set(conflicts))
        frame.fare_exclusions['parallel_experiment'] += 1




def check_lock_conflicts(record, maximum):
    measured = record.journey_facts.get('lock_conflicts')
    if measured is None:
        return None
    maximum = number(maximum, 'max_lock_conflicts', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (2.0 + clearance)
    return 0.34 * ratio, {'units': 'count', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_namespace_weight(record, target):
    measured = record.journey_facts.get('namespace_weight')
    if measured is None:
        return None
    target = number(target, 'requested_namespace_weight', 0, 1_000_000)

    gap = abs(measured - target)
    if gap > 4.0:
        return None
    ratio = 1 - gap / 4.0
    return 0.29 * ratio, {'units': 'grade', 'observed': measured,
                               'request': target, 'constraint': 'near'}



def check_closed_checkout(record, maximum):
    measured = record.journey_facts.get('closed_checkout')
    if measured is None:
        return None
    maximum = number(maximum, 'max_closed_checkout', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (2.0 + clearance)
    return 0.31 * ratio, {'units': 'count', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_quiet_duration(record, minimum):
    measured = record.journey_facts.get('quiet_duration')
    if measured is None:
        return None
    minimum = number(minimum, 'min_quiet_duration', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (8.0 + clearance)
    return 0.29 * ratio, {'units': 'min', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}


def operational_constraints(frame):
    checks = (
        ('max_lock_conflicts', check_lock_conflicts, 'lock_conflicts'),
        ('requested_namespace_weight', check_namespace_weight, 'namespace_weight'),
        ('max_closed_checkout', check_closed_checkout, 'closed_checkout'),
        ('min_quiet_duration', check_quiet_duration, 'quiet_duration'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'ticket_namespace'}
            credibility.append(weight)
        else:
            frame.eligible_entries[ref] = entry.vote('ticket_namespace_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_mutex(frame, policies)
