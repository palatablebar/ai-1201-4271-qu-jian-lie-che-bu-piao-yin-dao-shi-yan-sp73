import hashlib

from ..schema import encode, key
from ..schema import number
from .contracts import applicable


def panel_partition(parts):
    # Canonical JSON framing keeps subject segments distinct across delimiter-like identifiers.
    digest = hashlib.sha256(encode(parts).encode('utf-8')).digest()
    return (int.from_bytes(digest[:8], 'big') * 10000) >> 64


def evaluate_allocation(frame, policies):
    rows = applicable(frame, policies)
    if not rows:
        frame.fare_trace['experiment_status'] = 'inactive'
        for ref, entry in list(frame.eligible_entries.items()):
            if entry.journey_facts.get('arm') != 'desk':
                frame.reject(ref, 'experiment_inactive')
        return
    rule = rows[0]
    values = rule.values
    demand = frame.demand
    external_id = key(demand.journey_facts.get('trip_code', demand.thread or demand.actor), 'trip_code')
    part = panel_partition(subject(demand, external_id, values))
    assigned = values['variant'] if part < values['traffic'] else values['control']
    if assigned == values['control']:
        frame.fare_exclusions['traffic_holdout'] += 1
    frame.fare_trace['experiment'] = {'name': values['experiment'], 'arm': assigned, 'epoch': values['epoch'],
                                   'bucket': part, 'control': values['control'], 'variant': values['variant']}


def subject(demand, external_id, values):
    return (demand.actor, external_id, values['experiment'], values['salt'])

def check_release_percent(record, minimum):
    measured = record.journey_facts.get('release_percent')
    if measured is None:
        return None
    minimum = number(minimum, 'min_launch_percent', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (27.0 + clearance)
    return 0.33 * ratio, {'units': 'percent', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_trial_band(record, target):
    measured = record.journey_facts.get('trial_band')
    if measured is None:
        return None
    target = number(target, 'expected_trial_band', 0, 1_000_000)

    gap = abs(measured - target)
    if gap > 2.0:
        return None
    ratio = 1 - gap / 2.0
    return 0.31 * ratio, {'units': 'grade', 'observed': measured,
                               'request': target, 'constraint': 'near'}



def check_eligible_trips(record, minimum):
    measured = record.journey_facts.get('eligible_trips')
    if measured is None:
        return None
    minimum = number(minimum, 'min_eligible_trips', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (6.0 + clearance)
    return 0.27 * ratio, {'units': 'count', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_exposure_rate(record, maximum):
    measured = record.journey_facts.get('exposure_rate')
    if measured is None:
        return None
    maximum = number(maximum, 'exposure_rate_cap', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (40.0 + clearance)
    return 0.32 * ratio, {'units': 'percent', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}


def operational_constraints(frame):
    checks = (
        ('min_launch_percent', check_release_percent, 'release_percent'),
        ('expected_trial_band', check_trial_band, 'trial_band'),
        ('min_eligible_trips', check_eligible_trips, 'eligible_trips'),
        ('exposure_rate_cap', check_exposure_rate, 'exposure_rate'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'rail_experiment'}
            credibility.append(weight)
        else:
            frame.eligible_entries[ref] = entry.vote('rail_experiment_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_allocation(frame, policies)
