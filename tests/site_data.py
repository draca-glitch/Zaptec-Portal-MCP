"""A made-up charging site for the tests. Nothing here comes from a real installation: the
names, addresses, ids, serial numbers, people and sessions are invented."""
import copy


def uid(n):
    return f'00000000-0000-4000-8000-{n:012d}'


GARAGE, GUESTS = uid(1), uid(2)
ANNA, BO, CILLA = uid(301), uid(302), uid(303)
SECRET = 'do-not-show'           # stands in every field the client must never pass on

USERS = {
    ANNA: {'id': ANNA, 'email': 'anna@example.com', 'fullName': 'Anna Andersson'},
    BO: {'id': BO, 'email': 'bo@example.com', 'fullName': 'Bo Berg'},
    CILLA: {'id': CILLA, 'email': 'cilla@example.com', 'fullName': 'Cilla Cederström'},
}


def installation(iid, name, chargers, roles):
    return {
        'id': iid, 'name': name, 'address': 'Exempelgatan 1', 'zipCode': '123 45', 'city': 'Exempelstad',
        'installationType': 0, 'maxCurrent': 63.0, 'availableCurrent': 50.0, 'availableCurrentPhase1': 50.0,
        'availableCurrentPhase2': 50.0, 'availableCurrentPhase3': 50.0, 'availableCurrentMode': 0,
        'isRequiredAuthentication': True, 'authenticationType': 0, 'networkType': 4, 'active': True,
        'activeChargerCount': chargers, 'currentUserRoles': roles, 'timeZoneName': '(UTC+01:00) Stockholm',
        'timeZoneIanaName': 'Europe/Stockholm', 'updatedOn': '2026-11-20T09:15:00.1234567', 'useLoadBalancing': True,
        'propertyMainFuseCurrent': 63.0, 'powerLimitKw': None, 'threeToOnePhaseSwitchCurrent': 6.0,
        'propertyIsMinimumPowerOfflineMode': False, 'propertyOfflineModeAllowAnonymous': False,
        'propertyFirmwareAutomaticUpdates': True, 'notes': 'Elcentral i garaget', 'contactEmail': 'styrelsen@example.com',
        'ocppInitialChargePointPassword': SECRET + '-ocpp', 'webhooksAuthPayload': SECRET + '-webhook',
        'webhooksAuthUrl': 'https://hooks.example.com/' + SECRET, 'routingId': SECRET + '-routing', 'installationUsers': [],
    }


INSTALLATIONS = [installation(GARAGE, 'Brf Exempel garage', 4, 3), installation(GUESTS, 'Brf Exempel gästparkering', 1, 3)]
INSTALLATION_USERS = {GARAGE: [
    {'userId': ANNA, 'userFullName': 'Anna Andersson', 'userEmail': 'anna@example.com', 'userTokens': [SECRET + '-card-1', SECRET + '-card-2']},
    {'userId': BO, 'userFullName': 'Bo Berg', 'userEmail': 'bo@example.com', 'userTokens': [SECRET + '-card-3']},
    {'userId': None, 'userFullName': None, 'userEmail': None, 'userTokens': []},
], GUESTS: []}

CIRCUITS = {
    GARAGE: [{'id': uid(11), 'name': 'Krets A', 'maxCurrent': 32.0, 'isActive': True, 'chargers': [uid(101), uid(102)]},
             {'id': uid(12), 'name': 'Krets B', 'maxCurrent': 32.0, 'isActive': True, 'chargers': [uid(103), uid(104)]}],
    GUESTS: [{'id': uid(21), 'name': 'Krets G', 'maxCurrent': 16.0, 'isActive': True, 'chargers': [uid(201)]}],
}


def charger(n, name, iid, circuit, online=True, mode=1):
    inst = next(i for i in INSTALLATIONS if i['id'] == iid)
    return {
        'id': uid(n), 'name': name, 'deviceId': f'ZPR{n:06d}', 'serialNo': name, 'mid': f'ZPR{n:06d}', 'circuitId': circuit,
        'active': True, 'currentUserRoles': 3, 'deviceType': 1, 'installationName': inst['name'], 'installationId': iid,
        'installationActive': True, 'installationType': 0, 'isAuthorizationRequired': True, 'operatingMode': mode,
        'isOnline': online, 'warnings': None, 'pin': SECRET + '-pin', 'propertyOcppPassword': SECRET + '-ocpp-password',
        'signedMeterValue': SECRET + '-meter',
    }


CHARGERS = [
    charger(101, 'P01', GARAGE, uid(11), mode=3),
    charger(102, 'P02', GARAGE, uid(11), mode=1),
    charger(103, 'P03', GARAGE, uid(12), online=False, mode=1),
    charger(104, 'P04', GARAGE, uid(12), mode=5),
    charger(201, 'G01', GUESTS, uid(21), mode=1),
]

LIVE = uid(900)        # the session that is running on P01


def observations(cid, values, at='2026-12-09T18:40:05.5Z'):
    # The published description gives each value a stateName; the live service sends none, so neither does this.
    return [{'chargerId': cid, 'stateId': k, 'stateName': None, 'timestamp': at, 'valueAsString': v} for k, v in values.items()]


