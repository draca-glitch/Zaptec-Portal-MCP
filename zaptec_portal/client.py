"""Zaptec cloud client: stdlib only.

Library:
    from zaptec_portal.client import Zaptec
    z = Zaptec()                                   # login from the settings, token kept between runs
    z.installations()                              # what this login sees
    z.status('garage')                             # every charger of an installation, live
    z.state('P01')                                 # one charger: mode, power, session energy, currents
    z.sessions(month='2026-11', installation='garage')      # finished sessions that ended in that month
    z.usage(month='2026-11', installation='garage', by='user')
    plan = z.prepare_restart('P01')                # what a restart would do; nothing is sent
    z.restart(plan)                                # sends it; pause/resume and prepare_current/set_current go the same way

CLI (python3 -m zaptec_portal, or the `zaptec` command when installed):
    zaptec installations | installation [name] [--users] | circuits [name] | chargers [name] | status [name]
    zaptec state <charger> [--all] | firmware [name] [--history] | forget
    zaptec restart|pause|resume <charger> [--send] [--wait S] | current <amps> [name] [--send] | log [--limit N]
    zaptec sessions (--month YYYY-MM | --since D --until D) [--installation N | --charger C] [--limit N] [--voided]
    zaptec usage (--month YYYY-MM | --since D --until D) [--installation N] [--by user|charger|card]

The login comes from ~/.config/zaptec-portal/secrets.env (or ZAPTEC_SECRETS, must be mode 600),
other settings from ~/.config/zaptec-portal/settings.env (or ZAPTEC_SETTINGS); ZAPTEC_* variables
in the process environment win over both. See secrets.env.example and settings.env.example.

Only the calls of Zaptec's published API are used (https://docs.zaptec.com), in the way its usage
guidelines ask for: a User-Agent that names this program, the token kept until it runs out, the
lists of installations and chargers fetched at most once an hour and kept on disk, the state of a
charger at most once a minute, a pause between requests, waiting when the service says 429.

Everything reads, except restart(), pause(), resume() and set_current(). A read may be repeated
without harm, which is why a gateway error is tried again. A change does not go through that
path: it is switched off unless ZAPTEC_WRITES=1 stands in a settings file, it is written to a log
before it is sent, it is sent once, and an answer that does not arrive is reported as unknown and
never as a reason to send again.
"""
import argparse
import collections
import contextlib
import copy
import dataclasses
import datetime
import email.utils
import errno
import functools
import hashlib
import html.entities
import http.client
import json
import math
import os
import random
import re
import socket
import stat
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

try:
    import fcntl
except ImportError:         # not on Windows: msvcrt's lock is taken there
    fcntl = None
try:
    import msvcrt
except ImportError:
    msvcrt = None

USER_AGENT = f'Zaptec-Portal-MCP/{__version__}'
API = 'https://api.zaptec.com'
CONFIG_DIR = '.config/zaptec-portal'
CACHE_DIR = '.cache/zaptec-portal'
LOG_FILE = '.local/state/zaptec-portal/writes.jsonl'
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
MAX_BODY = 8 * 1024 * 1024
MAX_SETTINGS = 1024 * 1024          # bytes of a settings file that are read: one that is larger is no settings file
NO_BODY = 'it has no size or no name, so it is not a plain file on a disk'
LOG_INTERRUPTED = 'The log of changes could not be written afterwards (interrupted).'
YES_KEYS = ('code', 'details', 'message')       # what a JSON object that says yes to a command may hold at its top
MAX_VALUE = 300           # characters of one observation that are passed on
RETRY_BUSY = 4            # times a 429 is waited out
MAX_WAIT = 60.0           # a wait the service asks for that is longer than this is not sat out: the call gives up
RETRY_GATEWAY = 3         # times a 502, 503 or 504 is tried again
UNKNOWN_AFTER = 900.0     # a name that is not in the list makes the list be read again, if it is older than this
YEARS = (2010, 2100)      # a time range outside these years is a slip of the pen
VERIFY_STEP = 15.0        # seconds between two looks at a charger that was told to restart
LOOK_LATE = 1.0           # a look that would start more than this after the wait is over is not made
MAX_VERIFY = 600.0        # the longest a charger is watched after a restart
LOG_TAIL = 256 * 1024     # bytes at the end of the log of changes that are read: the newest entries
LOG_KEYS = ('at', 'user', 'event', 'id', 'charger', 'charger_id', 'device_id', 'installation', 'installation_id', 'amps', 'set', 'state',
            'answer', 'error', 'waited_s')
EARLIER_HOURS = 24        # how long the next preview mentions a restart that was sent from here
PREVIEW_LIFE = 600.0      # seconds a preview is good for the send it describes
NO_REASON = 'no reason given'
LOOK_LATER = ('Do not send it again: read the state of the charger in a while, an uptime that began again says it '
              'restarted.')
RESTART, PAUSE, RESUME, UPGRADE, DEAUTHORIZE = 102, 506, 507, 200, 10001     # the command numbers are Zaptec's
COMMANDS = {'restart': RESTART, 'pause': PAUSE, 'resume': RESUME, 'upgrade': UPGRADE, 'deauthorize': DEAUTHORIZE}
AFTERWARDS = {            # what to do about a change nobody knows the outcome of
    'restart': LOOK_LATER,
    'pause': 'Do not send it again: read the state of the charger in a while, a final stop that is set says it was paused.',
    'resume': 'Do not send it again: read the state of the charger in a while, a final stop that is no longer set says it was resumed.',
    'upgrade': 'Do not send it again: read the firmware of the charger in a while, a new version says it was upgraded.',
    'deauthorize': 'Do not send it again: read the state of the charger in a while, a charger that no longer charges says it was done.',
    'current': 'Do not send it again: read the installation in a while, its available current says whether it was done.',
    'priority': 'Do not send it again: read the state of the charger in a while, its allocated current says whether it was done.',
    'limits': 'Do not send it again: read the state of the charger in a while (all observations), its limits say whether it was done.',
    'settings': 'Do not send it again: read the installation in a while, its settings say whether it was done.'}
WHAT = {'restart': 'the restart of {}', 'pause': 'the pause of charging at {}', 'resume': 'the resume of charging at {}',
        'upgrade': 'the firmware upgrade of {}', 'deauthorize': 'the stop and deauthorization of the charge at {}'}
DONE = {'restart': 'restarted', 'pause': 'been paused', 'resume': 'been resumed', 'upgrade': 'been upgraded',
        'deauthorize': 'been stopped'}
SIGNS = {                 # what a charger shows after a change: in full, in short, and the key of the time in the result
    'restart': ('a new start (an uptime that began again)', 'a new start', 'restarted_at'),
    'pause': ('the stop (a final stop that is set)', 'the stop', 'paused_at'),
    'resume': ('that the stop was lifted (a final stop that is no longer set)', 'the stop being lifted', 'resumed_at'),
    'upgrade': ('another firmware version', 'another firmware version', 'upgraded_at'),
    'deauthorize': ('that it no longer charges', 'the charge ending', 'stopped_at')}
CHANGE_COMMANDS = ('restart', 'pause', 'resume', 'current', 'upgrade', 'deauthorize', 'priority', 'limits', 'settings')
STOPS = ('pause', 'resume')   # the commands a final stop is the sign of
TOP_CHARGER = 32          # amperes: the most Zaptec takes as a current of one charger
PRIORITY_PHASES = (1, 3)  # Zaptec's MaxPhase
OFFLINE_PHASES = {'auto': 0, '1': 1, '2': 2, '3': 4, 'all': 7}       # Zaptec's Phases: a set of bits, none = it chooses itself
MAX_METER_INTERVAL = 86400
LIMITS = {                # a limit of one charger: (Zaptec's name for it in the update, the observation that shows it)
    'max_current_a': ('maxChargeCurrent', 510), 'min_current_a': ('minChargeCurrent', 511), 'max_phases': ('maxChargePhases', None),
    'offline_current_a': ('offlineChargeCurrent', 523), 'offline_phases': ('offlineChargePhase', None),
    'meter_interval_s': ('meterValueInterval', None)}
SETTINGS = {              # a setting of an installation: (Zaptec's name for it in the update, the key that shows it in the details)
    'phase_switch_current_a': ('threeToOnePhaseSwitchCurrent', 'three_to_one_phase_switch_current_a'),
    'minimum_power_when_offline': ('minPowerOfflineMode', 'minimum_power_when_offline')}
CURRENT_GAP = 900.0       # seconds between two changes of the available current of one installation: Zaptec asks for that
HELD = frozenset({errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES})     # what a lock that someone else holds fails with
LOCK_BYTE = 2 ** 31 - 2   # where msvcrt's lock sits in the log: past anything a log grows to, so no read of it is kept out
SETTLED = ('disconnected', 'connected, waiting', 'connected, finished')     # modes of a charger that is known not to charge
LOW_CURRENT = 6           # amperes below which no car charges
ACCEPTED = (200, 201, 202, 204)
REJECTED = 528            # Zaptec's number for a command the charger turned down, as a status or in the answer
FIRMWARE, UPTIME, FINAL_STOP, MODE = 911, 820, 718, 710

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

_TOKEN = re.compile(r'[\x21-\x7e]{1,8192}')       # a login token: visible characters, no space, no line break
_UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', re.I)
_TIME = re.compile(r'(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d)(?::(\d\d))?(?:[.,](\d+))?\s*(Z|[+-]\d\d:?\d\d)?', re.I)
_DAY = re.compile(r'\d{4}-\d\d-\d\d')
_MONTH = re.compile(r'(\d{4})-(\d\d)')


class ZaptecError(Exception):
    pass


class ZaptecUnconfirmed(ZaptecError):
    """A change was sent and nothing says whether it was made. It must not be sent again on that ground."""


class ZaptecNotSent(ZaptecError):
    """A request that never left this machine: nothing listened at the address, or its name was not found."""


_SENT_HERE = {}             # (steady clock, installation id) -> when this process sent a change of its available current


# ---------------------------------------------------------------- configuration
def _env_file(path):
    """(the text of a settings file, what the system says of that file), both of the one file that
    was opened: between two looks a name can come to stand for another file. Only a plain file is
    read, and no more of it than a settings file can hold: a pipe may never answer, a device may
    never end. A mark at the start that says it is UTF-8 is no part of the text, and a file with
    bytes that stand in no text is not one."""
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0))
    try:
        found = os.fstat(fd)
        if not stat.S_ISREG(found.st_mode):
            raise OSError(errno.EINVAL, 'it is not a plain file', path)
        raw = b''
        while len(raw) <= MAX_SETTINGS and (piece := os.read(fd, MAX_SETTINGS + 1 - len(raw))):
            raw += piece
    finally:
        os.close(fd)
    if len(raw) > MAX_SETTINGS:
        raise ValueError(f'it is larger than {MAX_SETTINGS // 1024} KiB')
    if b'\x00' in raw:
        raise ValueError('it is no text')
    return raw.decode('utf-8-sig'), found


def _env_text(path):
    return _env_file(path)[0]


def _env_lines(text):
    return re.split(r'\r\n|\r|\n', text)


def _env_pair(line):
    """(key, value) of a KEY=value line, or None: blank lines and # comments say nothing, `export`
    in front is allowed, matching quotes around the value are taken off."""
    line = line.strip()
    if not line or line.startswith('#') or '=' not in line:
        return None
    key, value = line.split('=', 1)
    key, value = re.sub(r'^export\s+', '', key.strip()).strip(), value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in '\'"':
        value = value[1:-1]
    return key, value


def read_env_file(path):
    """The settings of a file of KEY=value lines."""
    return dict(pair for pair in map(_env_pair, _env_lines(_env_text(path))) if pair)


def _says(text):
    """What the text of a settings file says about the switch for changes: None for nothing, True
    for ZAPTEC_WRITES=1 and nothing else, False for anything else. Every line that mentions the
    switch and is no comment counts, however it is written: a line this program does not read as
    a yes may well have been meant as a no."""
    lines = [line for line in _env_lines(text) if 'zaptec_writes' in line.lower() and not line.lstrip().startswith('#')]
    return all(_env_pair(line) == ('ZAPTEC_WRITES', '1') for line in lines) if lines else None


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
    writes: bool = False           # changes may be sent: ZAPTEC_WRITES=1 in a settings file, never the environment
    verify: float = 150.0          # seconds a charger is watched after a restart was accepted
    log: str = '~/' + LOG_FILE     # every change is written here before it is sent
    switch_files: tuple = ()       # the files ZAPTEC_WRITES is read from again whenever a change is asked for

    def __post_init__(self):
        parts = urllib.parse.urlsplit(self.url)
        if parts.scheme not in ('http', 'https') or not parts.hostname:
            raise ZaptecError(f'ZAPTEC_URL must be the address of the API, {API} unless there is a reason (got {self.url!r})')
        if parts.scheme == 'http' and not (self.allow_http or parts.hostname in LOOPBACK):
            raise ZaptecError('ZAPTEC_URL is plain http: refused, because the password and the token would travel in the '
                              'clear. Use https, or set ZAPTEC_ALLOW_HTTP=1 if that really is intended')
        self.url = self.url.rstrip('/')
        self.cache_dir = os.path.expanduser(self.cache_dir)
        self.log = os.path.abspath(os.path.expanduser(self.log))
        if isinstance(self.timeout, bool) or not isinstance(self.timeout, (int, float)) or not 0 < self.timeout < float('inf'):
            raise ZaptecError('ZAPTEC_TIMEOUT is a number of seconds above zero')
        if isinstance(self.verify, bool) or not isinstance(self.verify, (int, float)) or not 0 <= self.verify <= MAX_VERIFY:
            raise ZaptecError(f'ZAPTEC_VERIFY is a number of seconds from 0 to {MAX_VERIFY:g}')
        if self.tz_name:
            try:
                zoneinfo.ZoneInfo(self.tz_name)
            except (KeyError, ValueError, OSError):
                raise ZaptecError(f'ZAPTEC_TZ is not a time zone this machine knows: {self.tz_name!r} (e.g. Europe/Stockholm)') from None


def _read_optional(explicit, default):
    path = os.path.expanduser(explicit or default)
    if os.path.exists(path):
        try:
            return path, read_env_file(path)
        except (OSError, ValueError) as e:
            why = getattr(e, 'strerror', None) or (e.args[0] if type(e) is ValueError else type(e).__name__)
            raise ZaptecError(f'{path} cannot be read as a settings file ({why})') from None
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


def _not_plain(path):
    """Whether a name stands for something that is not opened at all: what is no file, and what
    the system makes up as it is read (/proc, /sys, a device)."""
    return not stat.S_ISREG(os.stat(path).st_mode) or os.path.realpath(path).startswith(('/proc/', '/sys/', '/dev/'))


def _unsafe(found):
    """Why the file that was read cannot hold the switch for changes, or None; `found` is what the
    system says of that open file (_env_file). It must be a plain file on a disk that only its
    owner can write: what the environment or a command line can fill (a file without a name or
    without a size) is no such file, and neither is one that somebody else can change."""
    if not found.st_size or not found.st_nlink:
        return NO_BODY
    if found.st_mode & 0o022:
        return 'others than its owner can write it (chmod go-w makes it count)'
    if hasattr(os, 'geteuid') and found.st_uid not in (0, os.geteuid()):
        return 'it belongs to another user'
    return None


