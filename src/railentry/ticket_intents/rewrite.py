from heapq import heappop, heappush
import re

from ..schema import ContractError, active, number, phrase, terms, validate_request_filters

def resolve_glossary(rows, scope, at, band=None):
    if band == 'station':
        wanted = (scope,)
    elif band == 'global':
        wanted = ('global',)
    else:
        wanted = ('global', scope)
    applicable = [row for row in rows if active(row, at) and row.scope in wanted]
    applicable.sort(key=lambda row: (-(row.scope == scope), -row.priority, -row.starts, row.ref))
    references = {}
    for row in applicable:
        references.setdefault(row.form, row)
    return references


def resolve_terms(query, glossary, matches, expansion_limit=18):
    # Apply longest spans first and expand descendant terms breadth-first per original text.
    roots = sorted((term for term in glossary if matches(query,term)), key=lambda term:(-len(term),term))
    candidates = [(term,(term,)) for term in roots]
    attached, applied, looped = {}, set(), set()
    visited = set()
    for generation in range(6):
        next_wave = []
        for name, origin in candidates:
            if name in visited:
                continue
            tag = glossary[name]
            visited.add(name)
            applied.add(tag.ref)
            for fragment in tag.expansions:
                if fragment in origin:
                    looped.add(fragment)
                    continue
                if fragment not in attached and len(attached)<expansion_limit:
                    attached[fragment] = generation
                if fragment in glossary and fragment in attached:
                    next_wave.append((fragment,(*origin,fragment)))
        if not next_wave or len(attached)>=expansion_limit:
            break
        candidates = next_wave
    return list(attached), sorted(applied), looped


def bounded_phrase(query, form):
    return re.search(r'(?<!\w)' + re.escape(form) + r'(?!\w)', query) is not None


def rewrite(frame, rows):
    normalized = normalize(frame.demand)
    cleaned = strip_facets(frame, normalized)
    station_dictionary = resolve_glossary(rows, frame.demand.scope, frame.demand.at, 'station')
    global_dictionary = resolve_glossary(rows, frame.demand.scope, frame.demand.at, 'global')
    station_expansions, station_rules, station_cycles = resolve_terms(cleaned, station_dictionary, matcher)
    global_expansions, global_rules, global_cycles = resolve_terms(cleaned, global_dictionary, matcher)
    frame.fare_trace['rewritten'] = cleaned
    frame.fare_trace['glossary_rules'] = sorted(set(station_rules) | set(global_rules))
    frame.fare_trace['scoped_glossary_rules'] = {'station': sorted(station_rules), 'global': sorted(global_rules)}
    cycles = station_cycles | global_cycles
    if cycles:
        frame.fare_exclusions['alias_cycle_stopped'] += len(cycles)
    station_tokens = clue_tokens(cleaned, station_expansions)
    global_tokens = clue_tokens(cleaned, global_expansions)
    frame.station_terms = station_tokens[:40]
    frame.global_terms = global_tokens[:40]
    frame.ticket_terms = tuple(dict.fromkeys((*station_tokens, *global_tokens)))[:40]
    annotate(frame, cleaned, station_expansions, global_expansions)


def clue_tokens(query, expansions):
    return tuple(dict.fromkeys(token for form in (query, *expansions) for token in terms(form)))


def normalize(demand):
    return phrase(re.sub(r'车次\s*([gdzkt][0-9]+)', r'\1', demand.query, flags=re.I))


def matcher(query, form):
    return bounded_phrase(query, form)


def annotate(frame, cleaned, station_expansions, global_expansions):
    if frame.fare_trace.get('glossary_rules'):
        frame.fare_trace['expansion_count'] = len(set(station_expansions) | set(global_expansions))
        frame.fare_trace['scoped_expansion_count'] = {
            'station': len(station_expansions), 'global': len(global_expansions)}


