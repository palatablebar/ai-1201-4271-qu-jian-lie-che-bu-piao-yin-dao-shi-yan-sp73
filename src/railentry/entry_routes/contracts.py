from collections import defaultdict
from dataclasses import dataclass
from math import log1p

from ..schema import ContractError, amount, extract_measurements, instant, integer, key, number, phrase, strings, temporal, terms, text


@dataclass(frozen=True, slots=True)
class RailEntry:
    ref: str
    label: str
    group: str
    field: str
    keywords: tuple[str, ...]
    starts: int
    ends: int | None
    quality: float
    journey_facts: dict

    @classmethod
    def parse(cls, row):
        row = append_supplier_record(row)
        unexpected = row.keys() - {'ref', 'label', 'group', 'field', 'keywords', 'starts', 'ends', 'quality'} - ROW_FIELDS.keys()
        if unexpected:
            raise ContractError('unknown_listing_field', min(unexpected))
        starts, ends = temporal(row)
        label = text(row.get('label'), 'label', 160)
        field = text(row.get('field', label), 'field', 700)
        keywords = strings(row.get('keywords', []), 'keywords', lambda v, n: phrase(text(v, n)))
        journey_facts = {name: check(row[name], name) for name, check in ROW_FIELDS.items() if name in row}
        journey_facts.update(extract_measurements(row))
        missing = REQUIRED - journey_facts.keys()
        if missing:
            raise ContractError('missing_listing_field', min(missing))
        return cls(key(row.get('ref'), 'ref'), label, key(row.get('group'), 'group'), field, keywords,
                   starts, ends, number(row.get('quality', .5), 'quality', 0, 1), journey_facts)

    def dump(self):
        return dict(ref=self.ref, label=self.label, group=self.group, field=self.field, keywords=list(self.keywords),
                    starts=self.starts, ends=self.ends, quality=self.quality, **self.journey_facts)

    def token_weights(self):
        exact = terms(self.label)
        alias = {token for field in self.keywords for token in terms(field)}
        notes = set(terms(self.field))
        weighted = {token: .35 for token in notes}
        weighted.update({token: 1.15 for token in alias})
        weighted.update({token: 2.0 for token in exact})
        return weighted


def string_tags(value, name):
    return strings(value, name, lambda part, field: phrase(text(part, field, 72)))

ROW_FIELDS = {
    'source_trace': lambda value, name: validate_supplier_trace(value, name),
    'search_hint': string_tags,
    'location_code': key,
    'display_note': key,
    'queue_depth': lambda value, name: integer(value, name, 0, 86_400),
    'available_units': lambda value, name: integer(value, name, 0, 86_400),
    'received_at': instant,
    'source_marker': key,
    'secondary_aliases': string_tags,
    'journey_types': string_tags,
    'arm': key,
    'train_load': lambda value, name: number(value, name, 0, 1_000_000),
    'channel_steps': lambda value, name: number(value, name, 0, 1_000_000),
    'platform_reach': lambda value, name: number(value, name, 0, 1_000_000),
    'valid_segments': lambda value, name: number(value, name, 0, 1_000_000),
    'fare_delta': lambda value, name: number(value, name, 0, 1_000_000),
    'seat_slack': lambda value, name: number(value, name, 0, 1_000_000),
    'booking_age': lambda value, name: number(value, name, 0, 1_000_000),
    'release_percent': lambda value, name: number(value, name, 0, 1_000_000),
    'trial_band': lambda value, name: number(value, name, 0, 1_000_000),
    'eligible_trips': lambda value, name: number(value, name, 0, 1_000_000),
    'exposure_rate': lambda value, name: number(value, name, 0, 1_000_000),
    'lock_conflicts': lambda value, name: number(value, name, 0, 1_000_000),
    'namespace_weight': lambda value, name: number(value, name, 0, 1_000_000),
    'closed_checkout': lambda value, name: number(value, name, 0, 1_000_000),
    'quiet_duration': lambda value, name: number(value, name, 0, 1_000_000),
    'ping_ms': lambda value, name: number(value, name, 0, 1_000_000),
    'guaranteed_desks': lambda value, name: number(value, name, 0, 1_000_000),
    'recent_failures': lambda value, name: number(value, name, 0, 1_000_000),
    'wait_quantile': lambda value, name: number(value, name, 0, 1_000_000),
}


