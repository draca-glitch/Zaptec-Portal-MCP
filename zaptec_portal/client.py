"""Zaptec cloud client: stdlib only.

Library:
    from zaptec_portal.client import Zaptec
    z = Zaptec()                                   # login from the settings, token kept between runs
    z.installations()                              # what this login sees
    z.status('garage')                             # every charger of an installation, live
    z.state('P01')                                 # one charger: mode, power, session energy, currents
    z.sessions(month='2026-11', installation='garage')      # finished sessions that ended in that month
    z.usage(month='2026-11', installation='garage', by='user')

CLI (python3 -m zaptec_portal, or the `zaptec` command when installed):
    zaptec installations | installation [name] [--users] | circuits [name] | chargers [name] | status [name]
    zaptec state <charger> [--all] | firmware [name] | forget
    zaptec sessions (--month YYYY-MM | --since D --until D) [--installation N | --charger C] [--limit N] [--voided]
    zaptec usage (--month YYYY-MM | --since D --until D) [--installation N] [--by user|charger|card]

The login comes from ~/.config/zaptec-portal/secrets.env (or ZAPTEC_SECRETS, must be mode 600),
other settings from ~/.config/zaptec-portal/settings.env (or ZAPTEC_SETTINGS); ZAPTEC_* variables
in the process environment win over both. See secrets.env.example and settings.env.example.

Only the calls of Zaptec's published API are used (https://docs.zaptec.com), in the way its usage
guidelines ask for: a User-Agent that names this program, the token kept until it runs out, the
lists of installations and chargers fetched at most once an hour and kept on disk, the state of a
charger at most once a minute, a pause between requests, waiting when the service says 429.

This version only reads. Every call here may be repeated without harm, which is why a gateway
error is tried again; a call that changes something must not go through that path.
"""
import argparse
import collections
import dataclasses
import datetime
import email.utils
import functools
import hashlib
import http.client
import json
import math
import os
import random
import re
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zoneinfo

from . import __version__
from .observations import name_of

USER_AGENT = f'Zaptec-Portal-MCP/{__version__}'
API = 'https://api.zaptec.com'
CONFIG_DIR = '.config/zaptec-portal'
CACHE_DIR = '.cache/zaptec-portal'
LOOPBACK = {'127.0.0.1', 'localhost', '::1'}
UTC = datetime.timezone.utc

MIN_GAP = 0.12            # seconds between two requests: the service allows ten a second for one login
TOKEN_MARGIN = 300.0      # a token with less than this left is replaced
LIST_PAGE = 100           # the most the service gives per page of installations or chargers
MAX_LIST_PAGES = 50       # pages of one list that are read; a longer list is an error
SESSION_PAGE = 200        # the most it gives per page of archived sessions
MAX_SESSIONS = 5000       # sessions read for one question
MAX_SESSION_PAGES = 60    # requests made for the sessions of one question, however little each brings
MAX_STATUS = 60           # chargers read live for one status
MAX_BODY = 32 * 1024 * 1024
MAX_VALUE = 300           # characters of one observation that are passed on
RETRY_BUSY = 4            # times a 429 is waited out
MAX_WAIT = 60.0           # a wait the service asks for that is longer than this is not sat out: the call gives up
RETRY_GATEWAY = 3         # times a 502, 503 or 504 is tried again
UNKNOWN_AFTER = 900.0     # a name that is not in the list makes the list be read again, if it is older than this
YEARS = (2010, 2100)      # a time range outside these years is a slip of the pen

INSTALLATION_TYPES = {0: 'Pro', 1: 'Smart'}
NETWORKS = {0: 'Unknown', 1: 'IT_1_Phase', 2: 'IT_3_Phase', 3: 'TN_1_Phase', 4: 'TN_3_Phase'}
AUTHENTICATION = {0: 'Native', 1: 'WebHooks', 2: 'Ocpp', 3: 'OcppNative'}
CURRENT_MODES = {0: 'Manual', 1: 'Schedule', 2: 'Auto'}
DEVICE_TYPES = {0: 'Unknown', 1: 'Smart', 2: 'Portable', 3: 'HomeApm', 4: 'Apollo', 5: 'OtherApm', 6: 'GenericApm', 7: 'HanApm', 8: 'TicApm'}
ROLES = {1: 'User', 2: 'Owner', 4: 'Maintainer', 8: 'Administrator', 16: 'Onboarding', 32: 'DeviceAdministrator',
         64: 'PartnerAdministrator', 128: 'Technical', 256: 'InternalData'}
MODES = {0: 'unknown', 1: 'disconnected', 2: 'connected, waiting', 3: 'charging', 5: 'connected, finished'}
PHASES_SET = {0: 'none', 1: 'TN phase 1', 2: 'TN phase 2', 3: 'TN phase 3', 4: 'TN phase 1/2/3', 8: 'IT phase 1', 6: 'IT phase 2', 5: 'IT phase 3',
              9: 'IT phase 1/2/3'}
GROUPS = {'user': 0, 'charger': 1, 'card': 2}
# Never passed on and never kept: the cards a charger knows and a card just read (-100, 750), cloud plumbing (156-159,
# 801 routing id), signed meter values and signed session records (554, 723), a plug-and-charge request (724), internal,
# security and car session logs (807, 830, 850), OCPP connection details and keys (861-864, 867), MAC addresses
# (950-953), the SIM's identities (960-963) and the PIN code of a meter reader (1140). The ids are those of every kind of
# device in Zaptec's table of constants. An observation that is not in this list is judged by its name.
HIDDEN = frozenset({-100, 750, 156, 157, 158, 159, 554, 723, 724, 801, 807, 830, 850, 861, 862, 863, 864, 867,
                    950, 951, 952, 953, 960, 961, 962, 963, 1140})
HIDDEN_NAME = re.compile(r'authorizationcache|authorizationkey|chargecard|pincode|signed|routing|securitylog|diagnosticslog|sessionlog'
                         r'|ocppnative(url|cbid)|ocpptunnel|plugandcharge|imsi|iccid|imei|msisdn|^mac|password|secret|token|privatekey'
                         r'|nmk|npw|iothub|^dps', re.I)

_UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', re.I)
_TIME = re.compile(r'(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d)(?::(\d\d))?(?:[.,](\d+))?\s*(Z|[+-]\d\d:?\d\d)?', re.I)
_DAY = re.compile(r'\d{4}-\d\d-\d\d')
_MONTH = re.compile(r'(\d{4})-(\d\d)')


class ZaptecError(Exception):
    pass