UNIT_TOKENS = {'件': ('件','units'), 'count': ('count','pcs'), 'h': ('h','小时'), 'mm': ('mm','毫米'),
               'Nm3/h': ('nm3/h','标方每小时'), 'kPa': ('kpa','千帕'), 'percent': ('%','％'),
               'Nm': ('nm','牛米'), 'grade': ('grade','级'), 'legs': ('legs','段'), 'days': ('d','天'),
               'records': ('records','条'), 'm': ('m','米'), 'deg': ('°','度'), 'Hz': ('hz','赫兹'),
               'parts': ('parts','份'), 'ratio': ('ratio','倍'), '册': ('册',), 'km': ('km','千米'),
               '张': ('张',), 'kW': ('kw','千瓦'), 'm/s': ('m/s','米每秒'), 'min': ('min','分钟'),
               'C': ('c','℃','摄氏度'), 'cm': ('cm','厘米'), 'kg': ('kg','千克'), 'kg/m3': ('kg/m3','千克每立方米'),
               '元': ('元',), '千元': ('千元',), '百人': ('百人',), '行': ('行',), '个': ('个',),
               '人': ('人',), '处': ('处',), 's': ('s','秒'), 'lph': ('l/h','升每小时'), 'years': ('y','年'),
               'months': ('months','月'), 'N': ('n','牛'), 'ms': ('ms','毫秒'), 'minutes': ('min','分钟'),
               'dB': ('db','分贝'), 'chars': ('chars','字符'), '晚': ('晚','夜')}


def decode_quantity(raw, unit):
    source = phrase(raw)
    accepted = sorted(UNIT_TOKENS[unit], key=len, reverse=True)
    for suffix in accepted:
        if source.endswith(suffix):
            source = source[:-len(suffix)].strip()
            break
    if not re.fullmatch(r'(?:[0-9]{1,7})(?:\.[0-9]{1,4})?', source):
        raise ContractError('invalid_query_measurement', raw)
    return number(float(source), unit, 0, 1_000_000)


MEASUREMENT_FIELDS = {
    'maximum_service_load': 'percent',
    'maximum_channel_steps': 'count',
    'minimum_platform_access': 'count',
    'min_valid_segments': 'count',
    'fare_delta_cap': '元',
    'min_seat_slack': 'count',
    'max_booking_age': 'min',
    'min_launch_percent': 'percent',
    'expected_trial_band': 'grade',
    'min_eligible_trips': 'count',
    'exposure_rate_cap': 'percent',
    'max_lock_conflicts': 'count',
    'requested_namespace_weight': 'grade',
    'max_closed_checkout': 'count',
    'min_quiet_duration': 'min',
    'max_ping_ms': 'ms',
    'min_guaranteed_desks': 'count',
    'max_recent_failures': 'count',
    'max_wait_quantile': 's',
}


def strip_facets(frame, normalized):
    markers = re.compile(r'(?<!\w)([a-z][a-z0-9_]{2,63})\s*[=:]\s*([^ \t,;，；]+)')
    configured = {}
    parts = []
    previous = 0
    for marker in markers.finditer(normalized):
        name, raw = marker.group(1, 2)
        if name not in MEASUREMENT_FIELDS:
            continue
        if name in configured:
            raise ContractError('duplicate_query_measurement', name)
        configured[name] = decode_quantity(raw, MEASUREMENT_FIELDS[name])
        parts.append(normalized[previous:marker.start()])
        previous = marker.end()
    parts.append(normalized[previous:])
    for name, inferred in configured.items():
        if name in frame.demand.journey_facts and frame.demand.journey_facts[name] != inferred:
            raise ContractError('conflicting_query_measurement', name)
    if configured:
        from dataclasses import replace
        effective = validate_request_filters(configured | frame.demand.journey_facts)
        frame.demand = replace(frame.demand, journey_facts=effective)
        frame.fare_trace['quantities'] = configured
    return phrase(' '.join(parts))
