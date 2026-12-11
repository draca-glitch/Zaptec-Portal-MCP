"""An in-process stand-in for the Zaptec API, speaking the documented calls the client uses:
the token endpoint, installations, the hierarchy, chargers, charger state, archived sessions,
the usage report, the firmware list and the command call. It answers from the made-up site in
site_data.py.

Every request is recorded in `calls`, so a test can prove what was sent and how often.
`fail` and `token_fail` hold answers to give instead of the real one, first in first out
(('cut', status, body, n) sends the headers of the whole body and then only n bytes of it,
('raw', bytes) sends those bytes and nothing else):
(status, headers, body). `command_answers` does the same for the command call alone, and there
the answer 'drop' closes the connection without a word.

A restart (command 102) that is accepted shows in the state of the charger `restart_lag` seconds
later, by the clock a test hands over as `clock`: the charger reports its uptime (820) anew,
as `restart_uptime`. With `restart_lag = None` it never shows. A pause (506) or a resume (507)
that is accepted shows `command_lag` seconds later in the same way: the mode (710), the final
stop (718) and the power (513) are reported anew. The service takes a pause only from a charger
that is charging and a resume only from one that was paused, and answers anything else with its
code 528.

POST /api/installation/{id}/update takes the available current, for all phases or per phase, up
to the maximum of the installation; `updates` records what was taken, `update_answers` holds
answers to give instead, and with `update_sticks = False` the service says yes and the value
stays as it was (something else set it again)."""
import datetime
import http.server
import json
import re
import secrets
import threading
import urllib.parse
import zoneinfo

import site_data

USER, PASSWORD = 'styrelsen@example.com', 'correct horse battery'
UTC = datetime.timezone.utc


def instant(text):
    head, fraction, zone = re.fullmatch(r'(.*?)(\.\d+)?(Z|[+-]\d\d:\d\d)?', text.strip()).groups()
    return datetime.datetime.fromisoformat(head + (fraction or '')[:7] + ('+00:00' if zone == 'Z' else zone or ''))


