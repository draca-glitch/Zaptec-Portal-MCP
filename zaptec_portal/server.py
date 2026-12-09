"""MCP server (stdio, JSON-RPC, stdlib only) for a Zaptec charging installation: the
installations and chargers a login sees, what every charger is doing now, the finished charging
sessions and Zaptec's usage report.

Run:  zaptec-mcp      (or python3 -m zaptec_portal.server)
Config: see client.py, secrets.env.example and settings.env.example.

This version only reads. One client is kept for the life of the server, so the login token and
what the service asks not to be fetched often are reused from one tool call to the next.
"""
import json
import sys
import traceback

from . import __version__
from .client import GROUPS, Zaptec, ZaptecError

SERVER_INFO = {'name': 'zaptec-portal', 'version': __version__}
INSTRUCTIONS = (
    'Zaptec: the electric car chargers of a property, through Zaptec\'s published API. This server only reads; it cannot '
    'start, stop or change anything. Start with zaptec_installations: a login can see more than one. zaptec_status says '
    'what every charger of an installation is doing now, zaptec_charger_state gives one charger in detail. '
    'zaptec_sessions lists finished charging sessions and zaptec_usage gives the energy per user, charger or charge card '
    'for a time range: what a monthly settlement is made from. A time range is a month (2026-11) or since and until; until '
    'is not included; a session belongs to the range it ENDED in; days and months are local time of the installation. '
    'Where an installation needs no authorization to charge, sessions carry no user: usage per charger is the figure there. '
    'Zaptec asks integrations not to poll: lists are kept for an hour and the state of a charger for a minute, so asking '
    'again sooner gives the same answer, with the time it was read. Names of installations, chargers and people are the '
    'site\'s own: keep them as they are. Names and e-mail addresses of the people who charge are personal data.')

_client = None


def client():
    global _client
    if _client is None:
        _client = Zaptec()
    return _client


def reset():
    """Forget the client and with it the configuration (tests; a changed environment)."""
    global _client
    _client = None


# ---------------------------------------------------------------- tools
def t_installations(a):
    return client().installations()


def t_installation(a):
    return client().installation(a.get('installation'), users=a.get('users') is True)


def t_circuits(a):
    return client().circuits(a.get('installation'))


def t_chargers(a):
    return client().chargers(a.get('installation'))


def t_status(a):
    return client().status(a.get('installation'))


def t_charger_state(a):
    return client().state(a.get('charger'), everything=a.get('all') is True)


def t_sessions(a):
    return client().sessions(month=a.get('month'), since=a.get('since'), until=a.get('until'), installation=a.get('installation'),
                             charger=a.get('charger'), limit=a.get('limit', 50), include_voided=a.get('include_voided') is True)


def t_usage(a):
    return client().usage(month=a.get('month'), since=a.get('since'), until=a.get('until'), installation=a.get('installation'),
                          by=a.get('by', 'user'))


def t_firmware(a):
    return client().firmware(a.get('installation'))


INSTALLATION = {'type': 'string', 'description': 'Name of the installation, a part of the name, or its id. Not needed when the login sees only one.'}
CHARGER = {'type': 'string', 'description': 'Name of the charger, its serial number (device id) or its id.'}
MONTH = {'type': 'string', 'description': 'A calendar month, YYYY-MM, in local time of the installation. Instead of since and until.'}
SINCE = {'type': 'string', 'description': 'Start of the range: a day (2026-11-01, from midnight local time) or a time (2026-11-01T06:00, '
                                          'local unless it carries an offset or Z).'}
UNTIL = {'type': 'string', 'description': 'End of the range, not included: a day or a time, written like since.'}

