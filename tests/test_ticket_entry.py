import json
from pathlib import Path
from unittest import TestCase

from railentry.schema import FareInquiry, FareDestination, TicketReview
from railentry.ticket_entry import service
from railentry.ticket_entry import publication as engine
from railentry.entry_routes.retrieval import ORIGIN_GLOBAL, ORIGIN_STATION


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'interval_fare_entries.json').read_text(encoding='utf-8'))
ROWS = DATA['seed']['operations']['ticket_entry']
BASE_FACTS = ('trip_code', 'journey_type', 'occupied_namespaces')
CLOCK = DATA['demand']['at']


def incoming(at=CLOCK, **journey_facts):
    request = DATA['demand'] | {'at': at, 'facts': {name: value for name, value in DATA['demand']['facts'].items()
                                                    if name in BASE_FACTS} | journey_facts}
    return TicketReview(FareInquiry.parse(request))


def frame_with(origins):
    frame = incoming()
    frame.lexical_origins = dict(origins)
    frame.eligible_entries = {
        ref: FareDestination(ref, f'label-{ref}', 'north', {}).vote('match', 1.0)
        for ref in origins
    }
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


    def test_empty_decision(self):
        # TRAP-43: a result with no entries has an explicit empty business action.
        result = incoming()
        service.evaluate(result, ROWS)
        self.assertEqual(result.assigned_routes, [])
        self.assertTrue(result.fare_trace['decision'].endswith('_no_action'))

    def test_output_rejects_below_minimum(self):
        result = incoming()
        result.eligible_entries['weak'] = FareDestination('weak', 'evidence', 'one', {}).vote('match', -1.)
        service.evaluate(result, ROWS)
        self.assertEqual(result.fare_exclusions['below_evidence_floor'], 1)
        self.assertEqual(result.assigned_routes, [])

    def test_publication_respects_group_cap(self):
        result = incoming()
        result.eligible_entries = {ref: FareDestination(ref, 'available', 'north', {}).vote('match', float(score))
                          for score, ref in enumerate(('key-a', 'key-b', 'key-c'), 1)}
        service.evaluate(result, [dict(ROWS[0], group_cap=1)])
        self.assertEqual([row['ref'] for row in result.assigned_routes], ['key-c'])
        self.assertEqual(result.fare_exclusions['publication_group_limit'], 2)

    def test_station_recall_withholds_global_only_entrances(self):
        # A partial station glossary must not be blended with global meanings: while a
        # station-recalled entrance survives, global-only entrances are withheld.
        result = frame_with({'desk-entry': ORIGIN_STATION, 'global-entry': ORIGIN_GLOBAL})
        service.evaluate(result, ROWS)
        self.assertEqual([row['ref'] for row in result.assigned_routes], ['desk-entry'])
        self.assertNotIn('global-entry', result.eligible_entries)
        self.assertEqual(result.fare_exclusions['station_glossary_preferred'], 1)
        self.assertEqual(result.fare_trace['station_guard']['withheld'], ['global-entry'])

    def test_global_entrances_open_when_station_recall_loses_eligibility(self):
        # Once every station-recalled entrance is rejected downstream, eligible global
        # entrances take over instead of returning an empty action.
        result = frame_with({'desk-entry': ORIGIN_STATION, 'global-entry': ORIGIN_GLOBAL})
        result.reject('desk-entry', 'journey_excluded')
        service.evaluate(result, ROWS)
        self.assertEqual([row['ref'] for row in result.assigned_routes], ['global-entry'])
        self.assertNotIn('station_glossary_preferred', result.fare_exclusions)
        self.assertNotIn('station_guard', result.fare_trace)

    def test_global_fallback_never_revives_withdrawn_entrance(self):
        # A withdrawn entrance is absent from eligible entries; the fallback cannot release it.
        result = frame_with({'global-entry': ORIGIN_GLOBAL})
        result.withdrawn.add('global-entry')
        result.eligible_entries.pop('global-entry', None)
        service.evaluate(result, ROWS)
        self.assertEqual(result.assigned_routes, [])
        self.assertTrue(result.fare_trace['decision'].endswith('_no_action'))

    def test_domain_only_entrance_is_not_blocked_by_station_guard(self):
        # The journey-code lane is independent of glossary scope: even while the station
        # guard withholds global-only lexical entrances, a domain-only entrance stays alive.
        result = frame_with({'desk-entry': ORIGIN_STATION, 'global-entry': ORIGIN_GLOBAL})
        result.eligible_entries['domain-entry'] = FareDestination(
            'domain-entry', 'label-domain', 'north', {}).vote('match', 1.0)
        service.evaluate(result, ROWS)
        delivered = {row['ref'] for row in result.assigned_routes}
        self.assertIn('domain-entry', delivered)
        self.assertIn('desk-entry', delivered)
        self.assertNotIn('global-entry', delivered)
