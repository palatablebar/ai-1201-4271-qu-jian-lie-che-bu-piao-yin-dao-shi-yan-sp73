from collections import Counter, defaultdict
from math import log1p

from ..schema import FareDestination, active, number, phrase, terms

ORIGIN_STATION = 'station'
ORIGIN_GLOBAL = 'global'
RRF_OFFSET = 8
LEXICAL_WEIGHT = 1.35
GLOBAL_WEIGHT = 1.0
DOMAIN_WEIGHT = 0.4
DOMAIN_LABEL = 'journey_eligibility'


class Shelf:
    def __init__(self, listings):
        self.listings = tuple(listings)

    def lexical(self, frame, eligible, seed):
        # In physical stock search, a shared catalogue token has less value than a precise model token.
        seed = set(seed)
        term_maps = {ref: row.token_weights() for ref, row in eligible.items()}
        cardinality = len(term_maps)
        collections = Counter(word for weighted in term_maps.values() for word in seed & weighted.keys())
        for ref in sorted(eligible):
            if frame.indexed is not None and ref not in frame.indexed:
                continue
            assigned_routes = eligible[ref]
            matched = {word: weight for word, weight in term_maps[ref].items() if word in seed}
            if not matched:
                continue
            rare = sum(log1p((cardinality + .5) / (collections[word] + .5)) * weight for word, weight in matched.items())
            normalized = rare / max(1, len(seed))
            exact = phrase(frame.fare_trace.get('rewritten', frame.demand.query)) == phrase(assigned_routes.label)
            yield assigned_routes, normalized + (1.1 if exact else 0) + .15 * assigned_routes.quality, matched, exact


def lexical_candidates(frame, rows):
    shelf = Shelf(rows)
    visible = {}
    for row in shelf.listings:
        if row.ref in frame.withdrawn or not active(row, frame.demand.at):
            continue
        if permitted(frame, row):
            visible[row.ref] = row
    station_ranking, global_ranking = lexical_lanes(frame, shelf, visible)
    frame.fare_trace['lexical_lanes'] = {
        'station_terms': len(frame.station_terms), 'global_terms': len(frame.global_terms),
        'station': len(station_ranking), 'global': len(global_ranking),
        'exact_anchors': sorted(frame.fare_trace.get('exact_anchors', ()))
    }
    augment(frame, visible, station_ranking, global_ranking)
    operational_constraints(frame)


def lexical_lanes(frame, shelf, visible):
    station_ranking = []
    global_ranking = []
    # A label that matches the raw query verbatim is anchored to the station lane, so a global
    # glossary re-issue can neither remove the usable entrance nor reshuffle it behind its peers.
    station_seed = set(frame.station_terms or terms(frame.demand.query))
    global_seed = set(frame.global_terms)
    exact_anchors = frame.fare_trace.setdefault('exact_anchors', [])
    for assigned_routes, weight, hits, exact in shelf.lexical(frame, visible, frame.ticket_terms):
        journey_facts = assigned_routes.journey_facts | {'starts': assigned_routes.starts,
                         'ends': assigned_routes.ends, 'field': assigned_routes.field,
                         'keywords': assigned_routes.keywords, 'matched': sorted(hits)}
        destination = FareDestination(assigned_routes.ref, assigned_routes.label,
                                      assigned_routes.group, journey_facts).vote('lexical', weight)
        frame.eligible_entries[assigned_routes.ref] = destination
        via_station = exact or bool(station_seed & hits.keys())
        via_global = bool(global_seed & hits.keys())
        if exact:
            frame.lexical_origins[assigned_routes.ref] = ORIGIN_STATION
            exact_anchors.append(assigned_routes.ref)
        elif via_station:
            frame.lexical_origins[assigned_routes.ref] = ORIGIN_STATION
        elif via_global:
            frame.lexical_origins[assigned_routes.ref] = ORIGIN_GLOBAL
        if exact or via_station:
            station_ranking.append(assigned_routes.ref)
        if not exact and via_global:
            global_ranking.append(assigned_routes.ref)
    station_ranking.sort(key=lambda ref: (-frame.eligible_entries[ref].score, ref))
    global_ranking.sort(key=lambda ref: (-frame.eligible_entries[ref].score, ref))
    return tuple(station_ranking), tuple(global_ranking)


def permitted(frame, row):
    return True


def domain_lane(frame, inventory):
    # An exact published journey code can recall the desk even for a bare route number.
    service = frame.demand.journey_facts.get('trip_code')
    if not service:
        return ()
    return tuple(ref for ref, row in sorted(inventory.items()) if row.journey_facts.get('location_code') == service)


def reciprocal(lanes):
    sums = defaultdict(float)
    for weight, ranking in lanes:
        for position, ref in enumerate(dict.fromkeys(ranking), 1):
            sums[ref] += weight / (RRF_OFFSET + position)
    return dict(sums)


def augment(frame, visible, station_ranking, global_ranking):
    policy_based = domain_lane(frame, visible)
    fused = reciprocal(((LEXICAL_WEIGHT, station_ranking), (GLOBAL_WEIGHT, global_ranking),
                        (DOMAIN_WEIGHT, policy_based)))
    for ref, normal in fused.items():
        previous = frame.eligible_entries.get(ref)
        listing = visible[ref]
        if previous is None:
            journey_facts = listing.journey_facts | {'starts': listing.starts, 'ends': listing.ends, 'field': listing.field,
                                     'keywords': listing.keywords, 'matched': []}
            frame.eligible_entries[ref] = FareDestination(ref, listing.label, listing.group, journey_facts)
        else:
            journey_facts = previous.journey_facts
        methods = tuple(method for method, ordering in (
            ('term', station_ranking), ('global_term', global_ranking), (DOMAIN_LABEL, policy_based)) if ref in ordering)
        frame.eligible_entries[ref] = frame.eligible_entries[ref].vote(
            'rank_fusion', normal * RRF_OFFSET, recall=methods)
    frame.fare_trace['recall'] = {'terms': len(station_ranking), 'global_terms': len(global_ranking),
                                  DOMAIN_LABEL: len(policy_based)}


def check_train_load(record, maximum):
    measured = record.journey_facts.get('train_load')
    if measured is None:
        return None
    maximum = number(maximum, 'maximum_service_load', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (30.0 + clearance)
    return 0.32 * ratio, {'units': 'percent', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_channel_steps(record, maximum):
    measured = record.journey_facts.get('channel_steps')
    if measured is None:
        return None
    maximum = number(maximum, 'maximum_channel_steps', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (3.0 + clearance)
    return 0.31 * ratio, {'units': 'count', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_platform_reach(record, minimum):
    measured = record.journey_facts.get('platform_reach')
    if measured is None:
        return None
    minimum = number(minimum, 'minimum_platform_access', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (4.0 + clearance)
    return 0.31 * ratio, {'units': 'count', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}


def operational_constraints(frame):
    checks = (
        ('maximum_service_load', check_train_load, 'train_load'),
        ('maximum_channel_steps', check_channel_steps, 'channel_steps'),
        ('minimum_platform_access', check_platform_reach, 'platform_reach'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'entry_routes'}
            credibility.append(weight)
        else:
            frame.eligible_entries[ref] = entry.vote('entry_routes_measurements', sum(credibility), criteria=explanations)
