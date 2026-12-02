import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from .desk import FareDesk
from .gateway import serve
from .schema import ContractError


ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / 'sample_data' / 'interval_fare_entries.json'
LOOKUP = 'route-ticket'
EXPERIMENT = True


def read_input(path):
    if path == '-':
        return json.load(sys.stdin)
    return json.loads(Path(path).read_text(encoding='utf-8'))


def deliver(value):
    print(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False))


def trace_case(desk, sample):
    first = desk.publish(sample['seed'])
    normal = desk.lookup(sample['demand'])
    damaged = desk.publish(sample['change'])
    degraded = desk.lookup(sample['degraded'])
    if EXPERIMENT:
        observation = sample['feedback'] | {'exposure': degraded['request']}
        outcome = desk.feedback(observation)
    else:
        outcome = None
    receipt = desk.publish(sample['restore'])
    restored = desk.lookup(sample['recheck'])
    return {'installation': first, 'normal': normal, 'change': damaged, 'degraded': degraded,
            'feedback': outcome, 'restore': receipt, 'recheck': restored, 'journal': desk.status()}


def create_parser():
    control = argparse.ArgumentParser(prog='railentry', description='区间列车补票引导实验')
    control.add_argument('--db', default=os.environ.get('DESK_DATABASE', 'state/railentry.sqlite3'))
    verbs = control.add_subparsers(dest='verb', required=True)
    listen = verbs.add_parser('serve', help='启动服务')
    listen.add_argument('--host', default='127.0.0.1')
    listen.add_argument('--port', default=8000, type=int)
    listen.add_argument('--gateway', default=ROOT/'configs'/'demo-access.json', type=Path)
    for name in ('demo','seed'):
        command = verbs.add_parser(name, help='载入业务样本' if name == 'seed' else '重放业务样本')
        command.add_argument('--sample', default=SAMPLES)
    tasks = {'publish':'publish', LOOKUP:'lookup'}
    if EXPERIMENT:
        tasks['feedback'] = 'feedback'
    for action, function in tasks.items():
        parser = verbs.add_parser(action)
        parser.add_argument('input', metavar='JSON')
        parser.set_defaults(function=function)
    verbs.add_parser('status', help='查看实时发布状态')
    return control


def execute(selection):
    verb = selection.verb
    location = selection.db
    if verb == 'serve':
        return serve(selection.host, selection.port, location, selection.gateway)
    if verb == 'demo':
        with TemporaryDirectory() as transaction:
            return trace_case(FareDesk(Path(transaction)/'walkthrough.sqlite'), read_input(selection.sample))
    desk = FareDesk(location)
    if verb == 'seed':
        scenario = read_input(selection.sample)
        return desk.publish(scenario['seed'])
    if verb == 'status':
        return desk.status()
    payload = read_input(selection.input)
    operation = getattr(desk, selection.function)
    return operation(payload)


def main(argv=None):
    assigned_routes = create_parser().parse_args(argv)
    try:
        document = execute(assigned_routes)
    except (ContractError, OSError, KeyError, ValueError, sqlite3.Error) as failure:
        reason = getattr(failure, 'code', 'input_or_storage')
        print(json.dumps({'error':{'code':reason, 'detail':str(failure)}}, ensure_ascii=False), file=sys.stderr)
        return 2
    if document is not None:
        deliver(document)
    return 0
