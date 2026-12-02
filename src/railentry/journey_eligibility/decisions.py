from ..schema import phrase, strings, text
from ..schema import number
from .contracts import applicable


def evaluate_eligibility(frame, policies):
    settings = applicable(frame, policies)
    if not settings:
        return
    assigned_routes = settings[0]
    for reference, entry in list(frame.eligible_entries.items()):
        offered = set(assigned_routes.values['offers'])
        defaults = assigned_routes.values['requires']
        requested = frame.demand.journey_facts.get('journey_type', defaults)
        if isinstance(requested, str):
            requested = (requested,)
        needed = set(strings(requested, 'journey_type', lambda value, name: phrase(text(value, name))))
        supported = set(entry.journey_facts.get('journey_types', ())) & offered
        absent = sorted(needed - supported)
        if absent:
            if supported or not assigned_routes.values['unknown']:
                frame.reject(reference, 'journey_excluded')
                continue
            frame.fare_exclusions['unverified_capability'] += 1
        points = len(needed & supported) / max(1, len(needed))
        frame.eligible_entries[reference] = entry.vote('ticket_entitlement', points * assigned_routes.weight,
                                              eligibility=sorted(needed & supported))




def check_valid_segments(record, minimum):
    measured = record.journey_facts.get('valid_segments')
    if measured is None:
        return None
    minimum = number(minimum, 'min_valid_segments', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (3.0 + clearance)
    return 0.37 * ratio, {'units': 'count', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_fare_delta(record, maximum):
    measured = record.journey_facts.get('fare_delta')
    if measured is None:
        return None
    maximum = number(maximum, 'fare_delta_cap', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (12.0 + clearance)
    return 0.31 * ratio, {'units': '元', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_seat_slack(record, minimum):
    measured = record.journey_facts.get('seat_slack')
    if measured is None:
        return None
    minimum = number(minimum, 'min_seat_slack', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (3.0 + clearance)
    return 0.28 * ratio, {'units': 'count', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_booking_age(record, maximum):
    measured = record.journey_facts.get('booking_age')
    if measured is None:
        return None
    maximum = number(maximum, 'max_booking_age', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (22.0 + clearance)
    return 0.28 * ratio, {'units': 'min', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}


def operational_constraints(frame):
    checks = (
        ('min_valid_segments', check_valid_segments, 'valid_segments'),
        ('fare_delta_cap', check_fare_delta, 'fare_delta'),
        ('min_seat_slack', check_seat_slack, 'seat_slack'),
        ('max_booking_age', check_booking_age, 'booking_age'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'journey_eligibility'}
            credibility.append(weight)
        else:
            frame.eligible_entries[ref] = entry.vote('journey_eligibility_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_eligibility(frame, policies)