# ---------------------------------------------------------------- configuration
def read_env_file(path):
    """KEY=value lines; blank lines and # comments skipped, optional `export `, matching quotes stripped."""
    env = {}
    with open(path, encoding='utf-8') as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            key = key.removeprefix('export ').strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in '\'"':
                value = value[1:-1]
            env[key] = value
    return env


@dataclasses.dataclass
class Config:
    user: str
    password: str
    url: str = API
    tz_name: str = ''              # ZAPTEC_TZ: times are given in this zone instead of the installation's own
    timeout: float = 30.0
    cache_dir: str = '~/' + CACHE_DIR
    list_cache: float = 3600.0     # seconds the lists of installations and chargers are kept
    state_cache: float = 60.0      # seconds the state of a charger is kept
    allow_http: bool = False

    def __post_init__(self):
        parts = urllib.parse.urlsplit(self.url)
        if parts.scheme not in ('http', 'https') or not parts.hostname:
            raise ZaptecError(f'ZAPTEC_URL must be the address of the API, {API} unless there is a reason (got {self.url!r})')
        if parts.scheme == 'http' and not (self.allow_http or parts.hostname in LOOPBACK):
            raise ZaptecError('ZAPTEC_URL is plain http: refused, because the password and the token would travel in the '
                              'clear. Use https, or set ZAPTEC_ALLOW_HTTP=1 if that really is intended')
        self.url = self.url.rstrip('/')
        self.cache_dir = os.path.expanduser(self.cache_dir)
        if self.tz_name:
            try:
                zoneinfo.ZoneInfo(self.tz_name)
            except (KeyError, ValueError, OSError):
                raise ZaptecError(f'ZAPTEC_TZ is not a time zone this machine knows: {self.tz_name!r} (e.g. Europe/Stockholm)') from None


def _read_optional(explicit, default):
    path = os.path.expanduser(explicit or default)
    if os.path.exists(path):
        return path, read_env_file(path)
    if explicit:
        raise ZaptecError(f'{path} does not exist')
    return path, {}


def _seconds(values, key, default):
    try:
        number = float(values.get(key, default))
    except ValueError:
        raise ZaptecError(f'{key} is a number of seconds (got {values.get(key)!r})') from None
    if not 0 <= number < float('inf'):
        raise ZaptecError(f'{key} is a number of seconds, zero or more')
    return number


def load_config(settings_file=None, secrets_file=None, environ=None):
    """Settings can be read by anyone; the secrets file holds the login and must be private to its
    owner. One private file holding everything works too. A ZAPTEC_* variable in the process
    environment overrides both files."""
    environ = os.environ if environ is None else environ
    home = environ.get('HOME') or os.path.expanduser('~')
    folder = os.path.join(home, CONFIG_DIR)
    secrets_path, secrets = _read_optional(secrets_file or environ.get('ZAPTEC_SECRETS'), os.path.join(folder, 'secrets.env'))
    if secrets and os.stat(secrets_path).st_mode & 0o077:
        raise ZaptecError(f'{secrets_path} holds the Zaptec password and is readable by others: chmod 600 it')
    settings_path, settings = _read_optional(settings_file or environ.get('ZAPTEC_SETTINGS'), os.path.join(folder, 'settings.env'))
    if 'ZAPTEC_PASSWORD' in settings:
        raise ZaptecError(f'ZAPTEC_PASSWORD is in the settings file {settings_path}: move it to the secrets file {secrets_path}')
    values = {**secrets, **settings}
    values.update({k: v for k, v in environ.items() if k.startswith('ZAPTEC_') and v})
    missing = [k for k in ('ZAPTEC_USER', 'ZAPTEC_PASSWORD') if not values.get(k)]
    if missing:
        raise ZaptecError(f'{", ".join(missing)} not set (looked in the environment, {settings_path} and {secrets_path})')
    return Config(
        user=values['ZAPTEC_USER'], password=values['ZAPTEC_PASSWORD'], url=values.get('ZAPTEC_URL') or API,
        tz_name=values.get('ZAPTEC_TZ', ''), timeout=_seconds(values, 'ZAPTEC_TIMEOUT', 30),
        cache_dir=values.get('ZAPTEC_CACHE_DIR') or os.path.join(home, CACHE_DIR),
        list_cache=_seconds(values, 'ZAPTEC_LIST_CACHE', 3600), state_cache=_seconds(values, 'ZAPTEC_STATE_CACHE', 60),
        allow_http=values.get('ZAPTEC_ALLOW_HTTP') == '1')


# ---------------------------------------------------------------- reading what the service sends
def _plain(text):
    """Text that can be written anywhere: half a character, which JSON can carry, becomes a question mark."""
    try:
        text.encode('utf-8')
        return text
    except UnicodeEncodeError:
        return text.encode('utf-8', 'replace').decode('utf-8')


def fold_keys(value):
    """Every key in lower case. The published description of the API writes its fields in
    camelCase; the live service is reported to answer most calls in PascalCase. On the way, what
    cannot be passed on as JSON is taken out: NaN and infinity become nothing."""
    if isinstance(value, dict):
        return {_plain(str(k)).lower(): fold_keys(v) for k, v in value.items()}
    if isinstance(value, list):
        return [fold_keys(v) for v in value]
    if isinstance(value, str):
        return _plain(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _str(value):
    return value if isinstance(value, str) else None


def _text(value):
    """A field that should be text, as text; nothing when the service sent a list or an object."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return _str(value)


def _is_id(value):
    return isinstance(value, str) and bool(_UUID.fullmatch(value))


def _zone_named(name):
    if not isinstance(name, str) or not name:
        return None
    try:
        return zoneinfo.ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        return None


def _clean(row):
    return {k: v for k, v in row.items() if v is not None}


def _fold(text):
    text = unicodedata.normalize('NFKD', str(text))
    return ''.join(c for c in text if not unicodedata.combining(c)).casefold().strip()


def _name(table, value):
    """An enumeration the service sends as a number, in words; as it is when it is no number."""
    if isinstance(value, int) and not isinstance(value, bool):
        return table.get(value, value)
    return value


def _roles(value):
    if isinstance(value, int) and not isinstance(value, bool):
        return [name for bit, name in ROLES.items() if value & bit]
    if isinstance(value, str):
        return [part.strip() for part in value.split(',') if part.strip()]
    return None


def _number(value):
    """'7360' as 7360, '12.345' as 12.345; None when it is no plain number of a size a charger could mean."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if abs(value) < 10 ** 15 else None
    if isinstance(value, float):
        return value if math.isfinite(value) and abs(value) < 1e15 else None
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r'-?\d{1,15}', text):
            return int(text)
        if re.fullmatch(r'-?\d{1,15}[.,]\d{1,15}', text):
            return float(text.replace(',', '.'))
    return None