def _switch(paths, ignored=None):
    """Whether changes are switched on: ZAPTEC_WRITES=1 stands in one of these files, in one that
    may hold it (_unsafe), and nothing in any of them says otherwise. A file that is not there
    says nothing, and so does one that does not mention the switch. Everything else is a no,
    wherever it stands: a file that says anything but a clean yes (_says), one that says yes and
    may not hold it (added to `ignored` with the reason), one that cannot be read, and what is no
    plain file on a disk. That is not opened at all. Who may write a file is asked of the file
    the text was read from, not of its name a second time."""
    yes = spoiled = False
    for path in paths:
        try:
            if _not_plain(path):
                spoiled = True
                continue
            text, found = _env_file(path)
            said, why = _says(text), _unsafe(found)
        except FileNotFoundError:
            continue
        except (OSError, ValueError, TypeError):
            spoiled = True
            continue
        if said and why is None:
            yes = True
        elif said is not None:
            spoiled = True
            if said and ignored is not None:
                ignored.append(f'{path}: {why}')
    return yes and not spoiled


def load_config(settings_file=None, secrets_file=None, environ=None):
    """Settings can be read by anyone; the secrets file holds the login and must be private to its
    owner. One private file holding everything works too. A ZAPTEC_* variable in the process
    environment overrides both files, except the switch for changes: ZAPTEC_WRITES counts only
    where it stands in one of the two files, and it is read from them again whenever a change is
    asked for."""
    environ = os.environ if environ is None else environ
    home = environ.get('HOME') or os.path.expanduser('~')
    folder = os.path.join(home, CONFIG_DIR)
    secrets_path, secrets = _read_optional(secrets_file or environ.get('ZAPTEC_SECRETS'), os.path.join(folder, 'secrets.env'))
    if secrets and os.stat(secrets_path).st_mode & 0o077:
        raise ZaptecError(f'{secrets_path} holds the Zaptec password and is readable by others: chmod 600 it')
    settings_path, settings = _read_optional(settings_file or environ.get('ZAPTEC_SETTINGS'), os.path.join(folder, 'settings.env'))
    if 'ZAPTEC_PASSWORD' in settings:
        raise ZaptecError(f'ZAPTEC_PASSWORD is in the settings file {settings_path}: move it to the secrets file {secrets_path}')
    values = {**secrets, **settings, **{k: v for k, v in environ.items() if k.startswith('ZAPTEC_') and v}}
    missing = [k for k in ('ZAPTEC_USER', 'ZAPTEC_PASSWORD') if not values.get(k)]
    if missing:
        raise ZaptecError(f'{", ".join(missing)} not set (looked in the environment, {settings_path} and {secrets_path})')
    return Config(
        user=values['ZAPTEC_USER'], password=values['ZAPTEC_PASSWORD'], url=values.get('ZAPTEC_URL') or API,
        tz_name=values.get('ZAPTEC_TZ', ''), timeout=_seconds(values, 'ZAPTEC_TIMEOUT', 30),
        cache_dir=values.get('ZAPTEC_CACHE_DIR') or os.path.join(home, CACHE_DIR),
        list_cache=_seconds(values, 'ZAPTEC_LIST_CACHE', 3600), state_cache=_seconds(values, 'ZAPTEC_STATE_CACHE', 60),
        allow_http=values.get('ZAPTEC_ALLOW_HTTP') == '1', writes=_switch((secrets_path, settings_path)),
        verify=_seconds(values, 'ZAPTEC_VERIFY', 150), log=values.get('ZAPTEC_WRITE_LOG') or os.path.join(home, LOG_FILE),
        switch_files=(secrets_path, settings_path))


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


def _id(value):
    """An id of the service in lower case: the same id in other letters is the same id."""
    return value.lower() if isinstance(value, str) else value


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
        if re.fullmatch(r'-?[0-9]{1,15}', text):
            return int(text)
        if re.fullmatch(r'-?[0-9]{1,15}[.,][0-9]{1,15}', text):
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


_JSON_SHORT = {'"': '"', '\\': '\\\\', '/': '/', '\b': 'b', '\f': 'f', '\n': 'n', '\r': 'r', '\t': 't'}
_NAMED = collections.defaultdict(list)      # a character -> the names HTML has for it, the longest first
for _entity, _character in sorted(html.entities.html5.items(), key=lambda item: -len(item[0])):
    _NAMED[_character].append(_entity)
_WINDOWS = {bytes([b]).decode('cp1252'): b for b in range(0x80, 0xa0) if b not in (0x81, 0x8d, 0x8f, 0x90, 0x9d)}
ZEROS = 16                # zeros in front of the number of an HTML entity that are still read as that entity
SPELLED = 1 + max(max(map(len, html.entities.html5)), ZEROS + 9)       # the most characters one character takes in a spelling
_TAG = re.compile(r'<[^<>]*>')      # no < inside: a page of nothing but < costs one pass
_HALF_TAG = re.compile(r'<[^<>]*\Z')
GAP = '\x00'              # stands where a tag was taken out, until the secrets have been looked for


def _either_case(hexadecimal):
    return ''.join(f'[{c.lower()}{c.upper()}]' if c.isalpha() else c for c in hexadecimal)


def _spelled(secret, gaps=False):
    """A pattern that finds a secret however a service writes it back, character by character and
    in any mix: as it is, in a URL or a form (%XX of UTF-8 or Latin-1, + for a space), inside JSON
    (\\uXXXX, \\/ and the like), in HTML (a name such as &amp; or &ouml;, a number such as &#39;
    or &#x27;, with or without the semicolon). White space in a row counts as one or as many,
    because the text that is searched may have been tidied. With `gaps` the pattern is for a
    text in which GAP stands where a tag was: one may stand between any two characters, and in
    the place of white space. None for a secret that is empty."""
    def one(c):
        forms = [r'[\s\x00]+' if gaps else r'\s+', r'\+', '&nbsp;?'] if c.isspace() else [re.escape(c)]
        forms.append(''.join('%' + _either_case(f'{b:02x}') for b in c.encode('utf-8', 'surrogatepass')))
        if 0x80 <= ord(c) <= 0xff:
            forms.append('%' + _either_case(f'{ord(c):02x}'))
        units = c.encode('utf-16-be', 'surrogatepass')
        forms.append(''.join(r'\\u' + _either_case(units[i:i + 2].hex()) for i in range(0, len(units), 2)))
        if c in _JSON_SHORT:
            forms.append(r'\\' + _JSON_SHORT[c])
        forms += ['&' + re.escape(name) for name in _NAMED.get(c, ())]
        if c in _WINDOWS:                   # what a browser makes of &#128; and of %80: the byte of Windows-1252
            forms += ['%' + _either_case(f'{_WINDOWS[c]:02x}'), f'&#0{{0,{ZEROS}}}{_WINDOWS[c]};?',
                      f'&#[xX]0{{0,{ZEROS}}}' + _either_case(f'{_WINDOWS[c]:x}') + ';?']
        forms += [f'&#0{{0,{ZEROS}}}{ord(c)};?', f'&#[xX]0{{0,{ZEROS}}}' + _either_case(f'{ord(c):x}') + ';?']
        return '(?:' + '|'.join(forms) + ')'
    def run(text):
        out, spaced = [], False
        for c in text:
            out.append(one(c) + ('?' if c.isspace() and spaced else ''))
            spaced = c.isspace()
        return (r'\x00*' if gaps else '').join(out)
    secret = secret.strip()
    if not gaps:
        return run(secret) or None
    parts, at = [], 0
    for tag in _TAG.finditer(secret):       # a part of the secret that looks like a tag went with the tags
        parts += [run(secret[at:tag.start()]), f'(?:{run(tag.group())}|\\x00)']
        at = tag.end()
    return r'\x00*'.join(part for part in parts + [run(secret[at:])] if part) or None


def _said(text, scrub=None):
    """What the service said in an answer that is not a result, in one line of at most 300
    characters. `scrub` takes the secrets out of it, and the tags of a page, before the line is
    cut: half a secret is one no pattern finds. An answer that is JSON without a message is not
    quoted: it may be a result after all, with everything a result holds."""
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
            parts += [f'{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}'
                      for k, v in list(answer['errors'].items())[:5]]
    said = ' '.join((': '.join(dict.fromkeys(parts)) if parts else '' if is_json else text).split())
    if scrub:
        return scrub(said, 300, tags=not parts) or NO_REASON
    return (said if parts else ' '.join(_TAG.sub(' ', said).split()))[:300] or NO_REASON


def _installation_row(r):
    place = ' '.join(p for p in (_text(r.get('zipcode')), _text(r.get('city'))) if p)
    address = ', '.join(p for p in (_text(r.get('address')), place) if p)
    phases = [r.get(f'availablecurrentphase{n}') for n in (1, 2, 3)]
    return _clean({
        'id': _id(r.get('id')), 'name': r.get('name'), 'address': address or None, 'type': _name(INSTALLATION_TYPES, r.get('installationtype')),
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
        'id': _id(r.get('id')), 'name': r.get('name'), 'device_id': r.get('deviceid'), 'installation': r.get('installationname'),
        'installation_id': _id(r.get('installationid')), 'circuit_id': _id(r.get('circuitid')), 'type': _name(DEVICE_TYPES, r.get('devicetype')),
        'active': r.get('active'), 'online': r.get('isonline'), 'mode': _name(MODES, r.get('operatingmode')),
        'authorization_required': r.get('isauthorizationrequired'), 'warnings': r.get('warnings') or None,
        'your_roles': _roles(r.get('currentuserroles'))})