STATES = {
    uid(101): observations(uid(101), {
        -2: '1', 710: '3', 513: '7360', 553: '12.345', 507: '10.7', 508: '10.6', 509: '10.7', 501: '230.1', 502: '229.8',
        503: '231.0', 708: '16', 519: '4', 718: '0', 711: '1', 721: LIVE, 722: ANNA, 804: '0', 809: '-72', 150: 'LTE',
        201: '31.5', 911: '4.2.1', -100: SECRET + '-cards', 750: SECRET + '-new-card', 962: SECRET + '-iccid'}),
    uid(102): observations(uid(102), {-2: '1', 710: '1', 513: '0', 553: '0', 507: '0', 508: '0', 509: '0', 718: '0', 911: '4.2.1'}),
    uid(103): observations(uid(103), {-2: '0', 710: '1', 513: '0', 911: '4.1.0'}, at='2026-12-01T03:00:00Z'),
    uid(104): observations(uid(104), {-2: '1', 710: '5', 513: '0', 553: '22', 718: '1', 721: '', 911: '4.2.1'}),
    uid(201): observations(uid(201), {-2: '1', 710: '1', 513: '0', 911: '4.2.1'}),
}


def session(n, charger_no, user, start, end, energy, card='Tagg 1', **flags):
    ch = next(c for c in CHARGERS if c['id'] == uid(charger_no))
    row = {'id': uid(n), 'externalId': None, 'replacedBySessionId': None, 'authorizedUser': USERS.get(user), 'tokenName': card,
           'chargerId': ch['id'], 'deviceId': ch['deviceId'], 'deviceName': ch['name'], 'chargerFirmwareVersion': '4.2.1',
           'chargerDeviceType': 1, 'installationId': ch['installationId'], 'installationName': ch['installationName'],
           'startDateTime': start, 'endDateTime': end, 'recognizedDateTime': end, 'offline': False, 'reliableClock': True,
           'stoppedByRfid': False, 'signed': True, 'voided': False, 'aborted': False, 'ocppNative': False,
           'externallyAbandoned': False, 'sessionSignature': SECRET + '-signature', 'sessionSignatureEichreicht': None,
           'energy': energy, 'energyDetails': [{'timestamp': end, 'energy': energy}]}
    row.update(flags)
    return row


# Times are UTC, as the service gives them; the site is in Stockholm (UTC+1 in winter).
SESSIONS = [
    session(501, 101, ANNA, '2026-10-31T18:00:00Z', '2026-10-31T22:30:00Z', 20.0),                    # October
    session(502, 101, ANNA, '2026-10-31T20:00:00Z', '2026-10-31T23:30:00Z', 11.5),                    # ended 00:30 on 1 Nov, local
    session(503, 102, BO, '2026-11-03T17:05:12.1234567Z', '2026-11-04T05:35:12Z', 30.25, card='Bo bil'),
    session(504, 101, ANNA, '2026-11-10T16:00:00Z', '2026-11-10T19:00:00Z', 9.0, voided=True, replacedBySessionId=uid(505)),
    session(505, 101, ANNA, '2026-11-10T16:00:00Z', '2026-11-10T19:00:00Z', 9.5),                     # the corrected one
    session(506, 104, None, '2026-11-12T08:00:00Z', '2026-11-12T08:01:00Z', 0.0, card=None, aborted=True),
    session(507, 103, BO, '2026-11-20T10:00:00Z', '2026-11-20T14:00:00Z', 14.0, card='Bo bil', offline=True, reliableClock=False),
    session(508, 104, CILLA, '2026-11-30T20:00:00Z', '2026-11-30T22:59:59Z', 6.75),                   # 23:59:59 on 30 Nov, local
    session(509, 104, CILLA, '2026-11-30T21:00:00Z', '2026-11-30T23:30:00Z', 5.0),                    # ended 00:30 on 1 Dec, local
    session(510, 201, BO, '2026-11-15T09:00:00Z', '2026-11-15T10:00:00Z', 3.0, card='Bo bil'),        # the other installation
]

FIRMWARE = {GARAGE: [
    {'chargerId': uid(101), 'deviceId': 'ZPR000101', 'isOnline': True, 'currentVersion': '4.2.1', 'availableVersion': '4.2.1', 'deviceType': 1, 'isUpToDate': True},
    {'chargerId': uid(102), 'deviceId': 'ZPR000102', 'isOnline': True, 'currentVersion': '4.2.1', 'availableVersion': '4.2.1', 'deviceType': 1, 'isUpToDate': True},
    {'chargerId': uid(103), 'deviceId': 'ZPR000103', 'isOnline': False, 'currentVersion': '4.1.0', 'availableVersion': '4.2.1', 'deviceType': 1, 'isUpToDate': False},
    {'chargerId': uid(104), 'deviceId': 'ZPR000104', 'isOnline': True, 'currentVersion': '4.2.1', 'availableVersion': '4.2.1', 'deviceType': 1, 'isUpToDate': True},
], GUESTS: []}


def fresh():
    return copy.deepcopy({'installations': INSTALLATIONS, 'users': INSTALLATION_USERS, 'circuits': CIRCUITS, 'chargers': CHARGERS,
                          'states': STATES, 'sessions': SESSIONS, 'firmware': FIRMWARE})
