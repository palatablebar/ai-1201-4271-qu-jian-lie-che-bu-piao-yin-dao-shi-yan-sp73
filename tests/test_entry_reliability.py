import json
from pathlib import Path
from unittest import TestCase

from railentry.schema import FareInquiry, FareDestination, TicketReview
from railentry.entry_reliability import service
from railentry.entry_reliability import decisions as engine


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'interval_fare_entries.json').read_text(encoding='utf-8'))
ROWS = DATA['seed']['operations']['entry_reliability']
BASE_FACTS = ('trip_code', 'journey_type', 'occupied_namespaces')
CLOCK = DATA['demand']['at']


def incoming(at=CLOCK, **journey_facts):
    request = DATA['demand'] | {'at': at, 'facts': {name: value for name, value in DATA['demand']['facts'].items()
                                                    if name in BASE_FACTS} | journey_facts}
    return TicketReview(FareInquiry.parse(request))



def ready(values, **request):
    frame = incoming(**request)
    frame.eligible_entries['option'] = FareDestination('option','candidate','north',values)
    return frame

def traffic(stats, epoch='reissue-v2'):
    frame = ready({})
    frame.fare_trace['experiment'] = {'name':'interval-fare','epoch':'reissue-v2',
                                   'variant':'pilot','control':'desk','arm':'pilot'}
    frame.feedback[('interval-fare', 'pilot', epoch)] = stats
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


    def test_failure_window_shifts_to_manual_arm(self):
        demand = traffic({'measured':4, 'faults':4, 'elapsed':3000})
        service.evaluate(demand, ROWS)
        self.assertEqual(demand.fare_trace['experiment']['arm'], 'desk')
        self.assertEqual(demand.fare_exclusions['rail_entry_circuit_open'], 1)

    def test_fresh_epoch_ignores_stale_failures(self):
        demand = traffic({'measured':4, 'faults':4, 'elapsed':3000}, 'superseded-epoch')
        service.evaluate(demand, ROWS)
        self.assertEqual(demand.fare_trace['experiment']['arm'], 'pilot')

    def test_below_observation_floor_does_not_trip(self):
        demand = traffic({'measured':1, 'faults':1, 'elapsed':5000})
        service.evaluate(demand, [dict(ROWS[0], minimum=2)])
        self.assertEqual(demand.fare_trace['experiment']['arm'], 'pilot')