def _flag(value):
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower() if value is not None else ''
    return {'1': True, 'true': True, '0': False, 'false': False}.get(text)


def _split_time(text):
    """(time without zone, zone or None) of a time as the service or a person writes it."""
    match = _TIME.fullmatch(text.strip()) if isinstance(text, str) else None
    if not match:
        return None
    year, month, day, hour, minute, second, fraction, zone = match.groups()
    tz = None
    if zone in ('Z', 'z'):
        tz = UTC
    elif zone:
        digits = zone[1:].replace(':', '')
        offset = datetime.timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
        if offset >= datetime.timedelta(hours=24):
            return None
        tz = datetime.timezone(-offset if zone[0] == '-' else offset)
    try:
        naive = datetime.datetime(int(year), int(month), int(day), int(hour), int(minute), int(second or 0),
                                  int((fraction or '0')[:6].ljust(6, '0')))
    except ValueError:
        return None
    return naive, tz


def parse_time(text):
    """A time of the service as a moment; one without a zone is read as UTC."""
    got = _split_time(text)
    return got[0].replace(tzinfo=got[1] or UTC) if got else None


def _local(at, zone):
    try:
        return at.astimezone(zone).isoformat(timespec='seconds') if at else None
    except (OverflowError, ValueError):         # a time at the edge of the calendar
        return None


def _wire(at):
    return at.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def _moment(text, zone, what):
    got = _split_time(text.strip() + 'T00:00:00' if isinstance(text, str) and _DAY.fullmatch(text.strip()) else text)
    if not got:
        raise ZaptecError(f'{what} is a day (2026-11-01) or a time (2026-11-01T06:00, with or without an offset); got {text!r}')
    _sane_year(got[0].year, what)
    return got[0].replace(tzinfo=got[1] or zone)


def _sane_year(year, what):
    if not YEARS[0] <= year <= YEARS[1]:
        raise ZaptecError(f'{what} is in the year {year}: a year from {YEARS[0]} to {YEARS[1]} is expected')


def time_range(month, since, until, zone):
    """The two moments a question is about: a calendar month, or since and until, in the time
    zone of the installation. The second one is not included."""
    if month is not None:
        if since is not None or until is not None:
            raise ZaptecError('give a month, or since and until, not both')
        match = _MONTH.fullmatch(month.strip()) if isinstance(month, str) else None
        try:
            year, number = int(match.group(1)), int(match.group(2))
            _sane_year(year, 'month')
            return (datetime.datetime(year, number, 1, tzinfo=zone),
                    datetime.datetime(year + (number == 12), number % 12 + 1, 1, tzinfo=zone))
        except (AttributeError, ValueError):
            raise ZaptecError(f'month is written YYYY-MM, e.g. 2026-11 (got {month!r})') from None
    if since is None or until is None:
        raise ZaptecError('a time range is needed: month (YYYY-MM), or since and until (a day or a time; until is not included)')
    start, end = _moment(since, zone, 'since'), _moment(until, zone, 'until')
    if end.astimezone(UTC) <= start.astimezone(UTC):       # as moments: two wall clocks of one zone compare without their offsets
        raise ZaptecError('until has to be later than since')
    return start, end


def _spellings(secret):
    """The ways a service may say a secret back: as it is, in a form, in a URL, inside JSON; each
    with its white space tidied, because that is how the text is searched. Longest first."""
    forms = {secret, urllib.parse.quote_plus(secret, errors='replace'), urllib.parse.quote(secret, errors='replace'),
             urllib.parse.quote(secret, safe='', errors='replace'), json.dumps(secret)[1:-1], json.dumps(secret, ensure_ascii=False)[1:-1]}
    return sorted({' '.join(f.split()) for f in forms} - {''}, key=len, reverse=True)


def _said(text, hide=()):
    """What the service said in an answer that is not a result, in one line, without the secrets
    in `hide`. An answer that is JSON without a message is not quoted: it may be a result after
    all, with everything a result holds."""
    text = text or ''
    try:
        answer, is_json = fold_keys(json.loads(text)), True
    except (ValueError, RecursionError):
        answer, is_json = None, False
    parts = [answer] if isinstance(answer, str) and answer.strip() else []
    if isinstance(answer, dict):
        for key in ('error', 'error_description', 'title', 'detail', 'code', 'details', 'message'):
            if isinstance(answer.get(key), (str, int)) and not isinstance(answer.get(key), bool) and str(answer[key]).strip():
                parts.append(str(answer[key]).strip())
        if isinstance(answer.get('errors'), dict):
            parts += [f'{k}: {v}' for k, v in list(answer['errors'].items())[:5]]
    said = ' '.join((': '.join(dict.fromkeys(parts)) if parts else '' if is_json else text).split())
    for secret in hide:
        said = said.replace(secret, '***')
    if not parts:
        said = ' '.join(re.sub(r'<[^>]*>', ' ', said).split())      # the tags go last: a secret may hold one
    return said[:300] or 'no reason given'


def _installation_row(r):
    place = ' '.join(p for p in (_text(r.get('zipcode')), _text(r.get('city'))) if p)
    address = ', '.join(p for p in (_text(r.get('address')), place) if p)
    phases = [r.get(f'availablecurrentphase{n}') for n in (1, 2, 3)]
    return _clean({
        'id': r.get('id'), 'name': r.get('name'), 'address': address or None, 'type': _name(INSTALLATION_TYPES, r.get('installationtype')),
        'active': r.get('active'), 'time_zone': _str(r.get('timezoneiananame')), 'chargers': r.get('activechargercount'),
        'max_current_a': r.get('maxcurrent'), 'available_current_a': r.get('availablecurrent'),
        'available_current_per_phase_a': phases if any(p is not None for p in phases) else None,
        'available_current_mode': _name(CURRENT_MODES, r.get('availablecurrentmode')),
        'authorization_required': r.get('isrequiredauthentication'), 'authentication': _name(AUTHENTICATION, r.get('authenticationtype')),
        'network': _name(NETWORKS, r.get('networktype')), 'your_roles': _roles(r.get('currentuserroles'))})


