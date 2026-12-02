from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

from .desk import FareDesk
from .schema import ContractError, encode, key


BODY_LIMIT = 512 * 1024
LOOKUP_ROUTE = '/api/route-ticket'
EXPOSURE_ROUTE = '/api/outcomes'
EXPERIMENT = True
ROUTES = [
    ('GET', '/healthz', 'open'), ('GET', '/routes', 'open'), ('GET', '/api/status', 'publisher'),
    ('POST', '/api/releases', 'publisher'), ('POST', LOOKUP_ROUTE, 'reader'),
]
if EXPERIMENT:
    ROUTES.append(('POST', EXPOSURE_ROUTE, 'reader'))
ROUTE_MAP = {(method, route): permission for method, route, permission in ROUTES}
CONFLICTS = {'command_conflict', 'revision_conflict', 'feedback_conflict'}


@dataclass(frozen=True, slots=True)
class Identity:
    actor: str
    publisher: bool
    replay: bool


class Gateway:
    def __init__(self, auth_file):
        configured = json.loads(Path(auth_file).read_text(encoding='utf-8'))
        identities = {}
        for item in configured['accounts']:
            digest = bytes.fromhex(item['token_sha256'])
            if len(digest) != 32 or digest in identities:
                raise ValueError('gateway identity digests must be distinct SHA-256 values')
            identities[digest] = Identity(key(item['actor'], 'actor'), item.get('publisher') is True, item.get('replay') is True)
        self.identities = identities

    def identify(self, authorization):
        scheme, _, raw = (authorization or '').partition(' ')
        if scheme.casefold() != 'bearer' or not raw or len(raw) > 256:
            return None
        presented = sha256(raw.encode('utf-8')).digest()
        for digest, identity in self.identities.items():
            if compare_digest(presented, digest):
                return identity
        return None

    @staticmethod
    def enforce_time(identity, body):
        if 'at' in body and not identity.replay:
            raise ContractError('time_override_denied', 'only a replay identity can set evaluation time')


class RequestHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(8)
        super().setup()

    def log_message(self, fmt, *values):
        super().log_message('%s status=%s', self.command, values[1] if len(values) > 1 else '-')

    def response(self, status, body):
        data = encode(body).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def error(self, status, code, detail):
        self.response(status, {'error': {'code': code, 'detail': detail}})

    def payload(self):
        fields = dict(self.headers.items())
        available = self.headers.get_all('Content-Length', [])
        if len(available) != 1 or self.headers.get('Transfer-Encoding'):
            raise ContractError('invalid_length', 'size must be explicit and unique')
        raw_count = available[0]
        if len(raw_count) > 8 or any(character not in '0123456789' for character in raw_count) or not raw_count:
            raise ContractError('invalid_length', 'invalid request framing')
        required = int(raw_count)
        if not 1 <= required <= BODY_LIMIT:
            raise ContractError('body_limit', 'exceeded valid byte count')
        if self.headers.get_content_type() != 'application/json':
            raise ContractError('unsupported_content', 'expected an application/json document')
        incoming = self.rfile.read(required)
        if len(incoming) < required:
            raise ContractError('invalid_length', 'incomplete request document')
        decoder = json.JSONDecoder(object_pairs_hook=self.object_fields, parse_constant=self.bad_constant)
        decoded = decoder.decode(incoming.decode('utf-8'))
        if isinstance(decoded, dict):
            return decoded
        raise ContractError('invalid_body', 'request has no fields')

    @staticmethod
    def bad_constant(value):
        raise ContractError('invalid_number', value)

    @staticmethod
    def object_fields(pairs):
        output = {}
        for name, value in pairs:
            if name in output:
                raise ContractError('duplicate_field', name)
            output[name] = value
        return output

    def do_GET(self):
        self.dispatch_response('GET')

    def do_POST(self):
        self.dispatch_response('POST')

    def dispatch_response(self, request_method):
        try:
            target = urlsplit(self.path)
            if any((target.query, target.fragment, target.netloc)):
                raise ContractError('url_parameters', 'unexpected URI information')
            action = ROUTE_MAP.get((request_method, target.path))
            if action == 'open':
                service = {'status':'ok','service':'railentry'}
                inventory = [{'method':verb,'path':path,'permission':role} for verb,path,role in ROUTES]
                answer = service if target.path == '/healthz' else {'routes':inventory}
            elif action is None:
                return self.error(404,'not_found','resource is missing')
            else:
                answer = self.private_response(request_method, target.path, action)
            return self.response(200, answer)
        except ContractError as exc:
            return self.contract_error(exc)
        except (ValueError, RecursionError):
            return self.error(400,'malformed_request','request cannot be parsed')
        except sqlite3.OperationalError as fault:
            return self.busy_response(fault)

    def private_response(self, verb, route, action):
        user = self.server.gateway.identify(self.headers.get('Authorization'))
        if user is None:
            raise ContractError('identity_required','authenticated audience required')
        if action == 'publisher' and user.publisher is False:
            raise ContractError('publisher_required','this account cannot change active profiles')
        handlers = self.server.desk
        if verb == 'GET':
            return handlers.status()
        decoded = self.payload()
        if route == '/api/releases':
            return handlers.publish(decoded)
        Gateway.enforce_time(user, decoded)
        if route == LOOKUP_ROUTE:
            return handlers.lookup(decoded, actor=user.actor)
        return handlers.feedback(decoded, actor=user.actor)

    def contract_error(self, failure):
        codes = {'body_limit':413, 'unsupported_content':415, 'identity_required':401,
                 'publisher_required':403, 'actor_mismatch':403, 'time_override_denied':403}
        code = failure.code
        return self.error(codes.get(code, 409 if code in CONFLICTS else 400), code, str(failure))

    def busy_response(self, error):
        locks = (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
        if getattr(error,'sqlite_errorcode',None) not in locks:
            raise error
        return self.error(503, 'try_again', 'retry after the current publication')



def serve(host, port, database, credentials):
    with ThreadingHTTPServer((host, port), RequestHandler) as server:
        server.desk = FareDesk(database)
        server.gateway = Gateway(credentials)
        server.serve_forever()
