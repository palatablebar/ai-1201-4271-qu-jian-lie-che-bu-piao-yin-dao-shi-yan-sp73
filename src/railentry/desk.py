from time import time

from .journal import ExposureLedger
from .schema import ContractError, FareInquiry, TicketReview, boolean, checksum, encode, instant, integer, key, text

from .ticket_intents import service as ticket_intents
from .entry_routes import service as entry_routes
from .journey_eligibility import service as journey_eligibility
from .rail_experiment import service as rail_experiment
from .ticket_namespace import service as ticket_namespace
from .entry_reliability import service as entry_reliability
from .ticket_entry import service as ticket_entry

ORDER = (ticket_intents, entry_routes, journey_eligibility, rail_experiment, ticket_namespace, entry_reliability, ticket_entry)
OPERATORS = {module.STAGE: module for module in ORDER}
LEXICON, INVENTORY, *RULES, DELIVERY = ORDER
PROTECTED = ()


def parse_operations(raw):
    commands = raw.get('operations', {})
    if not isinstance(commands, dict) or set(commands) - OPERATORS.keys():
        raise ContractError('unknown_stage', 'operation keys must identify known stages')
    for stage, items in commands.items():
        if not isinstance(items, list) or len(items) > 1000:
            raise ContractError('invalid_patch', stage)
    return commands


def parse_blocks(raw):
    items = raw.get('withdrawals', {})
    if not isinstance(items, dict) or len(items) > 1000:
        raise ContractError('invalid_withdrawals', 'withdrawals must be keyed by reference')
    return {key(ref, 'reference'): boolean(block, ref) for ref, block in items.items()}


def parse_release(raw):
    unexpected = raw.keys() - {'command', 'expected', 'reason', 'operations', 'withdrawals', 'restore'}
    if unexpected:
        raise ContractError('unknown_release_field', min(unexpected))
    identifier = key(raw.get('command'), 'command')
    expected = integer(raw.get('expected'), 'expected', 0, 2**63 - 1)
    restore = raw.get('restore')
    if restore is not None:
        restore = integer(restore, 'restore', 0, 2**63 - 1)
    return identifier, expected, text(raw.get('reason'), 'reason'), restore