def _circuit_row(r):
    chargers = r.get('chargers') if isinstance(r.get('chargers'), list) else []
    active = r.get('isactive') if r.get('isactive') is not None else r.get('active')
    return _clean({
        'id': _id(r.get('id')), 'name': r.get('name'), 'max_current_a': r.get('maxcurrent'), 'active': active,
        'chargers': [_clean({'id': _id(c.get('id')), 'name': c.get('name'), 'device_id': c.get('deviceid'), 'active': c.get('active'),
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
    """The observations most questions are about, with the numbers as numbers. Where the service
    lists the same observation more than once, it counts as _observed() says."""
    reports = collections.defaultdict(list)
    for o in observations:
        reports[o['id']].append(o)
    value = {k: _observed(rows, k)[0] for k, rows in reports.items()}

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


def _observed(observations, number):
    """(value, when the charger reported it) of one observation; a charger reports a value when it
    changes. Where the service lists the same observation more than once, the newest report counts;
    reports without a time that do not agree say nothing: which of them is the newest is not known."""
    rows = [(o.get('value'), parse_time(o.get('at'))) for o in observations if o.get('id') == number]
    dated = [row for row in rows if row[1] is not None]
    if dated:
        return max(dated, key=lambda row: row[1])
    return rows[0] if len({value for value, _ in rows}) == 1 else (None, None)


def _restarted(before, after, sent_at):
    """When a charger reported a new start after a restart was sent: an uptime lower than the one it
    had reported before, reported later than that one and not before the send (by this machine's
    clock: one that runs fast hides a restart, it does not make one up). A charger also reports its
    uptime while it runs, so a later report alone proves nothing, and without an uptime from before
    there is nothing to compare with."""
    (was, was_at), (now, now_at) = _observed(before, UPTIME), _observed(after, UPTIME)
    was, now = _number(was), _number(now)
    if None in (was, was_at, now, now_at):
        return None
    return now_at if now_at > was_at and now_at >= sent_at and now < was else None


def _turned(command, before, after, sent_at):
    """When a charger showed what a command asks for, or None: for a restart a new start, for a
    pause a final stop that is set and no charging, for a resume a final stop that is no longer
    set. The look before the send had it the other way, so the value itself is the sign; the time
    is the one the charger gave the value, and True where it gave none or one from before the send.
    A pause is seen only with a mode that says the charger does not charge: one that cannot be read
    proves nothing."""
    if command == 'restart':
        return _restarted(before, after, sent_at)
    if command in ('upgrade', 'deauthorize'):
        # an upgrade shows as another version, a stop as a mode that no longer says charging: each a
        # value the charger reported anew, later than the one the look before the send had
        number = FIRMWARE if command == 'upgrade' else MODE
        (was, was_at), (now, now_at) = _observed(before, number), _observed(after, number)
        if not was or not now or now == was or now_at is None or (was_at is not None and now_at <= was_at):
            return None
        if command == 'deauthorize' and (_summary(before).get('mode') != 'charging' or _summary(after).get('mode') not in SETTLED):
            return None
        return now_at if now_at >= sent_at else True
    (was, was_at), (now, now_at) = _observed(before, FINAL_STOP), _observed(after, FINAL_STOP)
    want = command == 'pause'
    if _flag(was) is want or _flag(now) is not want or (want and _summary(after).get('mode') not in SETTLED):
        return None
    if was_at is not None and now_at is not None and now_at <= was_at:
        return None                     # another value under the same or an older time: not a new report
    return now_at if now_at is not None and now_at >= sent_at else True


def _plain_amps(amps, top):
    """A number of amperes from 0 to `top` as a plain int or float, or None: no truth value, no
    text, nothing that only says it is a number, nothing that is not finite. Minus zero is zero."""
    if type(amps) is int:
        return amps if 0 <= amps <= top else None
    if type(amps) is float and math.isfinite(amps) and 0 <= amps <= top:
        return amps + 0.0
    return None


def _amps(amps):
    """A number of amperes in words, never rounded: what is shown is what is sent."""
    return str(int(amps)) if amps == int(amps) else repr(float(amps))


def _shows(limits, amps):
    """Whether the limits of an installation show this available current, for all its phases."""
    phases = limits.get('available_current_per_phase_a')
    same = lambda v: type(v) in (int, float) and v == amps  # noqa: E731
    return same(limits.get('available_current_a')) and (phases is None or all(same(p) for p in phases))


def _same(shown, wanted):
    """Whether a value the service shows is the value that was asked for: a truth value only as
    itself, a number as a number."""
    if type(wanted) is bool or type(shown) is bool:
        return shown is wanted
    return type(shown) in (int, float) and type(wanted) in (int, float) and shown == wanted


def _shape(summary, stop=False):
    return (('offline' if summary.get('online') is False else 'online') + f', {summary.get("mode") or "mode unknown"}'
            + ((', whether a final stop is set is not known' if summary.get('final_stop') is None
                else ', a final stop is set' if summary.get('final_stop') else ', no final stop is set') if stop else ''))


def _command_outcome(status, text, scrub=None, whole=True, charger=True):
    """What the answer to a command says: ('accepted' | 'refused' | 'unknown', in words; for
    accepted the words are Zaptec's answer as it came, if it said anything). Zaptec's answers
    carry a number of their own next to the status: 200 with a yes, 528 when the charger turned
    the command down. A yes is a status that says so together with an answer whose end arrived
    (`whole`) and that this program knows as a yes: nothing at all or the white space of JSON, an
    empty JSON object, or a JSON object whose numbers of that kind all say yes and that holds
    nothing else but words (YES_KEYS). Refused is what the
    service or the charger turned down before anything was done. Everything else is unknown, an
    answer that cannot be read as a yes included: Zaptec's own clients report commands that were
    answered with a fault and carried out."""
    top, said, tidy = _top(text), _said(text, scrub), ' '.join(text.split())
    codes = None if top is None else _codes(top)
    word = scrub(tidy, 300) if scrub else tidy[:300]
    if charger and (status == REJECTED or REJECTED in (codes or ())):     # the number is one for commands to a charger
        return 'refused', f'the charger refused it (Zaptec\'s code {REJECTED}): {said}'
    if status in ACCEPTED:
        if not whole:
            return 'unknown', (f'Zaptec answered {status}, and the end of its answer did not arrive as HTTP marks one: the answer '
                               f'may have broken off ({word or "nothing came"})')
        if not text.strip(' \t\r\n'):
            return 'accepted', ''
        if top is None:                     # a page is shown without its tags, other JSON as it came
            return 'unknown', (f'Zaptec answered {status} with something that is not the answer to a command '
                               f'({(word or ascii(text[:60])) if said == NO_REASON else said})')
        more = [k for k, v in top if k.strip().lower() not in YES_KEYS
                or (k.strip().lower() != 'code' and v is not None and not isinstance(v, str))]
        if not top or (codes and not more and all(c is not None and 200 <= c < 300 for c in codes)):
            return 'accepted', word
        if not codes:
            return 'unknown', f'Zaptec answered {status} without the code of its own that says yes ({word})'
        odd = next((c for c in codes if c is None or not 200 <= c < 300), 200)
        if odd != 200:
            return 'unknown', f'Zaptec answered {status} with its own code {"that is no number" if odd is None else odd} ({word})'
        return 'unknown', f'Zaptec answered {status} with a yes and with more than this program knows of a yes ({word})'
    if not charger and 400 <= status < 500 and status != 408:     # a refused update may have been taken: nothing says it was not
        return 'refused', {401: 'it did not take the login token (401). Make a new preview',
                           403: f'this login may not do that (403): {said}. It needs the owner or service role on the installation',
                           429: 'it answered with too many requests (429): that is its own limit on how often this is changed'
                           }.get(status, f'it answered {status}: {said}')
    if status == 401:
        return 'refused', 'Zaptec did not take the login token (401): nothing was done. Make a new preview'
    if status == 403:
        return 'refused', (f'Zaptec says this login may not do that (403): {said}. '
                           'A command needs the owner or service role on the charger')
    if status == 429:
        return 'refused', 'Zaptec answered with too many requests (429): nothing was done, and a change is not tried again by itself'
    if 400 <= status < 500 and status != 408:
        return 'refused', f'Zaptec refused it ({status}): {said}'
    return 'unknown', f'Zaptec answered {status} ({said})'


class _Object(list):
    """A JSON object as its pairs: a key that stands there twice is seen twice."""


def _written(plan):
    """A plan as it is written out, which is how two of them are compared: to Python 1 equals
    True, and an object may answer anything when asked whether it equals another. None for a
    plan that cannot be written out."""
    try:
        return json.dumps(plan, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return None


def _top(text):
    """The pairs at the top of an answer that is a JSON object; None for any other answer."""
    try:
        answer = json.loads(text, object_pairs_hook=_Object)
    except (ValueError, RecursionError):
        return None
    return answer if isinstance(answer, _Object) else None


def _codes(top):
    """Zaptec's own numbers in an answer: one for every `code` among the pairs at its top, the key
    in any case and as often as it stands there; None in the place of one that is no whole number."""
    def whole(v):                   # as the service wrote it: no rounding, no digits of another script
        if isinstance(v, str) and v.strip().isascii() and v.strip().isdigit() and len(v.strip()) <= 9:
            return int(v.strip())
        return v if isinstance(v, int) and not isinstance(v, bool) else None
    return [whole(v) for k, v in top if k.strip().lower() == 'code']


def read_log(path, strict=False):
    """(the newest entries of the log of changes, oldest first; whether older ones were left unread).
    Only a plain file is read, and only its last LOG_TAIL bytes: what the file is and how large it
    has grown must not matter. A line that is not an entry of this program is skipped. With strict
    a log that is there and cannot be read is an error and not an empty log: a rule that rests
    on the log must not pass because the log could not be asked."""
    def unread(why):
        if strict:
            raise ZaptecError(f'the log of changes {_plain(path)} cannot be read ({why}): what was sent before is not known')
        return [], False

    try:
        lines, more, _ = _read_tail(path)
    except FileNotFoundError:
        return [], False
    except OSError as e:
        return unread(e.strerror or type(e).__name__)
    return _entries(lines), more


def _read_tail(path):
    """_tail() of the log of changes at `path`, opened to read."""
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0))
    try:
        return _tail(fd)
    finally:
        os.close(fd)


def _tail(fd):
    """(the lines in the last LOG_TAIL bytes of the log, whether something stands before them, when
    the log was last written). Only a plain file is read: what the file is and how large it has
    grown must not matter."""
    found = os.fstat(fd)
    if not stat.S_ISREG(found.st_mode):
        raise OSError(errno.EINVAL, 'it is not a plain file')
    start = max(found.st_size - LOG_TAIL, 0)
    os.lseek(fd, start, os.SEEK_SET)
    data = b''
    while len(data) < LOG_TAIL:
        more = os.read(fd, LOG_TAIL - len(data))
        if not more:
            break
        data += more
    lines = data.split(b'\n')[1 if start else 0:]     # the first piece is the end of a line that began earlier
    return [raw.decode('utf-8', 'replace') for raw in lines], bool(start), datetime.datetime.fromtimestamp(found.st_mtime, UTC)


def _entries(lines):
    """The lines of the log that are entries of this program, with what may be passed on of them."""
    entries = []
    for raw in lines:
        try:
            entry = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        if isinstance(entry, dict) and isinstance(entry.get('event'), str) and isinstance(entry.get('state'), str):
            entries.append({k: _plain(entry[k])[:MAX_VALUE] if isinstance(entry[k], str) else entry[k] for k in LOG_KEYS
                            if isinstance(entry.get(k), str) or (not isinstance(entry.get(k), str) and _number(entry.get(k)) is not None)})
    return entries


def _earlier(entries, charger_id, now, event='restart', key='charger_id', within=EARLIER_HOURS * 3600):
    """The last change of one kind to a charger (or, by another key, to an installation) that left
    from here, or may have, in the last `within` seconds: {'state', 'at'}. A try that was refused
    or kept from leaving is none, and hides no earlier one. A line that says sending with nothing
    after it is an outcome nobody knows."""
    tries = {}
    for e in entries:
        if e.get('event') != event or _id(e.get(key)) != _id(charger_id) or not isinstance(e.get('id'), str):
            continue
        if e['state'] == 'sending':
            tries[e['id']] = {'state': 'unknown', 'at': e.get('at')}
        elif e['id'] in tries:
            tries[e['id']]['state'] = e['state']
    for last in reversed(list(tries.values())):
        at = parse_time(last['at'])
        if last['state'] not in ('refused', 'not_sent') and at is not None and (now - at).total_seconds() < within:
            return last
    return None


_STATES = ('sending', 'accepted', 'refused', 'unknown', 'not_sent', 'seen', 'not_seen')


def _named(text, key):
    found = re.search(r'"%s"\s*:\s*"([^"\\]*)"' % key, text)
    return found.group(1) if found else None


def _last_current(lines, iid, now, written):
    """The newest change of the available current of one installation in the lines of the log that
    left from here, or may have, less than CURRENT_GAP before `now`: {'state', 'at'}, or None.
    Every try counts but one that never left (not_sent), a refused one too: the service may have
    taken it all the same. A time ahead of `now` counts as now. A line that may be such a change
    and cannot be read as one (cut off, without a time that can be read, changed by hand) counts as
    made when the log was last written (`written`, state 'unreadable')."""
    tries, iid = {}, iid.lower()
    for raw in lines:
        if not raw.strip():
            continue
        try:
            e = json.loads(raw)
        except (ValueError, RecursionError):
            e = None
        if not isinstance(e, dict):         # what it is about is looked for in the text itself
            event, installation = _named(raw, 'event'), _named(raw, 'installation_id')
            if (event is None or event == 'current') and (installation is None or installation.lower() == iid):
                tries[object()] = {'state': 'unreadable', 'at': written}
            continue
        event, installation, state = e.get('event'), e.get('installation_id'), e.get('state')
        if (isinstance(event, str) and event != 'current') or (isinstance(installation, str) and installation.lower() != iid):
            continue
        if event != 'current' or not isinstance(installation, str) or state not in _STATES:
            tries[object()] = {'state': 'unreadable', 'at': written}
        elif state == 'sending':
            at = parse_time(e.get('at'))
            tries[e['id'] if isinstance(e.get('id'), str) else object()] = {'state': 'unknown' if at else 'unreadable', 'at': at or written}
        elif isinstance(e.get('id'), str) and e['id'] in tries:
            tries[e['id']]['state'] = state
    counted = [t for t in tries.values() if t['state'] != 'not_sent' and (now - t['at']).total_seconds() < CURRENT_GAP]
    return max(counted, key=lambda t: t['at']) if counted else None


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


def _pick(rows, which, keys, what, label, partial=True):
    """The one row `which` names: by one of `keys` in full, else by a part of its name."""
    wanted = _fold(which)
    found = [r for r in rows if wanted and any(isinstance(r.get(k), str) and _fold(r[k]) == wanted for k in keys)]
    if not found and partial and wanted:
        found = [r for r in rows if isinstance(r.get('name'), str) and wanted in _fold(r['name'])]
    if len(found) == 1:
        return found[0]
    names = ', '.join(label(r) for r in (found or rows)) or 'none'
    if found:
        raise ZaptecError(f'{which!r} fits more than one {what}: {names}')
    raise ZaptecError(f'no {what} {which!r}; there are: {names}')


def _guarded(method):
    """What the service sends is not trusted to be well formed. Whatever goes wrong while it is
    read leaves as a ZaptecError that says where, and not what was read: that may be a secret.
    An error that quotes the service leaves without the password and the login token in it."""
    @functools.wraps(method)
    def call(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except ZaptecError as e:
            scrub = getattr(args[0], '_scrub', None) if args else None
            if scrub and scrub(str(e)) != str(e):
                raise type(e)(scrub(str(e))) from None
            raise
        except MemoryError:
            raise ZaptecError('ran out of memory while an answer of Zaptec was read: it is too large to take in') from None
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


class _Heard:
    """The stream of an answer, which keeps the last line that was read from it."""

    def __init__(self, stream):
        self._stream, self.last = stream, None

    def readline(self, *args):
        self.last = self._stream.readline(*args)
        return self.last

    def __getattr__(self, name):
        return getattr(self._stream, name)


class _Answer(http.client.HTTPResponse):
    """An answer that can say whether its end arrived. The library takes the end of the
    connection for the end of the headers, of the size of a chunk and of what follows the last
    chunk; here the empty line that closes them must have come."""

    def begin(self):
        self.fp = self._heard = _Heard(self.fp)
        super().begin()

    def closed_off(self):
        """Whether the last line read was the empty one that ends the headers (asked before the
        body is read) or, of an answer in chunks, the chunks (asked after it)."""
        return self._heard.last in (b'\r\n', b'\n')


class _Told:
    """Makes the connections of a handler give answers of that kind."""

    def do_open(self, http_class, req, **args):
        def connection(*a, **kw):
            made = http_class(*a, **kw)
            made.response_class = _Answer
            return made
        return super().do_open(connection, req, **args)


class _Http(_Told, urllib.request.HTTPHandler):
    pass


class _Https(_Told, urllib.request.HTTPSHandler):
    pass


# ---------------------------------------------------------------- the client
class Zaptec:
    def __init__(self, config=None, clock=None, sleep=time.sleep, monotonic=time.monotonic):
        self.config = config or load_config()
        self._clock = clock or (lambda: datetime.datetime.now(UTC))
        self._sleep, self._monotonic = sleep, monotonic
        self._opener = urllib.request.build_opener(_NoRedirect, _Http, _Https)
        self._who = hashlib.sha256(f'{self.config.url}\n{self.config.user}'.encode('utf-8', 'replace')).hexdigest()[:16]
        self._last = None             # when the last request was sent
        self._token = None            # (token, when it runs out)
        self._kept = {}               # what was fetched in this process: name -> (when, data)
        self._secrets = {}            # what leaves in no error and no log line: secret -> (its pattern, until when it matters)
        self._blank, self._blank_gaps, self._longest = None, None, 0
        self._previews = {}           # previews of a change made here: key -> the plan as it was given, and what it was made from
        self._keep_out(self.config.password)

    def _keep_out(self, secret, until=None):
        """From here on this secret is taken out of every text that quotes the service: the password
        for good, a login token until it has run out."""
        if secret in self._secrets:
            source, kept = self._secrets[secret]
            if kept is not None and (until is None or until > kept):
                self._secrets[secret] = (source, until)
            return
        now = self._clock().timestamp()
        self._secrets = {k: v for k, v in self._secrets.items() if v[1] is None or v[1] > now}
        if _spelled(secret):
            self._secrets[secret] = (_spelled(secret), until)
        sources = sorted((v[0] for v in self._secrets.values()), key=len, reverse=True)
        self._blank = re.compile('|'.join(f'(?:{source})' for source in sources)) if sources else None
        gapped = sorted((_spelled(k, gaps=True) for k in self._secrets), key=len, reverse=True)
        self._blank_gaps = re.compile('|'.join(f'(?:{source})' for source in gapped)) if gapped else None
        self._longest = (SPELLED + 1) * max((len(k) for k in self._secrets), default=0)

    def _scrub(self, text, limit=None, tags=False):
        """A text that quotes the service or an error, without the password and without a login
        token, however the service spelled them. With `limit`: the first `limit` characters of
        that, for a text with its white space tidied, without searching more of a long text than
        those characters need. With `tags`, the tags of a page are taken out as well. They go
        after the secrets, because a secret may hold one, and the secrets are looked for once
        more with the tags gone, because a tag may stand in the middle of one."""
        if tags:
            size = 4096
            while True:
                part = self._scrub(text, size)
                out = _TAG.sub(GAP, part)
                if len(part) == size:
                    out = _HALF_TAG.sub('', out)                               # a tag the cut went through
                out = self._blank_gaps.sub('***', out) if self._blank_gaps else out
                out = ' '.join(out.replace(GAP, ' ').split())
                if len(part) < size or len(out) >= limit + self._longest:      # all of it was read, or what a cut
                    return out[:limit]                                         # may have left in halves is not shown
                size *= 4
        if self._blank is None:
            return text if limit is None else text[:limit]
        if limit is None:
            return self._blank.sub('***', text)
        out, size, at = [], 0, 0
        while size < limit:
            window = text[at:at + (limit - size) + self._longest]
            found = self._blank.search(window)
            if found is None:
                out.append(window)
                break
            out += [window[:found.start()], '***']
            size += found.start() + 3
            at += found.end()
        return ''.join(out)[:limit]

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

    def _cached(self, name, ttl, fetch, fresh=False):
        """(data, when it was fetched as seconds since 1970): from this process, from disk, or fetched
        now. With fresh what is kept is not looked at."""
        now = self._clock().timestamp()
        at, data = (None, None) if fresh else self._kept.get(name, (None, None))
        if at is None and not fresh:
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
        """One request, no sooner than MIN_GAP after the one before: (status, headers, text,
        framed). Framed says the service marked where its answer ends, with a length or in chunks
        as the HTTP library read that, and that the end arrived: the empty line after the headers,
        the whole length, the line that closes the chunks. An answer without that ends where the
        connection does, and may have been longer."""
        url = self.config.url + path + ('?' + urllib.parse.urlencode(query) if query else '')
        headers = {'User-Agent': USER_AGENT, 'Accept': 'application/json'}
        if content_type:
            headers['Content-Type'] = content_type
        if token:
            headers['Authorization'] = 'Bearer ' + token
        self._pace()
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            try:
                answer = self._opener.open(request, timeout=self.config.timeout)
            except urllib.error.HTTPError as e:
                answer = e
            with answer:
                length, chunked = getattr(answer, 'length', None), bool(getattr(answer, 'chunked', False))
                closed_off = getattr(answer, 'closed_off', bool)
                headed = closed_off()
                body = answer.read(MAX_BODY + 1)
                framed = headed and (closed_off() if chunked else length is not None)
                status = answer.status if hasattr(answer, 'status') else answer.code
                headers = answer.headers
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
            reason = getattr(e, 'reason', None) or e
            never = isinstance(reason, (ConnectionRefusedError, socket.gaierror))
            raise (ZaptecNotSent if never else ZaptecError)(f'Zaptec could not be reached ({method} {path}): {reason}') from None
        if len(body) > MAX_BODY:
            raise ZaptecError(f'the answer to {method} {path} is larger than {MAX_BODY // 1048576} MB: not read')
        if length is not None and len(body) < length:
            raise ZaptecError(f'the answer to {method} {path} broke off after {len(body)} of {length} bytes')
        return status, headers, body.decode('utf-8-sig', 'replace'), framed

    def _pace(self):
        """No request sooner than MIN_GAP after the one before."""
        if self._last is not None:
            short = MIN_GAP - (self._monotonic() - self._last)
            if short > 0:
                self._sleep(short)
        self._last = self._monotonic()

    def _wait(self, headers, already):
        """Seconds to wait after a 429: never less than the service asks for, longer each time, never
        in step with others. A wait of more than MAX_WAIT is not sat out: the call gives up and says so."""
        asked = self._retry_after(headers)
        asked = max(1.0 if asked is None else asked, 1.0)
        if asked > MAX_WAIT:
            raise ZaptecError(f'Zaptec answers with too many requests (429) and asks for a wait of {math.ceil(asked)} seconds: '
                              'not waited for here, try again after that')
        return min(asked * 2 ** already * (1 + random.random() / 4), MAX_WAIT)

    def _retry_after(self, headers):
        """The seconds a 429 asks to wait (Retry-After as seconds or as a date), or None where it names none."""
        raw = (headers.get('Retry-After') or '').strip()
        if re.fullmatch(r'\d{1,9}', raw):
            return float(raw)
        if raw:
            try:
                at = email.utils.parsedate_to_datetime(raw)
                return ((at if at.tzinfo else at.replace(tzinfo=UTC)) - self._clock()).total_seconds()
            except (TypeError, ValueError, IndexError, OverflowError):
                pass
        return None

    @_guarded
    def login(self):
        """A new token for the login of the settings. The token endpoint allows one request a second."""
        form = urllib.parse.urlencode({'grant_type': 'password', 'username': self.config.user, 'password': self.config.password}).encode()
        for attempt in range(3):
            status, headers, text, _ = self._exchange('POST', '/oauth/token', data=form, content_type='application/x-www-form-urlencoded')
            if status != 429 or attempt == 2:
                break
            self._sleep(self._wait(headers, attempt))
        try:
            answer = fold_keys(json.loads(text))
        except (ValueError, RecursionError):
            answer = None
        token = answer.get('access_token') if isinstance(answer, dict) else None
        if status == 200 and isinstance(token, str) and token and not _TOKEN.fullmatch(token):
            raise ZaptecError('Zaptec answered the login with a token that cannot be one (a space, a line break or another '
                              'character no token has): it is not used')
        if status == 200 and isinstance(token, str) and token:
            life = _number(answer.get('expires_in'))
            expires = self._clock().timestamp() + (float(life) if life and life > 0 else 3600.0)
            self._keep_out(token, expires)
            self._token = (token, expires)
            self._store('token', token=token, expires=expires)
            return token
        said = _said(text, self._scrub)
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

    def _bearer(self, login=True):
        """The login token to send. Where none is held that lasts, a new one is fetched; without
        `login` none is fetched and there is none."""
        now = self._clock().timestamp()
        if self._token and self._token[1] - now > TOKEN_MARGIN:
            return self._token[0]
        kept = self._load('token')
        if (kept and isinstance(kept.get('token'), str) and _TOKEN.fullmatch(kept['token'])
                and isinstance(kept.get('expires'), (int, float)) and kept['expires'] - now > TOKEN_MARGIN):
            self._keep_out(kept['token'], kept['expires'])
            self._token = (kept['token'], kept['expires'])
            return kept['token']
        return self.login() if login else None

    def _call(self, method, path, query=None, body=None, patient=True):
        """A call that only reads, with the token. A token the service no longer takes is replaced
        once; a 429 is waited out; a gateway error is tried again, because nothing is changed by
        asking twice. Without patience nothing is waited for and no login is made: the call fails
        and the caller goes on."""
        data = json.dumps(body).encode() if body is not None else None
        again = busy = gateway = 0
        while True:
            token = self._bearer(login=patient)
            if token is None:
                raise ZaptecError('the login token ran out, and no new one is fetched for a look that does not wait')
            status, headers, text, _ = self._exchange(method, path, query, data, 'application/json' if data is not None else None, token)
            if status == 401 and not again:
                self.forget()
                again = 1
            elif status == 429 and patient and busy < RETRY_BUSY:
                self._sleep(self._wait(headers, busy))
                busy += 1
            elif status in (502, 503, 504) and patient and gateway < RETRY_GATEWAY:
                self._sleep(2 ** gateway * (1 + random.random() / 4))
                gateway += 1
            else:
                break
        if status in (200, 201):
            try:
                return fold_keys(json.loads(text)) if text.strip() else None
            except (ValueError, RecursionError):
                raise ZaptecError(f'Zaptec answered {method} {path} with something that is not JSON: '
                                  f'{self._scrub(" ".join(text.split()), 120)!r}') from None
        if status == 204:
            return None
        said = _said(text, self._scrub)
        if status == 401:
            raise ZaptecError('Zaptec does not take the login token (401), also not a new one')
        if status == 403:
            raise ZaptecError(f'Zaptec says this login may not do that (403 for {path}): {said}. Most calls need the owner or '
                              'service role on the installation or the charger')
        if status == 404:
            raise ZaptecError(f'Zaptec does not know that (404 for {path}): {said}')
        if status == 429:
            raise ZaptecError('Zaptec keeps answering with too many requests (429)'
                              + (f', also after waiting {RETRY_BUSY} times' if patient else '') + ': try again later')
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
            raise ZaptecError('the service gave an id that is not one')         # and it is not shown: it may be anything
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
    def firmware(self, which=None, history=False):
        """The firmware of every charger of an installation and whether a newer one waits. With
        history also since when each charger has reported the version it runs: one read of the
        state per charger."""
        row = self._installation(which)
        iid = self._uuid(row['id'])
        names = {c.get('id'): c.get('name') for c in self._chargers()[0]}

        def fetch():
            rows = self._call('GET', f'/api/chargerFirmware/installation/{iid}')
            if not isinstance(rows, list):
                raise ZaptecError('Zaptec answered the firmware list with something that is not a list')
            return [_clean({'charger': names.get(_id(r.get('chargerid'))), 'device_id': r.get('deviceid'), 'online': r.get('isonline'),
                            'version': r.get('currentversion'), 'available': r.get('availableversion'), 'up_to_date': r.get('isuptodate')})
                    for r in rows if isinstance(r, dict)]

        rows, at = self._cached(f'firmware-{iid}', self.config.list_cache, fetch)
        zone = self._zone(row['id'])
        versions = collections.Counter(r['version'] for r in rows if isinstance(r.get('version'), str))
        out = {'installation': row.get('name'), 'listed_at': self._at(at, zone), 'chargers': rows,
               'versions': dict(versions.most_common()),
               'not_up_to_date': [r.get('charger') or r.get('device_id') for r in rows if r.get('up_to_date') is False]}
        if history:
            mine = {c.get('device_id'): c for c in self._chargers()[0] if c.get('installation_id') == row['id']}
            out['chargers'], unknown = [dict(r) for r in rows], []
            for index, r in enumerate(out['chargers']):
                charger, since = mine.get(r.get('device_id')), None
                if charger and index < MAX_STATUS:
                    try:
                        since = _local(_observed(self._state(charger)[0], FIRMWARE)[1], zone)
                    except ZaptecError:
                        pass
                if since:
                    r['since'] = since
                else:
                    unknown.append(r.get('charger') or r.get('device_id'))
            if unknown:
                out['since_unknown'] = unknown
        return out

    # ---- chargers
    def _chargers(self):
        return self._cached('chargers', self.config.list_cache, lambda: [
            row for row in (_charger_row(r) for r in self._pages('/api/chargers')) if _is_id(row.get('id'))])

    def _charger(self, which, partial=True):
        """The charger `which` names. A change takes the name in full: a part of it is good enough to read with."""
        if not isinstance(which, str) or not which.strip():
            raise ZaptecError('a charger is named by its name, its serial number (device id) or its id')

        def label(r):
            return str(r.get('name') or r.get('device_id'))

        rows, at = self._chargers()
        try:
            return _pick(rows, which, ('id', 'device_id', 'name'), 'charger', label, partial)
        except ZaptecError:
            if self._clock().timestamp() - at <= UNKNOWN_AFTER:
                raise
        self._drop('chargers')            # it may have been installed since the list was read
        return _pick(self._chargers()[0], which, ('id', 'device_id', 'name'), 'charger', label, partial)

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
    def _state(self, charger, fresh=False, patient=True):
        cid = self._uuid(charger['id'])

        def fetch():
            rows = self._call('GET', f'/api/chargers/{cid}/state', patient=patient)
            if not isinstance(rows, list):
                raise ZaptecError('Zaptec answered the state of a charger with something that is not a list')
            return _observations(rows, charger.get('type'))

        return self._cached(f'state-{cid}', self.config.state_cache, fetch, fresh)

    @_guarded
    def state(self, charger, everything=False):
        """One charger now: the summary, and with everything each observation the service has."""
        row = self._charger(charger)
        observations, at = self._state(row)
        zone = self._zone(row.get('installation_id'))
        summary = _summary(observations)
        since = _local(_observed(observations, FIRMWARE)[1], zone)
        if since and 'firmware' in summary:
            summary['firmware_since'] = since
        out = {'charger': row.get('name'), 'device_id': row.get('device_id'), 'id': row.get('id'), 'installation': row.get('installation'),
               'read_at': self._at(at, zone), 'newest_value_at': _newest(observations, zone), 'summary': summary}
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

    # ---- changes: restarting a charger, pausing and resuming a charge
    def writes_off(self):
        """None while a change may be sent, else why not, in words. Where the settings came from
        files, the switch is read from them again: taking the line out stops a program that is
        already running."""
        ignored = []
        if _switch(self.config.switch_files, ignored) if self.config.switch_files else self.config.writes:
            return None
        return ('ZAPTEC_WRITES=1 in the settings file switches changes on (the environment does not count)'
                + (f'. It stands in a file that does not count: {"; ".join(ignored)}' if ignored else ''))

    def writes_allowed(self):
        return self.writes_off() is None

    def writes_on(self):
        why = self.writes_off()
        if why:
            raise ZaptecError('changes are switched off in this installation of the program: ' + why)

    @_guarded
    def charger_id(self, which):
        """The id of the charger a full name, serial number or id stands for."""
        return self._charger(which, partial=False)['id']

    def _look(self, row, patient=True):
        """The state of a charger as Zaptec has it now: asked for, whatever is kept."""
        return self._state(row, fresh=True, patient=patient)[0]

    def _still(self, row):
        """Ask Zaptec for this one charger and see that it is the charger the kept list says it is.
        The list may be an hour old, and a name that moved to another charger in that hour must not
        send a change to the charger that used to carry it."""
        raw = self._call('GET', f'/api/chargers/{self._uuid(row["id"])}')
        now = _charger_row(raw) if isinstance(raw, dict) else {}
        if now.get('id') != row['id']:
            raise ZaptecError('Zaptec was asked about that charger and answered about another charger or about none: nothing is done')
        if any(now.get(k) != row.get(k) for k in ('name', 'device_id')):
            self._drop('chargers')
            raise ZaptecError('the list of chargers kept here was out of date: Zaptec now has that charger as '
                              f'{_text(now.get("name")) or _text(now.get("device_id")) or "something else"}. '
                              'The list is read again: make a new preview')

    def _open_log(self):
        """The log of changes, opened to add to it. Only a plain file under its own name: not a
        link at the end of the path, not a device or a pipe; made 600 in a folder made 700, and a
        file that was just made is made to last."""
        path = self.config.log
        if os.path.lexists(path) and not stat.S_ISREG(os.lstat(path).st_mode):
            raise OSError(errno.EINVAL, 'it is not a plain file')          # a link, a device or a pipe
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        new = not os.path.lexists(path)
        fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0)
                     | getattr(os, 'O_BINARY', 0), 0o600)
        try:
            found = os.fstat(fd)
            if not stat.S_ISREG(found.st_mode):
                raise OSError(errno.EINVAL, 'it is not a plain file')
            if found.st_mode & 0o077 and hasattr(os, 'geteuid') and found.st_uid == os.geteuid():
                os.fchmod(fd, 0o600)
            if new and os.name != 'nt':     # a file that was just made lasts only when its folder knows of it
                folder = os.open(os.path.dirname(path), os.O_RDONLY)
                try:
                    os.fsync(folder)
                finally:
                    os.close(folder)
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _log(self, entry, zone=None, fd=None):
        """One line at the end of the log of changes, through `fd` where the log is open already."""
        entry = {k: self._scrub(v) if k in ('error', 'answer') and isinstance(v, str) else v for k, v in entry.items()}
        line = json.dumps({'at': _local(self._clock(), zone or UTC), 'user': self.config.user, **entry}, ensure_ascii=False) + '\n'
        data = line.encode('utf-8', 'backslashreplace')
        own = fd is None
        if own:
            fd = self._open_log()
        try:
            found = os.fstat(fd)
            if found.st_size:
                os.lseek(fd, found.st_size - 1, os.SEEK_SET)
                if os.read(fd, 1) != b'\n':
                    data = b'\n' + data           # what stands there is half a line: this one starts on its own
            written = os.write(fd, data)
            if written != len(data):
                try:                        # half a line is taken out again, unless another program wrote meanwhile
                    if os.fstat(fd).st_size == found.st_size + written:
                        os.ftruncate(fd, found.st_size)
                except OSError:
                    pass
                raise OSError(errno.ENOSPC, 'the line did not go in whole')
            os.fsync(fd)
        finally:
            if own:
                os.close(fd)

    def _log_or_stop(self, entry, zone, fd=None):
        """The line that says a change is about to be sent. Without it nothing is sent."""
        try:
            self._log(entry, zone, fd)
        except OSError as e:
            self._log_after({**entry, 'state': 'not_sent', 'error': 'the line before it could not be written'}, zone, fd)
            raise ZaptecError(f'the log of changes {_plain(self.config.log)} cannot be written ({e.strerror or e}): '
                              'nothing is sent without it') from None

    def _log_after(self, entry, zone, fd=None):
        """A line about something already sent, or not sent after all. A log that fails now must
        not hide what happened, and neither must an interrupt at this moment: the problem comes
        back as text."""
        try:
            self._log(entry, zone, fd)
        except KeyboardInterrupt:
            return LOG_INTERRUPTED
        except Exception as e:  # noqa: BLE001
            return f'The log of changes could not be written afterwards ({getattr(e, "strerror", None) or type(e).__name__}).'

    @_guarded
    def write_log(self, limit=20):
        """The changes that were sent from here, oldest first: the newest `limit` entries of the log."""
        limit = limit if isinstance(limit, int) and not isinstance(limit, bool) else 20
        entries, more = read_log(self.config.log)
        out = {'log': _plain(self.config.log), 'entries': entries[-max(1, min(limit, 200)):]}
        if more or len(entries) > len(out['entries']):
            out['older_entries'] = 'not shown'
        return out

    @_guarded
    def prepare_restart(self, charger):
        """What restarting a charger would mean, as the plan restart() takes. Nothing is sent. Zaptec
        is asked whether the charger is still the one the kept list says, its state is read anew,
        and the log of changes is read for a restart sent before."""
        return self._prepare('restart', charger)

    @_guarded
    def prepare_pause(self, charger):
        """What pausing the charge at a charger would mean, as the plan pause() takes. Nothing is
        sent. Zaptec takes a pause only from a charger that is charging, so only such a charger
        gets a plan."""
        return self._prepare('pause', charger)

    @_guarded
    def prepare_resume(self, charger):
        """What resuming a paused charge would mean, as the plan resume() takes. Nothing is sent.
        Zaptec takes a resume only from a charger whose charge was paused (connected, finished,
        with a final stop set), so only such a charger gets a plan."""
        return self._prepare('resume', charger)

    @_guarded
    def prepare_upgrade(self, charger):
        """What telling a charger to upgrade its firmware would mean (Zaptec's command 200), as the
        plan upgrade() takes. Nothing is sent. Only a charger no car is connected to gets a plan."""
        return self._prepare('upgrade', charger)

    @_guarded
    def prepare_deauthorize(self, charger):
        """What stopping and deauthorizing the charge at a charger would mean (Zaptec's command
        10001), as the plan deauthorize() takes. Nothing is sent. Only a charger with a car
        connected gets a plan."""
        return self._prepare('deauthorize', charger)

    def _prepare(self, command, charger):
        row = self._charger(charger, partial=False)
        self._still(row)
        zone = self._zone(row.get('installation_id'))
        now = _summary(self._look(row))
        name = row.get('name') or row.get('device_id') or row['id']
        if command == 'pause' and now.get('mode') != 'charging':
            raise ZaptecError(f'{name} is not charging (it is {_shape(now, True)}): Zaptec takes a pause only from a charger '
                              'that is charging')
        if command == 'resume' and (now.get('mode'), now.get('final_stop')) != ('connected, finished', True):
            raise ZaptecError(f'{name} is not paused (it is {_shape(now, True)}): Zaptec takes a resume only from a charger '
                              'whose charge was paused, which shows as connected, finished, with a final stop set')
        if command == 'upgrade' and now.get('mode') != 'disconnected':
            raise ZaptecError(f'{name} has a car connected or does not say what it is doing (it is {_shape(now)}): a firmware '
                              'upgrade restarts the charger, so one is sent only to a charger no car is connected to')
        if command == 'deauthorize' and now.get('mode') not in ('charging', 'connected, waiting', 'connected, finished'):
            raise ZaptecError(f'{name} has no car connected that Zaptec knows of (it is {_shape(now)}): there is no charge to '
                              'stop and deauthorize')
        notes = []
        if now.get('online') is False:
            notes.append(f'Zaptec has this charger as offline: {"an" if command == "upgrade" else "a"} {command} may not reach it.')
        so_far = f' ({now["session_kwh"]} kWh so far)' if now.get('session_kwh') is not None else ''
        if command == 'pause':
            notes.append(f'A car is charging here{so_far}: a pause stops that, and the car stays connected. Charging starts again '
                         'only when it is resumed, from here or from Zaptec\'s portal or app.')
        elif command == 'resume':
            notes.append('The charge here was paused: a resume lets the car charge again.')
        elif command == 'upgrade':
            notes.append(f'The charger runs firmware {now.get("firmware") or "of a version it does not report"}. Zaptec decides '
                         'which version it gets, and whether it gets one: a charger nothing is offered to stays as it is. An '
                         'upgrade takes minutes, the charger restarts in it and cannot charge meanwhile.')
            notes.append('Whether this login may send it is not known before it is tried: Zaptec may ask for the service role.')
        elif command == 'deauthorize':
            notes.append(f'A car is connected here{so_far if now.get("mode") == "charging" else ""}: this ends the charge and takes '
                         'its authorization away. Where charging needs authorization the car must be authorized again to charge; '
                         'where it needs none, what the charger does next is not documented.')
            notes.append('Zaptec\'s own clients report that this command is answered with a fault and carried out all the same: '
                         'such an answer is given here as an unknown outcome.')
        elif now.get('mode') == 'charging':
            notes.append(f'A car is charging here{so_far}: a restart interrupts that.')
        elif now.get('mode') in (None, 'unknown'):
            notes.append('Zaptec does not say what this charger is doing: whether a car is charging here is not known.')
        elif now.get('mode') != 'disconnected':
            notes.append('A car is connected here.')
        earlier = _earlier(read_log(self.config.log)[0], row['id'], self._clock(), command)
        if earlier and earlier['state'] == 'unknown':
            notes.append(f'{WHAT[command].format("this charger").capitalize()} was sent from here at {earlier["at"]} and its outcome is unknown: '
                         f'it may have {DONE[command]} then.')
        elif earlier:
            notes.append(f'{WHAT[command].format("this charger").capitalize()} was sent from here at {earlier["at"]} and accepted.')
        shown_now = ('online', 'mode', 'power_w', 'session_kwh', 'warnings', 'firmware') + (('final_stop',) if command in STOPS else ())
        plan = _clean({
            'command': command, 'charger': name, 'device_id': row.get('device_id'), 'id': row['id'], 'installation': row.get('installation'),
            'read_at': _local(self._clock(), zone), 'now': _clean({k: now.get(k) for k in shown_now}),
            'earlier': earlier, 'notes': notes})
        return self._previewed(plan, row.get('name'), row.get('device_id'))

    def _previewed(self, plan, name, device_id=None):
        """The plan with whether changes are on and with the key of its preview, and the preview
        kept: good once, for ten minutes, and retired by a newer one for the same thing."""
        key, off = os.urandom(8).hex(), self.writes_off()
        for old in [k for k, made in self._previews.items()
                    if self._monotonic() - made['mono'] > PREVIEW_LIFE or made['plan']['id'] == plan['id']]:
            del self._previews[old]
        plan = {**plan, 'writes': 'off: ' + off if off else 'on', '_preview': key}
        self._previews[key] = {'plan': copy.deepcopy(plan), 'name': name, 'device_id': device_id,
                               'mono': self._monotonic(), 'wall': self._clock()}
        return plan

    def _redeemed(self, plan, command, method, fits):
        """The kept plan of the preview a plan names. A plan is good once, for ten minutes, for the
        client that made it, for the change it was made for and as that client gave it: what is
        acted on is the client's own copy."""
        if type(plan) is not dict or plan.get('command') != command or not _is_id(plan.get('id')) or not fits(plan):
            raise ZaptecError(f'{method}() takes the plan prepare_{command}() gave, as it gave it')
        made = self._previews.pop(plan['_preview'], None) if type(plan.get('_preview')) is str else None
        if (made is None or made['plan']['id'] != plan['id'] or self._monotonic() - made['mono'] > PREVIEW_LIFE
                or not 0 <= (self._clock() - made['wall']).total_seconds() <= PREVIEW_LIFE):
            raise ZaptecError(f'{method}() takes the plan of a preview this client made in the last ten minutes, and takes it '
                              'once: make a new preview')
        if _written(plan) != _written(made['plan']):
            raise ZaptecError(f'{method}() takes the plan prepare_{command}() gave, as it gave it: make a new preview')
        return made

    def _ran_out(self, made):
        return self._monotonic() - made['mono'] > PREVIEW_LIFE or not 0 <= (self._clock() - made['wall']).total_seconds() <= PREVIEW_LIFE

    @_guarded
    def restart(self, plan, wait=None):
        """Send the restart a plan from prepare_restart() describes, then look at the charger every
        VERIFY_STEP seconds for up to `wait` seconds (ZAPTEC_VERIFY when not given) for the new
        start to show. Not seeing it within the wait is not a failure. A plan is good once, for ten
        minutes, for the client that made it, and as that client gave it: what is acted on is the
        client's own copy. The command goes out once, whatever happens after it."""
        return self._command('restart', plan, wait)

    @_guarded
    def pause(self, plan, wait=None):
        """Send the pause a plan from prepare_pause() describes (Zaptec's command 506), then look at
        the charger for up to `wait` seconds for the stop to show. As restart() in everything else."""
        return self._command('pause', plan, wait)

    @_guarded
    def resume(self, plan, wait=None):
        """Send the resume a plan from prepare_resume() describes (Zaptec's command 507), then look
        at the charger for up to `wait` seconds for the stop to be lifted. As restart() in
        everything else."""
        return self._command('resume', plan, wait)

    @_guarded
    def upgrade(self, plan, wait=None):
        """Send the firmware upgrade a plan from prepare_upgrade() describes, then look at the
        charger for up to `wait` seconds for another version to show. An upgrade takes minutes:
        not seeing it within the wait is the usual case. As restart() in everything else."""
        return self._command('upgrade', plan, wait)

    @_guarded
    def deauthorize(self, plan, wait=None):
        """Send the stop and deauthorization a plan from prepare_deauthorize() describes, then look
        at the charger for up to `wait` seconds for the charge to end. As restart() in everything else."""
        return self._command('deauthorize', plan, wait)

    def _command(self, command, plan, wait):
        self.writes_on()
        wait = self.config.verify if wait is None else wait
        if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not 0 <= wait <= MAX_VERIFY:
            raise ZaptecError(f'wait is a number of seconds from 0 to {MAX_VERIFY:g}')
        made = self._redeemed(plan, command, command, lambda p: isinstance(p.get('now'), dict))
        plan, stop = made['plan'], command in STOPS
        row = next((r for r in self._chargers()[0] if r.get('id') == plan['id']), None)
        if row is None:
            raise ZaptecError('the charger of this plan is not among the chargers this login sees: make a new preview')
        cid, zone = self._uuid(row['id']), self._zone(row.get('installation_id'))
        name = row.get('name') or row.get('device_id') or row['id']
        if any(row.get(k) != made[k] for k in ('name', 'device_id')):
            raise ZaptecError(f'the charger the preview showed as {plan["charger"]} is {name} at Zaptec by now: make a new preview')
        self._still(row)                    # a login, when one is due, is made here: before the charger is looked at
        before = self._look(row)
        was, now = plan['now'], _summary(before)
        if any(was.get(k) != now.get(k) for k in ('online', 'mode') + (('final_stop',) if stop else ())):
            raise ZaptecError(f'{name} is not as the preview showed it (it was {_shape(was, stop)}, it is {_shape(now, stop)}): '
                              'make a new preview')
        self.writes_on()                    # asked again: the looks above took time
        if self._ran_out(made):
            raise ZaptecError(f'the preview ran out while {name} was looked at: nothing was sent. Make a new preview')
        token = self._bearer(login=False)   # and none is made after it: the look would be old by the time the command left
        if token is None:
            raise ZaptecError(f'the login ran out while {name} was looked at: nothing was sent. Make a new preview')
        about = {'event': command, 'id': os.urandom(4).hex(), 'charger': name, 'charger_id': row['id'],
                 'device_id': row.get('device_id'), 'installation': row.get('installation')}
        what = WHAT[command].format(name)
        self._log_or_stop({**about, 'state': 'sending'}, zone)
        off = self.writes_off()             # the switch once more, with the line written and before the request
        if off:
            problem = self._log_after({**about, 'state': 'not_sent', 'error': 'changes were switched off'}, zone)
            raise ZaptecError(f'{what} was not sent: changes were switched off while it was prepared. {off}'
                              + (f'. {problem} For this try it still says sending.' if problem else ''))
        sent_at = self._clock()
        answer = self._send_command(cid, COMMANDS[command], token, about, zone, what)
        out = _clean({'command': command, 'charger': name, 'device_id': row.get('device_id'), 'id': row['id'],
                      'state': 'accepted', 'answer': self._scrub(answer) or None, 'sent_at': _local(sent_at, zone)})
        full, short, key = SIGNS[command]
        problem = None
        try:                                # the change is a fact by now: nothing that fails from here on may hide it
            self._drop('state-' + cid)
            problem = self._log_after(_clean({**about, 'state': 'accepted', 'answer': out.get('answer')}), zone)
            if problem == LOG_INTERRUPTED:
                raise KeyboardInterrupt
            if wait > 0:
                if command == 'restart' and None in (_number(_observed(before, UPTIME)[0]), _observed(before, UPTIME)[1]):
                    at, waited, looks = None, 0.0, 0
                    out['note'] = ('The charger had reported no uptime before the restart, so a new start cannot be told '
                                   'from here: read its state in a while.')
                elif command == 'deauthorize' and was.get('mode') != 'charging':
                    at, waited, looks = None, 0.0, 0
                    out['note'] = 'The charger was not charging before, so there is no end of a charge to look for: read its state in a while.'
                else:
                    at, waited, looks = self._watch(row, before, wait, sent_at, command)
                    if at is None and looks:
                        out['note'] = (f'In {waited:g} s the charger did not report {full}. '
                                       f'That is no proof it has not {DONE[command]}: read its state in a while.')
                    elif at is None:
                        out['note'] = (f'In {waited:g} s the charger could not be read once, so nothing is known of {short}: '
                                       'read its state in a while.')
                out.update(seen=at is not None, waited_s=waited)
                if isinstance(at, datetime.datetime):
                    out[key] = _local(at, zone)
                if looks:                   # not seen is said of a charger that was read, and of no other
                    problem = self._log_after({**about, 'state': 'seen' if at is not None else 'not_seen', 'waited_s': waited}, zone) or problem
        except KeyboardInterrupt:
            out['note'] = f'The {command} was accepted. What came after it was interrupted: read the state of the charger in a while.'
        except Exception as e:  # noqa: BLE001
            out['note'] = f'The {command} was accepted. Looking at the charger afterwards went wrong ({type(e).__name__}): read its state in a while.'
        if problem:
            out['log_problem'] = problem
        return out

    def _send_command(self, cid, number, token, about, zone, what):
        """One command to a charger, sent once; what Zaptec said with its yes comes back. Only a
        restart, a pause, a resume, a firmware upgrade and a stop with deauthorization leave from here."""
        if type(number) is not int or number not in COMMANDS.values():
            raise ZaptecError('this program does not send that command to a charger: only a restart, a pause, a resume, '
                              'a firmware upgrade and a stop with deauthorization')
        later = AFTERWARDS[next(k for k, v in COMMANDS.items() if v == number)]
        return self._send(f'/api/chargers/{cid}/sendCommand/{number}', None, token, about, zone, what, later)

    def _send(self, path, body, token, about, zone, what, later, charger=True):
        """One change, sent once; what Zaptec said with its yes comes back. Whatever goes wrong
        after it has left is written down and is never a reason for a second try: not a lost
        answer, not a gateway error, not a token the service turns down, not a 429."""
        def noted(state, error, message):
            """Write down how it went, and give the message back. Where the line cannot be written
            the message says so: the next preview will call the outcome of this try unknown."""
            problem = self._log_after({**about, 'state': state, 'error': error}, zone)
            return message if not problem else f'{message.rstrip(".")}. {problem} For this try it still says sending.'

        data = None if body is None else json.dumps(body, allow_nan=False).encode()
        try:
            status, headers, text, framed = self._exchange('POST', path, data=data, content_type='application/json' if data else None,
                                                     token=token)
            outcome, said = _command_outcome(status, text, self._scrub, framed, charger)
        except ZaptecNotSent as e:
            raise ZaptecNotSent(noted('not_sent', self._scrub(' '.join(str(e).split()), MAX_VALUE),
                                      f'{what} was not sent: {e}')) from None
        except KeyboardInterrupt:
            raise ZaptecUnconfirmed(noted('unknown', 'interrupted while the answer was awaited',
                                          f'{what} was interrupted while the answer of Zaptec was awaited: it may or may '
                                          f'not have been sent and done. {later}')) from None
        except Exception as e:  # noqa: BLE001  also an answer that arrived and could not be read
            raise ZaptecUnconfirmed(noted('unknown', f'no answer that could be read ({type(e).__name__})',
                                          f'{what} was sent, but no answer of Zaptec arrived that could be read '
                                          f'({self._scrub(" ".join(str(e).split()), 200)}): it may or may not have been '
                                          f'done. {later}')) from None
        if outcome == 'accepted':
            return said
        if outcome == 'unknown':
            raise ZaptecUnconfirmed(noted('unknown', said[:MAX_VALUE],
                                          f'{what} was sent and {said}: that does not say whether it was done, it may or '
                                          f'may not have been. {later}'))
        if status == 401:
            self.forget()
        if not charger and status == 429:
            wait = self._retry_after(headers)
            said += f', and it asks for a wait of {math.ceil(wait)} s' if wait is not None else ', and it names no wait'
        raise ZaptecError(noted('refused', said[:MAX_VALUE], f'{what} was not done: {said}' if charger else f'Zaptec refused {what}: {said}'))

    # ---- the available current of an installation
    @contextlib.contextmanager
    def _one_sender(self, name):
        """The log of changes, open and locked while it is asked about the last change and the
        line of the next one is written: two programs with the same log, under whatever name,
        cannot both find the 15 minutes free. The lock is the system's own on the file (flock, or
        msvcrt's on Windows); a lock that is held is not waited for, and where there is no lock
        no current is changed."""
        if fcntl is None and msvcrt is None:
            raise ZaptecError(f'this system offers no lock on a file, and without one two programs could both change the available '
                              f'current of {name} within the 15 minutes: it was not sent')
        try:
            fd = self._open_log()
        except OSError as e:
            raise ZaptecError(f'the log of changes {_plain(self.config.log)} cannot be opened ({e.strerror or e}): '
                              'nothing is sent without it') from None
        try:
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    os.lseek(fd, LOCK_BYTE, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as e:
                if e.errno in HELD:
                    raise ZaptecError(f'another change of the available current is being sent from here right now: the one of {name} '
                                      'was not sent. Make a new preview') from None
                raise ZaptecError(f'the log of changes {_plain(self.config.log)} cannot be locked '
                                  f'({errno.errorcode.get(e.errno, e.errno)}: {e.strerror or e}): the change of the available '
                                  f'current of {name} was not sent') from None
            try:
                yield fd
            finally:
                if fcntl is None:           # flock ends with the descriptor; msvcrt's lock is let go first
                    with contextlib.suppress(OSError):
                        os.lseek(fd, LOCK_BYTE, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)

    @_guarded
    def installation_id(self, which=None):
        """The id of the installation a name, a part of it or an id stands for."""
        return self._installation(which)['id']

    def _current_now(self, iid, row):
        """The current limits of an installation as Zaptec has them now: asked for, whatever is
        kept. The answer must be about this installation, under the name the kept list has for it."""
        details = self._details(iid, False)
        if details.get('id') != row['id']:
            raise ZaptecError('Zaptec was asked about that installation and answered about another one or about none: nothing is done')
        if details.get('name') != row.get('name'):
            self._drop('installations')
            raise ZaptecError('the list of installations kept here was out of date: Zaptec now has that installation as '
                              f'{_text(details.get("name")) or "something else"}. The list is read again: make a new preview')
        return _clean({k: details.get(k) for k in ('available_current_a', 'available_current_per_phase_a', 'max_current_a',
                                                   'available_current_mode', 'load_balancing')})

    def _too_soon(self, iid, name, fd=None):
        """Refuses a change of the available current of an installation within 15 minutes of one
        that left from here, or may have: one of this process by the steady clock, the others by
        the times in the log of changes (through `fd` where the log is open already)."""
        mine = _SENT_HERE.get((self._monotonic, _id(iid)))
        if mine is not None and self._monotonic() - mine < CURRENT_GAP:
            raise ZaptecError(f'a change of the available current of {name} left from this program '
                              f'{self._monotonic() - mine:.0f} s ago: Zaptec asks for at most one in 15 minutes. Make a new preview after that')
        try:
            lines, more, written = _read_tail(self.config.log) if fd is None else _tail(fd)
        except FileNotFoundError:
            lines, more, written = [], False, None
        except OSError as e:
            raise ZaptecError(f'the log of changes {_plain(self.config.log)} cannot be read ({e.strerror or type(e).__name__}): '
                              'what was sent before is not known') from None
        now = self._clock()
        if more:                            # the log grew past what is read of it: the 15 minutes must be inside that part
            first = next((t for t in (parse_time(e.get('at')) for e in _entries(lines)) if t is not None), None)
            if first is None or (now - first).total_seconds() < CURRENT_GAP:
                raise ZaptecError(f'the log of changes {_plain(self.config.log)} grew faster than it can be read back: whether '
                                  f'the available current of {name} was changed in the last 15 minutes is not known from it')
        last = _last_current(lines, iid, now, written)
        if last and last['state'] == 'unreadable':
            raise ZaptecError(f'a line in the log of changes {_plain(self.config.log)} cannot be read, and it may be a change of the '
                              f'available current of {name}: it counts as made when the log was last written '
                              f'({_local(last["at"], UTC)}). Zaptec asks for at most one in 15 minutes. Make a new preview after that')
        if last:
            raise ZaptecError(f'a change of the available current of {name} left from here at {_local(last["at"], UTC)}'
                              + {'unknown': ', and its outcome is unknown', 'refused': ', and Zaptec refused it, which may still '
                                 'have taken it'}.get(last['state'], '')
                              + ': Zaptec asks for at most one in 15 minutes. Make a new preview after that')

    @_guarded
    def prepare_current(self, amps, installation=None):
        """What setting the available current of an installation would mean, as the plan
        set_current() takes: one value in amperes for all phases, from 0 to the maximum of the
        installation. Nothing is sent. The installation is read anew."""
        row = self._installation(installation)
        iid, zone, name = self._uuid(row['id']), self._zone(row['id']), row.get('name') or row['id']
        now = self._current_now(iid, row)
        top = _number(now.get('max_current_a'))
        if top is None or top <= 0:
            raise ZaptecError(f'Zaptec does not say the maximum current of {name}: no available current is set without it')
        amps = _plain_amps(amps, top)
        if amps is None:
            raise ZaptecError(f'the available current is a number of amperes from 0 to {top:g}, the maximum current of {name}')
        if _shows(now, amps):
            raise ZaptecError(f'{name} already has {_amps(amps)} A as its available current: there is nothing to change')
        self._too_soon(row['id'], name)
        notes = ['Zaptec balances the installation anew at once: the cars that are charging get more or less within seconds.',
                 'Zaptec asks for at most one change of this in 15 minutes, so the next one from here waits that long. A load '
                 'balancer or another system that steers this installation sets its own value again, and is not seen from here.']
        if amps < LOW_CURRENT:
            notes.append(f'Below {LOW_CURRENT} A no car charges: this stops all charging at the installation until the value is raised again.')
        plan = {'command': 'current', 'installation': name, 'id': row['id'], 'read_at': _local(self._clock(), zone), 'now': now,
                'set': {'available_current_a': amps}, 'notes': notes}
        return self._previewed(plan, row.get('name'))

    @_guarded
    def set_current(self, plan):
        """Send the available current a plan from prepare_current() describes, then read the
        installation once more: seen says whether it shows the new value. A plan is good once, for
        ten minutes, for the client that made it and as that client gave it. The change goes out
        once, whatever happens after it, and not within 15 minutes of the one before."""
        self.writes_on()
        made = self._redeemed(plan, 'current', 'set_current',
                              lambda p: isinstance(p.get('now'), dict) and isinstance(p.get('set'), dict))
        plan = made['plan']
        amps = plan['set']['available_current_a']
        row = next((r for r in self._installations()[0] if r.get('id') == plan['id']), None)
        if row is None:
            raise ZaptecError('the installation of this plan is not among the installations this login sees: make a new preview')
        iid, zone, name = self._uuid(row['id']), self._zone(row['id']), row.get('name') or row['id']
        if row.get('name') != made['name']:
            raise ZaptecError(f'the installation the preview showed as {plan["installation"]} is {name} at Zaptec by now: make a new preview')
        now = self._current_now(iid, row)   # a login, when one is due, is made here
        if _plain_amps(amps, _number(now.get('max_current_a')) or 0) != amps or type(amps) not in (int, float):
            raise ZaptecError('set_current() takes the plan prepare_current() gave, as it gave it: make a new preview')
        if _written(now) != _written(plan['now']):
            raise ZaptecError(f'{name} is not as the preview showed it (its available current was '
                              f'{plan["now"].get("available_current_a")} A, it is {now.get("available_current_a")} A, or another '
                              'of its limits changed): make a new preview')
        self.writes_on()
        if self._ran_out(made):
            raise ZaptecError(f'the preview ran out while {name} was looked at: nothing was sent. Make a new preview')
        token = self._bearer(login=False)
        if token is None:
            raise ZaptecError(f'the login ran out while {name} was looked at: nothing was sent. Make a new preview')
        about = {'event': 'current', 'id': os.urandom(4).hex(), 'installation': name, 'installation_id': row['id'], 'amps': amps}
        what = f'the change of the available current of {name} to {_amps(amps)} A'
        here = (self._monotonic, row['id'])
        with self._one_sender(name) as fd:  # the 15 minutes are asked and the line is written as one step
            self._too_soon(row['id'], name, fd)
            self._log_or_stop({**about, 'state': 'sending'}, zone, fd)
            _SENT_HERE[here] = self._monotonic()
        off = self.writes_off()
        if off:
            _SENT_HERE.pop(here, None)
            problem = self._log_after({**about, 'state': 'not_sent', 'error': 'changes were switched off'}, zone)
            raise ZaptecError(f'{what} was not sent: changes were switched off while it was prepared. {off}'
                              + (f'. {problem} For this try it still says sending.' if problem else ''))
        sent_at = self._clock()
        try:
            answer = self._send(f'/api/installation/{iid}/update', {'availableCurrent': amps}, token, about, zone, what,
                                AFTERWARDS['current'], charger=False)
        except ZaptecNotSent:
            _SENT_HERE.pop(here, None)
            raise
        except ZaptecUnconfirmed:
            raise
        except ZaptecError as e:            # refused: what the installation shows now is said with it
            raise ZaptecError(f'{str(e).rstrip(".")}. {self._shows_now(iid, row)}') from None
        out = _clean({'command': 'current', 'installation': name, 'id': row['id'], 'state': 'accepted',
                      'answer': self._scrub(answer) or None, 'sent_at': _local(sent_at, zone), 'set_a': amps})
        problem = None
        try:                                # the change is a fact by now: nothing that fails from here on may hide it
            for kept in (f'installation-{iid}', f'installation-{iid}-users', 'installations'):
                self._drop(kept)
            problem = self._log_after(_clean({**about, 'state': 'accepted', 'answer': out.get('answer')}), zone)
            if problem == LOG_INTERRUPTED:
                raise KeyboardInterrupt
            after = self._current_now(iid, row)
            seen = _shows(after, amps)
            out.update(now=after, seen=seen)
            if not seen:
                out['note'] = (f'Zaptec said yes, and the installation shows {after.get("available_current_a")} A: another system '
                               'may have set its own value again, or the change does not show yet. Read the installation in a while.')
            problem = self._log_after({**about, 'state': 'seen' if seen else 'not_seen'}, zone) or problem
        except KeyboardInterrupt:
            out['note'] = 'The change was accepted. What came after it was interrupted: read the installation in a while.'
        except Exception as e:  # noqa: BLE001
            out['note'] = f'The change was accepted. Reading the installation afterwards went wrong ({type(e).__name__}): read it in a while.'
        if problem:
            out['log_problem'] = problem
        return out

    # ---- changes with a body: the priority of a session, the limits of a charger, the settings of an installation
    def _deliver(self, made, command, path, body, about, zone, name, what, after):
        """The part every change with a body shares, from the last look to the result: the switch
        and the age of the preview asked once more, no login, the line before the send, one
        request, the line after it, and `after()` for what the site shows then (a dict that is
        added to the result; it may hold seen)."""
        self.writes_on()
        if self._ran_out(made):
            raise ZaptecError(f'the preview ran out while {name} was looked at: nothing was sent. Make a new preview')
        token = self._bearer(login=False)
        if token is None:
            raise ZaptecError(f'the login ran out while {name} was looked at: nothing was sent. Make a new preview')
        about = {'event': command, 'id': os.urandom(4).hex(), **about}
        self._log_or_stop({**about, 'state': 'sending'}, zone)
        off = self.writes_off()
        if off:
            problem = self._log_after({**about, 'state': 'not_sent', 'error': 'changes were switched off'}, zone)
            raise ZaptecError(f'{what} was not sent: changes were switched off while it was prepared. {off}'
                              + (f'. {problem} For this try it still says sending.' if problem else ''))
        sent_at = self._clock()
        answer = self._send(path, body, token, about, zone, what, AFTERWARDS[command], charger=False)
        out = _clean({'command': command, 'state': 'accepted', 'answer': self._scrub(answer) or None, 'sent_at': _local(sent_at, zone)})
        problem = None
        try:                                # the change is a fact by now: nothing that fails from here on may hide it
            problem = self._log_after(_clean({**about, 'state': 'accepted', 'answer': out.get('answer')}), zone)
            if problem == LOG_INTERRUPTED:
                raise KeyboardInterrupt
            shows = after() or {}
            out.update(shows)
            if isinstance(shows.get('seen'), bool):
                problem = self._log_after({**about, 'state': 'seen' if shows['seen'] else 'not_seen'}, zone) or problem
        except KeyboardInterrupt:
            out['note'] = 'The change was accepted. What came after it was interrupted: read it in a while.'
        except Exception as e:  # noqa: BLE001
            out['note'] = f'The change was accepted. Reading what it shows afterwards went wrong ({type(e).__name__}): read it in a while.'
        if problem:
            out['log_problem'] = problem
        return out

    def _charger_of(self, made, plan):
        """The charger of a plan as the kept list and Zaptec have it now: (row, id for a path, zone, name)."""
        row = next((r for r in self._chargers()[0] if r.get('id') == plan['id']), None)
        if row is None:
            raise ZaptecError('the charger of this plan is not among the chargers this login sees: make a new preview')
        name = row.get('name') or row.get('device_id') or row['id']
        if any(row.get(k) != made[k] for k in ('name', 'device_id')):
            raise ZaptecError(f'the charger the preview showed as {plan["charger"]} is {name} at Zaptec by now: make a new preview')
        self._still(row)                    # a login, when one is due, is made here
        return row, self._uuid(row['id']), self._zone(row.get('installation_id')), name

    @staticmethod
    def _said_set(chosen):
        return ', '.join(f'{k}={json.dumps(v)}' for k, v in sorted(chosen.items()))

    @_guarded
    def prepare_priority(self, charger, amps, phases=3):
        """What giving the session that runs at a charger a priority would mean, as the plan
        set_priority() takes: Zaptec allocates current to a session with a priority before the
        others, at least `amps` on `phases` (1 or 3) phases. Nothing is sent. Only a charger with
        a session gets a plan."""
        row = self._charger(charger, partial=False)
        self._still(row)
        zone, name = self._zone(row.get('installation_id')), row.get('name') or row.get('device_id') or row['id']
        now = _summary(self._look(row))
        session = _id(now.get('session_id'))
        if not _is_id(session) or now.get('mode') not in ('charging', 'connected, waiting', 'connected, finished'):
            raise ZaptecError(f'{name} has no session that Zaptec knows of (it is {_shape(now)}): a priority is given to a session')
        amps = _plain_amps(amps, TOP_CHARGER)
        if amps is None or amps < LOW_CURRENT:
            raise ZaptecError(f'the prioritized current is a number of amperes from {LOW_CURRENT} to {TOP_CHARGER}')
        if type(phases) is not int or phases not in PRIORITY_PHASES:
            raise ZaptecError('phases is 1 or 3')
        notes = ['Zaptec allocates current to this session before the sessions without a priority, at least this much: the other '
                 'cars at the installation share what is left, and may get none.',
                 'Zaptec does not check that the installation has that much to give: where it has not, the sessions with a '
                 'priority are served in the order they came.',
                 'The priority belongs to this session and ends with it. How one is taken back before that is not documented, '
                 'and what Zaptec shows of it afterwards is not known: the allocated current in the state of the charger is the sign.']
        if now.get('online') is False:
            notes.append('Zaptec has this charger as offline: the change may not reach it.')
        plan = _clean({'command': 'priority', 'charger': name, 'device_id': row.get('device_id'), 'id': row['id'],
                       'installation': row.get('installation'), 'read_at': _local(self._clock(), zone),
                       'now': _clean({k: now.get(k) for k in ('online', 'mode', 'power_w', 'session_kwh', 'allocated_current_a', 'session_id')}),
                       'set': {'prioritized_current_a': amps, 'phases': phases}, 'notes': notes})
        return self._previewed(plan, row.get('name'), row.get('device_id'))

    @_guarded
    def set_priority(self, plan):
        """Send the priority a plan from prepare_priority() describes: once, for the session the
        preview showed. A plan is good once, for ten minutes, for the client that made it and as
        that client gave it."""
        self.writes_on()
        made = self._redeemed(plan, 'priority', 'set_priority', lambda p: isinstance(p.get('now'), dict) and isinstance(p.get('set'), dict))
        plan = made['plan']
        row, cid, zone, name = self._charger_of(made, plan)
        chosen = plan['set']
        amps, phases = chosen.get('prioritized_current_a'), chosen.get('phases')
        if (set(chosen) != {'prioritized_current_a', 'phases'} or _plain_amps(amps, TOP_CHARGER) != amps or type(amps) not in (int, float)
                or amps < LOW_CURRENT or type(phases) is not int or phases not in PRIORITY_PHASES):
            raise ZaptecError('set_priority() takes the plan prepare_priority() gave, as it gave it: make a new preview')
        was, now = plan['now'], _summary(self._look(row))
        session = _id(now.get('session_id'))
        if not _is_id(session) or any(was.get(k) != now.get(k) for k in ('online', 'mode', 'session_id')):
            raise ZaptecError(f'{name} is not as the preview showed it (it was {_shape(was)}, it is {_shape(now)}, or its session '
                              'is another one): make a new preview')
        what = f'the priority of {_amps(amps)} A on {phases} phase{"s" if phases != 1 else ""} for the session at {name}'
        about = {'charger': name, 'charger_id': row['id'], 'device_id': row.get('device_id'), 'installation': row.get('installation'),
                 'set': self._said_set(chosen)}

        def after():
            self._drop('state-' + cid)
            return {'now': _clean({k: _summary(self._look(row)).get(k) for k in ('mode', 'power_w', 'allocated_current_a', 'session_id')}),
                    'note': 'Zaptec said yes. Whether the session got the current shows in the allocated current of the charger, '
                            'which it reports when it changes: read its state in a while.'}

        out = self._deliver(made, 'priority', f'/api/session/{self._uuid(session)}/priority',
                            {'prioritizedPhases': phases, 'prioritizedCurrent': amps}, about, zone, name, what, after)
        return {'charger': name, 'device_id': row.get('device_id'), 'id': row['id'], 'session_id': session, 'set': chosen, **out}

    def _limits_now(self, row):
        """The limits of a charger that its observations show, as numbers."""
        observations = self._look(row)
        return _clean({k: _number(_observed(observations, number)[0]) for k, (_, number) in LIMITS.items() if number is not None})

    @staticmethod
    def _limits(max_current_a=None, min_current_a=None, max_phases=None, offline_current_a=None, offline_phases=None, meter_interval_s=None):
        """The limits that were named, checked: {our name: value}. A value that is not what Zaptec
        takes for that limit is an error; None is a limit that was not named."""
        chosen = {}
        for key, amps in (('max_current_a', max_current_a), ('min_current_a', min_current_a)):
            if amps is not None:
                chosen[key] = _plain_amps(amps, TOP_CHARGER)
                if chosen[key] is None:
                    raise ZaptecError(f'{key} is a number of amperes from 0 to {TOP_CHARGER}')
        if max_phases is not None:
            if type(max_phases) is not int or max_phases not in PRIORITY_PHASES:
                raise ZaptecError('max_phases is 1 or 3')
            chosen['max_phases'] = max_phases
        if offline_current_a is not None:
            auto = type(offline_current_a) in (int, float) and offline_current_a == -1
            chosen['offline_current_a'] = -1 if auto else _plain_amps(offline_current_a, TOP_CHARGER)
            if chosen['offline_current_a'] is None:
                raise ZaptecError(f'offline_current_a is a number of amperes from 0 to {TOP_CHARGER}, or -1 to let Zaptec choose')
        if offline_phases is not None:
            if type(offline_phases) is not str or offline_phases not in OFFLINE_PHASES:
                raise ZaptecError(f'offline_phases is one of {", ".join(OFFLINE_PHASES)}')
            chosen['offline_phases'] = offline_phases
        if meter_interval_s is not None:
            if type(meter_interval_s) is not int or not 0 <= meter_interval_s <= MAX_METER_INTERVAL:
                raise ZaptecError(f'meter_interval_s is a whole number of seconds from 0 to {MAX_METER_INTERVAL}')
            chosen['meter_interval_s'] = meter_interval_s
        if not chosen:
            raise ZaptecError(f'name at least one limit to set: {", ".join(LIMITS)}')
        low, top = chosen.get('min_current_a'), chosen.get('max_current_a')
        if low is not None and top is not None and low > top:
            raise ZaptecError('min_current_a is above max_current_a')
        return chosen

    @staticmethod
    def _limits_body(chosen):
        return {LIMITS[k][0]: OFFLINE_PHASES[v] if k == 'offline_phases' else v for k, v in chosen.items()}

    @_guarded
    def prepare_limits(self, charger, **limits):
        """What setting limits of one charger would mean, as the plan set_limits() takes: any of
        max_current_a, min_current_a, max_phases, offline_current_a, offline_phases and
        meter_interval_s. Nothing is sent. Zaptec says of the first two that they should generally
        not be used: they override its load balancing."""
        unknown = sorted(set(limits) - set(LIMITS))
        if unknown:
            raise ZaptecError(f'a charger has no limit {", ".join(unknown)[:100]}. It has: {", ".join(LIMITS)}')
        chosen = self._limits(**limits)
        row = self._charger(charger, partial=False)
        self._still(row)
        zone, name = self._zone(row.get('installation_id')), row.get('name') or row.get('device_id') or row['id']
        state = _summary(self._look(row))
        now = self._limits_now(row)
        if all(LIMITS[k][1] is not None and type(now.get(k)) in (int, float) and now[k] == v for k, v in chosen.items()):
            raise ZaptecError(f'{name} already shows {self._said_set(chosen)}: there is nothing to change')
        notes = []
        if 'max_current_a' in chosen or 'min_current_a' in chosen:
            notes.append('Zaptec says the maximum and the minimum current of a charger should generally not be set: they are for '
                         'an outside system that must override its load balancing, and may cause unexpected behaviour. The '
                         'available current of the installation is the setting it recommends.')
        if chosen.get('max_current_a', LOW_CURRENT) < LOW_CURRENT:
            notes.append(f'Below {LOW_CURRENT} A no car charges: no current is allocated to this charger until the value is raised again.')
        if 'offline_current_a' in chosen or 'offline_phases' in chosen:
            notes.append('The offline values say what the charger gives while it cannot reach Zaptec. Zaptec does not check that '
                         'the offline values of all chargers together stay below the fuse: that is the caller\'s to see to.')
        if chosen.get('meter_interval_s') == 0:
            notes.append('An interval of 0 switches the periodic meter values off, which affects session data and signed meter values.')
        if state.get('mode') == 'charging':
            notes.append('A car is charging here: a changed limit applies to it at once.')
        if state.get('online') is False:
            notes.append('Zaptec has this charger as offline: the change may not reach it.')
        unseen = sorted(k for k in chosen if LIMITS[k][1] is None)
        if unseen:
            notes.append(f'What the charger has as {", ".join(unseen)} is not among what it reports, so neither the value now nor '
                         'the change can be read back from here.')
        plan = _clean({'command': 'limits', 'charger': name, 'device_id': row.get('device_id'), 'id': row['id'],
                       'installation': row.get('installation'), 'read_at': _local(self._clock(), zone),
                       'now': _clean({'online': state.get('online'), 'mode': state.get('mode'), **now}), 'set': chosen, 'notes': notes})
        return self._previewed(plan, row.get('name'), row.get('device_id'))

    @_guarded
    def set_limits(self, plan):
        """Send the limits a plan from prepare_limits() describes, then read the charger once
        more: seen says whether it shows the values it reports. As set_priority() in everything else."""
        self.writes_on()
        made = self._redeemed(plan, 'limits', 'set_limits', lambda p: isinstance(p.get('now'), dict) and isinstance(p.get('set'), dict))
        plan = made['plan']
        row, cid, zone, name = self._charger_of(made, plan)
        try:
            chosen = self._limits(**plan['set']) if set(plan['set']) <= set(LIMITS) else None
        except (ZaptecError, TypeError):
            chosen = None
        if chosen is None or _written(chosen) != _written(plan['set']):
            raise ZaptecError('set_limits() takes the plan prepare_limits() gave, as it gave it: make a new preview')
        state = _summary(self._look(row))
        now = _clean({'online': state.get('online'), 'mode': state.get('mode'), **self._limits_now(row)})
        if _written(now) != _written(plan['now']):
            raise ZaptecError(f'{name} is not as the preview showed it (it was {_shape(plan["now"])}, it is {_shape(now)}, or one '
                              'of its limits changed): make a new preview')
        what = f'the change of the limits of {name} ({self._said_set(chosen)})'
        about = {'charger': name, 'charger_id': row['id'], 'device_id': row.get('device_id'), 'installation': row.get('installation'),
                 'set': self._said_set(chosen)}

        def after():
            self._drop('state-' + cid)
            shows = self._limits_now(row)
            told = [k for k in chosen if LIMITS[k][1] is not None]
            out = {'now': shows}
            if told:
                out['seen'] = all(type(shows.get(k)) in (int, float) and shows[k] == chosen[k] for k in told)
                if not out['seen']:
                    out['note'] = ('Zaptec said yes, and the charger does not show the new value yet: it reports a limit when '
                                   'it changes, so read its state in a while.')
            return out

        out = self._deliver(made, 'limits', f'/api/chargers/{cid}/update', self._limits_body(chosen), about, zone, name, what, after)
        return {'charger': name, 'device_id': row.get('device_id'), 'id': row['id'], 'set': chosen, **out}

    def _settings_now(self, iid, row):
        """The settings of an installation as Zaptec has them now, with the check _current_now() makes."""
        self._current_now(iid, row)
        details = self._details(iid, False)
        return _clean({'max_current_a': details.get('max_current_a'), **{k: details.get(shown) for k, (_, shown) in SETTINGS.items()}})

    @staticmethod
    def _settings(top, phase_switch_current_a=None, minimum_power_when_offline=None):
        chosen = {}
        if phase_switch_current_a is not None:
            chosen['phase_switch_current_a'] = _plain_amps(phase_switch_current_a, top)
            if chosen['phase_switch_current_a'] is None:
                raise ZaptecError(f'phase_switch_current_a is a number of amperes from 0 to {top:g}, the maximum current of the installation')
        if minimum_power_when_offline is not None:
            if type(minimum_power_when_offline) is not bool:
                raise ZaptecError('minimum_power_when_offline is true or false')
            chosen['minimum_power_when_offline'] = minimum_power_when_offline
        if not chosen:
            raise ZaptecError(f'name at least one setting to change: {", ".join(SETTINGS)}')
        return chosen

    @_guarded
    def prepare_settings(self, installation=None, **settings):
        """What changing settings of an installation would mean, as the plan set_settings() takes:
        phase_switch_current_a (the current below which Zaptec moves a three-phase charge to one
        phase) and minimum_power_when_offline (chargers that cannot reach Zaptec give only their
        minimum current). Nothing is sent. The installation is read anew."""
        unknown = sorted(set(settings) - set(SETTINGS))
        if unknown:
            raise ZaptecError(f'an installation has no setting {", ".join(unknown)[:100]} here. It has: {", ".join(SETTINGS)}')
        row = self._installation(installation)
        iid, zone, name = self._uuid(row['id']), self._zone(row['id']), row.get('name') or row['id']
        now = self._settings_now(iid, row)
        top = _number(now.get('max_current_a'))
        if top is None or top <= 0:
            raise ZaptecError(f'Zaptec does not say the maximum current of {name}: no setting is changed without it')
        chosen = self._settings(top, **settings)
        if all(_same(now.get(k), v) for k, v in chosen.items()):
            raise ZaptecError(f'{name} already has {self._said_set(chosen)}: there is nothing to change')
        notes = []
        if 'phase_switch_current_a' in chosen:
            notes.append('Below this current per phase Zaptec moves a car that charges on three phases to one phase, so that it '
                         'can go on charging with little current available. It applies to every charger of the installation.')
        if 'minimum_power_when_offline' in chosen:
            notes.append('With this on, a charger that cannot reach Zaptec gives only its minimum current; with it off, it gives '
                         'its offline current.')
        notes.append('This goes through the same call as the available current. Zaptec asks for at most one change of the '
                     'available current in 15 minutes; this change is not counted toward that from here.')
        plan = {'command': 'settings', 'installation': name, 'id': row['id'], 'read_at': _local(self._clock(), zone), 'now': now,
                'set': chosen, 'notes': notes}
        return self._previewed(plan, row.get('name'))

    @_guarded
    def set_settings(self, plan):
        """Send the settings a plan from prepare_settings() describes, then read the installation
        once more: seen says whether it shows them. As set_priority() in everything else."""
        self.writes_on()
        made = self._redeemed(plan, 'settings', 'set_settings', lambda p: isinstance(p.get('now'), dict) and isinstance(p.get('set'), dict))
        plan = made['plan']
        row = next((r for r in self._installations()[0] if r.get('id') == plan['id']), None)
        if row is None:
            raise ZaptecError('the installation of this plan is not among the installations this login sees: make a new preview')
        iid, zone, name = self._uuid(row['id']), self._zone(row['id']), row.get('name') or row['id']
        if row.get('name') != made['name']:
            raise ZaptecError(f'the installation the preview showed as {plan["installation"]} is {name} at Zaptec by now: make a new preview')
        now = self._settings_now(iid, row)  # a login, when one is due, is made here
        try:
            chosen = self._settings(_number(now.get('max_current_a')) or 0, **plan['set']) if set(plan['set']) <= set(SETTINGS) else None
        except (ZaptecError, TypeError):
            chosen = None
        if chosen is None or _written(chosen) != _written(plan['set']):
            raise ZaptecError('set_settings() takes the plan prepare_settings() gave, as it gave it: make a new preview')
        if _written(now) != _written(plan['now']):
            raise ZaptecError(f'{name} is not as the preview showed it (one of its settings changed): make a new preview')
        what = f'the change of the settings of {name} ({self._said_set(chosen)})'
        about = {'installation': name, 'installation_id': row['id'], 'set': self._said_set(chosen)}

        def after():
            for kept in (f'installation-{iid}', f'installation-{iid}-users', 'installations'):
                self._drop(kept)
            shows = self._settings_now(iid, row)
            seen = all(_same(shows.get(k), v) for k, v in chosen.items())
            out = {'now': shows, 'seen': seen}
            if not seen:
                out['note'] = 'Zaptec said yes, and the installation does not show the new value: read it in a while.'
            return out

        out = self._deliver(made, 'settings', f'/api/installation/{iid}/update', {SETTINGS[k][0]: v for k, v in chosen.items()},
                            about, zone, name, what, after)
        return {'installation': name, 'id': row['id'], 'set': chosen, **out}

    def _shows_now(self, iid, row):
        """What an installation shows as its available current after a refused change, in words."""
        try:
            for kept in (f'installation-{iid}', f'installation-{iid}-users', 'installations'):
                self._drop(kept)
            shown = self._current_now(iid, row).get('available_current_a')
        except Exception as e:  # noqa: BLE001
            return (f'What the installation shows now could not be read ({type(e).__name__}): read it in a while. The change '
                    'counts for the 15 minutes all the same')
        shown = f'{_amps(shown)} A' if type(shown) in (int, float) else 'no available current'
        return f'The installation shows {shown} now. The change counts for the 15 minutes all the same'

    def _watch(self, row, before, wait, sent_at, command='restart'):
        """(when the charger showed what the command asks for or None, seconds waited, looks that
        were answered). The wait is by the clock, and a look does not sit out what the service asks for
        and makes no login: it is skipped."""
        start, looks = self._monotonic(), 0
        while (left := wait - (self._monotonic() - start)) > 0.001:
            self._sleep(min(VERIFY_STEP, left))
            if self._monotonic() - start > wait + LOOK_LATE:        # the sleep ran long: the wait is over, no look begins now
                break
            try:
                at = _turned(command, before, self._look(row, patient=False), sent_at)
            except ZaptecError:             # a charger that is starting may not answer, and the service may not either
                continue
            looks += 1
            if at is not None:
                return at, round(self._monotonic() - start, 1), looks
        return None, round(self._monotonic() - start, 1), looks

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
def _terminal():
    """Whether a person can be asked: both the question (stderr) and the answer (stdin) are a terminal."""
    try:
        return all(stream.isatty() for stream in (sys.stdin, sys.stderr))
    except (AttributeError, ValueError, OSError):       # a stream that is closed or missing is no terminal
        return False


def _typed():
    """The line typed at the terminal, without its end; nothing where there is none."""
    try:
        return sys.stdin.readline().rstrip('\r\n')
    except (OSError, ValueError, AttributeError):
        return ''


def _emit(out, stream=None, must=False):
    """An answer as JSON: on stdout, or on `stream`. Where the stream cannot show a character the
    JSON is written with escapes. Where there is no stdout, or it is gone, what was read is not
    poured into stderr, which may be collected anywhere. Only an answer that `must` be said goes
    there: the result of a change that was sent."""
    target = stream or sys.stdout
    try:
        try:
            print(json.dumps(out, ensure_ascii=False, indent=1), file=target)
        except UnicodeEncodeError:
            print(json.dumps(out, indent=1), file=target)
        target.flush()
    except (OSError, ValueError, AttributeError):
        if stream is not None or target is not sys.stdout:
            return
        try:
            if must:
                print(json.dumps(out), file=sys.stderr)
        except (OSError, ValueError):
            pass
        try:                                # so that the interpreter does not fail on the same stream when it ends
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError, AttributeError):
            pass


def shown(plan):
    """A preview without what only the program needs."""
    return {k: v for k, v in plan.items() if not k.startswith('_')}


def _asked(z, args, prepare, send, question):
    """The preview; with --send the preview and a question on the terminal, then the change when the answer is yes."""
    if not args.send:
        return shown(prepare())
    if not _terminal():
        raise ZaptecError('--send asks for a yes at a terminal and this is not one: nothing was sent')
    z.writes_on()
    plan = prepare()
    _emit(shown(plan), sys.stderr)
    try:                                    # what was typed before the question was shown is no answer to it
        import termios
        termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
    except Exception:  # noqa: BLE001  no terminal queue to empty: nothing was typed ahead into one either
        pass
    print(_shown_here(f'{question(plan)} Type yes to send it: '), end='', file=sys.stderr, flush=True)
    if _typed().strip() != 'yes':
        raise ZaptecError('not sent: the answer was not yes')
    return send(plan)


def _change_asked(z, args):
    if args.command == 'current':
        return _asked(z, args, lambda: z.prepare_current(args.amps, args.installation), z.set_current,
                      lambda plan: f'Set the available current of {json.dumps(plan["installation"], ensure_ascii=False)} to {_amps(plan["set"]["available_current_a"])} A now?')
    if args.command == 'pause':
        return _asked(z, args, lambda: z.prepare_pause(args.charger), lambda plan: z.pause(plan, wait=args.wait),
                      lambda plan: f'Pause charging at {json.dumps(plan["charger"], ensure_ascii=False)} now?')
    if args.command == 'resume':
        return _asked(z, args, lambda: z.prepare_resume(args.charger), lambda plan: z.resume(plan, wait=args.wait),
                      lambda plan: f'Resume charging at {json.dumps(plan["charger"], ensure_ascii=False)} now?')
    if args.command in ('upgrade', 'deauthorize'):
        ask = {'upgrade': 'Tell {} to upgrade its firmware now?', 'deauthorize': 'Stop and deauthorize the charge at {} now?'}[args.command]
        return _asked(z, args, lambda: getattr(z, 'prepare_' + args.command)(args.charger),
                      lambda plan: getattr(z, args.command)(plan, wait=args.wait),
                      lambda plan: ask.format(json.dumps(plan['charger'], ensure_ascii=False)))
    if args.command == 'priority':
        return _asked(z, args, lambda: z.prepare_priority(args.charger, args.amps, args.phases), z.set_priority,
                      lambda plan: (f'Give the session at {json.dumps(plan["charger"], ensure_ascii=False)} a priority of '
                                    f'{_amps(plan["set"]["prioritized_current_a"])} A on {plan["set"]["phases"]} phase(s) now?'))
    if args.command == 'limits':
        named = {k: getattr(args, k) for k in LIMITS if getattr(args, k) is not None}
        return _asked(z, args, lambda: z.prepare_limits(args.charger, **named), z.set_limits,
                      lambda plan: f'Set {Zaptec._said_set(plan["set"])} at {json.dumps(plan["charger"], ensure_ascii=False)} now?')
    if args.command == 'settings':
        named = {k: getattr(args, k) for k in SETTINGS if getattr(args, k) is not None}
        return _asked(z, args, lambda: z.prepare_settings(args.installation, **named), z.set_settings,
                      lambda plan: f'Set {Zaptec._said_set(plan["set"])} at {json.dumps(plan["installation"], ensure_ascii=False)} now?')
    return _asked(z, args, lambda: z.prepare_restart(args.charger), lambda plan: z.restart(plan, wait=args.wait),
                  lambda plan: f'Restart {json.dumps(plan["charger"], ensure_ascii=False)} now?')


def _one_line(e):
    """An error as one line the terminal can show."""
    return _shown_here(' '.join(str(e).split()))


def _shown_here(text):
    """Text as stderr can show it: a name with letters beyond ASCII stays readable where the
    terminal takes them, and is escaped where it does not or does not say."""
    try:
        encoding = getattr(sys.stderr, 'encoding', None) or 'ascii'
        return text.encode(encoding, 'backslashreplace').decode(encoding)
    except (LookupError, UnicodeError):
        return text.encode('ascii', 'backslashreplace').decode()


def _run(argv):
    parser = argparse.ArgumentParser(prog='zaptec', description='Read a Zaptec charging installation through the published API, '
                                     'and where ZAPTEC_WRITES=1 allows: restart a charger, pause, resume or stop a charge, have a charger '
                                     'upgrade its firmware, give a session a priority, set the limits of a charger, and set the '
                                     'available current and two settings of an installation.')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('installations', help='the installations this login sees')
    one = sub.add_parser('installation', help='one installation with its settings')
    one.add_argument('installation', nargs='?')
    one.add_argument('--users', action='store_true', help='with the people who charged there in the last year')
    for name, text in (('circuits', 'circuits and the chargers on each'), ('chargers', 'the chargers'),
                       ('status', 'every charger as it is now'), ('firmware', 'firmware per charger')):
        listed = sub.add_parser(name, help=text)
        listed.add_argument('installation', nargs='?')
        if name == 'firmware':
            listed.add_argument('--history', action='store_true', help='also since when each charger runs its version (reads every charger)')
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
    for name, text in (('restart', 'restart one charger'), ('pause', 'pause the charge at one charger'),
                       ('resume', 'resume a charge that was paused'),
                       ('upgrade', 'tell one charger to upgrade its firmware'),
                       ('deauthorize', 'stop the charge at one charger and take its authorization away')):
        again = sub.add_parser(name, help=text + '; only shows what would be sent unless --send is given')
        again.add_argument('charger', help='its name, serial number or id, in full')
        again.add_argument('--send', action='store_true', help='show it, ask on the terminal, then send it')
        again.add_argument('--wait', type=float, help='seconds to watch the charger afterwards (default ZAPTEC_VERIFY, 0 = do not watch)')
    amps = sub.add_parser('current', help='set the available current of an installation; only shows what would be sent unless --send is given')
    amps.add_argument('amps', type=float, help='amperes for all phases, from 0 to the maximum current of the installation')
    amps.add_argument('installation', nargs='?')
    amps.add_argument('--send', action='store_true', help='show it, ask on the terminal, then send it')
    send_help = 'show it, ask on the terminal, then send it'
    first = sub.add_parser('priority', help='give the session at one charger a priority; only shows what would be sent unless --send is given')
    first.add_argument('charger', help='its name, serial number or id, in full')
    first.add_argument('amps', type=float, help='amperes the session gets at least, from 6 to 32')
    first.add_argument('--phases', type=int, default=3, choices=PRIORITY_PHASES)
    first.add_argument('--send', action='store_true', help=send_help)
    limits = sub.add_parser('limits', help='set limits of one charger; only shows what would be sent unless --send is given')
    limits.add_argument('charger', help='its name, serial number or id, in full')
    limits.add_argument('--max-current', dest='max_current_a', type=float)
    limits.add_argument('--min-current', dest='min_current_a', type=float)
    limits.add_argument('--max-phases', dest='max_phases', type=int, choices=PRIORITY_PHASES)
    limits.add_argument('--offline-current', dest='offline_current_a', type=float, help='amperes, or -1 to let Zaptec choose')
    limits.add_argument('--offline-phases', dest='offline_phases', choices=list(OFFLINE_PHASES))
    limits.add_argument('--meter-interval', dest='meter_interval_s', type=int, help='seconds between meter values')
    limits.add_argument('--send', action='store_true', help=send_help)
    settings = sub.add_parser('settings', help='change settings of an installation; only shows what would be sent unless --send is given')
    settings.add_argument('installation', nargs='?')
    settings.add_argument('--phase-switch-current', dest='phase_switch_current_a', type=float)
    settings.add_argument('--minimum-power-when-offline', dest='minimum_power_when_offline', choices=('on', 'off'))
    settings.add_argument('--send', action='store_true', help=send_help)
    sub.add_parser('log', help='the changes that were sent from here').add_argument('--limit', type=int, default=20)
    sub.add_parser('forget', help='drop the kept login token')
    args = parser.parse_args(argv)
    if args.command == 'settings' and args.minimum_power_when_offline is not None:
        args.minimum_power_when_offline = args.minimum_power_when_offline == 'on'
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
            'firmware': lambda: z.firmware(args.installation, history=args.history),
            'restart': lambda: _change_asked(z, args), 'pause': lambda: _change_asked(z, args),
            'resume': lambda: _change_asked(z, args), 'current': lambda: _change_asked(z, args),
            **{name: (lambda: _change_asked(z, args)) for name in ('upgrade', 'deauthorize', 'priority', 'limits', 'settings')},
            'log': lambda: z.write_log(args.limit),
            'state': lambda: z.state(args.charger, everything=args.all),
            'sessions': lambda: z.sessions(args.month, args.since, args.until, args.installation, args.charger, args.limit, args.voided),
            'usage': lambda: z.usage(args.month, args.since, args.until, args.installation, args.by),
        }[args.command]()
    except ZaptecUnconfirmed as e:          # sent, and nobody knows how it went: not the same as an error before anything left
        print('zaptec: ' + _one_line(e), file=sys.stderr)
        return 3
    except ZaptecError as e:
        print('zaptec: ' + _one_line(e), file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001  a fault of the program itself: still one line, and its own exit code
        print(f'zaptec: a fault in the program itself ({type(e).__name__})', file=sys.stderr)
        return 4
    _emit(out, must=args.command in CHANGE_COMMANDS and args.send)
    return 0


def main(argv=None):
    try:
        return _run(argv)
    except KeyboardInterrupt:               # wherever it lands: one line, and the exit code a shell expects
        print('zaptec: interrupted', file=sys.stderr)
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