def _installation_details(r, users):
    out = _installation_row(r)
    out.update(_clean({
        'load_balancing': r.get('useloadbalancing'), 'main_fuse_a': r.get('propertymainfusecurrent'), 'power_limit_kw': r.get('powerlimitkw'),
        'three_to_one_phase_switch_current_a': r.get('threetoonephaseswitchcurrent'),
        'minimum_power_when_offline': r.get('propertyisminimumpowerofflinemode'),
        'anonymous_charging_when_offline': r.get('propertyofflinemodeallowanonymous'),
        'firmware_automatic_updates': r.get('propertyfirmwareautomaticupdates'), 'notes': r.get('notes'), 'contact_email': r.get('contactemail')}))
    if users:
        listed = r.get('installationusers') if isinstance(r.get('installationusers'), list) else []
        out['users'] = [_clean({'id': u.get('userid'), 'name': u.get('userfullname'), 'email': u.get('useremail'),
                                'cards': len(u['usertokens']) if isinstance(u.get('usertokens'), list) else None})
                        for u in listed if isinstance(u, dict) and (u.get('userid') or u.get('userfullname') or u.get('useremail'))]
    return out


def _charger_row(r):
    return _clean({
        'id': r.get('id'), 'name': r.get('name'), 'device_id': r.get('deviceid'), 'installation': r.get('installationname'),
        'installation_id': r.get('installationid'), 'circuit_id': r.get('circuitid'), 'type': _name(DEVICE_TYPES, r.get('devicetype')),
        'active': r.get('active'), 'online': r.get('isonline'), 'mode': _name(MODES, r.get('operatingmode')),
        'authorization_required': r.get('isauthorizationrequired'), 'warnings': r.get('warnings') or None,
        'your_roles': _roles(r.get('currentuserroles'))})


def _circuit_row(r):
    chargers = r.get('chargers') if isinstance(r.get('chargers'), list) else []
    active = r.get('isactive') if r.get('isactive') is not None else r.get('active')
    return _clean({
        'id': r.get('id'), 'name': r.get('name'), 'max_current_a': r.get('maxcurrent'), 'active': active,
        'chargers': [_clean({'id': c.get('id'), 'name': c.get('name'), 'device_id': c.get('deviceid'), 'active': c.get('active'),
                             'type': _name(DEVICE_TYPES, c.get('devicetype'))}) for c in chargers if isinstance(c, dict)]})


def _observations(rows, device=None):
    """The observations of a charger that may be passed on and kept, sorted by id. The service
    sends them by number; the name is the one Zaptec's table has for that kind of device."""
    out = []
    for r in rows:
        if not isinstance(r, dict) or isinstance(r.get('stateid'), bool) or not isinstance(r.get('stateid'), int):
            continue
        name = _str(r.get('statename')) or name_of(r['stateid'], device)
        if r['stateid'] in HIDDEN or (isinstance(name, str) and HIDDEN_NAME.search(name)):
            continue
        value = r.get('valueasstring')
        out.append(_clean({'id': r['stateid'], 'name': name if isinstance(name, str) else None,
                           'value': value[:MAX_VALUE] if isinstance(value, str) else None,
                           'at': r.get('timestamp') if isinstance(r.get('timestamp'), str) else None}))
    return sorted(out, key=lambda o: o['id'])


def _summary(observations):
    """The observations most questions are about, with the numbers as numbers."""
    value = {o['id']: o.get('value') for o in observations}

    def number(key):
        return _number(value.get(key))

    def three(*keys):
        numbers = [number(k) for k in keys]
        return numbers if any(n is not None for n in numbers) else None

    warnings = value.get(804)
    return _clean({
        'online': _flag(value.get(-2)), 'mode': _name(MODES, number(710)), 'power_w': number(513), 'session_kwh': number(553),
        'current_a': three(507, 508, 509), 'voltage_v': three(501, 502, 503), 'allocated_current_a': number(708),
        'phases_set': _name(PHASES_SET, number(519)), 'final_stop': _flag(value.get(718)), 'enabled': _flag(value.get(711)),
        'session_id': value.get(721) or None, 'user_id': value.get(722) or None,
        'warnings': warnings if warnings not in (None, '', '0') else None, 'signal': number(809), 'network': value.get(150) or None,
        'temperature_c': number(201), 'firmware': value.get(911) or None})


def _newest(observations, zone):
    times = [t for t in (parse_time(o.get('at')) for o in observations) if t]
    return _local(max(times), zone) if times else None


def _session_row(r, zone):
    start, end = parse_time(r.get('startdatetime')), parse_time(r.get('enddatetime'))
    user = r.get('authorizeduser') if isinstance(r.get('authorizeduser'), dict) else {}
    flags = ['voided'] if r.get('voided') else []
    if r.get('replacedbysessionid'):
        flags.append(f'replaced by {r["replacedbysessionid"]}')
    flags += [text for key, text in (('aborted', 'aborted'), ('offline', 'offline')) if r.get(key)]
    if r.get('reliableclock') is False:
        flags.append('clock not reliable')
    if r.get('externallyabandoned'):
        flags.append('not taken up by the third party')
    return _clean({
        'id': r.get('id'), 'charger': r.get('devicename'), 'device_id': r.get('deviceid'), 'user': user.get('fullname'),
        'email': user.get('email'), 'card': r.get('tokenname'), 'start': _local(start, zone), 'end': _local(end, zone),
        'hours': round((end - start).total_seconds() / 3600, 2) if start and end else None, 'kwh': _number(r.get('energy')),
        'flags': flags or None})


def _pick(rows, which, keys, what, label):
    """The one row `which` names: by one of `keys` in full, else by a part of its name."""
    wanted = _fold(which)
    found = [r for r in rows if any(_fold(r.get(k, '')) == wanted for k in keys)]
    if not found:
        found = [r for r in rows if wanted and wanted in _fold(r.get('name', ''))]
    if len(found) == 1:
        return found[0]
    names = ', '.join(label(r) for r in (found or rows)) or 'none'
    if found:
        raise ZaptecError(f'{which!r} fits more than one {what}: {names}')
    raise ZaptecError(f'no {what} {which!r}; there are: {names}')