TOOLS = [
    ('zaptec_installations', 'The installations this login sees: name, address, type, time zone, number of chargers, the maximum and the '
     'available current, whether charging needs authorization, and the roles of this login. Read once an hour at most.', {}, [], t_installations),
    ('zaptec_installation', 'One installation with its settings: current limits, load balancing, main fuse, behaviour when offline, automatic '
     'firmware updates, notes. With users=true also the people who charged there in the last twelve months: name, e-mail and how many '
     'charge cards each has used (the card numbers themselves are not passed on).',
     {'installation': INSTALLATION, 'users': {'type': 'boolean', 'description': 'Include the people who charged there in the last year.'}},
     [], t_installation),
    ('zaptec_circuits', 'The circuits of an installation: name, fuse (max current) and the chargers on each.', {'installation': INSTALLATION}, [], t_circuits),
    ('zaptec_chargers', 'The chargers this login sees, or those of one installation: name, serial number (device id), installation, circuit, '
     'type, whether authorization is required. Online and mode in this list are as of listed_at and can be an hour old: use zaptec_status '
     'or zaptec_charger_state for what a charger is doing now.', {'installation': INSTALLATION}, [], t_chargers),
    ('zaptec_status', 'What every charger of an installation is doing now: charging, connected (waiting or finished), disconnected or offline, '
     'with power, energy of the running session and current where that applies, and counts per kind. One request per charger, each kept '
     'for a minute.', {'installation': INSTALLATION}, [], t_status),
    ('zaptec_charger_state', 'One charger now: online, mode, power in W, energy of the running session in kWh, current and voltage per phase, '
     'allocated current, phases in use, final stop, the id of the running session and of the user charging, warnings, signal strength, '
     'temperature, firmware. A charger reports a value when it changes, so each has its own time and a power or current can be older '
     'than the reading: all=true gives every observation the service has for the charger, by number and name, each with its time. '
     'Kept for a minute.',
     {'charger': CHARGER, 'all': {'type': 'boolean', 'description': 'Every observation, not only the summary.'}}, ['charger'], t_charger_state),
    ('zaptec_sessions', 'Finished charging sessions of an installation, or of one charger, that ended in a time range, oldest first: charger, '
     'user, charge card, start, end, hours, kWh, and flags such as offline or aborted. totals counts every session of the range also when '
     'limit hides rows (not_shown). A voided session, usually one a corrected session replaced, is counted under voided and never in the '
     'totals; include_voided=true shows those rows. complete=false means the range holds more sessions than were read: ask for a shorter range. '
     'A session still running is not here: see zaptec_charger_state.',
     {'month': MONTH, 'since': SINCE, 'until': UNTIL, 'installation': INSTALLATION,
      'charger': {'type': 'string', 'description': 'Only this charger (name, serial number or id), instead of an installation.'},
      'limit': {'type': 'integer', 'description': 'Rows at most, default 50.'},
      'include_voided': {'type': 'boolean', 'description': 'Show voided sessions too.'}}, [], t_sessions),
    ('zaptec_usage', "Zaptec's own usage report of an installation for a time range: number of sessions and kWh per user, per charger or per "
     'charge card, and the totals. Where charging needs no authorization a session has no user and no card: ask per charger '
     'then. Needs the owner role on the installation.',
     {'month': MONTH, 'since': SINCE, 'until': UNTIL, 'installation': INSTALLATION,
      'by': {'type': 'string', 'enum': list(GROUPS), 'description': 'What to sum per: user (default), charger or card.'}}, [], t_usage),
    ('zaptec_firmware', 'The firmware of every charger of an installation: its version, how many chargers run each version, and what '
     'Zaptec reports as the available version and as not up to date (passed on as reported; compare the versions yourself). Read once '
     'an hour at most.', {'installation': INSTALLATION}, [], t_firmware),
]
TOOL_MAP = {t[0]: t for t in TOOLS}


# ---------------------------------------------------------------- JSON-RPC over stdio
def send(msg):
    line = json.dumps(msg, ensure_ascii=False)
    try:
        line.encode('utf-8')
    except UnicodeEncodeError:      # half a character, in an id the client sent: escaped, it goes back as it came
        line = json.dumps(msg)
    sys.stdout.write(line + '\n')
    sys.stdout.flush()


def handle(req):
    method, rid = req.get('method'), req.get('id')
    params = req.get('params') if isinstance(req.get('params'), dict) else {}
    if method == 'initialize':
        return {'protocolVersion': params.get('protocolVersion') or '2025-06-18', 'capabilities': {'tools': {}},
                'instructions': INSTRUCTIONS, 'serverInfo': SERVER_INFO}
    if method == 'ping':
        return {}
    if method == 'tools/list':
        return {'tools': [{'name': n, 'description': d, 'inputSchema': {'type': 'object', 'properties': p, 'required': r},
                           'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': True}}
                          for n, d, p, r, _ in TOOLS]}
    if method == 'tools/call':
        name = params.get('name')
        args = params.get('arguments') if isinstance(params.get('arguments'), dict) else {}
        if not isinstance(name, str) or name not in TOOL_MAP:
            return {'content': [{'type': 'text', 'text': f'unknown tool {name}'}], 'isError': True}
        try:
            return {'content': [{'type': 'text', 'text': json.dumps(TOOL_MAP[name][4](args), ensure_ascii=False, indent=1)}]}
        except ZaptecError as e:
            return {'content': [{'type': 'text', 'text': f'Zaptec error: {e}'}], 'isError': True}
        except Exception as e:  # noqa: BLE001
            print(traceback.format_exc(), file=sys.stderr)
            return {'content': [{'type': 'text', 'text': f'{type(e).__name__}: {e}'}], 'isError': True}
    if rid is not None:
        raise LookupError(method)
    return None


def serve():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(req, dict):
            continue
        rid = req.get('id')
        try:
            res = handle(req)
            if rid is not None:
                send({'jsonrpc': '2.0', 'id': rid, 'result': res})
        except LookupError as e:
            send({'jsonrpc': '2.0', 'id': rid, 'error': {'code': -32601, 'message': f'method not found: {e}'}})
        except Exception as e:  # noqa: BLE001
            if rid is not None:
                send({'jsonrpc': '2.0', 'id': rid, 'error': {'code': -32603, 'message': str(e)}})


def main():
    serve()


if __name__ == '__main__':
    main()
