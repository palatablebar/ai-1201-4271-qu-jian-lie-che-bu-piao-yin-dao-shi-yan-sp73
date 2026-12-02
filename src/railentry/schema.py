from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
import hashlib
import json
import math
import re
import time
import unicodedata


class ContractError(ValueError):
    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def checksum(value):
    return hashlib.sha256(encode(value).encode('utf-8')).hexdigest()


def phrase(value):
    normalized = unicodedata.normalize('NFKC', value).casefold()
    return ' '.join(normalized.split())


def terms(value):
    return tuple(dict.fromkeys(re.findall(r'[^\W_]+', phrase(value))))


def text(value, field, limit=200):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ContractError('invalid_text', field)
    if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ContractError('invalid_text', field)
    return value.strip()


def key(value, name='key'):
    value = text(value, name, 96)
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,95}', value):
        raise ContractError('invalid_key', name)
    return value


def integer(value, name, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise ContractError('invalid_integer', name)
    return value


def number(value, name, lower, upper):
    if type(value) not in (float, int) or not lower <= value <= upper:
        raise ContractError('invalid_number', name)
    return float(value)


def choices(value, name, allowed):
    if not isinstance(value, str) or value not in allowed:
        raise ContractError('invalid_choice', name)
    return value


def boolean(value, name):
    if type(value) is not bool:
        raise ContractError('invalid_boolean', name)
    return value


def strings(value, name, normalizer=text):
    if not isinstance(value, (list, tuple)) or len(value) > 32:
        raise ContractError('invalid_list', name)
    return tuple(dict.fromkeys(normalizer(item, name) for item in value))


def instant(value, name):
    return integer(value, name, 0, 32_503_680_000)


def temporal(row):
    begin = instant(row.get('starts', 0), 'starts')
    end = row.get('ends')
    if end is not None and instant(end, 'ends') <= begin:
        raise ContractError('invalid_window', 'ends must be strictly later than starts')
    return begin, end


@dataclass(frozen=True, slots=True)
class FareInquiry:
    query: str
    at: int
    actor: str
    scope: str
    limit: int
    journey_facts: dict
    thread: str | None

    @classmethod
    def parse(cls, raw, actor=None):
        unknown = raw.keys() - {'query', 'at', 'actor', 'scope', 'limit', 'facts', 'thread'}
        if unknown:
            raise ContractError('unknown_request_field', min(unknown))
        journey_facts = raw.get('facts', {})
        if not isinstance(journey_facts, dict) or len(journey_facts) > 24:
            raise ContractError('invalid_facts', 'facts must be an object with at most 24 fields')
        claimed_actor = raw.get('actor', actor or 'operator')
        if actor is not None and claimed_actor != actor:
            raise ContractError('actor_mismatch', 'the request actor is determined by the gateway')
        return cls(
            text(raw.get('query'), 'query', 480),
            instant(raw.get('at', int(time.time())), 'at'),
            key(claimed_actor, 'actor'),
            key(raw.get('scope', 'desk'), 'scope'),
            integer(raw.get('limit', 5), 'limit', 1, 20),
            validate_request_filters(journey_facts),
            key(raw['thread'], 'thread') if raw.get('thread') is not None else None,
        )


@dataclass(frozen=True, slots=True)
class FareDestination:
    ref: str
    label: str
    group: str
    journey_facts: dict
    votes: tuple[tuple[str, float], ...] = ()

    @property
    def score(self):
        return math.fsum(weight for _, weight in self.votes)

    def vote(self, name, amount, **updates):
        return replace(self, votes=(*self.votes, (name, amount)), journey_facts=self.journey_facts | updates)

    def deliver(self, fields):
        result = {'ref': self.ref, 'label': self.label, 'group': self.group, 'score': round(self.score, 8),
                  'signals': {key: round(weight, 8) for key, weight in self.votes}}
        result.update({name: self.journey_facts[name] for name in fields if name in self.journey_facts})
        return result


@dataclass(slots=True)
class TicketReview:
    demand: FareInquiry
    ticket_terms: tuple[str, ...] = ()
    eligible_entries: dict[str, FareDestination] = field(default_factory=dict)
    fare_exclusions: Counter = field(default_factory=Counter)
    campaign_profiles: dict = field(default_factory=dict)
    previous_trip: dict = field(default_factory=dict)
    feedback: dict = field(default_factory=dict)
    internal: dict = field(default_factory=dict)
    indexed: set[str] | None = None
    withdrawn: set[str] = field(default_factory=set)
    station_terms: tuple[str, ...] = ()
    global_terms: tuple[str, ...] = ()
    lexical_origins: dict[str, str] = field(default_factory=dict)
    fare_trace: dict = field(default_factory=dict)
    assigned_routes: list[dict] = field(default_factory=list)

    def __post_init__(self):
        self.ticket_terms = self.ticket_terms or terms(self.demand.query)

    def reject(self, reference, reason):
        if self.eligible_entries.pop(reference, None) is not None:
            self.fare_exclusions[reason] += 1

    def ordered(self):
        return sorted(self.eligible_entries.values(), key=lambda entry: (-entry.score, entry.ref))


def active(row, at):
    return row.starts <= at and (row.ends is None or at < row.ends)



def amount(raw, label, minimum, maximum, precision):
    measurement = number(raw, label, minimum, maximum)
    quantized = round(measurement, precision)
    if abs(quantized - measurement) > 1e-9:
        raise ContractError('invalid_precision', label)
    return quantized


def measurements(raw, name):
    if not isinstance(raw, (list,tuple)) or len(raw) != 3:
        raise ContractError('invalid_dimensions', name)
    return tuple(amount(edge, name, .1, 2000, 2) for edge in raw)


def validate_request_filters(submitted):
    checked = {}
    if 'trip_code' in submitted:
        trip_code = submitted['trip_code']
        checked['trip_code'] = text(trip_code, 'trip_code', 120)
    if 'journey_type' in submitted:
        journey_type = submitted['journey_type']
        checked['journey_type'] = (text(journey_type, 'journey_type', 96) if isinstance(journey_type, str) else strings(journey_type, 'journey_type'))
    if 'occupied_namespaces' in submitted:
        occupied_namespaces = submitted['occupied_namespaces']
        checked['occupied_namespaces'] = strings(occupied_namespaces, 'occupied_namespaces')
    if 'expected_wait' in submitted:
        expected_wait = submitted['expected_wait']
        checked['expected_wait'] = number(expected_wait, 'expected_wait', 0, 1_000_000)
    if 'maximum_service_load' in submitted:
        maximum_service_load = submitted['maximum_service_load']
        checked['maximum_service_load'] = amount(maximum_service_load, 'maximum_service_load', 0, 100, 3)
    if 'maximum_channel_steps' in submitted:
        maximum_channel_steps = submitted['maximum_channel_steps']
        checked['maximum_channel_steps'] = amount(maximum_channel_steps, 'maximum_channel_steps', 0, 10000, 0)
    if 'minimum_platform_access' in submitted:
        minimum_platform_access = submitted['minimum_platform_access']
        checked['minimum_platform_access'] = amount(minimum_platform_access, 'minimum_platform_access', 0, 10000, 0)
    if 'min_valid_segments' in submitted:
        min_valid_segments = submitted['min_valid_segments']
        checked['min_valid_segments'] = amount(min_valid_segments, 'min_valid_segments', 0, 10000, 0)
    if 'fare_delta_cap' in submitted:
        fare_delta_cap = submitted['fare_delta_cap']
        checked['fare_delta_cap'] = amount(fare_delta_cap, 'fare_delta_cap', 0, 100000, 2)
    if 'min_seat_slack' in submitted:
        min_seat_slack = submitted['min_seat_slack']
        checked['min_seat_slack'] = amount(min_seat_slack, 'min_seat_slack', 0, 10000, 0)
    if 'max_booking_age' in submitted:
        max_booking_age = submitted['max_booking_age']
        checked['max_booking_age'] = amount(max_booking_age, 'max_booking_age', 0, 10000, 2)
    if 'min_launch_percent' in submitted:
        min_launch_percent = submitted['min_launch_percent']
        checked['min_launch_percent'] = amount(min_launch_percent, 'min_launch_percent', 0, 100, 3)
    if 'expected_trial_band' in submitted:
        expected_trial_band = submitted['expected_trial_band']
        checked['expected_trial_band'] = amount(expected_trial_band, 'expected_trial_band', 0, 10, 0)
    if 'min_eligible_trips' in submitted:
        min_eligible_trips = submitted['min_eligible_trips']
        checked['min_eligible_trips'] = amount(min_eligible_trips, 'min_eligible_trips', 0, 10000, 0)
    if 'exposure_rate_cap' in submitted:
        exposure_rate_cap = submitted['exposure_rate_cap']
        checked['exposure_rate_cap'] = amount(exposure_rate_cap, 'exposure_rate_cap', 0, 100, 3)
    if 'max_lock_conflicts' in submitted:
        max_lock_conflicts = submitted['max_lock_conflicts']
        checked['max_lock_conflicts'] = amount(max_lock_conflicts, 'max_lock_conflicts', 0, 10000, 0)
    if 'requested_namespace_weight' in submitted:
        requested_namespace_weight = submitted['requested_namespace_weight']
        checked['requested_namespace_weight'] = amount(requested_namespace_weight, 'requested_namespace_weight', 0, 10, 0)
    if 'max_closed_checkout' in submitted:
        max_closed_checkout = submitted['max_closed_checkout']
        checked['max_closed_checkout'] = amount(max_closed_checkout, 'max_closed_checkout', 0, 10000, 0)
    if 'min_quiet_duration' in submitted:
        min_quiet_duration = submitted['min_quiet_duration']
        checked['min_quiet_duration'] = amount(min_quiet_duration, 'min_quiet_duration', 0, 10000, 2)
    if 'max_ping_ms' in submitted:
        max_ping_ms = submitted['max_ping_ms']
        checked['max_ping_ms'] = amount(max_ping_ms, 'max_ping_ms', 0, 100000, 2)
    if 'min_guaranteed_desks' in submitted:
        min_guaranteed_desks = submitted['min_guaranteed_desks']
        checked['min_guaranteed_desks'] = amount(min_guaranteed_desks, 'min_guaranteed_desks', 0, 10000, 0)
    if 'max_recent_failures' in submitted:
        max_recent_failures = submitted['max_recent_failures']
        checked['max_recent_failures'] = amount(max_recent_failures, 'max_recent_failures', 0, 10000, 0)
    if 'max_wait_quantile' in submitted:
        max_wait_quantile = submitted['max_wait_quantile']
        checked['max_wait_quantile'] = amount(max_wait_quantile, 'max_wait_quantile', 0, 100000, 3)
    extras = submitted.keys() - checked.keys()
    if extras:
        raise ContractError('unknown_business_field', min(extras))
    return checked

def extract_measurements(row):
    resolved = {}
    if 'train_load' in row:
        train_load = row['train_load']
        resolved['train_load'] = amount(train_load, 'train_load', 0, 100, 3)
    if 'channel_steps' in row:
        channel_steps = row['channel_steps']
        resolved['channel_steps'] = amount(channel_steps, 'channel_steps', 0, 10000, 0)
    if 'platform_reach' in row:
        platform_reach = row['platform_reach']
        resolved['platform_reach'] = amount(platform_reach, 'platform_reach', 0, 10000, 0)
    if 'valid_segments' in row:
        valid_segments = row['valid_segments']
        resolved['valid_segments'] = amount(valid_segments, 'valid_segments', 0, 10000, 0)
    if 'fare_delta' in row:
        fare_delta = row['fare_delta']
        resolved['fare_delta'] = amount(fare_delta, 'fare_delta', 0, 100000, 2)
    if 'seat_slack' in row:
        seat_slack = row['seat_slack']
        resolved['seat_slack'] = amount(seat_slack, 'seat_slack', 0, 10000, 0)
    if 'booking_age' in row:
        booking_age = row['booking_age']
        resolved['booking_age'] = amount(booking_age, 'booking_age', 0, 10000, 2)
    if 'release_percent' in row:
        release_percent = row['release_percent']
        resolved['release_percent'] = amount(release_percent, 'release_percent', 0, 100, 3)
    if 'trial_band' in row:
        trial_band = row['trial_band']
        resolved['trial_band'] = amount(trial_band, 'trial_band', 0, 10, 0)
    if 'eligible_trips' in row:
        eligible_trips = row['eligible_trips']
        resolved['eligible_trips'] = amount(eligible_trips, 'eligible_trips', 0, 10000, 0)
    if 'exposure_rate' in row:
        exposure_rate = row['exposure_rate']
        resolved['exposure_rate'] = amount(exposure_rate, 'exposure_rate', 0, 100, 3)
    if 'lock_conflicts' in row:
        lock_conflicts = row['lock_conflicts']
        resolved['lock_conflicts'] = amount(lock_conflicts, 'lock_conflicts', 0, 10000, 0)
    if 'namespace_weight' in row:
        namespace_weight = row['namespace_weight']
        resolved['namespace_weight'] = amount(namespace_weight, 'namespace_weight', 0, 10, 0)
    if 'closed_checkout' in row:
        closed_checkout = row['closed_checkout']
        resolved['closed_checkout'] = amount(closed_checkout, 'closed_checkout', 0, 10000, 0)
    if 'quiet_duration' in row:
        quiet_duration = row['quiet_duration']
        resolved['quiet_duration'] = amount(quiet_duration, 'quiet_duration', 0, 10000, 2)
    if 'ping_ms' in row:
        ping_ms = row['ping_ms']
        resolved['ping_ms'] = amount(ping_ms, 'ping_ms', 0, 100000, 2)
    if 'guaranteed_desks' in row:
        guaranteed_desks = row['guaranteed_desks']
        resolved['guaranteed_desks'] = amount(guaranteed_desks, 'guaranteed_desks', 0, 10000, 0)
    if 'recent_failures' in row:
        recent_failures = row['recent_failures']
        resolved['recent_failures'] = amount(recent_failures, 'recent_failures', 0, 10000, 0)
    if 'wait_quantile' in row:
        wait_quantile = row['wait_quantile']
        resolved['wait_quantile'] = amount(wait_quantile, 'wait_quantile', 0, 100000, 3)
    return resolved