def _guarded(method):
    """What the service sends is not trusted to be well formed. Whatever goes wrong while it is
    read leaves as a ZaptecError that says where, and not what was read: that may be a secret."""
    @functools.wraps(method)
    def call(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except ZaptecError:
            raise
        except (ArithmeticError, AttributeError, LookupError, TypeError, ValueError, RecursionError) as e:
            frames, tb = [], e.__traceback__
            while tb:
                frames.append((tb.tb_frame.f_code.co_filename, tb.tb_lineno))
                tb = tb.tb_next
            here = [f for f in frames if f[0] == __file__] or frames
            raise ZaptecError(f'could not make sense of an answer of Zaptec, or of the question ({type(e).__name__} at '
                              f'{os.path.basename(here[-1][0])}:{here[-1][1]}): the service sent something unexpected, or this '
                              'program has a fault') from e
    return call


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an error: following one would hand the token to wherever it points."""

    def redirect_request(self, *args, **kwargs):
        return None


# ---------------------------------------------------------------- the client
class Zaptec:
    def __init__(self, config=None, clock=None, sleep=time.sleep, monotonic=time.monotonic):
        self.config = config or load_config()
        self._clock = clock or (lambda: datetime.datetime.now(UTC))
        self._sleep, self._monotonic = sleep, monotonic
        self._opener = urllib.request.build_opener(_NoRedirect)
        self._who = hashlib.sha256(f'{self.config.url}\n{self.config.user}'.encode('utf-8', 'replace')).hexdigest()[:16]
        self._hide = _spellings(self.config.password)
        self._last = None             # when the last request was sent
        self._token = None            # (token, when it runs out)
        self._kept = {}               # what was fetched in this process: name -> (when, data)

    # ---- what is kept on disk: the token and what the service asks not to be fetched often
    def _path(self, name):
        if not re.fullmatch(r'[a-z0-9-]+', name):
            raise ZaptecError(f'not a name to keep something under: {name!r}')
        return os.path.join(self.config.cache_dir, name + '.json')

    def _load(self, name):
        try:
            with open(self._path(name), encoding='utf-8') as fh:
                kept = json.load(fh)
        except (OSError, ValueError, RecursionError):
            return None
        return kept if isinstance(kept, dict) and kept.get('who') == self._who else None

    def _store(self, name, **content):
        """Private to the owner, written whole or not at all. Without a place to write, nothing is kept.
        A folder of this program's own name that others can look into is closed; one with another
        name may be shared on purpose and is left as it is, the files in it are private either way."""
        tmp, folder = None, self.config.cache_dir
        try:
            os.makedirs(folder, mode=0o700, exist_ok=True)
            if os.path.basename(folder.rstrip(os.sep)) == os.path.basename(CACHE_DIR) and hasattr(os, 'geteuid'):
                found = os.stat(folder)
                if found.st_uid == os.geteuid() and found.st_mode & 0o077:
                    os.chmod(folder, 0o700)
            fd, tmp = tempfile.mkstemp(dir=folder, prefix='.new-')
            with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                json.dump({'who': self._who, **content}, fh)
            os.replace(tmp, self._path(name))
            tmp = None
        except OSError:
            pass
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def _drop(self, name):
        self._kept.pop(name, None)
        try:
            os.unlink(self._path(name))
        except OSError:
            pass

    def _cached(self, name, ttl, fetch):
        """(data, when it was fetched as seconds since 1970): from this process, from disk, or fetched now."""
        now = self._clock().timestamp()
        at, data = self._kept.get(name, (None, None))
        if at is None:
            kept = self._load(name)
            if kept and isinstance(kept.get('at'), (int, float)) and 'data' in kept:
                at, data = kept['at'], kept['data']
        if at is not None and 0 <= now - at < ttl:
            self._kept[name] = (at, data)
            return data, at
        data = fetch()
        at = self._clock().timestamp()
        self._kept[name] = (at, data)
        self._store(name, at=at, data=data)
        return data, at

    # ---- HTTP
    def _exchange(self, method, path, query=None, data=None, content_type=None, token=None):
        """One request, no sooner than MIN_GAP after the one before: (status, headers, text)."""
        url = self.config.url + path + ('?' + urllib.parse.urlencode(query) if query else '')
        headers = {'User-Agent': USER_AGENT, 'Accept': 'application/json'}
        if content_type:
            headers['Content-Type'] = content_type
        if token:
            headers['Authorization'] = 'Bearer ' + token
        if self._last is not None and self._monotonic() - self._last < MIN_GAP:
            self._sleep(MIN_GAP - (self._monotonic() - self._last))
        self._last = self._monotonic()
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            try:
                answer = self._opener.open(request, timeout=self.config.timeout)
            except urllib.error.HTTPError as e:
                answer = e
            with answer:
                body = answer.read(MAX_BODY + 1)
                status = answer.status if hasattr(answer, 'status') else answer.code
                headers = answer.headers
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
            reason = getattr(e, 'reason', None) or e
            raise ZaptecError(f'Zaptec could not be reached ({method} {path}): {reason}') from None
        if len(body) > MAX_BODY:
            raise ZaptecError(f'the answer to {method} {path} is larger than {MAX_BODY // 1048576} MB: not read')
        return status, headers, body.decode('utf-8', 'replace')

    def _wait(self, headers, already):
        """Seconds to wait after a 429: never less than the service asks for, longer each time, never
        in step with others. A wait of more than MAX_WAIT is not sat out: the call gives up and says so."""
        raw = (headers.get('Retry-After') or '').strip()
        asked = 1.0
        if re.fullmatch(r'\d{1,9}', raw):
            asked = float(raw)
        elif raw:
            try:
                at = email.utils.parsedate_to_datetime(raw)
                asked = ((at if at.tzinfo else at.replace(tzinfo=UTC)) - self._clock()).total_seconds()
            except (TypeError, ValueError, IndexError, OverflowError):
                pass
        asked = max(asked, 1.0)
        if asked > MAX_WAIT:
            raise ZaptecError(f'Zaptec answers with too many requests (429) and asks for a wait of {math.ceil(asked)} seconds: '
                              'not waited for here, try again after that')
        return min(asked * 2 ** already * (1 + random.random() / 4), MAX_WAIT)

    @_guarded
    def login(self):
        """A new token for the login of the settings. The token endpoint allows one request a second."""
        form = urllib.parse.urlencode({'grant_type': 'password', 'username': self.config.user, 'password': self.config.password}).encode()
        for attempt in range(3):
            status, headers, text = self._exchange('POST', '/oauth/token', data=form, content_type='application/x-www-form-urlencoded')
            if status != 429 or attempt == 2:
                break
            self._sleep(self._wait(headers, attempt))
        try:
            answer = fold_keys(json.loads(text))
        except (ValueError, RecursionError):
            answer = None
        token = answer.get('access_token') if isinstance(answer, dict) else None
        if status == 200 and isinstance(token, str) and token:
            life = _number(answer.get('expires_in'))
            expires = self._clock().timestamp() + (float(life) if life and life > 0 else 3600.0)
            self._token = (token, expires)
            self._store('token', token=token, expires=expires)
            return token
        said = _said(text, self._hide)
        if status in (400, 401, 403):
            raise ZaptecError(f'Zaptec refused the login ({status}): {said}')
        if status == 429:
            raise ZaptecError('Zaptec keeps answering the login with too many requests (429): try again in a while')
        if status >= 500:
            raise ZaptecError(f"Zaptec's login service answered {status}: {said}. That is a fault at their end and says nothing "
                              'about the password; it was not tried again')
        raise ZaptecError(f'the login was answered with {status}: {said}')

    def forget(self):
        """Drop the kept token: the next call logs in again."""
        self._token = None
        self._drop('token')

    def _bearer(self):
        now = self._clock().timestamp()
        if self._token and self._token[1] - now > TOKEN_MARGIN:
            return self._token[0]
        kept = self._load('token')
        if (kept and isinstance(kept.get('token'), str) and isinstance(kept.get('expires'), (int, float))
                and kept['expires'] - now > TOKEN_MARGIN):
            self._token = (kept['token'], kept['expires'])
            return kept['token']
        return self.login()

    def _call(self, method, path, query=None, body=None):
        """A call that only reads, with the token. A token the service no longer takes is replaced
        once; a 429 is waited out; a gateway error is tried again, because nothing is changed by
        asking twice."""
        data = json.dumps(body).encode() if body is not None else None
        again = busy = gateway = 0
        while True:
            status, headers, text = self._exchange(method, path, query, data, 'application/json' if data is not None else None,
                                                   self._bearer())
            if status == 401 and not again:
                self.forget()
                again = 1
            elif status == 429 and busy < RETRY_BUSY:
                self._sleep(self._wait(headers, busy))
                busy += 1
            elif status in (502, 503, 504) and gateway < RETRY_GATEWAY:
                self._sleep(2 ** gateway * (1 + random.random() / 4))
                gateway += 1
            else:
                break
        if status in (200, 201):
            try:
                return fold_keys(json.loads(text)) if text.strip() else None
            except (ValueError, RecursionError):
                raise ZaptecError(f'Zaptec answered {method} {path} with something that is not JSON: {" ".join(text.split())[:120]!r}') from None
        if status == 204:
            return None
        said = _said(text)
        if status == 401:
            raise ZaptecError('Zaptec does not take the login token (401), also not a new one')
        if status == 403:
            raise ZaptecError(f'Zaptec says this login may not do that (403 for {path}): {said}. Most calls need the owner or '
                              'service role on the installation or the charger')
        if status == 404:
            raise ZaptecError(f'Zaptec does not know that (404 for {path}): {said}')
        if status == 429:
            raise ZaptecError(f'Zaptec keeps answering with too many requests (429), also after waiting {RETRY_BUSY} times: try again later')
        if status >= 500:
            raise ZaptecError(f'Zaptec answered {status} to {method} {path}: {said}. Their service may be in trouble; their status page says more')
        raise ZaptecError(f'Zaptec refused {method} {path} ({status}): {said}')

    def _pages(self, path):
        rows, index = [], 0
        while True:
            answer = self._call('GET', path, {'PageSize': LIST_PAGE, 'PageIndex': index})
            if not isinstance(answer, dict) or not isinstance(answer.get('data'), list):
                raise ZaptecError(f'Zaptec answered {path} with something that is not a list')
            rows += [r for r in answer['data'] if isinstance(r, dict)]
            index += 1
            pages = answer.get('pages')
            counted = isinstance(pages, int) and not isinstance(pages, bool)
            if not answer['data'] or (index >= pages if counted else len(answer['data']) < LIST_PAGE):
                return rows
            if index >= MAX_LIST_PAGES:
                raise ZaptecError(f'the list at {path} is longer than {MAX_LIST_PAGES} pages of {LIST_PAGE}: this client does not read that much')

    @staticmethod
    def _uuid(value):
        """An id of the service, checked before it becomes part of an address or a file name."""
        if not isinstance(value, str) or not _UUID.fullmatch(value):
            raise ZaptecError(f'the service gave an id that is not one: {str(value)[:60]!r}')
        return value.lower()

    # ---- time
    def _zone(self, installation_id=None):
        """The zone times are given in: the one of the settings, else the installation's own, else UTC."""
        if self.config.tz_name:
            return zoneinfo.ZoneInfo(self.config.tz_name)
        if installation_id:
            zone = _zone_named(next((r.get('time_zone') for r in self._installations()[0] if r.get('id') == installation_id), None))
            if zone is None:        # the list is reported to come without it
                iid = self._uuid(installation_id)
                zone = _zone_named(self._cached(f'zone-{iid}', self.config.list_cache, lambda: self._details(iid, False).get('time_zone'))[0])
            if zone is not None:
                return zone
        return UTC

    def _only_zone(self):
        """The zone to date a list in when the login sees one installation; with several, None."""
        rows = self._installations()[0]
        return self._zone(rows[0]['id']) if len(rows) == 1 else None

    def _at(self, seconds, zone=None):
        return _local(datetime.datetime.fromtimestamp(seconds, UTC), zone or self._zone())

    # ---- installations
    def _installations(self):
        return self._cached('installations', self.config.list_cache, lambda: [
            row for row in (_installation_row(r) for r in self._pages('/api/installation')) if _is_id(row.get('id'))])

    def _installation(self, which=None):
        rows, _ = self._installations()
        names = ', '.join(str(r.get('name')) for r in rows)
        if not rows:
            raise ZaptecError('this login sees no installation through the API')
        if which is None or (isinstance(which, str) and not which.strip()):
            if len(rows) == 1:
                return rows[0]
            raise ZaptecError(f'which installation? This login sees: {names}')
        if not isinstance(which, str):
            raise ZaptecError('an installation is named by its name, a part of it, or its id')
        return _pick(rows, which, ('id', 'name'), 'installation', lambda r: str(r.get('name')))

    def _details(self, iid, users):
        raw = self._call('GET', f'/api/installation/{iid}', {'DetailLevel': 1} if users else None)
        if not isinstance(raw, dict):
            raise ZaptecError('Zaptec answered the installation with something that is not one')
        return _installation_details(raw, users)

    @_guarded
    def installations(self):
        """The installations this login sees, with their current limits and how charging is authorized."""
        rows, at = self._installations()
        return {'listed_at': self._at(at, self._only_zone()), 'installations': rows}

    @_guarded
    def installation(self, which=None, users=False):
        """One installation with its settings; with users, the people who charged there in the last year."""
        row = self._installation(which)
        iid = self._uuid(row['id'])
        details, at = self._cached(f'installation-{iid}' + ('-users' if users else ''), self.config.state_cache,
                                   lambda: self._details(iid, users))
        return {**details, 'read_at': self._at(at, self._zone(row['id']))}

    @_guarded
    def circuits(self, which=None):
        """The circuits of an installation with their fuse and the chargers on each."""
        row = self._installation(which)
        iid = self._uuid(row['id'])

        def fetch():
            tree = self._call('GET', f'/api/installation/{iid}/hierarchy')
            if not isinstance(tree, dict) or not isinstance(tree.get('circuits'), list):
                raise ZaptecError('Zaptec answered the hierarchy with something that is not one')
            return [_circuit_row(c) for c in tree['circuits'] if isinstance(c, dict)]

        circuits, at = self._cached(f'hierarchy-{iid}', self.config.list_cache, fetch)
        return {'installation': row.get('name'), 'listed_at': self._at(at, self._zone(row['id'])), 'circuits': circuits}

    @_guarded
    def firmware(self, which=None):
        """The firmware of every charger of an installation and whether a newer one waits."""
        row = self._installation(which)
        iid = self._uuid(row['id'])
        names = {c.get('id'): c.get('name') for c in self._chargers()[0]}

        def fetch():
            rows = self._call('GET', f'/api/chargerFirmware/installation/{iid}')
            if not isinstance(rows, list):
                raise ZaptecError('Zaptec answered the firmware list with something that is not a list')
            return [_clean({'charger': names.get(r.get('chargerid')), 'device_id': r.get('deviceid'), 'online': r.get('isonline'),
                            'version': r.get('currentversion'), 'available': r.get('availableversion'), 'up_to_date': r.get('isuptodate')})
                    for r in rows if isinstance(r, dict)]

        rows, at = self._cached(f'firmware-{iid}', self.config.list_cache, fetch)
        versions = collections.Counter(r['version'] for r in rows if isinstance(r.get('version'), str))
        return {'installation': row.get('name'), 'listed_at': self._at(at, self._zone(row['id'])), 'chargers': rows,
                'versions': dict(versions.most_common()),
                'not_up_to_date': [r.get('charger') or r.get('device_id') for r in rows if r.get('up_to_date') is False]}

    # ---- chargers
    def _chargers(self):
        return self._cached('chargers', self.config.list_cache, lambda: [
            row for row in (_charger_row(r) for r in self._pages('/api/chargers')) if _is_id(row.get('id'))])

    def _charger(self, which):
        if not isinstance(which, str) or not which.strip():
            raise ZaptecError('a charger is named by its name, its serial number (device id) or its id')

        def label(r):
            return str(r.get('name') or r.get('device_id'))

        rows, at = self._chargers()
        try:
            return _pick(rows, which, ('id', 'device_id', 'name'), 'charger', label)
        except ZaptecError:
            if self._clock().timestamp() - at <= UNKNOWN_AFTER:
                raise
        self._drop('chargers')            # it may have been installed since the list was read
        return _pick(self._chargers()[0], which, ('id', 'device_id', 'name'), 'charger', label)

    @_guarded
    def chargers(self, installation=None):
        """The chargers this login sees, or those of one installation. Online and mode are as of
        listed_at: status() and state() read them live."""
        rows, at = self._chargers()
        zone = self._only_zone()
        if installation is not None:
            row = self._installation(installation)
            rows, zone = [r for r in rows if r.get('installation_id') == row['id']], self._zone(row['id'])
        return {'listed_at': self._at(at, zone), 'chargers': rows}

    @_guarded
    def _state(self, charger):
        cid = self._uuid(charger['id'])

        def fetch():
            rows = self._call('GET', f'/api/chargers/{cid}/state')
            if not isinstance(rows, list):
                raise ZaptecError('Zaptec answered the state of a charger with something that is not a list')
            return _observations(rows, charger.get('type'))

        return self._cached(f'state-{cid}', self.config.state_cache, fetch)

    @_guarded
    def state(self, charger, everything=False):
        """One charger now: the summary, and with everything each observation the service has."""
        row = self._charger(charger)
        observations, at = self._state(row)
        zone = self._zone(row.get('installation_id'))
        out = {'charger': row.get('name'), 'device_id': row.get('device_id'), 'id': row.get('id'), 'installation': row.get('installation'),
               'read_at': self._at(at, zone), 'newest_value_at': _newest(observations, zone), 'summary': _summary(observations)}
        if everything:
            out['observations'] = [_clean({**o, 'at': _local(parse_time(o.get('at')), zone)}) for o in observations]
        return _clean(out)

    @_guarded
    def status(self, installation=None):
        """Every charger of an installation as it is now: one read of the state per charger."""
        inst = self._installation(installation)
        zone = self._zone(inst['id'])
        mine = [r for r in self._chargers()[0] if r.get('installation_id') == inst['id'] and r.get('active') is not False]
        counts = {'charging': 0, 'connected': 0, 'free': 0, 'offline': 0}
        rows = []
        for charger in mine[:MAX_STATUS]:
            name = charger.get('name') or charger.get('device_id')
            try:
                observations, _ = self._state(charger)
            except ZaptecError as e:
                counts['not read'] = counts.get('not read', 0) + 1
                rows.append({'charger': name, 'error': str(e)})
                continue
            s = _summary(observations)
            row = {'charger': name, 'mode': s.get('mode')}
            if s.get('online') is False:
                row['mode'] = 'offline'
                counts['offline'] += 1
            else:
                kind = {'charging': 'charging', 'disconnected': 'free'}.get(s.get('mode'), 'connected')
                counts[kind] += 1
                row.update(_clean({'power_w': s.get('power_w') or None, 'session_kwh': s.get('session_kwh') if kind != 'free' else None,
                                   'current_a': s.get('current_a') if kind == 'charging' else None, 'final_stop': s.get('final_stop') or None,
                                   'warnings': s.get('warnings')}))
            row['value_at'] = _newest(observations, zone)
            rows.append(_clean(row))
        out = {'installation': inst.get('name'), 'read_at': _local(self._clock(), zone), 'counts': counts, 'chargers': rows}
        if len(mine) > MAX_STATUS:
            out['not_read'] = f'{len(mine) - MAX_STATUS} more chargers: read them one by one'
        return out

    # ---- sessions and usage
    @_guarded
    def sessions(self, month=None, since=None, until=None, installation=None, charger=None, limit=200, include_voided=False):
        """The finished sessions of an installation or of one charger that ENDED in a time range,
        oldest first. A session that was voided, usually because a corrected one replaced it, is
        counted apart and never in the totals."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ZaptecError('limit is a whole number of at least 1')
        if installation is not None and charger is not None:
            raise ZaptecError('name an installation or a charger, not both')
        if charger is not None:
            row = self._charger(charger)
            scope, about = {'ChargerId': self._uuid(row['id'])}, {'charger': row.get('name') or row.get('device_id')}
            zone = self._zone(row.get('installation_id'))
        else:
            row = self._installation(installation)
            scope, about, zone = {'InstallationId': self._uuid(row['id'])}, {'installation': row.get('name')}, self._zone(row['id'])
        start, end = time_range(month, since, until, zone)
        rows, ids, cursors, cursor, complete = [], set(), set(), None, True
        for _ in range(MAX_SESSION_PAGES):
            query = {'From': _wire(start), 'To': _wire(end), **scope, 'PageSize': SESSION_PAGE, 'Order': 0}
            if cursor:
                query['Cursor'] = cursor
            page = self._call('GET', '/api/sessions/archived', query)
            if not isinstance(page, dict) or not isinstance(page.get('sessions'), list):
                raise ZaptecError('Zaptec answered the archived sessions with something that is not a page of them')
            for r in page['sessions']:
                if isinstance(r, dict) and r.get('id') not in ids:       # a session that comes twice is counted once
                    rows.append(r)
                    if isinstance(r.get('id'), str):
                        ids.add(r['id'])
            cursor = page.get('cursor')
            if not page.get('hasmore') or not isinstance(cursor, str) or not cursor or not page['sessions']:
                break
            if cursor in cursors or len(rows) >= MAX_SESSIONS:           # going in circles, or more than is read
                complete = False
                break
            cursors.add(cursor)
        else:
            complete = False
        shown, voided, count, energy = [], 0, 0, 0.0
        for r in rows:
            void = bool(r.get('voided') or r.get('replacedbysessionid'))
            if void:
                voided += 1
            else:
                count += 1
                energy += _number(r.get('energy')) or 0
            if include_voided or not void:
                shown.append(_session_row(r, zone))
        out = {**about, 'from': _local(start, zone), 'to': _local(end, zone), 'time_zone': str(zone), 'sessions': shown[:limit],
               'totals': {'sessions': count, 'kwh': round(energy, 3)}, 'complete': complete}
        if voided:
            out['voided'] = voided
        if len(shown) > limit:
            out['not_shown'] = len(shown) - limit
        return out

    @_guarded
    def usage(self, month=None, since=None, until=None, installation=None, by='user'):
        """Zaptec's own usage report of an installation for a time range: sessions and energy per
        user, per charger or per charge card."""
        if not isinstance(by, str) or by not in GROUPS:
            raise ZaptecError(f'by is one of {", ".join(GROUPS)}')
        row = self._installation(installation)
        zone = self._zone(row['id'])
        start, end = time_range(month, since, until, zone)
        report = self._call('POST', '/api/chargehistory/installationreport', body={
            'fromDate': _wire(start), 'endDate': _wire(end), 'installationId': self._uuid(row['id']), 'groupBy': GROUPS[by], 'reportFormat': 0})
        if not isinstance(report, dict):
            raise ZaptecError('Zaptec answered the usage report with something that is not one')
        listed = report.get('totaluserchargerreportmodel') if isinstance(report.get('totaluserchargerreportmodel'), list) else []
        rows, count, energy = [], 0, 0.0
        for r in listed:
            if not isinstance(r, dict):
                continue
            sessions, kwh = _number(r.get('totalchargesessioncount')) or 0, _number(r.get('totalchargesessionenergy')) or 0
            user = r.get('userdetails') if isinstance(r.get('userdetails'), dict) else {}
            rows.append(_clean({'group': r.get('groupasstring'), 'email': user.get('email'),
                                'sessions': int(sessions) if float(sessions).is_integer() else sessions, 'kwh': round(kwh, 3)}))
            count += sessions
            energy += kwh
        return {'installation': _str(report.get('installationname')) or row.get('name'), 'from': _local(start, zone), 'to': _local(end, zone),
                'time_zone': str(zone), 'grouped_by': by, 'rows': rows,
                'totals': {'sessions': int(count) if float(count).is_integer() else count, 'kwh': round(energy, 3)}}


# ---------------------------------------------------------------- command line
def main(argv=None):
    parser = argparse.ArgumentParser(prog='zaptec', description='Read a Zaptec charging installation through the published API.')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('installations', help='the installations this login sees')
    one = sub.add_parser('installation', help='one installation with its settings')
    one.add_argument('installation', nargs='?')
    one.add_argument('--users', action='store_true', help='with the people who charged there in the last year')
    for name, text in (('circuits', 'circuits and the chargers on each'), ('chargers', 'the chargers'),
                       ('status', 'every charger as it is now'), ('firmware', 'firmware per charger')):
        sub.add_parser(name, help=text).add_argument('installation', nargs='?')
    state = sub.add_parser('state', help='one charger now')
    state.add_argument('charger')
    state.add_argument('--all', action='store_true', help='every observation, not only the summary')
    for name, text in (('sessions', 'finished sessions that ended in a time range'), ('usage', "Zaptec's usage report for a time range")):
        ranged = sub.add_parser(name, help=text)
        ranged.add_argument('--month', help='YYYY-MM')
        ranged.add_argument('--since', help='a day or a time')
        ranged.add_argument('--until', help='a day or a time, not included')
        ranged.add_argument('--installation')
        if name == 'sessions':
            ranged.add_argument('--charger')
            ranged.add_argument('--limit', type=int, default=200)
            ranged.add_argument('--voided', action='store_true', help='show voided sessions too')
        else:
            ranged.add_argument('--by', default='user', choices=list(GROUPS))
    sub.add_parser('forget', help='drop the kept login token')
    args = parser.parse_args(argv)
    try:
        z = Zaptec()
        if args.command == 'forget':
            z.forget()
            return 0
        out = {
            'installations': lambda: z.installations(),
            'installation': lambda: z.installation(args.installation, users=args.users),
            'circuits': lambda: z.circuits(args.installation),
            'chargers': lambda: z.chargers(args.installation),
            'status': lambda: z.status(args.installation),
            'firmware': lambda: z.firmware(args.installation),
            'state': lambda: z.state(args.charger, everything=args.all),
            'sessions': lambda: z.sessions(args.month, args.since, args.until, args.installation, args.charger, args.limit, args.voided),
            'usage': lambda: z.usage(args.month, args.since, args.until, args.installation, args.by),
        }[args.command]()
    except ZaptecError as e:
        print('zaptec: ' + ' '.join(str(e).split()), file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