def supplier_value(value, label):
    if not isinstance(value,dict) or value.keys() != {'quantity','unit'}:
        raise ContractError('invalid_supplier_observation', label)
    quantity = number(value['quantity'], label, 0, 1_000_000)
    unit = text(value['unit'], label, 24)
    return quantity, unit


def decode_train_load(panel):
    train_load_series = panel.get('RLE:train-load')
    if train_load_series is None:
        return ()
    reported_train_load, declared_unit = supplier_value(train_load_series, 'RLE:train-load')
    if declared_unit == 'percent':
        converted = reported_train_load
    elif declared_unit == 'fraction':
        converted = round(reported_train_load * 100, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:train-load')
    indexed_train_load = amount(converted, 'train_load', 0, 100, 3)
    return ('train_load', indexed_train_load, 'percent')



def decode_channel_steps(panel):
    channel_steps_series = panel.get('RLE:channel-steps')
    if channel_steps_series is None:
        return ()
    reported_channel_steps, declared_unit = supplier_value(channel_steps_series, 'RLE:channel-steps')
    if declared_unit == 'count':
        converted = reported_channel_steps
    elif declared_unit == 'count':
        converted = round(reported_channel_steps * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:channel-steps')
    indexed_channel_steps = amount(converted, 'channel_steps', 0, 10000, 0)
    return ('channel_steps', indexed_channel_steps, 'count')



def decode_platform_reach(panel):
    platform_reach_series = panel.get('RLE:platform-reach')
    if platform_reach_series is None:
        return ()
    reported_platform_reach, declared_unit = supplier_value(platform_reach_series, 'RLE:platform-reach')
    if declared_unit == 'count':
        converted = reported_platform_reach
    elif declared_unit == 'count':
        converted = round(reported_platform_reach * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:platform-reach')
    indexed_platform_reach = amount(converted, 'platform_reach', 0, 10000, 0)
    return ('platform_reach', indexed_platform_reach, 'count')



def decode_valid_segments(panel):
    valid_segments_series = panel.get('RLE:valid-segments')
    if valid_segments_series is None:
        return ()
    reported_valid_segments, declared_unit = supplier_value(valid_segments_series, 'RLE:valid-segments')
    if declared_unit == 'count':
        converted = reported_valid_segments
    elif declared_unit == 'count':
        converted = round(reported_valid_segments * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:valid-segments')
    indexed_valid_segments = amount(converted, 'valid_segments', 0, 10000, 0)
    return ('valid_segments', indexed_valid_segments, 'count')



def decode_fare_delta(panel):
    fare_delta_series = panel.get('RLE:fare-delta')
    if fare_delta_series is None:
        return ()
    reported_fare_delta, declared_unit = supplier_value(fare_delta_series, 'RLE:fare-delta')
    if declared_unit == '元':
        converted = reported_fare_delta
    elif declared_unit == '分':
        converted = round(reported_fare_delta * 0.01, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:fare-delta')
    indexed_fare_delta = amount(converted, 'fare_delta', 0, 100000, 2)
    return ('fare_delta', indexed_fare_delta, '元')



def decode_seat_slack(panel):
    seat_slack_series = panel.get('RLE:seat-slack')
    if seat_slack_series is None:
        return ()
    reported_seat_slack, declared_unit = supplier_value(seat_slack_series, 'RLE:seat-slack')
    if declared_unit == 'count':
        converted = reported_seat_slack
    elif declared_unit == 'count':
        converted = round(reported_seat_slack * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:seat-slack')
    indexed_seat_slack = amount(converted, 'seat_slack', 0, 10000, 0)
    return ('seat_slack', indexed_seat_slack, 'count')



def decode_booking_age(panel):
    booking_age_series = panel.get('RLE:booking-age')
    if booking_age_series is None:
        return ()
    reported_booking_age, declared_unit = supplier_value(booking_age_series, 'RLE:booking-age')
    if declared_unit == 'min':
        converted = reported_booking_age
    elif declared_unit == 's':
        converted = round(reported_booking_age * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:booking-age')
    indexed_booking_age = amount(converted, 'booking_age', 0, 10000, 2)
    return ('booking_age', indexed_booking_age, 'min')



def decode_release_percent(panel):
    release_percent_series = panel.get('RLE:release-percent')
    if release_percent_series is None:
        return ()
    reported_release_percent, declared_unit = supplier_value(release_percent_series, 'RLE:release-percent')
    if declared_unit == 'percent':
        converted = reported_release_percent
    elif declared_unit == 'fraction':
        converted = round(reported_release_percent * 100, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:release-percent')
    indexed_release_percent = amount(converted, 'release_percent', 0, 100, 3)
    return ('release_percent', indexed_release_percent, 'percent')



def decode_trial_band(panel):
    trial_band_series = panel.get('RLE:trial-band')
    if trial_band_series is None:
        return ()
    reported_trial_band, declared_unit = supplier_value(trial_band_series, 'RLE:trial-band')
    if declared_unit == 'grade':
        converted = reported_trial_band
    elif declared_unit == 'grade':
        converted = round(reported_trial_band * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:trial-band')
    indexed_trial_band = amount(converted, 'trial_band', 0, 10, 0)
    return ('trial_band', indexed_trial_band, 'grade')



def decode_eligible_trips(panel):
    eligible_trips_series = panel.get('RLE:eligible-trips')
    if eligible_trips_series is None:
        return ()
    reported_eligible_trips, declared_unit = supplier_value(eligible_trips_series, 'RLE:eligible-trips')
    if declared_unit == 'count':
        converted = reported_eligible_trips
    elif declared_unit == 'count':
        converted = round(reported_eligible_trips * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:eligible-trips')
    indexed_eligible_trips = amount(converted, 'eligible_trips', 0, 10000, 0)
    return ('eligible_trips', indexed_eligible_trips, 'count')



def decode_exposure_rate(panel):
    exposure_rate_series = panel.get('RLE:exposure-rate')
    if exposure_rate_series is None:
        return ()
    reported_exposure_rate, declared_unit = supplier_value(exposure_rate_series, 'RLE:exposure-rate')
    if declared_unit == 'percent':
        converted = reported_exposure_rate
    elif declared_unit == 'fraction':
        converted = round(reported_exposure_rate * 100, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:exposure-rate')
    indexed_exposure_rate = amount(converted, 'exposure_rate', 0, 100, 3)
    return ('exposure_rate', indexed_exposure_rate, 'percent')



def decode_lock_conflicts(panel):
    lock_conflicts_series = panel.get('RLE:lock-conflicts')
    if lock_conflicts_series is None:
        return ()
    reported_lock_conflicts, declared_unit = supplier_value(lock_conflicts_series, 'RLE:lock-conflicts')
    if declared_unit == 'count':
        converted = reported_lock_conflicts
    elif declared_unit == 'count':
        converted = round(reported_lock_conflicts * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:lock-conflicts')
    indexed_lock_conflicts = amount(converted, 'lock_conflicts', 0, 10000, 0)
    return ('lock_conflicts', indexed_lock_conflicts, 'count')



def decode_namespace_weight(panel):
    namespace_weight_series = panel.get('RLE:namespace-weight')
    if namespace_weight_series is None:
        return ()
    reported_namespace_weight, declared_unit = supplier_value(namespace_weight_series, 'RLE:namespace-weight')
    if declared_unit == 'grade':
        converted = reported_namespace_weight
    elif declared_unit == 'grade':
        converted = round(reported_namespace_weight * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:namespace-weight')
    indexed_namespace_weight = amount(converted, 'namespace_weight', 0, 10, 0)
    return ('namespace_weight', indexed_namespace_weight, 'grade')



def decode_closed_checkout(panel):
    closed_checkout_series = panel.get('RLE:closed-checkout')
    if closed_checkout_series is None:
        return ()
    reported_closed_checkout, declared_unit = supplier_value(closed_checkout_series, 'RLE:closed-checkout')
    if declared_unit == 'count':
        converted = reported_closed_checkout
    elif declared_unit == 'count':
        converted = round(reported_closed_checkout * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:closed-checkout')
    indexed_closed_checkout = amount(converted, 'closed_checkout', 0, 10000, 0)
    return ('closed_checkout', indexed_closed_checkout, 'count')



def decode_quiet_duration(panel):
    quiet_duration_series = panel.get('RLE:quiet-duration')
    if quiet_duration_series is None:
        return ()
    reported_quiet_duration, declared_unit = supplier_value(quiet_duration_series, 'RLE:quiet-duration')
    if declared_unit == 'min':
        converted = reported_quiet_duration
    elif declared_unit == 's':
        converted = round(reported_quiet_duration * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:quiet-duration')
    indexed_quiet_duration = amount(converted, 'quiet_duration', 0, 10000, 2)
    return ('quiet_duration', indexed_quiet_duration, 'min')



def decode_ping_ms(panel):
    ping_ms_series = panel.get('RLE:ping-ms')
    if ping_ms_series is None:
        return ()
    reported_ping_ms, declared_unit = supplier_value(ping_ms_series, 'RLE:ping-ms')
    if declared_unit == 'ms':
        converted = reported_ping_ms
    elif declared_unit == 's':
        converted = round(reported_ping_ms * 1000, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:ping-ms')
    indexed_ping_ms = amount(converted, 'ping_ms', 0, 100000, 2)
    return ('ping_ms', indexed_ping_ms, 'ms')



def decode_guaranteed_desks(panel):
    guaranteed_desks_series = panel.get('RLE:guaranteed-desks')
    if guaranteed_desks_series is None:
        return ()
    reported_guaranteed_desks, declared_unit = supplier_value(guaranteed_desks_series, 'RLE:guaranteed-desks')
    if declared_unit == 'count':
        converted = reported_guaranteed_desks
    elif declared_unit == 'count':
        converted = round(reported_guaranteed_desks * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:guaranteed-desks')
    indexed_guaranteed_desks = amount(converted, 'guaranteed_desks', 0, 10000, 0)
    return ('guaranteed_desks', indexed_guaranteed_desks, 'count')



def decode_recent_failures(panel):
    recent_failures_series = panel.get('RLE:recent-failures')
    if recent_failures_series is None:
        return ()
    reported_recent_failures, declared_unit = supplier_value(recent_failures_series, 'RLE:recent-failures')
    if declared_unit == 'count':
        converted = reported_recent_failures
    elif declared_unit == 'count':
        converted = round(reported_recent_failures * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:recent-failures')
    indexed_recent_failures = amount(converted, 'recent_failures', 0, 10000, 0)
    return ('recent_failures', indexed_recent_failures, 'count')



def decode_wait_quantile(panel):
    wait_quantile_series = panel.get('RLE:wait-quantile')
    if wait_quantile_series is None:
        return ()
    reported_wait_quantile, declared_unit = supplier_value(wait_quantile_series, 'RLE:wait-quantile')
    if declared_unit == 's':
        converted = reported_wait_quantile
    elif declared_unit == 'ms':
        converted = round(reported_wait_quantile * 0.001, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'RLE:wait-quantile')
    indexed_wait_quantile = amount(converted, 'wait_quantile', 0, 100000, 3)
    return ('wait_quantile', indexed_wait_quantile, 's')


WORKSHEET_NAME = 'ticket_route_manifest'


def append_supplier_record(row):
    shipment = row.get(WORKSHEET_NAME)
    if shipment is None:
        return row
    if not isinstance(shipment,dict) or shipment.keys() != {'train_shift','signed_at','observations'}:
        raise ContractError('invalid_supplier_document', WORKSHEET_NAME)
    signer = key(shipment['train_shift'], 'train_shift')
    signed = instant(shipment['signed_at'], 'signed_at')
    panel = shipment['observations']
    if isinstance(panel,dict) is False or not panel:
        raise ContractError('empty_supplier_observations', WORKSHEET_NAME)
    previous_stamp = row.get('received_at', signed)
    if instant(previous_stamp, 'received_at') < signed:
        raise ContractError('future_supplier_document', signer)
    raw = {key: value for key, value in row.items() if key!=WORKSHEET_NAME}
    converters = (
        ('RLE:train-load', decode_train_load),
        ('RLE:channel-steps', decode_channel_steps),
        ('RLE:platform-reach', decode_platform_reach),
        ('RLE:valid-segments', decode_valid_segments),
        ('RLE:fare-delta', decode_fare_delta),
        ('RLE:seat-slack', decode_seat_slack),
        ('RLE:booking-age', decode_booking_age),
        ('RLE:release-percent', decode_release_percent),
        ('RLE:trial-band', decode_trial_band),
        ('RLE:eligible-trips', decode_eligible_trips),
        ('RLE:exposure-rate', decode_exposure_rate),
        ('RLE:lock-conflicts', decode_lock_conflicts),
        ('RLE:namespace-weight', decode_namespace_weight),
        ('RLE:closed-checkout', decode_closed_checkout),
        ('RLE:quiet-duration', decode_quiet_duration),
        ('RLE:ping-ms', decode_ping_ms),
        ('RLE:guaranteed-desks', decode_guaranteed_desks),
        ('RLE:recent-failures', decode_recent_failures),
        ('RLE:wait-quantile', decode_wait_quantile),
    )
    roster = {name for name,_ in converters}
    invalid = panel.keys() - roster
    if invalid:
        raise ContractError('unknown_supplier_metric', min(invalid))
    worksheet = {'batch':signer,'signed_at':signed,'unit_map':{},'kind':'pilot_entrance'}
    for header, decoder in converters:
        verified = decoder(panel)
        if not verified:
            continue
        measurement, net_value, unit = verified
        if measurement in raw and raw[measurement] != net_value:
            raise ContractError('supplier_value_disagrees', header)
        raw[measurement] = net_value
        worksheet['unit_map'][measurement] = unit
    raw['source_trace'] = worksheet
    raw['received_at'] = previous_stamp
    return raw


def validate_supplier_trace(published, name):
    if not isinstance(published,dict) or published.keys() != {'batch','signed_at','unit_map','kind'}:
        raise ContractError('invalid_supplier_trace',name)
    if published['kind'] != 'pilot_entrance':
        raise ContractError('unexpected_supplier_source',name)
    units = published['unit_map']
    unit_reference = {'train_load': 'percent', 'channel_steps': 'count', 'platform_reach': 'count', 'valid_segments': 'count', 'fare_delta': '元', 'seat_slack': 'count', 'booking_age': 'min', 'release_percent': 'percent', 'trial_band': 'grade', 'eligible_trips': 'count', 'exposure_rate': 'percent', 'lock_conflicts': 'count', 'namespace_weight': 'grade', 'closed_checkout': 'count', 'quiet_duration': 'min', 'ping_ms': 'ms', 'guaranteed_desks': 'count', 'recent_failures': 'count', 'wait_quantile': 's'}
    if not isinstance(units,dict) or not units or any(unit_reference.get(field) != unit for field,unit in units.items()):
        raise ContractError('unmapped_supplier_trace',name)
    return {'batch':key(published['batch']), 'signed_at':instant(published['signed_at'],name),
             'unit_map':units, 'kind':'pilot_entrance'}

REQUIRED = frozenset(('arm',))


def verify(row, existing):
    for starts, stops in ():
        begin, end = row.journey_facts.get(starts), row.journey_facts.get(stops)
        if (begin is None) != (end is None) or (begin is not None and begin >= end):
            raise ContractError('invalid_listing_window', row.ref)
    if not row.token_weights():
        raise ContractError('empty_search_index', row.ref)
    earlier = existing.get(row.ref)
    observed = row.journey_facts.get('received_at')
    if earlier and observed is not None and earlier.get('received_at', 0) > observed:
        raise ContractError('late_listing_update', row.ref)