def pascal(value):
    """The casing the live service is reported to use on most calls, where it also leaves out
    what has no value."""
    if isinstance(value, dict):
        return {k[:1].upper() + k[1:]: pascal(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [pascal(v) for v in value]
    return value


class Refuse(Exception):
    def __init__(self, status, title, detail='', code=None):
        super().__init__(title)
        self.status, self.title, self.detail, self.code = status, title, detail, code


class StubApi:
    def __init__(self):
        self.site = site_data.fresh()
        self.tokens = set()
        self.token_ttl = 86399
        self.calls = []               # {'method', 'path', 'query', 'ua', 'auth', 'body'}
        self.token_calls = []         # the form of every token request, plus 'ua'
        self.fail = []                # answers for the next calls to /api/...
        self.token_fail = []          # answers for the next token requests
        self.pascal = False           # answer with PascalCase keys and without the keys that have no value
        self.list_without_zone = False   # the list of installations has no time zone, the details have it
        self.naive_times = False      # session times without the Z
        self.forbidden = set()        # charger ids this login may not read the state of
        self.commands = []            # (charger id, command number) of every command that was accepted
        self.command_answers = []     # answers for the next command calls, or 'drop'
        self.clock = lambda: datetime.datetime.now(UTC)     # the time, for what a restart does to the state
        self.restart_lag = 20         # seconds until a restart shows in the state; None: never
        self.restart_uptime = '0.002'
        self._restarting = {}         # charger id -> when its new uptime shows
        self.command_lag = 5          # seconds until a pause or a resume shows in the state; None: never
        self._turning = {}            # charger id -> (when it shows, the command)
        self.upgrade_lag = 30         # seconds until a firmware upgrade shows in the state; None: never
        self.upgrade_version = '9.9.9.9'
        self.charger_updates = []     # (charger id, body) of every update of a charger that was taken
        self.charger_update_sticks = True
        self.priorities = []          # (session id, body) of every priority that was taken
        self.change_answers = []      # answers for the next update of a charger or priority of a session
        self.updates = []             # (installation id, body) of every update that was taken
        self.update_answers = []      # answers for the next update calls, or 'drop'
        self.update_sticks = True     # False: the update is answered with a yes and changes nothing
        self.update_phases = True     # False: the value changes and what the phases show stays
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), self._handler())
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True).start()

    @property
    def url(self):
        return f'http://127.0.0.1:{self.server.server_address[1]}'

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def count(self, path):
        return sum(1 for c in self.calls if c['path'] == path or c['path'].startswith(path + '/'))

    def expire_tokens(self):
        self.tokens.clear()

    # ---------------------------------------------------------------- the calls
    def token(self, form):
        if form.get('grant_type') != 'password':
            return 400, {'error': 'unsupported_grant_type', 'error_description': 'The grant type is not supported.'}
        if form.get('username') != USER or form.get('password') != PASSWORD:
            return 400, {'error': 'invalid_grant', 'error_description': 'The provided credentials are invalid.'}
        token = secrets.token_urlsafe(24)
        self.tokens.add(token)
        return 200, {'access_token': token, 'token_type': 'Bearer', 'expires_in': self.token_ttl, 'scope': 'openid'}

    def _paged(self, rows, query):
        size = min(int(query.get('PageSize', ['50'])[0]), 100)
        index = int(query.get('PageIndex', ['0'])[0])
        pages = max(1, -(-len(rows) // size))
        return {'pages': pages, 'totalCount': len(rows), 'data': rows[index * size:(index + 1) * size], 'message': None}

    def _installation(self, iid):
        for row in self.site['installations']:
            if row['id'] == iid:
                return row
        raise Refuse(403, 'Forbidden', 'No access to the installation.')

    def _zone(self, iid):
        return zoneinfo.ZoneInfo(self._installation(iid)['timeZoneIanaName'])

    def _session_out(self, row):
        row = dict(row)
        if self.naive_times:
            for key in ('startDateTime', 'endDateTime', 'recognizedDateTime'):
                row[key] = row[key].rstrip('Z')
        return row

    def api(self, method, path, query, body):
        parts = path.strip('/').split('/')[1:]          # without the leading "api"
        one = lambda name: query.get(name, [None])[0]   # noqa: E731
        if method == 'GET' and parts == ['installation']:
            rows = self.site['installations']
            if self.list_without_zone:
                rows = [{**r, 'timeZoneIanaName': None, 'timeZoneName': None} for r in rows]
            return self._paged(rows, query)
        if method == 'GET' and len(parts) == 2 and parts[0] == 'installation':
            row = dict(self._installation(parts[1]))
            if int(one('DetailLevel') or 0) & 1:
                row['installationUsers'] = self.site['users'][parts[1]]
            return row
        if method == 'GET' and len(parts) == 3 and parts[0] == 'installation' and parts[2] == 'hierarchy':
            inst = self._installation(parts[1])
            by_id = {c['id']: c for c in self.site['chargers']}
            circuits = [{**c, 'active': c['isActive'], 'installationId': inst['id'], 'installationName': inst['name'],
                         'chargers': [{k: by_id[i][k] for k in ('id', 'deviceId', 'mid', 'name', 'serialNo', 'active', 'deviceType')}
                                      for i in c['chargers'] if i in by_id]}
                        for c in self.site['circuits'][inst['id']]]
            return {'id': inst['id'], 'name': inst['name'], 'installationName': inst['name'], 'networkType': 4, 'circuits': circuits}
        if method == 'GET' and parts == ['chargers']:
            rows = [c for c in self.site['chargers'] if one('InstallationId') in (None, c['installationId'])]
            return self._paged(rows, query)
        if method == 'GET' and len(parts) == 2 and parts[0] == 'chargers':
            for row in self.site['chargers']:
                if row['id'] == parts[1]:
                    return row
            raise Refuse(404, 'Not Found', 'Charger not found.')
        if method == 'GET' and len(parts) == 3 and parts[0] == 'chargers' and parts[2] == 'state':
            if parts[1] in self.forbidden:
                raise Refuse(403, 'Forbidden', 'Owner or service permissions are required.')
            if parts[1] not in self.site['states']:
                raise Refuse(404, 'Not Found', 'Charger not found.')
            self._restarted(parts[1])
            return self.site['states'][parts[1]]
        if method == 'POST' and len(parts) == 4 and parts[0] == 'chargers' and parts[2] == 'sendCommand':
            if parts[1] not in self.site['states']:
                raise Refuse(404, 'Not Found', 'Charger not found.')
            if body is not None or parts[3] not in ('102', '200', '506', '507', '10001'):
                raise Refuse(400, 'Bad Request', 'A supported command, without a body.')
            if parts[3] in ('506', '507'):
                self._restarted(parts[1])
                value = {r['stateId']: r['valueAsString'] for r in self.site['states'][parts[1]]}
                fits = value.get(710) == '3' if parts[3] == '506' else (value.get(710), value.get(718)) == ('5', '1')
                if not fits:
                    raise Refuse(500, 'DeviceCommandRejected', 'The charger is not in a state that takes this command.', code=528)
                if self.command_lag is not None:
                    self._turning[parts[1]] = (self.clock() + datetime.timedelta(seconds=self.command_lag), parts[3])
            if parts[3] == '200' and self.upgrade_lag is not None:
                self._turning[parts[1]] = (self.clock() + datetime.timedelta(seconds=self.upgrade_lag), '200')
            if parts[3] == '10001' and self.command_lag is not None:
                self._turning[parts[1]] = (self.clock() + datetime.timedelta(seconds=self.command_lag), '10001')
            self.commands.append((parts[1], int(parts[3])))
            if parts[3] == '102' and self.restart_lag is not None:
                self._restarting[parts[1]] = self.clock() + datetime.timedelta(seconds=self.restart_lag)
            return ''
        if method == 'POST' and len(parts) == 3 and parts[0] == 'installation' and parts[2] == 'update':
            row = self._installation(parts[1])
            phases = ('availableCurrentPhase1', 'availableCurrentPhase2', 'availableCurrentPhase3')
            known = ('availableCurrent', 'maxCurrent', 'minPowerOfflineMode', 'threeToOnePhaseSwitchCurrent') + phases
            if not isinstance(body, dict) or not body or any(k not in known for k in body):
                raise Refuse(400, 'Bad Request', 'One or more of the documented fields.')
            amps = [v for k, v in body.items() if k.startswith('availableCurrent')]
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= row['maxCurrent'] for v in amps):
                raise Refuse(400, 'Bad Request', 'Available current is limited to the maximum current of the installation.')
            if not row['currentUserRoles'] & 2:
                raise Refuse(403, 'Forbidden', 'Owner or service permissions are required.')
            self.updates.append((parts[1], body))
            if self.update_sticks:
                if 'availableCurrent' in body:
                    row.update({k: float(body['availableCurrent']) for k in ('availableCurrent',) + (phases if self.update_phases else ())})
                for k in phases:
                    if k in body:
                        row[k] = float(body[k])
                if 'threeToOnePhaseSwitchCurrent' in body:
                    row['threeToOnePhaseSwitchCurrent'] = float(body['threeToOnePhaseSwitchCurrent'])
                if 'minPowerOfflineMode' in body:
                    row['propertyIsMinimumPowerOfflineMode'] = body['minPowerOfflineMode']
            return ''
        if method == 'POST' and len(parts) == 3 and parts[0] == 'chargers' and parts[2] == 'update':
            if parts[1] not in self.site['states']:
                raise Refuse(404, 'Not Found', 'Charger not found.')
            shows = {'maxChargeCurrent': 510, 'minChargeCurrent': 511, 'offlineChargeCurrent': 523}
            known = tuple(shows) + ('maxChargePhases', 'offlineChargePhase', 'meterValueInterval')
            if not isinstance(body, dict) or not body or any(k not in known for k in body):
                raise Refuse(400, 'Bad Request', 'One or more of the documented fields.')
            self.charger_updates.append((parts[1], body))
            if self.charger_update_sticks:
                rows, at = self.site['states'][parts[1]], self.clock().astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
                new = {shows[k]: format(v, 'g') for k, v in body.items() if k in shows}
                rows[:] = [r for r in rows if r['stateId'] not in new]
                rows.extend({'chargerId': parts[1], 'stateId': k, 'stateName': None, 'valueAsString': v, 'timestamp': at} for k, v in new.items())
            return ''
        if method == 'POST' and len(parts) == 3 and parts[0] == 'session' and parts[2] == 'priority':
            live = {r['valueAsString'] for rows in self.site['states'].values() for r in rows if r['stateId'] == 721}
            if parts[1] not in live:
                raise Refuse(404, 'Not Found', 'Session not found.')
            if (not isinstance(body, dict) or set(body) != {'prioritizedPhases', 'prioritizedCurrent'}
                    or body['prioritizedPhases'] not in (1, 3)):
                raise Refuse(400, 'Bad Request', 'Phases and current.')
            self.priorities.append((parts[1], body))
            return ''
        if method == 'GET' and parts == ['sessions', 'archived']:
            return self._archived(query, one)
        if method == 'POST' and parts == ['chargehistory', 'installationreport']:
            return self._report(body)
        if method == 'GET' and len(parts) == 3 and parts[:2] == ['chargerFirmware', 'installation']:
            self._installation(parts[2])
            return self.site['firmware'][parts[2]]
        raise Refuse(404, 'Not Found', f'No such call: {method} {path}')

    def _restarted(self, cid):
        turn = self._turning.get(cid)
        if turn is not None and self.clock() >= turn[0]:
            del self._turning[cid]
            rows, at = self.site['states'][cid], turn[0].astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
            new = {'506': {710: '5', 718: '1', 513: '0'}, '507': {710: '3', 718: '0', 513: '7360'},
                   '200': {911: self.upgrade_version}, '10001': {710: '2', 513: '0'}}[turn[1]]
            rows[:] = [r for r in rows if r['stateId'] not in new]
            rows.extend({'chargerId': cid, 'stateId': k, 'stateName': None, 'valueAsString': v, 'timestamp': at} for k, v in new.items())
        due = self._restarting.get(cid)
        if due is None or self.clock() < due:
            return
        del self._restarting[cid]
        rows = self.site['states'][cid]
        rows[:] = [r for r in rows if r['stateId'] != 820]
        rows.append({'chargerId': cid, 'stateId': 820, 'stateName': None, 'valueAsString': self.restart_uptime,
                     'timestamp': due.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%S.%fZ')})

    def _archived(self, query, one):
        if not one('From') or not one('To'):
            raise Refuse(400, 'Bad Request', 'from and to are required.')
        start, end = instant(one('From')), instant(one('To'))
        if start.tzinfo is None or end.tzinfo is None or end <= start:
            raise Refuse(400, 'Bad Request', 'to must be after from, both with an offset.')
        scope = [k for k in ('InstallationId', 'ChargerId', 'AuthorizedUserId') if one(k)]
        if len(scope) != 1:
            raise Refuse(400, 'Bad Request', 'Exactly one of installationId, chargerId or authorizedUserId is required.')
        key = {'InstallationId': 'installationId', 'ChargerId': 'chargerId'}.get(scope[0])
        if key is None:
            raise Refuse(403, 'Forbidden', 'Only your own user id.')
        if key == 'installationId':
            self._installation(one(scope[0]))
        rows = [s for s in self.site['sessions'] if s[key] == one(scope[0]) and start <= instant(s['endDateTime']) < end]
        rows.sort(key=lambda s: instant(s['recognizedDateTime']), reverse=one('Order') == '1')
        size = min(int(one('PageSize') or 50), 200)
        offset = int((one('Cursor') or 'c0')[1:])
        more = offset + size < len(rows)
        return {'sessions': [self._session_out(s) for s in rows[offset:offset + size]],
                'cursor': f'c{offset + size}' if more else None, 'hasMore': more}

    def _report(self, body):
        inst = self._installation(body.get('installationId'))
        zone = self._zone(inst['id'])

        def wall(text):
            at = instant(text)
            return at.replace(tzinfo=zone) if at.tzinfo is None else at

        start, end = wall(body['fromDate']), wall(body['endDate'])
        groups = {}
        for s in self.site['sessions']:
            if s['installationId'] != inst['id'] or s['voided'] or not start <= instant(s['endDateTime']) < end:
                continue
            user = s['authorizedUser']
            name = {0: (user or {}).get('fullName') or 'Unknown', 1: s['deviceName'], 2: s['tokenName'] or 'Unknown'}[body.get('groupBy', 0)]
            g = groups.setdefault(name, {'groupAsString': name, 'userDetails': user if body.get('groupBy', 0) == 0 else None,
                                         'totalChargeSessionCount': 0.0, 'totalChargeSessionEnergy': 0.0, 'totalChargeSessionDuration': 0.0})
            g['totalChargeSessionCount'] += 1
            g['totalChargeSessionEnergy'] += s['energy']
            g['totalChargeSessionDuration'] += (instant(s['endDateTime']) - instant(s['startDateTime'])).total_seconds() / 3600
        return {'installationName': inst['name'], 'installationAddress': inst['address'], 'installationZipCode': inst['zipCode'],
                'installationCity': inst['city'], 'installationTimeZone': inst['timeZoneIanaName'],
                'groupedBy': {0: 'User', 1: 'Charger', 2: 'ChargeCardName'}[body.get('groupBy', 0)],
                'fromdate': body['fromDate'], 'enddate': body['endDate'], 'totalUserChargerReportModel': list(groups.values())}

    # ---------------------------------------------------------------- HTTP
    def _handler(stub):  # noqa: N805
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def _spoiled(self, answer):
                if answer[0] == 'raw':              # ('raw', bytes): exactly these bytes, then the connection ends
                    self.wfile.write(answer[1])
                    self.close_connection = True
                    return None
                if answer[0] == 'cut':              # ('cut', status, body, bytes that arrive): the connection ends in the middle
                    _, status, body, arrive = answer
                    body = body.encode() if isinstance(body, str) else body
                    self.send_response(status)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body[:arrive])
                    self.close_connection = True
                    return None
                status, headers, body = (tuple(answer) + ({}, ''))[:3]
                return self._send(status, body, headers)

            def _send(self, status, body=b'', headers=()):
                if isinstance(body, (dict, list)):
                    body = json.dumps(pascal(body) if stub.pascal else body).encode()
                elif isinstance(body, str):
                    body = body.encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                for k, v in dict(headers).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _body(self):
                return self.rfile.read(int(self.headers.get('Content-Length') or 0))

            def _serve(self, method):
                url = urllib.parse.urlsplit(self.path)
                raw = self._body() if method == 'POST' else b''
                ua = self.headers.get('User-Agent', '')
                if url.path == '/oauth/token':
                    form = {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode()).items()}
                    stub.token_calls.append({**form, 'ua': ua, 'type': self.headers.get('Content-Type', '')})
                    if stub.token_fail:
                        return self._spoiled(stub.token_fail.pop(0))
                    status, answer = stub.token(form)
                    return self._send(status, json.dumps(answer))          # OAuth answers keep their own casing
                query = urllib.parse.parse_qs(url.query)
                auth = self.headers.get('Authorization', '')
                body = json.loads(raw) if raw else None
                stub.calls.append({'method': method, 'path': url.path, 'query': query, 'ua': ua, 'auth': auth, 'body': body,
                                   'type': self.headers.get('Content-Type', '')})
                if stub.fail:
                    return self._spoiled(stub.fail.pop(0))
                spoil = (stub.command_answers if '/sendCommand/' in url.path
                         else stub.update_answers if method == 'POST' and url.path.endswith(('/update', '/priority')) else None)
                if spoil:
                    answer = spoil.pop(0)
                    if answer == 'drop':
                        self.close_connection = True
                        return None
                    return self._spoiled(answer)
                if not auth.startswith('Bearer ') or auth[7:] not in stub.tokens:
                    return self._send(401)
                try:
                    return self._send(200, stub.api(method, url.path, query, body))
                except Refuse as e:
                    if e.code is not None:      # a refusal of the charger: Zaptec's own code next to the status
                        return self._send(e.status, json.dumps({'Code': e.code, 'Message': e.title, 'Details': e.detail}))
                    return self._send(e.status, json.dumps({'type': 'about:blank', 'title': e.title, 'status': e.status, 'detail': e.detail}))

            def do_GET(self):
                self._serve('GET')

            def do_POST(self):
                self._serve('POST')

        return Handler