class FareDesk:
    def __init__(self, filename):
        self.journal = ExposureLedger(filename)

    def publish(self, incoming):
        intent = dict(zip(('identifier','base','reason','restoration'),parse_release(incoming),strict=True))
        edits = parse_operations(incoming)
        removals = parse_blocks(incoming)
        if intent['restoration'] is not None and any((edits,removals)):
            raise ContractError('mixed_restore','send only the target revision when restoring')
        with self.journal.transaction(change=True) as db:
            mark = checksum(incoming)
            receipt = self.journal.load_replay(db,intent['identifier'],mark)
            if receipt is not None:
                receipt['replayed'] = True
                return receipt
            current = self.journal.head(db)
            if current != intent['base']:
                raise ContractError('revision_conflict',f'current release {current}')
            if intent['restoration'] is not None:
                receipt = self.restore_to(db,current,intent)
            else:
                receipt = self.apply_to(db,current,intent,edits,removals)
            receipt['replayed'] = False
            db.execute('INSERT INTO commands VALUES (:id,:digest,:response)',
                       {'id':intent['identifier'],'digest':mark,'response':encode(receipt)})
            return receipt

    def restore_to(self, db, current, event):
        origin = event['restoration']
        if db.execute('SELECT revision FROM releases WHERE revision=?',(origin,)).fetchone() is None:
            raise ContractError('unknown_release',str(origin))
        carry = self.journal.read_profiles(db,origin)
        newer = self.journal.read_profiles(db,current)
        for guard in PROTECTED:
            if guard in newer:
                carry[guard] = newer[guard]
        refs = {resource:body[0] for resource,body in carry.items()}
        self.journal.commit_release(db,current+1,current,origin,event['reason'],refs,{})
        return dict(revision=current+1,parent=current,restored_from=origin,profiles=refs,changes={},
                    rejected={},withdrawal_changes=0)

    def apply_to(self, db, current, event, edits, removals):
        live = self.journal.read_profiles(db,current)
        demand = current + 1
        written = {}
        quarantined = {}
        bindings = {table:record[0] for table,record in live.items()}
        for table in edits:
            number, signature, original = live.get(table, (0,'',[]))
            service = OPERATORS[table]
            normalized, rejected = service.apply_patch(original,edits[table],demand)
            if rejected:
                quarantined[table] = rejected
            if checksum(normalized) != signature and (normalized or original):
                written[table] = {'before':len(original),'after':len(normalized)}
                bindings[table] = demand
                index = INVENTORY.index_rows if table == INVENTORY.STAGE else None
                self.journal.build_profile(db,table,demand,(number,original),normalized,index)
        final = demand if written or removals else current
        if final == demand:
            self.journal.commit_release(db,final,current,None,event['reason'],bindings,removals)
        return {'revision':final,'parent':current,'restored_from':None,'profiles':bindings,
                'changes':written,'rejected':quarantined,'withdrawal_changes':len(removals)}

    def lookup(self, raw, actor=None):
        demand = FareInquiry.parse(raw, actor)
        with self.journal.transaction(change=True) as db:
            revision = self.journal.head(db)
            source = self.journal.read_profiles(db, revision)
            frame = TicketReview(demand, previous_trip=self.journal.remembered(db, demand),
                          feedback=self.journal.measured(db, demand.at) if True else {},
                          withdrawn=self.journal.withdrawal_refs(db))

            for module in ORDER:
                profile, digest, rows = source.get(module.STAGE, (0, '', []))
                frame.campaign_profiles[module.STAGE] = {'version': profile, 'digest': digest[:16]}
                if module is INVENTORY:
                    frame.indexed = self.journal.find_refs(db, module.STAGE, profile, frame.ticket_terms)
                module.evaluate(frame, rows)
            exposure = self.journal.record_lookup(db, demand, revision, frame.fare_trace.get('remember'),
                                                  len(frame.assigned_routes), frame.fare_trace.pop('allocation', None))
        for private_field in ('remember',):
            frame.fare_trace.pop(private_field, None)
        return {'revision': revision, 'request': exposure, 'profiles': frame.campaign_profiles, 'result': frame.assigned_routes,
                'context': frame.fare_trace, 'reasons': dict(sorted(frame.fare_exclusions.items()))}

    def feedback(self, raw, actor=None):
        if not True:
            raise ContractError('unsupported_feedback', 'this service does not allocate exposures')
        if raw.keys() - {'exposure', 'actor', 'event', 'success', 'elapsed_ms', 'at'}:
            raise ContractError('unknown_feedback_field', 'unexpected outcome data')
        claimed_actor = key(raw.get('actor', actor or 'operator'), 'actor')
        if actor is not None and claimed_actor != actor:
            raise ContractError('actor_mismatch', 'feedback actor is determined by the gateway')
        exposure = integer(raw.get('exposure'), 'exposure', 1, 2**63 - 1)
        event = key(raw.get('event'), 'event')
        success = boolean(raw.get('success'), 'success')
        duration = integer(raw.get('elapsed_ms'), 'elapsed_ms', 0, 600_000)
        received = instant(raw.get('at', int(time())), 'at')
        with self.journal.transaction(change=True) as db:
            return self.journal.record_feedback(db, exposure, claimed_actor, event, success, duration, received)

    def status(self):
        with self.journal.transaction() as db:
            parent = self.journal.head(db)
            current = self.journal.read_profiles(db, parent)
            history = [dict(row) for row in db.execute('SELECT * FROM releases ORDER BY revision DESC LIMIT 15')]
            return {'revision': parent, 'history': history,
                    'withdrawn': sorted(self.journal.withdrawal_refs(db)),
                    'profiles': {stage: {'version': ver, 'rows': len(rows), 'digest': digest[:16]}
                                 for stage, (ver, digest, rows) in current.items()}}
