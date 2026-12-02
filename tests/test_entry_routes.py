import json
from pathlib import Path
from unittest import TestCase

from railentry.schema import FareInquiry, FareDestination, TicketReview
from railentry.entry_routes import service
from railentry.entry_routes import retrieval as engine
from railentry.entry_routes.retrieval import ORIGIN_GLOBAL, ORIGIN_STATION
from railentry.ticket_intents import service as intent_service
from railentry.ticket_entry import service as delivery_service


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'interval_fare_entries.json').read_text(encoding='utf-8'))
ROWS = DATA['seed']['operations']['entry_routes']
BASE_FACTS = ('trip_code', 'journey_type', 'occupied_namespaces')
CLOCK = DATA['demand']['at']


def incoming(at=CLOCK, **journey_facts):
    request = DATA['demand'] | {'at': at, 'facts': {name: value for name, value in DATA['demand']['facts'].items()
                                                    if name in BASE_FACTS} | journey_facts}
    return TicketReview(FareInquiry.parse(request))


def custom_incoming(query, scope='desk'):
    request = {'query': query, 'at': CLOCK, 'actor': 'operator', 'scope': scope, 'limit': 10,
               'facts': {}, 'thread': None}
    return TicketReview(FareInquiry.parse(request))


def listing(ref, label, keywords, location_code=None):
    row = {'ref': ref, 'label': label, 'group': 'north', 'field': label,
           'keywords': keywords, 'starts': 0, 'arm': 'desk'}
    if location_code:
        row['location_code'] = location_code
    return row


def intent(ref, term, expansions, scope):
    return {'ref': ref, 'form': term, 'expansions': expansions,
            'scope': scope, 'starts': 0}


def run_recall(frame, intents, entries):
    intent_service.evaluate(frame, intents)
    service.evaluate(frame, entries)
    return frame


class TestBusinessRules(TestCase):
    def test_reject_duplicate_references(self):
        # TRAP-14: same sheet has two competing updates for a single business key.
        updates = [ROWS[0], ROWS[0]]
        stored, denied = service.apply_patch([], updates, 1)
        self.assertEqual(stored, [])
        self.assertEqual([row['code'] for row in denied], ['duplicate_patch_key'] * 2)

    def test_all_supplied_rows_round_trip(self):
        stored, denied = service.apply_patch([], ROWS, 1)
        self.assertEqual(denied, [])
        self.assertEqual(len(stored), len(ROWS))
        actual = [type(row['ref']) for row in stored]
        self.assertEqual(actual, [str] * len(ROWS))

    def test_tombstone_writes_one_record(self):
        stored, _ = service.apply_patch([], ROWS, 1)
        after, denied = service.apply_patch(stored, [{'ref': ROWS[0]['ref'], 'delete': True}], 2)
        self.assertEqual(denied, [])
        self.assertEqual(len(after), len(stored) - 1)
        self.assertNotIn(ROWS[0]['ref'], {row['ref'] for row in after})


    def test_visibility_clock(self):
        # TRAP-42: a future record cannot influence the current decision.
        frame = incoming()
        frame.ticket_terms = tuple(ROWS[0]['keywords'])
        frame.internal['grants'] = {entry.get('access_class') for entry in ROWS}
        frame.fare_trace['rewritten'] = frame.demand.query
        service.evaluate(frame, ROWS)
        self.assertIn(ROWS[0]['ref'], frame.eligible_entries)
        self.assertNotIn(ROWS[-1]['ref'], frame.eligible_entries)
        frame.withdrawn.add(ROWS[0]['ref'])
        frame.eligible_entries.clear()
        service.evaluate(frame, ROWS)
        self.assertNotIn(ROWS[0]['ref'], frame.eligible_entries)

    def test_reciprocal_ranking(self):
        # TRAP-50: a higher raw-score scale does not alter rank fusion; ignore repeated keys.
        merged = engine.reciprocal(((2, ('b','a','a')), (1, ('a','b','c'))))
        bias = engine.RRF_OFFSET if hasattr(engine, 'RRF_OFFSET') else engine.rank_offset()
        self.assertAlmostEqual(merged['b'], 2 / (bias + 1) + 1 / (bias + 2))
        self.assertAlmostEqual(merged['a'], 2 / (bias + 2) + 1 / (bias + 1))
        self.assertLess(merged['c'], merged['a'])

    def test_index_emits_only_distinct_token_keys(self):
        pairs = list(service.index_rows(ROWS))
        self.assertEqual(len(set(pairs)), len(pairs))
        self.assertGreater(len(pairs), len(ROWS))

    def test_station_and_global_glossaries_feed_separate_lanes(self):
        # The same short name points at different entrances on the desk glossary and the
        # global glossary; each entrance must keep its own recall origin instead of merging.
        frame = custom_incoming('补票')
        intents = [intent('desk-term', '补票', ['站台窗口'], 'desk'),
                   intent('global-term', '补票', ['通用页面'], 'global')]
        entries = [listing('desk-entry', '站内补票服务台', ['站台窗口']),
                   listing('global-entry', '通用补票页面', ['通用页面'])]
        run_recall(frame, intents, entries)
        self.assertEqual(frame.lexical_origins['desk-entry'], ORIGIN_STATION)
        self.assertEqual(frame.lexical_origins['global-entry'], ORIGIN_GLOBAL)
        self.assertIn('站台窗口', frame.station_terms)
        self.assertNotIn('通用页面', frame.station_terms)
        self.assertIn('通用页面', frame.global_terms)
        self.assertNotIn('站台窗口', frame.global_terms)

    def test_exact_label_hit_is_anchored_to_station_lane(self):
        # A verbatim label match must stay a station entrance even when only the global
        # glossary carries a token that reaches it, so global re-issues cannot reshuffle it.
        frame = custom_incoming('通用页面')
        intents = [intent('global-term', '通用页面', ['无关词'], 'global')]
        entries = [listing('global-entry', '通用页面', ['通用页面'])]
        run_recall(frame, intents, entries)
        self.assertEqual(frame.lexical_origins['global-entry'], ORIGIN_STATION)
        self.assertEqual(frame.fare_trace['exact_anchors'], ['global-entry'])
        self.assertIn('global-entry', frame.fare_trace['lexical_lanes']['exact_anchors'])

    def test_withdrawn_entrance_is_never_recalled(self):
        # Withdrawal outranks every recall lane, including the global fallback lane.
        frame = custom_incoming('补票')
        intents = [intent('global-term', '补票', ['通用页面'], 'global')]
        entries = [listing('global-entry', '通用补票页面', ['通用页面'])]
        frame.withdrawn.add('global-entry')
        run_recall(frame, intents, entries)
        self.assertNotIn('global-entry', frame.eligible_entries)
        self.assertNotIn('global-entry', frame.lexical_origins)

    def test_global_glossary_reissue_does_not_drop_exact_hit(self):
        # Re-issuing the global glossary with a fresh expansion must not remove an entrance
        # whose label matches the raw query verbatim.
        frame = custom_incoming('通用页面')
        first = [intent('global-term', '通用页面', ['旧版展开'], 'global')]
        revised = [intent('global-term', '通用页面', ['全新展开'], 'global')]
        entries = [listing('exact-entry', '通用页面', ['通用页面'])]
        run_recall(frame, first, entries)
        self.assertIn('exact-entry', frame.eligible_entries)
        again = custom_incoming('通用页面')
        run_recall(again, revised, entries)
        self.assertIn('exact-entry', again.eligible_entries)
        self.assertEqual(again.lexical_origins['exact-entry'], ORIGIN_STATION)
