from collections import Counter, defaultdict
from math import log1p
import re

from ..schema import FareDestination, active, instant, number, phrase, terms

class Shelf:
    def __init__(self, listings):
        self.listings = tuple(listings)

    def lexical(self, frame, eligible):
        # In physical stock search, a shared catalogue token has less value than a precise model token.
        seed = set(frame.ticket_terms)
        term_maps = {ref: row.token_weights() for ref,row in eligible.items()}
        cardinality = len(term_maps)
        collections = Counter(word for weighted in term_maps.values() for word in seed & weighted.keys())
        for ref in sorted(eligible):
            if frame.indexed is not None and ref not in frame.indexed:
                continue
            assigned_routes = eligible[ref]
            matched = {word: weight for word, weight in term_maps[ref].items() if word in seed}
            if not matched:
                continue
            rare = sum(log1p((cardinality + .5) / (collections[word] + .5)) * weight for word,weight in matched.items())
            normalized = rare / max(1,len(seed))
            exact = phrase(frame.demand.query) == phrase(assigned_routes.label)
            yield assigned_routes, normalized + (1.1 if exact else 0) + .15*assigned_routes.quality, matched


def lexical_candidates(frame, rows):
    shelf = Shelf(rows)
    visible = {}
    for row in shelf.listings:
        if row.ref in frame.withdrawn or not active(row, frame.demand.at):
            continue
        if permitted(frame, row):
            visible[row.ref] = row
    scores = list(shelf.lexical(frame, visible))
    for row, weight, hits in scores:
        journey_facts = row.journey_facts | {'starts': row.starts, 'ends': row.ends, 'field': row.field,
                             'keywords': row.keywords, 'matched': sorted(hits)}
        frame.eligible_entries[row.ref] = FareDestination(row.ref, row.label, row.group, journey_facts).vote('lexical', weight)
    augment(frame, visible)
    operational_constraints(frame)


def permitted(frame, row):
    return True
RRF_OFFSET = 8
LEXICAL_WEIGHT = 1.35
DOMAIN_WEIGHT = 0.4
DOMAIN_LABEL = 'journey_eligibility'

def domain_lane(frame, inventory):
    # An exact published journey code can recall the desk even for a bare route number.
    service = frame.demand.journey_facts.get('trip_code')
    if not service:
        return ()
    return tuple(ref for ref,row in sorted(inventory.items()) if row.journey_facts.get('location_code') == service)


def ordered(scored):
    above_zero = (pair for pair in scored if pair[0] > 0)
    return tuple(ref for _, ref in sorted(above_zero, key=lambda pair: (-pair[0], pair[1]))[:120])


def reciprocal(lanes):
    sums = defaultdict(float)
    for weight, ranking in lanes:
        for position, ref in enumerate(dict.fromkeys(ranking), 1):
            sums[ref] += weight / (RRF_OFFSET + position)
    return dict(sums)


def augment(frame, visible):
    rank_based = tuple(item.ref for item in frame.ordered())
    policy_based = domain_lane(frame, visible)
    fused = reciprocal(((LEXICAL_WEIGHT, rank_based), (DOMAIN_WEIGHT, policy_based)))
    for ref, normal in fused.items():
        previous = frame.eligible_entries.get(ref)
        listing = visible[ref]
        if previous is None:
            journey_facts = listing.journey_facts | {'starts': listing.starts, 'ends': listing.ends, 'field': listing.field,
                                     'keywords': listing.keywords, 'matched': []}
        else:
            journey_facts = previous.journey_facts
        methods = tuple(method for method, ordering in (('term', rank_based), (DOMAIN_LABEL, policy_based)) if ref in ordering)
        frame.eligible_entries[ref] = FareDestination(ref, listing.label, listing.group, journey_facts | {'recall': methods}).vote('rank_fusion', normal * RRF_OFFSET)
    frame.fare_trace['recall'] = {'terms': len(rank_based), DOMAIN_LABEL: len(policy_based)}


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
