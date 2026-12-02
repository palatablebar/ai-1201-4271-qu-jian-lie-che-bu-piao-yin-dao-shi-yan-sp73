from collections import Counter, defaultdict
from heapq import heappop, heappush
from ..entry_routes.retrieval import ORIGIN_GLOBAL, ORIGIN_STATION
from .contracts import outlet


def apply_station_guard(frame):
    # Station-scoped meanings are authoritative: while any surviving entrance was recalled
    # through them, global-only lexical entrances stay withheld to avoid sending travellers
    # to the wrong counter. When every station recall loses eligibility, global entrances open.
    station_survivors = [ref for ref in frame.eligible_entries
                         if frame.lexical_origins.get(ref) == ORIGIN_STATION]
    if not station_survivors:
        return
    withheld = []
    for ref, origin in list(frame.lexical_origins.items()):
        if origin == ORIGIN_GLOBAL and ref in frame.eligible_entries:
            frame.reject(ref, 'station_glossary_preferred')
            withheld.append(ref)
    if withheld:
        frame.fare_trace['station_guard'] = {'withheld': sorted(withheld),
                                             'station_routes': sorted(station_survivors)}


def select_representatives(frame, versions):
    apply_station_guard(frame)
    proof = outlet(frame, versions)
    cap = Counter()
    results = []
    ready = sorted(frame.eligible_entries.values(),key=lambda row: operational_priority(row,frame))
    preferred = proof.fields.get('mandatory_group')
    if preferred:
        ready.sort(key=lambda row:row.group!=preferred)
    for candidate in ready:
        if len(results)>=frame.demand.limit:
            break
        if candidate.score < proof.min_score:
            frame.reject(candidate.ref,'below_evidence_floor')
        elif cap[candidate.group]>=proof.group_cap:
            frame.reject(candidate.ref,'publication_group_limit')
        else:
            proposal = result_record(candidate,frame)
            if not validate_proof(proposal,frame):
                frame.reject(candidate.ref,'publication_evidence_missing')
                continue
            cap[candidate.group] += 1
            results.append(proposal)
    if len(results)<proof.fields.get('minimum_choices',0) or (preferred and not cap[preferred]):
        frame.fare_exclusions['coverage_below_publication_minimum'] += 1
    return finalize(frame, proof, results)


def operational_priority(option, frame):
    at = frame.demand.at
    request = frame.demand.journey_facts
    return (option.journey_facts.get('channel_steps', 10**4), -len(option.journey_facts.get('eligibility', ())), -option.score, option.ref)


def finalize(frame, proof, delivered):
    frame.assigned_routes = delivered
    frame.fare_trace['decision'] = 'route-ticket_ready' if delivered else 'route-ticket_no_action'
    frame.fare_trace['publication'] = proof.ref
    attach_bundle(frame)
    publication_record(frame)


RESULT_KEYS = ('arm', 'experiment_arm', 'eligibility', 'recall', 'criteria', 'source_trace')


def result_record(entry, frame):
    record = entry.deliver(RESULT_KEYS)
    record['ticket_destination'] = {'route': entry.ref, 'intent': frame.demand.journey_facts.get('trip_code'), 'arm': entry.journey_facts.get('experiment_arm', entry.journey_facts.get('arm'))}
    return record


KNOWN_CRITERIA = ('maximum_service_load', 'maximum_channel_steps', 'minimum_platform_access', 'min_valid_segments', 'fare_delta_cap', 'min_seat_slack', 'max_booking_age', 'min_launch_percent', 'expected_trial_band', 'min_eligible_trips', 'exposure_rate_cap', 'max_lock_conflicts', 'requested_namespace_weight', 'max_closed_checkout', 'min_quiet_duration', 'max_ping_ms', 'min_guaranteed_desks', 'max_recent_failures', 'max_wait_quantile')

def attach_bundle(frame):
    status = {'missing': [], 'applied': {}, 'active_release_profiles': len(frame.campaign_profiles)}
    requested = [field for field in KNOWN_CRITERIA if field in frame.demand.journey_facts]
    for field in requested:
        values = [item['criteria'][field] for item in frame.assigned_routes if field in item.get('criteria', {})]
        if not values:
            status['missing'].append(field)
            continue
        readings = [proof['observed'] for proof in values]
        status['applied'][field] = {'stage': values[0]['stage'], 'min': min(readings), 'max': max(readings),
                                    'coverage': len(values), 'units': values[0]['units']}
    if requested:
        frame.fare_trace['evidence'] = status


def validate_proof(packet, frame):
    stop = packet['ticket_destination']
    assignment = frame.fare_trace.get('experiment', {})
    if assignment and stop['arm'] != assignment['arm']:
        return False
    if stop['arm']:
        packet['fare_navigation'] = {'handoff': 'crew' if stop['arm'] == 'desk' else 'self-service',
                                     'route': stop['route'], 'operator': frame.demand.actor}
    return True


from ..schema import checksum


def publication_record(frame):
    if not frame.assigned_routes:
        return
    proof = [value['fare_navigation'] for value in frame.assigned_routes if 'fare_navigation' in value]
    origin = {name: frame.campaign_profiles[name] for name in ('ticket_intents', 'entry_routes', 'entry_reliability', 'ticket_entry') if name in frame.campaign_profiles}
    packet = {'records': proof, 'catalogue': origin, 'scope': frame.demand.scope, 'time': frame.demand.at}
    if proof:
        frame.fare_trace['ticket_entry_receipt'] = {'count': len(proof), 'digest': checksum(packet),
                                                         'versions': {key: value['version'] for key, value in origin.items()}}
