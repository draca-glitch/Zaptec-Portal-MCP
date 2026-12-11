"""The client against the stand-in for the Zaptec API (stub_api.py) and the made-up site."""
import argparse
import datetime
import email.utils
import html
import io
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
import zoneinfo
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import site_data  # noqa: E402
from site_data import ANNA, BO, GARAGE, LIVE, SECRET, uid  # noqa: E402
from stub_api import PASSWORD, USER, StubApi  # noqa: E402
from zaptec_portal import __version__, client  # noqa: E402
from zaptec_portal.client import ZaptecError  # noqa: E402


class FakeTime:
    """A clock that only moves when the client sleeps or the test says so."""

    def __init__(self):
        self.now = datetime.datetime(2026, 12, 9, 18, 45, tzinfo=datetime.timezone.utc)
        self.mono = 1000.0
        self.slept = []

    def clock(self):
        return self.now

    def monotonic(self):
        return self.mono

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.pass_(seconds)

    def pass_(self, seconds):
        self.mono += seconds
        self.now += datetime.timedelta(seconds=seconds)


def without_reading_times(value):
    if isinstance(value, dict):
        return {k: without_reading_times(v) for k, v in value.items() if k not in ('listed_at', 'read_at')}
    if isinstance(value, list):
        return [without_reading_times(v) for v in value]
    return value


class Base(unittest.TestCase):
    def setUp(self):
        self.stub = StubApi()
        self.addCleanup(self.stub.close)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = os.path.join(self.tmp.name, 'cache')
        self.log = os.path.join(self.tmp.name, 'state', 'writes.jsonl')
        self.t = FakeTime()
        client._SENT_HERE.clear()              # what this process sent is kept per process: each test is a process of its own
        self.stub.clock = self.t.clock
        self.z = self.new()

    def new(self, sleep=None, **changes):
        settings = {'url': self.stub.url, 'user': USER, 'password': PASSWORD, 'cache_dir': self.cache, 'log': self.log, **changes}
        return client.Zaptec(client.Config(**settings), clock=self.t.clock, sleep=sleep or self.t.sleep, monotonic=self.t.monotonic)

    def sent(self, path):
        return [c for c in self.stub.calls if c['path'] == path]


class LoginTest(Base):
    def test_the_first_call_logs_in_with_the_password_grant(self):
        self.z.installations()
        self.assertEqual(len(self.stub.token_calls), 1)
        form = self.stub.token_calls[0]
        self.assertEqual((form['grant_type'], form['username'], form['password']), ('password', USER, PASSWORD))
        self.assertEqual(form['type'], 'application/x-www-form-urlencoded')
        self.assertEqual(form['ua'], f'Zaptec-Portal-MCP/{__version__}')
        self.assertTrue(self.stub.calls[0]['auth'].startswith('Bearer '))
        self.assertEqual(self.stub.calls[0]['ua'], f'Zaptec-Portal-MCP/{__version__}')

    def test_the_token_is_kept_for_the_next_client(self):
        self.z.installations()
        self.new().chargers()
        self.assertEqual(len(self.stub.token_calls), 1)

    def test_the_token_file_is_private_and_holds_no_password(self):
        self.z.installations()
        path = os.path.join(self.cache, 'token.json')
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.cache).st_mode), 0o700)
        with open(path, encoding='utf-8') as fh:
            self.assertNotIn(PASSWORD, fh.read())

    def test_a_token_about_to_run_out_is_replaced(self):
        self.stub.token_ttl = 3600
        self.z.installations()
        self.t.pass_(3600 - 200)
        self.new().chargers()
        self.assertEqual(len(self.stub.token_calls), 2)

    def test_the_same_client_also_replaces_a_token_about_to_run_out(self):
        self.stub.token_ttl = 3600
        self.z.installations()
        self.t.pass_(3600 - 200)
        self.z.chargers()
        self.assertEqual(len(self.stub.token_calls), 2)

    def test_a_token_the_service_no_longer_knows_is_replaced_once(self):
        self.z.installations()
        self.stub.expire_tokens()
        self.assertEqual(len(self.z.chargers()['chargers']), 5)
        self.assertEqual(len(self.stub.token_calls), 2)

    def test_a_login_that_keeps_being_refused_is_not_repeated_for_ever(self):
        self.stub.fail = [(401,), (401,), (401,)]
        with self.assertRaisesRegex(ZaptecError, '401'):
            self.z.installations()
        self.assertEqual((len(self.stub.token_calls), len(self.stub.calls)), (2, 2))

    def test_a_wrong_password_is_said_in_the_services_words_without_the_password(self):
        with self.assertRaises(ZaptecError) as cm:
            self.new(password='wrong one').installations()
        self.assertIn('The provided credentials are invalid', str(cm.exception))
        self.assertNotIn('wrong one', str(cm.exception))
        self.assertEqual(len(self.stub.token_calls), 1)

    def test_a_password_the_service_says_back_is_blanked_in_every_spelling(self):
        pw = 'wr ong  "one"&<x>'
        for body in (json.dumps({'error': 'invalid_grant', 'error_description': f'no user with password {pw} (password={urllib.parse.quote_plus(pw)})'}),
                     '<html>bad form: ' + json.dumps({'password': pw}) + ' ' + urllib.parse.quote(pw) + ('.' * 400) + '</html>',
                     ('.' * 290) + pw, 'the service tidied it: ' + ' '.join(pw.split()), 'and broke it up:\n' + pw.replace(' ', '\n\t')):
            self.stub.token_fail = [(400, {}, body)]
            with self.assertRaises(ZaptecError) as cm:
                self.new(password=pw).installations()
            said = str(cm.exception)
            for spelling in (pw, ' '.join(pw.split()), urllib.parse.quote_plus(pw), urllib.parse.quote(pw), 'wr ong', '"one"', 'one%22', 'wr+ong'):
                self.assertNotIn(spelling, said, body[:40])

    def test_a_token_endpoint_that_says_slow_down_is_waited_for(self):
        self.stub.token_fail = [(429, {'Retry-After': '5'}, '')]
        self.z.installations()
        self.assertEqual(len(self.stub.token_calls), 2)
        self.assertGreaterEqual(sum(self.t.slept), 5.0)

    def test_a_token_endpoint_that_asks_for_a_long_wait_is_left_alone(self):
        self.stub.token_fail = [(429, {'Retry-After': '900'}, '')]
        with self.assertRaisesRegex(ZaptecError, '900'):
            self.z.installations()
        self.assertEqual(len(self.stub.token_calls), 1)
        self.assertLess(sum(self.t.slept), 1.0)

    def test_a_token_lifetime_that_is_no_sane_number_is_taken_as_an_hour(self):
        self.stub.tokens.add('tok-x')
        self.stub.token_fail = [(200, {}, json.dumps({'access_token': 'tok-x', 'expires_in': 10 ** 400}))]
        self.z.installations()
        with open(os.path.join(self.cache, 'token.json'), encoding='utf-8') as fh:
            self.assertAlmostEqual(json.load(fh)['expires'] - self.t.now.timestamp(), 3600.0, delta=1.0)

    def test_a_cache_folder_of_its_own_name_that_others_could_read_is_closed(self):
        folder = os.path.join(self.tmp.name, 'zaptec-portal')
        os.mkdir(folder)
        os.chmod(folder, 0o755)
        self.new(cache_dir=folder).installations()
        self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)

    def test_a_folder_with_another_name_is_left_as_it_is_and_the_files_are_private(self):
        folder = os.path.join(self.tmp.name, 'shared')
        os.mkdir(folder)
        os.chmod(folder, 0o755)
        self.new(cache_dir=folder).installations()
        self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o755)
        self.assertEqual({stat.S_IMODE(os.stat(os.path.join(folder, n)).st_mode) for n in os.listdir(folder)}, {0o600})

    def test_a_broken_login_service_is_reported_and_not_hammered(self):
        self.stub.token_fail = [(500, {}, json.dumps({'error': 'server_error', 'error_description': 'An error occurred while executing the token hook.'}))]
        with self.assertRaises(ZaptecError) as cm:
            self.z.installations()
        self.assertIn('500', str(cm.exception))
        self.assertIn('token hook', str(cm.exception))
        self.assertEqual(len(self.stub.token_calls), 1)

    def test_what_one_login_fetched_is_not_served_to_another(self):
        self.z.installations()
        with self.assertRaises(ZaptecError):
            self.new(user='someone@example.com', password='x').installations()
        self.assertEqual(len(self.stub.token_calls), 2)

    def test_forget_removes_the_token(self):
        self.z.installations()
        self.z.forget()
        self.assertFalse(os.path.exists(os.path.join(self.cache, 'token.json')))
        self.z.chargers()
        self.assertEqual(len(self.stub.token_calls), 2)


class TransportTest(Base):
    def test_too_many_requests_is_waited_out_longer_each_time(self):
        self.stub.fail = [(429, {'Retry-After': '1'}, ''), (429, {'Retry-After': '1'}, '')]
        self.assertEqual(len(self.z.installations()['installations']), 2)
        self.assertGreaterEqual(sum(self.t.slept), 3.0)

    def test_the_wait_the_service_asks_for_is_kept(self):
        self.stub.fail = [(429, {'Retry-After': '7'}, '')]
        self.z.installations()
        self.assertGreaterEqual(max(self.t.slept), 7.0)

    def test_a_long_wait_asked_for_is_not_sat_out_and_not_cut_short(self):
        self.stub.fail = [(429, {'Retry-After': '120'}, '')]
        with self.assertRaisesRegex(ZaptecError, '120'):
            self.z.installations()
        self.assertEqual(len(self.stub.calls), 1)
        self.assertLess(sum(self.t.slept), 1.0)

    def test_a_wait_given_as_a_date_is_kept(self):
        at = email.utils.format_datetime(self.t.now + datetime.timedelta(seconds=9), usegmt=True)
        self.stub.fail = [(429, {'Retry-After': at}, '')]
        self.assertEqual(len(self.z.installations()['installations']), 2)
        self.assertGreaterEqual(max(self.t.slept), 8.5)        # the date, less the moment that passed before it was read

    def test_a_wait_that_is_nonsense_is_a_second_and_grows(self):
        self.stub.fail = [(429, {'Retry-After': 'nan'}, ''), (429, {'Retry-After': '-5'}, ''), (429, {'Retry-After': 'inf'}, ''),
                          (429, {'Retry-After': 'Thursday'}, '')]
        self.assertEqual(len(self.z.installations()['installations']), 2)
        self.assertTrue(all(math.isfinite(s) and 0 <= s < 60 for s in self.t.slept), self.t.slept)
        self.assertGreaterEqual(sum(self.t.slept), 15.0)

    def test_an_answer_with_a_status_nobody_expects_is_not_quoted(self):
        self.stub.fail = [(206, {}, json.dumps({'pin': SECRET, 'data': [self.stub.site['chargers'][0]]}))]
        with self.assertRaises(ZaptecError) as cm:
            self.z.chargers()
        self.assertIn('206', str(cm.exception))
        self.assertNotIn(SECRET, str(cm.exception))

    def test_endless_too_many_requests_gives_up(self):
        self.stub.fail = [(429, {'Retry-After': '1'}, '')] * 20
        with self.assertRaisesRegex(ZaptecError, 'too many requests'):
            self.z.installations()
        self.assertLessEqual(len(self.stub.calls), 6)

    def test_a_gateway_error_on_a_read_is_tried_again(self):
        self.stub.fail = [(502, {}, '<html>Bad Gateway</html>'), (503, {}, '')]
        self.assertEqual(len(self.z.installations()['installations']), 2)

    def test_a_service_that_stays_down_is_reported(self):
        self.stub.fail = [(502, {}, '<html>Bad Gateway</html>')] * 20
        with self.assertRaisesRegex(ZaptecError, '502'):
            self.z.installations()
        self.assertLessEqual(len(self.stub.calls), 5)

    def test_requests_are_spaced(self):
        self.z.status('garage')
        requests = len(self.stub.calls) + len(self.stub.token_calls)
        self.assertGreater(requests, 5)
        self.assertGreaterEqual(sum(self.t.slept), (requests - 1) * client.MIN_GAP - 1e-6)

    def test_plain_http_is_refused_except_on_this_machine(self):
        with self.assertRaisesRegex(ZaptecError, 'http'):
            client.Config(url='http://api.example.com', user='u', password='p')
        client.Config(url='http://127.0.0.1:1', user='u', password='p')
        client.Config(url='http://api.example.com', user='u', password='p', allow_http=True)

    def test_an_answer_that_is_not_json_is_an_error(self):
        self.stub.fail = [(200, {}, '<html>maintenance</html>')]
        with self.assertRaises(ZaptecError):
            self.z.installations()

    def test_a_service_that_cannot_be_reached_is_an_error(self):
        self.stub.close()
        with self.assertRaises(ZaptecError):
            self.z.installations()

    def test_a_refusal_is_given_with_the_services_reason(self):
        self.stub.forbidden.add(uid(101))
        with self.assertRaises(ZaptecError) as cm:
            self.z.state('P01')
        self.assertIn('403', str(cm.exception))
        self.assertIn('Owner or service permissions are required', str(cm.exception))

    def test_a_redirect_is_not_followed(self):
        self.z.installations()
        self.stub.fail = [(302, {'Location': self.stub.url + '/api/installation'}, '')]
        with self.assertRaisesRegex(ZaptecError, '302'):
            self.z.chargers()
        self.assertEqual(len(self.sent('/api/installation')), 1)

    def test_pascal_case_answers_without_the_empty_fields_read_the_same(self):
        def everything(z):
            return without_reading_times([
                z.installations(), z.installation('garage', users=True), z.circuits('garage'), z.chargers(), z.state('P01', everything=True),
                z.status('garage'), z.sessions(month='2026-11', installation='garage', include_voided=True),
                z.usage(month='2026-11', installation='garage'), z.firmware('garage')])

        camel = everything(self.z)
        self.stub.pascal = True
        self.assertEqual(everything(self.new(cache_dir=os.path.join(self.tmp.name, 'other'))), camel)


class ListsTest(Base):
    def test_installations(self):
        out = self.z.installations()
        self.assertEqual(out['listed_at'], '2026-12-09T18:45:00+00:00')
        self.assertEqual(out['installations'][0], {
            'id': GARAGE, 'name': 'Brf Exempel garage', 'address': 'Exempelgatan 1, 123 45 Exempelstad', 'type': 'Pro', 'active': True,
            'time_zone': 'Europe/Stockholm', 'chargers': 4, 'max_current_a': 63.0, 'available_current_a': 50.0,
            'available_current_per_phase_a': [50.0, 50.0, 50.0], 'available_current_mode': 'Manual', 'authorization_required': True,
            'authentication': 'Native', 'network': 'TN_3_Phase', 'your_roles': ['User', 'Owner']})

    def test_with_one_installation_the_lists_are_dated_in_its_time(self):
        del self.stub.site['installations'][1]
        self.assertEqual(self.z.installations()['listed_at'], '2026-12-09T19:45:00+01:00')
        self.assertEqual(self.z.chargers()['listed_at'], '2026-12-09T19:45:00+01:00')

    def _everything(self):
        return [self.z.installations(), self.z.installation('garage', users=True), self.z.chargers(), self.z.circuits('garage'),
                self.z.state('P01', everything=True), self.z.status('garage'),
                self.z.sessions(month='2026-11', installation='garage', include_voided=True),
                self.z.usage(month='2026-11', installation='garage'), self.z.firmware('garage')]

    def test_nothing_secret_is_passed_on(self):
        self.assertNotIn(SECRET, json.dumps(self._everything()))

    def test_nothing_secret_is_kept_on_disk(self):
        self._everything()
        names = os.listdir(self.cache)
        self.assertGreater(len(names), 4)
        for name in names:
            path = os.path.join(self.cache, name)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600, name)
            with open(path, encoding='utf-8') as fh:
                self.assertNotIn(SECRET, fh.read(), name)

    def test_lists_are_fetched_once_an_hour(self):
        self.z.installations()
        self.new().installations()
        self.z.chargers()
        self.new().chargers('garage')
        self.assertEqual((len(self.sent('/api/installation')), len(self.sent('/api/chargers'))), (1, 1))
        self.t.pass_(3601)
        self.new().installations()
        self.assertEqual(len(self.sent('/api/installation')), 2)

    def test_long_lists_are_read_page_by_page(self):
        with mock.patch.object(client, 'LIST_PAGE', 2):
            out = self.z.chargers()
        self.assertEqual([c['name'] for c in out['chargers']], ['P01', 'P02', 'P03', 'P04', 'G01'])
        self.assertEqual([c['query']['PageIndex'] for c in self.sent('/api/chargers')], [['0'], ['1'], ['2']])
        self.assertEqual(self.sent('/api/chargers')[0]['query']['PageSize'], ['2'])

    def test_a_charger_row(self):
        self.assertEqual(self.z.chargers()['chargers'][0], {
            'id': uid(101), 'name': 'P01', 'device_id': 'ZPR000101', 'installation': 'Brf Exempel garage', 'installation_id': GARAGE,
            'circuit_id': uid(11), 'type': 'Smart', 'active': True, 'online': True, 'mode': 'charging', 'authorization_required': True,
            'your_roles': ['User', 'Owner']})

    def test_chargers_of_one_installation(self):
        self.assertEqual([c['name'] for c in self.z.chargers('gäst')['chargers']], ['G01'])

    def test_an_installation_by_id_or_part_of_its_name(self):
        for which in (GARAGE, 'Brf Exempel garage', 'BRF EXEMPEL GARAGE', 'garage'):
            self.assertEqual(self.z.installation(which)['name'], 'Brf Exempel garage', which)

    def test_a_name_that_fits_two_installations_is_refused(self):
        with self.assertRaisesRegex(ZaptecError, 'Brf Exempel garage.*Brf Exempel gästparkering'):
            self.z.installation('exempel')

    def test_an_unknown_installation_lists_the_ones_there_are(self):
        with self.assertRaisesRegex(ZaptecError, 'Brf Exempel garage.*Brf Exempel gästparkering'):
            self.z.installation('nowhere')

    def test_with_two_installations_one_has_to_be_named(self):
        with self.assertRaisesRegex(ZaptecError, 'which installation'):
            self.z.circuits()

    def test_a_single_installation_needs_no_name(self):
        self.stub.site['installations'].pop()
        self.assertEqual(self.z.circuits()['installation'], 'Brf Exempel garage')

    def test_installation_details(self):
        out = self.z.installation('garage')
        self.assertEqual((out['main_fuse_a'], out['load_balancing'], out['notes'], out['contact_email'], out['firmware_automatic_updates']),
                         (63.0, True, 'Elcentral i garaget', 'styrelsen@example.com', True))
        self.assertNotIn('users', out)
        self.assertNotIn('DetailLevel', self.stub.calls[-1]['query'])

    def test_installation_details_with_the_users_who_charged(self):
        out = self.z.installation('garage', users=True)
        self.assertEqual(out['users'], [{'id': ANNA, 'name': 'Anna Andersson', 'email': 'anna@example.com', 'cards': 2},
                                        {'id': BO, 'name': 'Bo Berg', 'email': 'bo@example.com', 'cards': 1}])
        self.assertEqual(self.stub.calls[-1]['query']['DetailLevel'], ['1'])

    def test_circuits(self):
        out = self.z.circuits('garage')
        self.assertEqual(out['installation'], 'Brf Exempel garage')
        self.assertEqual(out['circuits'][0], {
            'id': uid(11), 'name': 'Krets A', 'max_current_a': 32.0, 'active': True,
            'chargers': [{'id': uid(101), 'name': 'P01', 'device_id': 'ZPR000101', 'active': True, 'type': 'Smart'},
                         {'id': uid(102), 'name': 'P02', 'device_id': 'ZPR000102', 'active': True, 'type': 'Smart'}]})

    def test_a_charger_by_name_serial_or_id(self):
        for which in ('P01', 'p01', 'ZPR000101', uid(101)):
            self.assertEqual(self.z.state(which)['charger'], 'P01', which)

    def test_a_charger_added_since_the_list_was_read_is_found(self):
        self.z.chargers()
        self.t.pass_(1000)
        self.stub.site['chargers'].append(site_data.charger(105, 'P05', GARAGE, uid(12)))
        self.stub.site['states'][uid(105)] = site_data.observations(uid(105), {-2: '1', 710: '1'})
        self.assertEqual(self.z.state('P05')['charger'], 'P05')
        self.assertEqual(len(self.sent('/api/chargers')), 2)

    def test_an_unknown_charger_does_not_make_the_list_be_read_over_and_over(self):
        self.z.chargers()
        self.t.pass_(1000)
        for _ in range(3):
            with self.assertRaisesRegex(ZaptecError, 'P01, P02'):
                self.z.state('nope')
        self.assertEqual(len(self.sent('/api/chargers')), 2)

    def test_unknown_names_all_hour_long_read_the_list_a_few_times_at_most(self):
        self.z.chargers()
        for _ in range(30):
            self.t.pass_(120)
            with self.assertRaises(ZaptecError):
                self.z.state('nope')
        self.assertLessEqual(len(self.sent('/api/chargers')), 5)

    def test_a_list_longer_than_the_client_reads_is_an_error_and_not_a_silent_cut(self):
        with mock.patch.object(client, 'LIST_PAGE', 2), mock.patch.object(client, 'MAX_LIST_PAGES', 2):
            with self.assertRaisesRegex(ZaptecError, 'longer'):
                self.z.chargers()
        self.assertEqual(len(self.sent('/api/chargers')), 2)

    def test_a_list_that_does_not_say_how_many_pages_it_has_is_read_to_its_end(self):
        rows = self.stub.site['chargers']
        self.stub.fail = [(200, {}, json.dumps({'data': rows[:2]})), (200, {}, json.dumps({'data': rows[2:4]})),
                          (200, {}, json.dumps({'data': rows[4:]}))]
        with mock.patch.object(client, 'LIST_PAGE', 2):
            self.assertEqual(len(self.z.chargers()['chargers']), 5)

    def test_firmware(self):
        out = self.z.firmware('garage')
        self.assertEqual(out['chargers'][2], {'charger': 'P03', 'device_id': 'ZPR000103', 'online': False, 'version': '4.1.0',
                                              'available': '4.2.1', 'up_to_date': False})
        self.assertEqual(out['not_up_to_date'], ['P03'])
        self.assertEqual(out['versions'], {'4.2.1': 3, '4.1.0': 1})


class StateTest(Base):
    def test_the_state_of_a_charger_that_is_charging(self):
        self.assertEqual(self.z.state('P01'), {
            'charger': 'P01', 'device_id': 'ZPR000101', 'id': uid(101), 'installation': 'Brf Exempel garage',
            'read_at': '2026-12-09T19:45:00+01:00', 'newest_value_at': '2026-12-09T19:40:05+01:00',
            'summary': {'online': True, 'mode': 'charging', 'power_w': 7360, 'session_kwh': 12.345, 'current_a': [10.7, 10.6, 10.7],
                        'voltage_v': [230.1, 229.8, 231.0], 'allocated_current_a': 16, 'phases_set': 'TN phase 1/2/3',
                        'final_stop': False, 'enabled': True, 'session_id': LIVE, 'user_id': ANNA, 'signal': -72, 'network': 'LTE',
                        'temperature_c': 31.5, 'firmware': '4.2.1', 'firmware_since': '2026-12-09T19:40:05+01:00'}})

    def test_every_observation_on_request_except_card_and_sim_identities(self):
        out = self.z.state('P01', everything=True)
        ids = [o['id'] for o in out['observations']]
        self.assertEqual(out['observations'][0], {'id': -2, 'name': 'IsOnline', 'value': '1', 'at': '2026-12-09T19:40:05+01:00'})
        self.assertIn(513, ids)
        for hidden in (-100, 750, 962):
            self.assertNotIn(hidden, ids)

    def test_signed_records_routing_ids_logs_and_identities_are_never_passed_on_or_kept(self):
        never = [-100, 156, 157, 158, 159, 554, 723, 724, 750, 801, 807, 830, 850, 861, 862, 863, 864, 867, 950, 951, 952, 953,
                 960, 961, 962, 963, 1140]
        rows = self.stub.site['states'][uid(101)]
        rows[:] = [r for r in rows if r['stateId'] not in never]
        kept = len(rows)
        rows += [{'chargerId': uid(101), 'stateId': n, 'stateName': None, 'timestamp': '2026-12-09T18:40:05Z', 'valueAsString': SECRET} for n in never]
        out = self.z.state('P01', everything=True)
        self.assertEqual(len(out['observations']), kept)
        self.assertNotIn(SECRET, json.dumps(out))
        self.z.status('garage')
        for name in os.listdir(self.cache):
            with open(os.path.join(self.cache, name), encoding='utf-8') as fh:
                self.assertNotIn(SECRET, fh.read(), name)

    def test_an_observation_the_client_does_not_know_is_judged_by_its_name(self):
        rows = self.stub.site['states'][uid(101)]
        names = ['LteImsiNew', 'MacBluetooth', 'OcppNativePassword', 'SignedSessionV2', 'RoutingKey', 'ChargeCardSeen',
                 'AuthorizationCacheV2', 'SecurityLogV2', 'PlcNmk', 'ApiSecret', 'AccessToken', 'OcppAuthorizationKeyNew', 'PinCodeV2']
        for n, name in enumerate(names):
            rows.append({'chargerId': uid(101), 'stateId': 99000 + n, 'stateName': name, 'timestamp': '2026-12-09T18:40:05Z', 'valueAsString': SECRET})
        rows.append({'chargerId': uid(101), 'stateId': 99100, 'stateName': 'SomethingHarmless', 'timestamp': '2026-12-09T18:40:05Z', 'valueAsString': 'fine'})
        out = self.z.state('P01', everything=True)
        self.assertNotIn(SECRET, json.dumps(out))
        self.assertIn(99100, [o['id'] for o in out['observations']])

    def test_card_and_sim_identities_are_left_out_by_their_number_when_the_service_gives_no_names(self):
        for o in self.stub.site['states'][uid(101)]:
            o['stateName'] = None
        out = self.z.state('P01', everything=True)
        self.assertNotIn(SECRET, json.dumps(out))
        self.assertEqual(len(out['observations']), len(self.stub.site['states'][uid(101)]) - 3)

    def test_all_three_phases_on_an_it_network_have_a_name(self):
        for o in self.stub.site['states'][uid(101)]:
            if o['stateId'] == 519:
                o['valueAsString'] = '9'
        self.assertEqual(self.z.state('P01')['summary']['phases_set'], 'IT phase 1/2/3')

    def test_no_phase_set_is_said_in_words(self):
        for o in self.stub.site['states'][uid(102)]:
            if o['stateId'] == 519:
                o['valueAsString'] = '0'
        self.assertEqual(self.z.state('P02')['summary'].get('phases_set', 'none'), 'none')
        self.stub.site['states'][uid(102)].append({'chargerId': uid(102), 'stateId': 519, 'stateName': None, 'timestamp': '2026-12-09T18:40:05Z', 'valueAsString': '0'})
        self.t.pass_(100)
        self.assertEqual(self.z.state('P02')['summary']['phases_set'], 'none')

    def test_state_is_read_at_most_once_a_minute(self):
        self.z.state('P01')
        self.new().state('P01', everything=True)
        self.assertEqual(len(self.sent(f'/api/chargers/{uid(101)}/state')), 1)
        self.t.pass_(61)
        self.z.state('P01')
        self.assertEqual(len(self.sent(f'/api/chargers/{uid(101)}/state')), 2)

    def test_observations_come_without_names_and_get_the_one_of_zaptecs_table(self):
        self.assertEqual({o['stateName'] for o in self.stub.site['states'][uid(101)]}, {None})      # as the live service sends them
        out = self.z.state('P01', everything=True)
        self.assertEqual(out['summary']['mode'], 'charging')
        self.assertEqual([o['id'] for o in out['observations'] if 'name' not in o], [])
        self.assertEqual(next(o for o in out['observations'] if o['id'] == 513)['name'], 'TotalChargePower')

    def test_a_name_the_service_does_send_is_taken(self):
        next(o for o in self.stub.site['states'][uid(101)] if o['stateId'] == 513)['stateName'] = 'Renamed'
        out = self.z.state('P01', everything=True)
        self.assertEqual(next(o for o in out['observations'] if o['id'] == 513)['name'], 'Renamed')

    def test_a_number_means_what_it_means_on_that_kind_of_device(self):
        at = '2026-12-09T18:40:05Z'
        self.stub.site['states'][uid(101)] += [{'chargerId': uid(101), 'stateId': n, 'stateName': None, 'timestamp': at, 'valueAsString': '1'}
                                               for n in (205, 547, 99999)]
        names = {o['id']: o.get('name') for o in self.z.state('P01', everything=True)['observations']}
        self.assertEqual((names[205], names[547], names[99999]), ('TemperaturePowerBoard', None, None))
        self.stub.site['chargers'][0]['deviceType'] = 4
        self.stub.site['states'][uid(101)].append({'chargerId': uid(101), 'stateId': 864, 'stateName': None, 'timestamp': at, 'valueAsString': SECRET})
        again = self.new(cache_dir=os.path.join(self.tmp.name, 'other'))
        out = again.state('P01', everything=True)
        names = {o['id']: o.get('name') for o in out['observations']}
        self.assertEqual((names[205], names[547]), ('TemperatureEMeterPhase3', 'StandAloneCurrent'))
        self.assertNotIn(SECRET, json.dumps(out))

    def test_status_of_an_installation(self):
        out = self.z.status('garage')
        self.assertEqual(out['installation'], 'Brf Exempel garage')
        self.assertEqual(out['counts'], {'charging': 1, 'connected': 1, 'free': 1, 'offline': 1})
        self.assertEqual([(c['charger'], c['mode']) for c in out['chargers']],
                         [('P01', 'charging'), ('P02', 'disconnected'), ('P03', 'offline'), ('P04', 'connected, finished')])
        self.assertEqual(out['chargers'][0], {'charger': 'P01', 'mode': 'charging', 'power_w': 7360, 'session_kwh': 12.345,
                                              'current_a': [10.7, 10.6, 10.7], 'value_at': '2026-12-09T19:40:05+01:00'})
        self.assertEqual(out['chargers'][2], {'charger': 'P03', 'mode': 'offline', 'value_at': '2026-12-01T04:00:00+01:00'})
        self.assertEqual(sum(1 for c in self.stub.calls if c['path'].endswith('/state')), 4)

    def test_status_goes_on_past_a_charger_it_may_not_read(self):
        self.stub.forbidden.add(uid(102))
        out = self.z.status('garage')
        self.assertIn('403', out['chargers'][1]['error'])
        self.assertEqual(out['counts'], {'charging': 1, 'connected': 1, 'free': 0, 'offline': 1, 'not read': 1})


class SessionsTest(Base):
    def month(self, **more):
        return self.z.sessions(month='2026-11', installation='garage', **more)

    def test_a_month_is_the_local_month_of_the_installation(self):
        out = self.month()
        query = self.sent('/api/sessions/archived')[0]['query']
        self.assertEqual((query['From'], query['To'], query['InstallationId']), (['2026-10-31T23:00:00Z'], ['2026-11-30T23:00:00Z'], [GARAGE]))
        self.assertNotIn('ChargerId', query)
        self.assertEqual([s['id'] for s in out['sessions']], [uid(n) for n in (502, 503, 505, 506, 507, 508)])
        self.assertEqual(out['totals'], {'sessions': 6, 'kwh': 72.0})
        self.assertEqual(out['voided'], 1)
        self.assertEqual((out['installation'], out['from'], out['to'], out['time_zone'], out['complete']),
                         ('Brf Exempel garage', '2026-11-01T00:00:00+01:00', '2026-12-01T00:00:00+01:00', 'Europe/Stockholm', True))

    def test_the_time_zone_comes_from_the_details_when_the_list_has_none(self):
        self.stub.list_without_zone = True
        out = self.month()
        self.assertEqual(self.sent('/api/sessions/archived')[0]['query']['From'], ['2026-10-31T23:00:00Z'])
        self.assertEqual(out['time_zone'], 'Europe/Stockholm')
        self.new().sessions(month='2026-10', installation='garage')
        self.assertEqual(len(self.sent(f'/api/installation/{GARAGE}')), 1)

    def test_a_set_time_zone_wins(self):
        z = self.new(tz_name='Europe/Helsinki')
        self.assertEqual(z.sessions(month='2026-11', installation='garage')['time_zone'], 'Europe/Helsinki')
        self.assertEqual(self.sent('/api/sessions/archived')[0]['query']['From'], ['2026-10-31T22:00:00Z'])

    def test_a_session_row(self):
        rows = {s['id']: s for s in self.month()['sessions']}
        self.assertEqual(rows[uid(503)], {
            'id': uid(503), 'charger': 'P02', 'device_id': 'ZPR000102', 'user': 'Bo Berg', 'email': 'bo@example.com', 'card': 'Bo bil',
            'start': '2026-11-03T18:05:12+01:00', 'end': '2026-11-04T06:35:12+01:00', 'hours': 12.5, 'kwh': 30.25})
        self.assertEqual(rows[uid(507)]['flags'], ['offline', 'clock not reliable'])
        self.assertEqual(rows[uid(506)], {'id': uid(506), 'charger': 'P04', 'device_id': 'ZPR000104', 'start': '2026-11-12T09:00:00+01:00',
                                          'end': '2026-11-12T09:01:00+01:00', 'hours': 0.02, 'kwh': 0.0, 'flags': ['aborted']})

    def test_voided_sessions_are_shown_on_request_and_never_counted(self):
        out = self.month(include_voided=True)
        row = next(s for s in out['sessions'] if s['id'] == uid(504))
        self.assertEqual(row['flags'], ['voided', f'replaced by {uid(505)}'])
        self.assertEqual((out['totals'], out['voided']), ({'sessions': 6, 'kwh': 72.0}, 1))

    def test_voided_alone_and_replaced_alone_both_stay_out_of_the_totals(self):
        row = next(s for s in self.stub.site['sessions'] if s['id'] == uid(504))
        for voided, replaced in ((True, None), (False, uid(505))):
            row['voided'], row['replacedBySessionId'] = voided, replaced
            out = self.month(include_voided=True)
            self.assertEqual((out['totals'], out['voided']), ({'sessions': 6, 'kwh': 72.0}, 1), (voided, replaced))
            self.assertEqual(len(out['sessions']), 7)
            self.assertEqual(len(self.month()['sessions']), 6)

    def test_a_cursor_that_comes_again_ends_the_reading(self):
        self.z.installations()
        self.stub.fail = [(200, {}, json.dumps({'sessions': [None], 'cursor': 'c', 'hasMore': True}))] * 50
        out = self.month()
        self.assertFalse(out['complete'])
        self.assertLessEqual(len(self.sent('/api/sessions/archived')), 2)

    def test_pages_that_never_end_are_read_up_to_a_bound(self):
        self.z.installations()
        self.stub.fail = [(200, {}, json.dumps({'sessions': [None], 'cursor': f'c{n}', 'hasMore': True})) for n in range(50)]
        with mock.patch.object(client, 'MAX_SESSION_PAGES', 5):
            out = self.month()
        self.assertFalse(out['complete'])
        self.assertEqual(len(self.sent('/api/sessions/archived')), 5)

    def test_a_session_sent_twice_is_counted_once(self):
        self.z.installations()
        row = self.stub.site['sessions'][2]
        self.stub.fail = [(200, {}, json.dumps({'sessions': [row], 'cursor': 'a', 'hasMore': True})),
                          (200, {}, json.dumps({'sessions': [row, row], 'cursor': 'b', 'hasMore': False}))]
        out = self.month()
        self.assertEqual((out['totals'], len(out['sessions']), out['complete']), ({'sessions': 1, 'kwh': row['energy']}, 1, True))

    def test_all_pages_are_read(self):
        with mock.patch.object(client, 'SESSION_PAGE', 2):
            out = self.month()
        self.assertEqual(out['totals']['sessions'], 6)
        sent = self.sent('/api/sessions/archived')
        self.assertEqual([c['query'].get('Cursor') for c in sent], [None, ['c2'], ['c4'], ['c6']])
        self.assertEqual(sent[0]['query']['PageSize'], ['2'])

    def test_limit_bounds_the_rows_and_not_the_totals(self):
        out = self.month(limit=2)
        self.assertEqual(([s['id'] for s in out['sessions']], out['not_shown']), ([uid(502), uid(503)], 4))
        self.assertEqual(out['totals'], {'sessions': 6, 'kwh': 72.0})

    def test_more_sessions_than_the_client_reads_is_said(self):
        with mock.patch.object(client, 'SESSION_PAGE', 2), mock.patch.object(client, 'MAX_SESSIONS', 4):
            out = self.month()
        self.assertFalse(out['complete'])
        self.assertEqual(len(self.sent('/api/sessions/archived')), 2)

    def test_sessions_of_one_charger(self):
        out = self.z.sessions(month='2026-11', charger='P04')
        query = self.sent('/api/sessions/archived')[0]['query']
        self.assertEqual(query['ChargerId'], [uid(104)])
        self.assertNotIn('InstallationId', query)
        self.assertEqual(([s['id'] for s in out['sessions']], out['charger']), ([uid(506), uid(508)], 'P04'))

    def test_since_and_until_are_local_days(self):
        out = self.z.sessions(since='2026-11-10', until='2026-11-13', installation='garage')
        query = self.sent('/api/sessions/archived')[0]['query']
        self.assertEqual((query['From'], query['To']), (['2026-11-09T23:00:00Z'], ['2026-11-12T23:00:00Z']))
        self.assertEqual([s['id'] for s in out['sessions']], [uid(505), uid(506)])

    def test_times_with_an_offset_are_taken_as_they_are(self):
        self.z.sessions(since='2026-11-10T00:00:00Z', until='2026-11-10T20:00:01+01:00', installation='garage')
        query = self.sent('/api/sessions/archived')[0]['query']
        self.assertEqual((query['From'], query['To']), (['2026-11-10T00:00:00Z'], ['2026-11-10T19:00:01Z']))

    def test_a_range_is_needed_and_has_to_run_forward(self):
        for bad in ({}, {'since': '2026-11-10'}, {'since': '2026-11-10', 'until': '2026-11-10'}, {'month': '2026-13'},
                    {'month': '2026-11', 'since': '2026-11-02'}, {'since': 'yesterday', 'until': '2026-11-10'}):
            with self.assertRaises(ZaptecError, msg=bad):
                self.z.sessions(installation='garage', **bad)
        self.assertEqual(self.sent('/api/sessions/archived'), [])

    def test_times_without_a_zone_are_read_as_utc(self):
        with_zone = self.month()
        self.stub.naive_times = True
        self.assertEqual(self.month(), with_zone)

    def test_an_installation_or_a_charger_and_not_both(self):
        with self.assertRaises(ZaptecError):
            self.z.sessions(month='2026-11', installation='garage', charger='P01')

    def test_with_two_installations_one_has_to_be_named(self):
        with self.assertRaisesRegex(ZaptecError, 'which installation'):
            self.z.sessions(month='2026-11')

    def test_limit_is_a_whole_number(self):
        for bad in (0, -1, 2.5, True, '10'):
            with self.assertRaises(ZaptecError, msg=bad):
                self.month(limit=bad)


class UsageTest(Base):
    def test_usage_per_user(self):
        out = self.z.usage(month='2026-11', installation='garage')
        call = self.stub.calls[-1]
        self.assertEqual((call['method'], call['path'], call['type']), ('POST', '/api/chargehistory/installationreport', 'application/json'))
        self.assertEqual(call['body'], {'fromDate': '2026-10-31T23:00:00Z', 'endDate': '2026-11-30T23:00:00Z', 'installationId': GARAGE,
                                        'groupBy': 0, 'reportFormat': 0})
        self.assertEqual(out['rows'], [{'group': 'Anna Andersson', 'email': 'anna@example.com', 'sessions': 2, 'kwh': 21.0},
                                       {'group': 'Bo Berg', 'email': 'bo@example.com', 'sessions': 2, 'kwh': 44.25},
                                       {'group': 'Unknown', 'sessions': 1, 'kwh': 0.0},
                                       {'group': 'Cilla Cederström', 'email': 'cilla@example.com', 'sessions': 1, 'kwh': 6.75}])
        self.assertEqual(out['totals'], {'sessions': 6, 'kwh': 72.0})
        self.assertEqual((out['installation'], out['grouped_by'], out['from'], out['to'], out['time_zone']),
                         ('Brf Exempel garage', 'user', '2026-11-01T00:00:00+01:00', '2026-12-01T00:00:00+01:00', 'Europe/Stockholm'))

    def test_usage_per_charger_and_per_card(self):
        self.assertEqual([r['group'] for r in self.z.usage(month='2026-11', installation='garage', by='charger')['rows']],
                         ['P01', 'P02', 'P04', 'P03'])
        self.assertEqual(self.stub.calls[-1]['body']['groupBy'], 1)
        self.assertEqual([r['group'] for r in self.z.usage(month='2026-11', installation='garage', by='card')['rows']],
                         ['Tagg 1', 'Bo bil', 'Unknown'])
        self.assertEqual(self.stub.calls[-1]['body']['groupBy'], 2)

    def test_usage_between_two_days(self):
        self.z.usage(since='2026-11-10', until='2026-11-13T12:00:00+01:00', installation='garage')
        body = self.stub.calls[-1]['body']
        self.assertEqual((body['fromDate'], body['endDate']), ('2026-11-09T23:00:00Z', '2026-11-13T11:00:00Z'))

    def test_an_unknown_grouping_is_refused(self):
        with self.assertRaisesRegex(ZaptecError, 'user, charger, card'):
            self.z.usage(month='2026-11', installation='garage', by='week')


class TimeRangeTest(unittest.TestCase):
    ZONE = zoneinfo.ZoneInfo('Europe/Stockholm')

    def wire(self, month=None, since=None, until=None):
        start, end = client.time_range(month, since, until, self.ZONE)
        return client._wire(start), client._wire(end)

    def test_december_runs_into_january(self):
        self.assertEqual(self.wire('2026-12'), ('2026-11-30T23:00:00Z', '2026-12-31T23:00:00Z'))

    def test_the_months_the_clocks_change_in(self):
        self.assertEqual(self.wire('2026-03'), ('2026-02-28T23:00:00Z', '2026-03-31T22:00:00Z'))
        self.assertEqual(self.wire('2026-10'), ('2026-09-30T22:00:00Z', '2026-10-31T23:00:00Z'))

    def test_a_range_that_runs_backwards_in_real_time_is_refused(self):
        with self.assertRaisesRegex(ZaptecError, 'later'):       # 02:30 does not exist that night; as moments these run backwards
            self.wire(since='2026-03-29T02:30', until='2026-03-29T03:10')

    def test_years_no_charger_has_seen_are_refused(self):
        for bad in ({'month': '0001-01'}, {'month': '9999-12'}, {'since': '0001-01-01', 'until': '2026-01-01'},
                    {'since': '2026-01-01', 'until': '9999-12-31T23:59:59+14:00'}):
            with self.assertRaises(ZaptecError, msg=bad):
                self.wire(**bad)


class HostileTest(Base):
    """Answers no honest service gives. Whatever comes, a public method gives a result or a ZaptecError."""

    def page(self, rows):
        return (200, {}, json.dumps({'pages': 1, 'totalCount': len(rows), 'data': rows}))

    def test_list_rows_without_a_usable_id_are_left_out(self):
        good = self.stub.site['installations'][0]
        self.stub.fail = [self.page([{**good, 'id': None}, {**good, 'id': []}, {**good, 'id': '../../etc/passwd'}, 'text', None, good])]
        self.assertEqual([r['id'] for r in self.z.installations()['installations']], [GARAGE])
        good = self.stub.site['chargers'][0]
        self.stub.fail = [self.page([{**good, 'id': None}, {**good, 'id': {'a': 1}}, {**good, 'id': uid(101) + '/../x'}, 7, good])]
        self.assertEqual([r['id'] for r in self.z.chargers()['chargers']], [uid(101)])
        self.assertEqual(self.z.state('P01')['charger'], 'P01')
        self.assertEqual(self.z.status()['counts']['charging'], 1)

    def test_fields_of_the_wrong_kind_do_not_break_a_row(self):
        good = self.stub.site['installations'][0]
        self.stub.fail = [self.page([{**good, 'zipCode': 12345, 'address': ['x'], 'city': None, 'currentUserRoles': 'Owner, User',
                                      'installationType': 'Pro', 'timeZoneIanaName': 7, 'availableCurrentPhase1': 'a lot'}])]
        row = self.z.installations()['installations'][0]
        self.assertEqual((row['address'], row['your_roles'], row['type']), ('12345', ['Owner', 'User'], 'Pro'))
        self.assertEqual(self.z.sessions(month='2026-11')['time_zone'], 'Europe/Stockholm')     # asked from the details instead

    def test_times_and_numbers_out_of_range_do_not_break_a_state(self):
        self.z.installations()
        self.z.chargers()
        rows = [{'chargerId': uid(101), 'stateId': 513, 'stateName': 'TotalChargePower', 'timestamp': '9999-12-31T23:59:59Z', 'valueAsString': '9' * 5000},
                {'chargerId': uid(101), 'stateId': 553, 'timestamp': '0001-01-01T00:00:00', 'valueAsString': '1e999'},
                {'chargerId': uid(101), 'stateId': 507, 'timestamp': '2026-12-09T18:40:05Z', 'valueAsString': 'NaN'},
                {'chargerId': uid(101), 'stateId': 710, 'timestamp': 17, 'valueAsString': 3}, {'stateId': 'x'}, {'stateId': 10 ** 30}, None, 7]
        for zone in ('', 'Europe/London', 'Pacific/Kiritimati'):
            self.stub.fail = [(200, {}, json.dumps(rows))]
            self.t.pass_(100)
            out = self.new(tz_name=zone).state('P01', everything=True)
            self.assertNotIn('power_w', out['summary'])
            self.assertLess(len(json.dumps(out, allow_nan=False)), 3000)

    def test_sessions_with_broken_times_and_numbers_are_still_listed(self):
        self.z.installations()
        row = self.stub.site['sessions'][2]
        rows = [{**row, 'id': uid(801), 'energy': 10 ** 400}, {**row, 'id': uid(802), 'energy': '9' * 4000},
                {**row, 'id': uid(803), 'startDateTime': '0001-01-01T00:00:00', 'endDateTime': '9999-12-31T23:59:59Z'},
                {**row, 'id': uid(804), 'authorizedUser': 'x', 'energy': float('inf')}, {**row, 'id': uid(805), 'energy': float('nan')},
                {**row, 'id': uid(806), 'startDateTime': None, 'endDateTime': 5, 'energy': None}, {**row, 'id': uid(807)}, None, 'x']
        self.stub.fail = [(200, {}, json.dumps({'sessions': rows, 'cursor': None, 'hasMore': False}))]
        out = self.z.sessions(month='2026-11', installation='garage')
        self.assertEqual(json.loads(json.dumps(out, allow_nan=False))['totals'], {'sessions': 7, 'kwh': 2 * row['energy']})
        self.assertEqual(len(out['sessions']), 7)

    def test_a_usage_report_with_broken_numbers(self):
        self.z.installations()
        self.stub.fail = [(200, {}, json.dumps({'installationName': 5, 'totalUserChargerReportModel': [
            {'groupAsString': 'A', 'totalChargeSessionCount': 10 ** 400, 'totalChargeSessionEnergy': 10 ** 400},
            {'groupAsString': 'B', 'totalChargeSessionCount': 2.5, 'totalChargeSessionEnergy': '12,5', 'userDetails': []},
            {'groupAsString': 'C', 'totalChargeSessionCount': float('nan'), 'totalChargeSessionEnergy': float('inf')}, None, 'x']}))]
        out = self.z.usage(month='2026-11', installation='garage')
        self.assertEqual(json.loads(json.dumps(out, allow_nan=False))['totals'], {'sessions': 2.5, 'kwh': 12.5})

    def test_numbers_that_are_not_numbers_never_reach_an_answer(self):
        good = self.stub.site['installations'][0]
        self.stub.fail = [self.page([{**good, 'maxCurrent': float('nan'), 'availableCurrent': float('inf'), 'availableCurrentPhase1': float('-inf')}])]
        json.dumps(self.z.installations(), allow_nan=False)

    def test_text_that_is_not_valid_unicode_is_passed_on_readable_and_kept(self):
        good = self.stub.site['chargers'][0]
        self.stub.fail = [self.page([{**good, 'name': 'P01\ud800', 'deviceId': '\udfff'}])]
        out = self.z.chargers()
        json.dumps(out, ensure_ascii=False).encode('utf-8')
        self.assertTrue(out['chargers'][0]['name'].startswith('P01'))
        self.assertIn('chargers.json', os.listdir(self.cache))

    def test_json_nested_deeper_than_can_be_read_is_an_error(self):
        self.stub.fail = [(200, {}, '[' * 100000 + ']' * 100000)]
        with self.assertRaises(ZaptecError):
            self.z.installations()

    def test_a_fault_while_reading_an_answer_is_an_error_and_says_where(self):
        with mock.patch.object(client, '_charger_row', side_effect=KeyError(SECRET)):
            with self.assertRaisesRegex(ZaptecError, r'KeyError at client\.py:\d+') as cm:
                self.z.chargers()
        self.assertNotIn(SECRET, str(cm.exception))

    def test_one_charger_that_cannot_be_read_does_not_take_the_status_with_it(self):
        self.z.chargers()
        real = client._observations
        with mock.patch.object(client, '_observations', side_effect=lambda rows, kind: 1 / 0 if any(r.get('chargerid') == uid(102) for r in rows) else real(rows, kind)):
            out = self.z.status('garage')
        self.assertEqual(out['counts'].get('not read'), 1)
        self.assertEqual(len(out['chargers']), 4)


class RestartTest(Base):
    def setUp(self):
        super().setUp()
        self.w = self.new(writes=True, verify=0)

    def lines(self):
        with open(self.log, encoding='utf-8') as fh:
            return [json.loads(line) for line in fh]

    def commands_sent(self):
        return [c for c in self.stub.calls if '/sendCommand/' in c['path']]

    def mode(self, cid, value):
        next(o for o in self.stub.site['states'][cid] if o['stateId'] == 710)['valueAsString'] = value

    def uptime(self, cid, value, at='2026-12-09T08:00:00Z'):
        self.stub.site['states'][cid].append({'chargerId': cid, 'stateId': 820, 'stateName': None, 'valueAsString': value, 'timestamp': at})

    def test_a_change_takes_the_name_of_the_charger_in_full(self):
        self.assertEqual(self.w.state('02')['charger'], 'P02')
        with self.assertRaisesRegex(ZaptecError, 'no charger'):
            self.w.prepare_restart('02')
        self.assertEqual(self.w.prepare_restart('zpr000102')['charger'], 'P02')

    def test_a_preview_sends_nothing_and_says_what_a_restart_would_interrupt(self):
        plan = self.w.prepare_restart('P01')
        self.assertEqual((plan['command'], plan['charger'], plan['device_id'], plan['id']), ('restart', 'P01', 'ZPR000101', uid(101)))
        self.assertEqual((plan['now']['mode'], plan['now']['online'], plan['writes']), ('charging', True, 'on'))
        self.assertRegex(' '.join(plan['notes']), 'interrupt')
        self.assertEqual(self.commands_sent(), [])
        self.assertFalse(os.path.exists(self.log))

    def test_a_preview_reads_the_state_anew(self):
        self.w.state('P02')
        self.mode(uid(102), '3')
        self.assertEqual(self.w.prepare_restart('P02')['now']['mode'], 'charging')

    def test_a_charger_zaptec_has_as_offline_is_said_so(self):
        self.assertRegex(' '.join(self.w.prepare_restart('P03')['notes']), 'offline')

    def test_nothing_is_sent_while_changes_are_switched_off(self):
        plan = self.z.prepare_restart('P02')
        self.assertRegex(plan['writes'], '^off')
        with self.assertRaisesRegex(ZaptecError, 'ZAPTEC_WRITES=1'):
            self.z.restart(plan)
        self.assertEqual(self.commands_sent(), [])
        self.assertFalse(os.path.exists(self.log))

    def test_a_restart_goes_out_once_without_a_body_and_is_logged_before_and_after(self):
        out = self.w.restart(self.w.prepare_restart('P02'))
        self.assertEqual([(c['method'], c['path'], c['body']) for c in self.commands_sent()],
                         [('POST', f'/api/chargers/{uid(102)}/sendCommand/102', None)])
        self.assertEqual(self.stub.commands, [(uid(102), 102)])
        self.assertEqual((out['state'], out['charger'], out['command']), ('accepted', 'P02', 'restart'))
        self.assertRegex(out['sent_at'], r'^2026-12-09T19:45:0\d\+01:00$')
        self.assertEqual([(e['state'], e['event'], e['charger'], e['charger_id']) for e in self.lines()],
                         [('sending', 'restart', 'P02', uid(102)), ('accepted', 'restart', 'P02', uid(102))])
        self.assertEqual(len({e['id'] for e in self.lines()}), 1)
        self.assertEqual(stat.S_IMODE(os.stat(self.log).st_mode), 0o600)
        with open(self.log, encoding='utf-8') as fh:
            text = fh.read()
        self.assertNotIn(PASSWORD, text)
        self.assertNotIn(self.commands_sent()[0]['auth'][7:], text)

    def test_the_line_is_in_the_log_before_anything_leaves(self):
        plan = self.w.prepare_restart('P02')
        real, seen = self.w._exchange, []

        def spy(method, path, *args, **kwargs):
            if 'sendCommand' in path:
                seen.append([e['state'] for e in self.lines()])
            return real(method, path, *args, **kwargs)

        with mock.patch.object(self.w, '_exchange', side_effect=spy):
            self.w.restart(plan)
        self.assertEqual(seen, [['sending']])

    def test_without_a_log_nothing_is_sent(self):
        blocked = os.path.join(self.tmp.name, 'a-file')
        open(blocked, 'w').close()
        for log in (os.path.join(blocked, 'writes.jsonl'), '/dev/null', self.tmp.name):
            with self.subTest(log=log):
                w = self.new(writes=True, verify=0, log=log)
                with self.assertRaisesRegex(ZaptecError, 'nothing is sent'):
                    w.restart(w.prepare_restart('P02'))
        self.assertEqual(self.commands_sent(), [])

    def test_an_answer_that_never_arrives_is_unknown_and_is_not_sent_again(self):
        self.stub.command_answers = ['drop']
        plan = self.w.prepare_restart('P02')
        with self.assertRaisesRegex(client.ZaptecUnconfirmed, 'may or may not'):
            self.w.restart(plan)
        self.assertEqual(len(self.commands_sent()), 1)
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'unknown'])

    def test_a_fault_of_the_service_is_unknown_and_is_not_tried_again(self):
        for status in (500, 502, 503, 504, 206, 302, 408):
            with self.subTest(status=status):
                self.stub.command_answers = [(status, {'Location': '/elsewhere'} if status == 302 else {}, 'Bad Gateway')]
                before = len(self.commands_sent())
                with self.assertRaises(client.ZaptecUnconfirmed):
                    self.w.restart(self.w.prepare_restart('P02'))
                self.assertEqual(len(self.commands_sent()), before + 1)
                self.assertEqual(self.lines()[-1]['state'], 'unknown')
        self.assertEqual([s for s in self.t.slept if s > 0.5], [])

    def test_what_the_charger_or_the_service_refuses_is_refused_and_not_unknown(self):
        cases = [((500, {}, '{"Code": 528, "Details": "The device rejected the command"}'), 'refused'),
                 ((528, {}, '{"Code": 528, "Details": "The device rejected the command"}'), 'refused'), ((403, {}, '{"title": "Forbidden"}'), '403'),
                 ((401, {}, ''), 'token'), ((429, {'Retry-After': '30'}, ''), 'too many'), ((404, {}, ''), '404'), ((400, {}, ''), '400')]
        for answer, word in cases:
            with self.subTest(answer=answer[0]):
                self.stub.command_answers = [answer]
                before = len(self.commands_sent())
                with self.assertRaisesRegex(ZaptecError, word) as caught:
                    self.w.restart(self.w.prepare_restart('P02'))
                self.assertNotIsInstance(caught.exception, client.ZaptecUnconfirmed)
                self.assertEqual(len(self.commands_sent()), before + 1)
                self.assertEqual(self.lines()[-1]['state'], 'refused')
                logins = len(self.stub.token_calls)
                self.w.prepare_restart('P02')
                self.assertEqual(len(self.stub.token_calls) - logins, 1 if answer[0] == 401 else 0)     # a token that was turned down is dropped
        self.assertEqual(self.stub.commands, [])
        self.assertEqual([s for s in self.t.slept if s > 0.5], [])       # a 429 is not waited out for a change

    def test_an_answer_that_cannot_be_read_is_unknown_and_never_an_ordinary_error(self):
        for answer in ((400, {}, 'no'), (200, {}, ''), (500, {}, '{"Code": 528}')):
            with self.subTest(answer=answer[0]):
                self.stub.command_answers = [answer] if answer[0] != 200 else []
                before = len(self.commands_sent())
                with mock.patch.object(client, '_command_outcome', side_effect=TypeError('broken')), self.assertRaises(client.ZaptecUnconfirmed):
                    self.w.restart(self.w.prepare_restart('P04'))
                self.assertEqual(len(self.commands_sent()), before + 1)
                self.assertEqual(self.lines()[-1]['state'], 'unknown')

    def test_a_look_after_the_send_does_not_sit_out_what_the_service_asks_for(self):
        self.stub.restart_lag = None
        self.uptime(uid(102), '212.5')
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            self.t.sleep(seconds)
            if seconds >= 10:
                self.stub.fail += [(429, {'Retry-After': '60'}, ''), (503, {}, '')][len(slept) % 2:][:1]

        w = self.new(sleep=sleep, writes=True, verify=0)
        out = w.restart(w.prepare_restart('P02'), wait=30)
        self.assertEqual((out['seen'], out['waited_s']), (False, 30.0))
        self.assertEqual([s for s in slept if s > 0.5], [15.0, 15.0])

    def test_neither_the_token_nor_the_password_gets_into_an_error_or_the_log(self):
        plan = self.w.prepare_restart('P02')
        token = next(iter(self.stub.tokens))
        for status in (500, 400, 528):
            with self.subTest(status=status):
                self.stub.command_answers = [(status, {}, json.dumps({'detail': f'rejected Authorization: Bearer {token} of {USER} with {PASSWORD}'}))]
                with self.assertRaises(ZaptecError) as caught:
                    self.w.restart(plan)
                with open(self.log, encoding='utf-8') as fh:
                    text = str(caught.exception) + fh.read() + json.dumps(self.w.write_log())
                self.assertNotIn(token, text)
                self.assertNotIn(PASSWORD, text)
                self.assertIn('***', str(caught.exception))
                plan = self.w.prepare_restart('P02')
        self.stub.fail = [(403, {}, json.dumps({'detail': f'token {token}, password {PASSWORD}'}))]
        with self.assertRaises(ZaptecError) as caught:
            self.w.prepare_restart('P04')
        self.assertNotIn(token, str(caught.exception))
        self.assertNotIn(PASSWORD, str(caught.exception))

    def test_a_login_token_that_could_not_be_one_is_not_used(self):
        self.stub.token_fail = [(200, {}, json.dumps({'access_token': 'abc\ndef secret', 'expires_in': 86399}))]
        z = self.new(cache_dir=os.path.join(self.tmp.name, 'other'))
        with self.assertRaisesRegex(ZaptecError, 'token') as caught:
            z.installations()
        self.assertNotIn('secret', str(caught.exception))
        self.assertEqual(self.stub.calls, [])

    def swap_names(self, a='P02', b='P04'):
        by = {c['name']: c for c in self.stub.site['chargers']}
        by[a]['name'], by[b]['name'] = b, a

    def test_a_charger_renamed_since_the_list_was_read_is_noticed_at_the_preview(self):
        self.w.chargers()
        self.swap_names()
        with self.assertRaisesRegex(ZaptecError, 'out of date'):
            self.w.prepare_restart('P02')
        plan = self.w.prepare_restart('P02')                    # the list was read again
        self.assertEqual((plan['charger'], plan['device_id'], plan['id']), ('P02', 'ZPR000104', uid(104)))
        self.assertEqual(self.commands_sent(), [])

    def test_a_charger_renamed_between_the_preview_and_the_send_needs_a_new_preview(self):
        plan = self.w.prepare_restart('P02')
        self.swap_names()
        with self.assertRaisesRegex(ZaptecError, 'out of date'):
            self.w.restart(plan)
        self.assertEqual(self.commands_sent(), [])
        self.assertFalse(os.path.exists(self.log))

    def test_the_look_before_the_send_does_not_depend_on_what_is_kept(self):
        plan = self.w.prepare_restart('P02')
        self.mode(uid(102), '3')
        with mock.patch.object(self.w, '_drop'), self.assertRaisesRegex(ZaptecError, 'new preview'):
            self.w.restart(plan)
        self.assertEqual(self.commands_sent(), [])
        with mock.patch.object(self.w, '_drop'):
            self.assertEqual(self.w.prepare_restart('P02')['now']['mode'], 'charging')

    def test_a_half_written_line_does_not_swallow_the_next(self):
        os.makedirs(os.path.dirname(self.log))
        with open(self.log, 'wb') as fh:
            fh.write(b'{"event": "restart", "st')
        os.chmod(self.log, 0o644)
        self.w.restart(self.w.prepare_restart('P02'))
        self.assertEqual([e['state'] for e in self.w.write_log()['entries']], ['sending', 'accepted'])
        self.assertEqual(stat.S_IMODE(os.stat(self.log).st_mode), 0o600)         # and a log others could read is closed

    def test_a_line_that_went_in_only_partly_is_taken_out_again(self):
        plan = self.w.prepare_restart('P02')
        real, calls = os.write, []

        def half(fd, data):
            calls.append(1)
            return real(fd, data[:len(data) // 2] if len(calls) == 1 else data)

        with mock.patch.object(client.os, 'write', side_effect=half), self.assertRaisesRegex(ZaptecError, 'nothing is sent'):
            self.w.restart(plan)
        self.assertEqual(self.commands_sent(), [])
        with open(self.log, encoding='utf-8') as fh:
            states = [json.loads(line)['state'] for line in fh]          # whole lines only, and none that says sending
        self.assertEqual(states, ['not_sent'])
        self.assertNotIn('earlier', self.w.prepare_restart('P02'))

    def test_a_restart_that_could_not_leave_is_not_sent_and_says_so(self):
        import urllib.error
        plan = self.w.prepare_restart('P02')
        real = self.w._opener.open

        def refuse(request, *args, **kwargs):
            if 'sendCommand' in request.full_url:
                raise urllib.error.URLError(ConnectionRefusedError(111, 'Connection refused'))
            return real(request, *args, **kwargs)

        with mock.patch.object(self.w._opener, 'open', side_effect=refuse), self.assertRaisesRegex(ZaptecError, 'not sent') as caught:
            self.w.restart(plan)
        self.assertNotIsInstance(caught.exception, client.ZaptecUnconfirmed)
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'not_sent'])
        self.assertNotIn('earlier', self.w.prepare_restart('P02'))

    def test_a_yes_that_carries_a_refusal_is_not_a_yes(self):
        self.stub.command_answers = [(200, {}, '{"Code": 528, "Details": "The device rejected the command"}')]
        with self.assertRaisesRegex(ZaptecError, 'refused') as caught:
            self.w.restart(self.w.prepare_restart('P02'))
        self.assertNotIsInstance(caught.exception, client.ZaptecUnconfirmed)
        self.stub.command_answers = [(200, {}, '{"Code": 505, "Details": "Operation failed"}')]
        with self.assertRaises(client.ZaptecUnconfirmed):
            self.w.restart(self.w.prepare_restart('P02'))
        self.stub.command_answers = [(200, {}, '{"Code": 200, "Details": "Restarting"}')]
        self.assertEqual(self.w.restart(self.w.prepare_restart('P02'))['state'], 'accepted')
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'refused', 'sending', 'unknown', 'sending', 'accepted'])

    def test_a_start_reported_from_before_the_send_is_not_this_restart(self):
        self.stub.restart_lag = None
        self.uptime(uid(102), '212.5')
        rows = self.stub.site['states'][uid(102)]

        def sleep(seconds):
            self.t.sleep(seconds)
            if seconds >= 10:
                rows[-1].update(valueAsString='0.002', timestamp='2026-12-09T18:44:50Z')       # ten seconds before the send

        w = self.new(sleep=sleep, writes=True, verify=30)
        out = w.restart(w.prepare_restart('P02'))
        self.assertEqual((out['state'], out['seen']), ('accepted', False))
        self.assertNotIn('restarted_at', out)

    def test_a_plan_is_good_once_and_only_for_the_client_that_made_it(self):
        other = self.new(writes=True, verify=0)
        plan = self.w.prepare_restart('P02')
        with self.assertRaisesRegex(ZaptecError, 'this client made'):
            other.restart(plan)
        with self.assertRaisesRegex(ZaptecError, 'this client made'):
            self.w.restart({**plan, 'id': uid(104)})
        plan = self.w.prepare_restart('P02')
        self.t.pass_(601)
        with self.assertRaisesRegex(ZaptecError, 'this client made'):
            self.w.restart(plan)
        self.assertEqual(self.commands_sent(), [])
        plan = self.w.prepare_restart('P02')
        self.w.restart(plan)
        with self.assertRaisesRegex(ZaptecError, 'this client made'):
            self.w.restart(plan)
        self.assertEqual(len(self.commands_sent()), 1)
        older, newer = self.w.prepare_restart('P02'), self.w.prepare_restart('P02')
        with self.assertRaisesRegex(ZaptecError, 'this client made'):
            self.w.restart(older)                               # a newer preview of the same charger retired it
        self.w.restart(newer)
        self.assertEqual(len(self.commands_sent()), 2)

    def test_a_switch_taken_out_while_the_charger_is_looked_at_stops_the_send(self):
        path = os.path.join(self.tmp.name, 'switch.env')
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write('ZAPTEC_WRITES=1\n')
        os.chmod(path, 0o600)
        w = self.new(writes=False, switch_files=(path,))
        plan, look = w.prepare_restart('P02'), w._look

        def look_and_switch_off(row, patient=True):
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write('#ZAPTEC_WRITES=1\n')
            return look(row, patient)

        with mock.patch.object(w, '_look', side_effect=look_and_switch_off), self.assertRaisesRegex(ZaptecError, 'ZAPTEC_WRITES=1'):
            w.restart(plan)
        self.assertEqual(self.commands_sent(), [])
        self.assertFalse(os.path.exists(self.log))

    def test_a_charger_whose_serial_number_changed_needs_a_new_preview(self):
        plan = self.w.prepare_restart('P02')
        self.stub.site['chargers'][1]['deviceId'] = 'ZPR000199'
        with self.assertRaisesRegex(ZaptecError, 'out of date'):
            self.w.restart(plan)
        self.assertEqual(self.commands_sent(), [])

    def test_a_name_that_folds_to_nothing_names_no_charger(self):
        self.stub.site['chargers'][1]['name'] = None
        for name in ('\u0301', 'None', 'none'):
            with self.subTest(name=name), self.assertRaises(ZaptecError):
                self.w.prepare_restart(name)
            with self.subTest(read=name), self.assertRaises(ZaptecError):
                self.w.state(name)
        plan = self.w.prepare_restart('ZPR000102')
        self.assertEqual((plan['charger'], plan['id']), ('ZPR000102', uid(102)))
        self.stub.site['chargers'][1]['name'] = ' '             # a name that is itself nothing is not what an empty name asks for
        blank = self.new(writes=True, verify=0, cache_dir=os.path.join(self.tmp.name, 'blank'))
        with self.assertRaises(ZaptecError):
            blank.prepare_restart('\u0301')
        self.assertEqual(self.commands_sent(), [])

    def test_what_the_log_holds_comes_back_as_strict_json(self):
        os.makedirs(os.path.dirname(self.log))
        with open(self.log, 'w', encoding='utf-8') as fh:
            fh.write('{"event": "restart", "state": "\\ud800", "charger": "P\\udfff", "waited_s": NaN}\n')
            fh.write('{"event": "restart", "state": "seen", "waited_s": 1e999}\n')
            fh.write('{"event": "restart", "state": "seen", "waited_s": ' + '9' * 4000 + '}\n')
            fh.write('{"event": "restart", "state": "seen", "waited_s": 12.5}\n')
        out = self.w.write_log()
        json.dumps(out, allow_nan=False, ensure_ascii=False).encode('utf-8')
        self.assertEqual([e.get('waited_s') for e in out['entries']], [None, None, None, 12.5])

    def test_no_other_command_than_those_of_this_program_leaves(self):
        token = self.w._bearer()
        with self.assertRaisesRegex(ZaptecError, 'restart'):
            self.w._send_command(uid(102), 201, token, {'event': 'forced'}, None, 'the forced upgrade')
        self.assertEqual(self.commands_sent(), [])

    def test_what_zaptec_answered_to_a_yes_is_kept(self):
        self.stub.command_answers = [(200, {}, '{"Code": 200, "Details": "Restart requested"}')]
        out = self.w.restart(self.w.prepare_restart('P02'))
        self.assertEqual(out['answer'], '{"Code": 200, "Details": "Restart requested"}')
        self.assertEqual(self.w.write_log()['entries'][-1]['answer'], '{"Code": 200, "Details": "Restart requested"}')
        self.assertNotIn('answer', self.w.restart(self.w.prepare_restart('P04')))

    def test_a_new_log_is_made_to_last_together_with_its_folder(self):
        plan, real, synced = self.w.prepare_restart('P02'), os.fsync, []

        def fsync(fd):
            synced.append(stat.S_ISDIR(os.fstat(fd).st_mode))
            return real(fd)

        with mock.patch.object(client.os, 'fsync', side_effect=fsync):
            self.w.restart(plan)
        self.assertEqual(synced, [True, False, False])          # the folder of the new log, the line before the send, the line after

    def test_an_answer_about_another_charger_stops_the_preview(self):
        self.w.chargers()
        self.stub.fail = [(200, {}, json.dumps({'Id': uid(104), 'Name': 'P02', 'DeviceId': 'ZPR000102'}))]
        with self.assertRaisesRegex(ZaptecError, 'another charger'):
            self.w.prepare_restart('P02')
        self.assertEqual(self.w.prepare_restart('P02')['id'], uid(102))          # the list was not thrown away for it

    def test_a_login_that_runs_out_while_the_charger_is_looked_at_stops_the_send(self):
        self.stub.token_ttl = 310
        w = self.new(writes=True, verify=0, cache_dir=os.path.join(self.tmp.name, 'other'))
        plan, look, logins = w.prepare_restart('P02'), w._look, len(self.stub.token_calls)

        def slow_look(row, patient=True):
            state = look(row, patient)
            self.t.pass_(20)                                    # the token now has less than its margin left
            return state

        with mock.patch.object(w, '_look', side_effect=slow_look), self.assertRaisesRegex(ZaptecError, 'new preview'):
            w.restart(plan)
        self.assertEqual((self.commands_sent(), len(self.stub.token_calls)), ([], logins))     # no login between the look and a send
        self.assertFalse(os.path.exists(self.log))

    def test_a_plan_altered_on_the_way_counts_for_nothing(self):
        plan = self.w.prepare_restart('P02')
        self.mode(uid(102), '3')
        with self.assertRaisesRegex(ZaptecError, 'as it gave it'):
            self.w.restart({**plan, 'now': {**plan['now'], 'mode': 'charging'}})
        self.assertEqual(self.commands_sent(), [])

    def test_a_plan_changed_in_place_counts_for_nothing(self):
        plan = self.w.prepare_restart('P02')
        self.mode(uid(102), '3')
        plan['now']['mode'] = 'charging'
        with self.assertRaisesRegex(ZaptecError, 'as it gave it'):
            self.w.restart(plan)
        self.assertEqual(self.commands_sent(), [])

    def test_a_plan_is_compared_as_it_is_written_and_not_by_what_python_calls_equal(self):
        class Agrees(dict):
            def __eq__(self, other):
                return True

            def __ne__(self, other):
                return False

        for alter in (lambda p: {**p, 'now': {**p['now'], 'online': 1}},
                      lambda p: Agrees({**p, 'charger': 'another name'}),
                      lambda p: {**p, 'extra': {1, 2}}):
            plan = self.w.prepare_restart('P02')
            self.assertIs(plan['now']['online'], True)
            with self.subTest(plan=alter(plan)), self.assertRaisesRegex(ZaptecError, 'as it gave it'):
                self.w.restart(alter(plan))
        self.assertEqual(self.commands_sent(), [])

    def test_a_plan_that_reads_differently_the_second_time_is_not_believed(self):
        plan = self.w.prepare_restart('P02')

        class Shifty(dict):                         # written out it is the plan of the preview, read by key it is not
            def items(self):
                return plan.items()

        self.mode(uid(102), '3')
        with self.assertRaisesRegex(ZaptecError, 'as it gave it'):     # a plan is a plain dict, nothing that only says it is one
            self.w.restart(Shifty({**plan, 'now': {**plan['now'], 'mode': 'charging'}}))
        self.assertEqual(self.commands_sent(), [])

    def test_a_serial_number_that_changed_and_was_listed_anew_needs_a_new_preview(self):
        plan = self.w.prepare_restart('P02')
        next(c for c in self.stub.site['chargers'] if c['name'] == 'P02')['deviceId'] = 'ZPR000199'
        self.w._drop('chargers')
        with self.assertRaisesRegex(ZaptecError, 'new preview'):
            self.w.restart(plan)
        self.assertEqual(self.commands_sent(), [])

    def test_a_secret_put_together_by_taking_tags_out_is_blanked_too(self):
        z = self.new(password='two words', cache_dir=os.path.join(self.tmp.name, 'tags'))
        for body in ('<html><p>wrong: two<br>words</p></html>', '<html>' + 'x' * 293 + ' two<br>words</html>'):
            with self.subTest(body=body[:20]):
                self.stub.token_fail = [(400, {}, body)]
                with self.assertRaises(ZaptecError) as caught:
                    z.installations()
                self.assertIn('***', str(caught.exception))
                self.assertNotIn('two wor', str(caught.exception))

    def test_the_first_part_of_a_blanked_text_is_the_blanked_text_cut(self):
        z = self.new(password='pass word+1', cache_dir=os.path.join(self.tmp.name, 'cut'))
        z._keep_out('tok.en-' + 'b' * 40, self.t.now.timestamp() + 60)
        texts = ['x' * 95 + 'pass word+1' + 'tail', 'pass word+1 ' * 60, 'pass%20word%2B1' * 40 + 'pass wor', 'q' * 500,
                 ('tok.en-' + 'b' * 40) * 9 + 'tok.en-' + 'b' * 39, 'a pass word+1 b tok.en-' + 'b' * 40 + ' c ' + 'pass+word%2b1' * 30, '']
        for text in texts:
            for limit in (1, 3, 20, 99, 100, 120, 300):
                with self.subTest(text=text[:30], limit=limit):
                    self.assertEqual(z._scrub(text, limit), z._scrub(text)[:limit])
        self.assertEqual(z._scrub('x' * 95 + 'pass word+1' + 'tail', 100), 'x' * 95 + '***ta')

    def test_a_login_token_taken_from_disk_is_blanked_too(self):
        self.w.installations()
        token, logins = self.w._token[0], len(self.stub.token_calls)
        other = self.new()                                      # the same folder: it finds the kept token
        self.stub.fail = [(403, {}, f'no: {token}')]
        with self.assertRaises(ZaptecError) as caught:
            other.chargers()
        self.assertIn('***', str(caught.exception))
        self.assertNotIn(token, str(caught.exception))
        self.assertEqual(len(self.stub.token_calls), logins)

    def test_every_login_token_that_still_counts_is_blanked_and_one_that_ran_out_is_let_go(self):
        w = self.new(writes=True, verify=0, cache_dir=os.path.join(self.tmp.name, 'two'))
        w.installations()
        first = w._token[0]
        self.stub.expire_tokens()                               # the service drops it: the client logs in again
        w.chargers()
        second = w._token[0]
        self.assertNotEqual(first, second)
        self.stub.command_answers = [(400, {}, f'odd: {first} and {second}')]
        with self.assertRaises(ZaptecError) as caught:
            w.restart(w.prepare_restart('P02'))
        self.assertNotIn(first, str(caught.exception))
        self.assertNotIn(second, str(caught.exception))
        self.t.pass_(90000)                                     # both have run out by now
        self.stub.expire_tokens()
        w._drop('chargers')
        w.chargers()
        self.assertEqual(sorted(w._secrets), sorted([PASSWORD, w._token[0]]))

    def test_a_preview_runs_out_by_the_wall_clock_too(self):
        plan = self.w.prepare_restart('P02')
        self.t.now += datetime.timedelta(seconds=601)           # the machine slept: its monotonic clock stood still
        with self.assertRaisesRegex(ZaptecError, 'this client made'):
            self.w.restart(plan)
        plan = self.w.prepare_restart('P02')
        self.t.now -= datetime.timedelta(seconds=60)            # the clock was set back
        with self.assertRaisesRegex(ZaptecError, 'this client made'):
            self.w.restart(plan)
        plan = self.w.prepare_restart('P02')
        self.t.mono += 601                                      # ten minutes went by and the wall clock was set back by as much
        with self.assertRaisesRegex(ZaptecError, 'this client made'):
            self.w.restart(plan)
        self.assertEqual(self.commands_sent(), [])

    def test_a_charger_renamed_and_listed_anew_since_the_preview_needs_a_new_preview(self):
        plan = self.w.prepare_restart('P02')
        self.swap_names()
        self.w._drop('chargers')                                # the hour of the kept list ran out: it is read again
        with self.assertRaisesRegex(ZaptecError, 'new preview') as caught:
            self.w.restart(plan)
        self.assertIn('P04', str(caught.exception))
        self.assertEqual(self.commands_sent(), [])

    def test_an_outcome_nobody_knows_stays_mentioned_after_a_try_that_was_refused(self):
        self.stub.command_answers = ['drop']
        with self.assertRaises(client.ZaptecUnconfirmed):
            self.w.restart(self.w.prepare_restart('P02'))
        self.t.pass_(300)
        self.stub.command_answers = [(429, {}, '')]
        with self.assertRaises(ZaptecError):
            self.w.restart(self.w.prepare_restart('P02'))
        plan = self.w.prepare_restart('P02')
        self.assertEqual(plan['earlier']['state'], 'unknown')
        self.assertRegex(' '.join(plan['notes']), 'unknown')

    def test_only_a_clean_yes_is_a_yes(self):
        bom = '\ufeff'
        cases = [((200, {}, bom + '{"Code": 528, "Details": "rejected"}'), 'refused'),
                 ((200, {}, '{"Code": 528, "code": 200}'), 'refused'),
                 ((200, {}, '{"code": 200, "Code": 528}'), 'refused'),
                 ((200, {}, bom + '{"Code": 500}'), 'unknown'),
                 ((200, {}, '{"Code": 0}'), 'unknown'), ((200, {}, '{"Code": 199}'), 'unknown'), ((200, {}, '{"Code": 300}'), 'unknown'),
                 ((528, {}, ''), 'refused'), ((528, {}, 'rejected'), 'refused'), ((200, {}, '{"Code": true}'), 'unknown'),
                 ((200, {}, '{"Code": 200, "code": 500}'), 'unknown'),
                 ((200, {}, '{"Code": 200.5}'), 'unknown'),
                 ((200, {}, '[{"Code": 200}]'), 'unknown'),
                 ((200, {}, '[["code", 200]]'), 'unknown'),
                 ((200, {}, '{"Code": "200"}'), 'accepted'),
                 ((200, {}, '{"Code": "528 Rejected"}'), 'unknown'),
                 ((200, {}, '{"Code": 1e20}'), 'unknown'),
                 ((200, {}, 'OK'), 'unknown'),
                 ((200, {}, '<html><body>Sign in</body></html>'), 'unknown'),
                 (('cut', 200, '{"Code":528,"Message":"Charger rejected the command"}', 10), 'unknown'),
                 ((200, {}, '{"error": "The device rejected the command", "success": false}'), 'unknown'),
                 ((200, {}, '{"StatusCode": 528, "Message": "rejected"}'), 'unknown'),
                 ((200, {}, '{"type": "about:blank", "title": "Internal Server Error", "status": 500}'), 'unknown'),
                 ((200, {}, '{"result": {"Code": 528}}'), 'unknown'),
                 ((200, {}, '{"Result": "OK", "CommandId": 17}'), 'unknown'),
                 ((200, {}, '{"Code ": 528}'), 'refused'), ((200, {}, '{"Code": "528"}'), 'refused'),
                 ((200, {}, '{"Code": "２００"}'), 'unknown'), ((200, {}, '{"Code": "200,0"}'), 'unknown'),
                 ((200, {}, '{"Code": 199.99999999999999999}'), 'unknown'), ((200, {}, '{"Code": 200.0}'), 'unknown'),
                 ((200, {}, '{"Code": " 200 "}'), 'accepted'),
                 (('raw', b'HTTP/1.1 200 OK\r\n'), 'unknown'),
                 (('raw', b'HTTP/1.1 200'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n'), 'accepted'),
                 (('raw', b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n'), 'accepted'),
                 (('raw', b'HTTP/1.1 204 No Content\r\n\r\n'), 'accepted'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length: +13\r\n\r\n'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length: 1_3\r\n\r\n'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length:'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length: 13, 13\r\n\r\n'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length: -1\r\n\r\n'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length: 0\r\nContent-Length: 0\r\n\r\n'), 'accepted'),
                 (('raw', b'HTTP/1.1 200 OK\r\nTransfer-Encoding: gzip, chunked\r\n\r\n'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked;x=1\r\n\r\n'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nTransfer-Encoding: notchunked\r\n\r\n'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length: +40\r\n\r\n{}'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length: +40\r\n\r\n{"Code":200}'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n  '), 'accepted'),
                 ((200, {}, '{"Code": 200, "Error": "charger refused", "Success": false}'), 'unknown'),
                 ((200, {}, '{"Code": 200, "StatusCode": 528, "Result": {"Code": 528}}'), 'unknown'),
                 ((200, {}, '{"Code": 200, "C\u043ede": 528}'), 'unknown'), ((200, {}, '{"Code": 200, "Code\u200b": 528}'), 'unknown'),
                 ((200, {}, '{"Code": 200, "Details": {"Code": 528}}'), 'unknown'),
                 ((200, {}, '{"Code": 200, "Error": "charger refused"}'), 'unknown'), ((200, {}, '{"Code": 200, "Result": "rejected"}'), 'unknown'),
                 ((200, {}, '{"Code": 200, "Status": "failed"}'), 'unknown'), ((200, {}, '{"Code": 200, "StatusCode": "528"}'), 'unknown'),
                 ((200, {}, '{"Code": 200, "Success": null}'), 'unknown'),
                 ((200, {}, '{"Code": 200, "Details": ["rejected"]}'), 'unknown'),
                 ((200, {}, '{"Code": 200, "Details": "Restart requested", "Message": null}'), 'accepted'),
                 ((200, {}, '{"Details": "Restart requested"}'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\n\xef\xbb\xbf'), 'accepted'),
                 (('raw', b'HTTP/1.1 200 OK\r\n\r\n{"Code": 200}'), 'unknown'),      # no mark of where it ends: it may have been longer
                 (('raw', b'HTTP/1.1 200 OK\r\n\r\n{}'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\n\r\n{"Code": 528}'), 'refused'),
                 (('raw', b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n0'), 'unknown'),    # the library reads these as ended
                 (('raw', b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n00'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n000'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n0\r\nX-Trailer: 1'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n0\r\nX-Trailer: 1\r\n\r\n'), 'accepted'),
                 (('raw', b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nc\r\n{"Code":200}\r\n0'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nc\r\n{"Code":200}\r\n0\r\n\r\n'), 'accepted'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length: 0'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length: 0\r\n'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length: 0\r\nX-Next: 1'), 'unknown'),
                 (('raw', b'HTTP/1.1 204 No Content\r\n'), 'unknown'),
                 (('raw', b'HTTP/1.1 204 No Content\r\nDate: x'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\nContent-Length: 0\n\n'), 'accepted'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\n\x1c\x1d\x1e\x1f'), 'unknown'),      # no white space of JSON
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n\xc2\xa0'), 'unknown'),
                 (('raw', b'HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\n \t\r\n'), 'accepted'),
                 ((200, {}, ' { } '), 'accepted'),
                 ((200, {}, '{}'), 'accepted'), ((200, {}, ''), 'accepted'), ((204, {}, ''), 'accepted'),
                 ((200, {}, bom + '{"Code": 200}'), 'accepted')]
        for answer, expected in cases:
            with self.subTest(answer=answer):
                self.stub.command_answers = [answer]
                try:
                    got = self.w.restart(self.w.prepare_restart('P04'))['state']
                except client.ZaptecUnconfirmed:
                    got = 'unknown'
                except ZaptecError:
                    got = 'refused'
                self.assertEqual(got, expected)
        self.assertEqual(len(self.commands_sent()), len(cases))

    def test_an_answer_of_white_space_that_is_not_nothing_is_shown_as_what_it_is(self):
        self.stub.command_answers = [(200, {}, '\u00a0\u2003')]
        with self.assertRaises(client.ZaptecUnconfirmed) as caught:
            self.w.restart(self.w.prepare_restart('P04'))
        self.assertIn("not the answer to a command ('\\xa0\\u2003')", str(caught.exception))

    def test_an_answer_over_https_can_say_whether_its_end_arrived_too(self):
        made = []

        def do_open(handler, http_class, req, **args):                  # where the library would connect
            made.append(http_class('example.invalid', timeout=1))
            raise LookupError('not from a test')

        with mock.patch.object(urllib.request.AbstractHTTPHandler, 'do_open', do_open):
            for url in ('https://example.invalid/x', 'http://example.invalid/x'):
                with self.assertRaises(LookupError):
                    self.w._opener.open(url)
        self.assertEqual([type(c).__name__ for c in made], ['HTTPSConnection', 'HTTPConnection'])
        self.assertEqual([c.response_class for c in made], [client._Answer, client._Answer])

    def test_a_secret_in_the_answer_to_a_yes_is_blanked_before_the_answer_is_cut(self):
        token = self.w._bearer()
        for pad in range(262, 300, 3):
            with self.subTest(pad=pad):
                self.stub.command_answers = [(200, {}, json.dumps({'Code': 200, 'Details': 'x' * pad + ' ' + token + ' end'}))]
                out = self.w.restart(self.w.prepare_restart('P02'))
                self.assertEqual(out['state'], 'accepted')
                for kept in (out['answer'], self.lines()[-1]['answer']):
                    self.assertNotIn(token[:6], kept)
                    self.assertLessEqual(len(kept), 300)

    def test_a_page_in_answer_to_the_command_is_shown_without_its_tags_and_without_a_secret(self):
        token = self.w._bearer()
        self.stub.command_answers = [(200, {}, f'<html><body><h1>Sent</h1>{token[:4]}<b>{token[4:]}</b> staple</body></html>')]
        with self.assertRaises(client.ZaptecUnconfirmed) as caught:
            self.w.restart(self.w.prepare_restart('P02'))
        self.assertIn('(Sent *** staple)', str(caught.exception))
        self.assertNotIn(token[4:], str(caught.exception) + self.lines()[-1]['error'])
        self.stub.command_answers = [(200, {}, '[{"Code": 200}]')]
        with self.assertRaisesRegex(client.ZaptecUnconfirmed, r'\(\[\{"Code": 200\}\]\)'):
            self.w.restart(self.w.prepare_restart('P02'))

    def test_a_preview_that_runs_out_while_the_charger_is_looked_at_is_not_sent(self):
        plan = self.w.prepare_restart('P02')
        self.t.pass_(590)
        self.stub.fail = [(429, {'Retry-After': '20'}, '')]             # the look before the send waits for the service
        with self.assertRaisesRegex(ZaptecError, 'the preview ran out while .* nothing was sent'):
            self.w.restart(plan)
        self.assertEqual(self.commands_sent(), [])
        self.assertEqual(self.lines() if os.path.exists(self.log) else [], [])

    def test_an_interrupt_while_the_outcome_is_written_down_does_not_hide_the_outcome(self):
        for answer, kind in (((403, {}, '{"detail": "no"}'), ZaptecError), ((500, {}, 'down'), client.ZaptecUnconfirmed), ((200, {}, ''), None)):
            with self.subTest(answer=answer):
                w = self.new(writes=True, verify=45, cache_dir=os.path.join(self.tmp.name, f'int{answer[0]}'))
                self.uptime(uid(102), '100.5')
                plan, log, lines = w.prepare_restart('P02'), w._log, []

                def once(entry, zone=None, *rest):
                    lines.append(entry['state'])
                    if len(lines) > 1:
                        raise KeyboardInterrupt
                    log(entry, zone, *rest)

                self.stub.command_answers = [answer]
                with mock.patch.object(w, '_log', side_effect=once):
                    if kind:
                        with self.assertRaisesRegex(kind, 'log of changes .* still says sending') as caught:
                            w.restart(plan)
                        self.assertIs(type(caught.exception), kind)
                    else:
                        out = w.restart(plan)
                        self.assertEqual((out['state'], lines), ('accepted', ['sending', 'accepted']))
                        self.assertRegex(out['log_problem'], 'interrupted')
                        self.assertRegex(out['note'], 'interrupted')
                        self.assertEqual([s for s in self.t.slept if s >= 10], [])      # the interrupt ends it: no watch

    def test_a_log_problem_is_still_said_when_the_watch_is_interrupted(self):
        w = self.new(writes=True, verify=45, cache_dir=os.path.join(self.tmp.name, 'both'))
        self.uptime(uid(102), '100.5')
        plan, log, lines = w.prepare_restart('P02'), w._log, []

        def once(entry, zone=None, *rest):
            lines.append(entry['state'])
            if len(lines) > 1:
                raise OSError(28, 'No space left on device')
            log(entry, zone, *rest)

        with mock.patch.object(w, '_log', side_effect=once), mock.patch.object(w, '_watch', side_effect=KeyboardInterrupt):
            out = w.restart(plan)
        self.assertEqual(out['state'], 'accepted')
        self.assertRegex(out['log_problem'], 'No space left')
        self.assertRegex(out['note'], 'interrupted')

    def test_not_seen_is_said_only_of_a_charger_that_was_read(self):
        w = self.new(writes=True, verify=45, cache_dir=os.path.join(self.tmp.name, 'unread'))
        self.uptime(uid(102), '100.5')
        plan, look = w.prepare_restart('P02'), w._look

        def busy(row, patient=True):
            if not patient:
                raise ZaptecError('Zaptec answered with too many requests')
            return look(row, patient)

        with mock.patch.object(w, '_look', side_effect=busy):
            out = w.restart(plan)
        self.assertEqual((out['state'], out['seen'], out['waited_s']), ('accepted', False, 45.0))
        self.assertRegex(out['note'], 'could not be read')
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'accepted'])
        out = w.restart(w.prepare_restart('P02'), wait=0.0005)                  # a wait too short for one look
        self.assertRegex(out['note'], 'could not be read')
        self.assertEqual([e['state'] for e in self.lines()][2:], ['sending', 'accepted'])

    def test_an_id_that_is_not_one_is_not_quoted(self):
        with self.assertRaises(ZaptecError) as caught:
            client.Zaptec._uuid('x' * 40 + 'correct horse battery')
        self.assertNotRegex(str(caught.exception), 'correct|xxxx')
        self.stub.site['chargers'][1]['installationId'] = 'x' * 46 + PASSWORD
        with self.assertRaises(ZaptecError) as caught:
            self.w.prepare_restart('P02')
        self.assertNotIn(PASSWORD[:4], str(caught.exception))

    def test_a_secret_is_blanked_in_the_windows_spellings_of_its_characters(self):
        z = self.new(password='Sommar\u20132026\u20ac', cache_dir=os.path.join(self.tmp.name, 'windows'))
        for text in ('Sommar&#150;2026&#128;', 'Sommar&#x96;2026&#x80', 'Sommar%962026%80', 'Sommar&ndash;2026&euro;', 'Sommar&#8211;2026&#x20AC;'):
            with self.subTest(text=text):
                self.stub.token_fail = [(400, {}, f'no user with {text} here')]
                with self.assertRaises(ZaptecError) as caught:
                    z.installations()
                self.assertTrue(str(caught.exception).endswith('no user with *** here'), str(caught.exception))

    def test_a_secret_that_holds_something_like_a_tag_is_blanked_in_a_page_too(self):
        z = self.new(password='horse<3>battery9', cache_dir=os.path.join(self.tmp.name, 'heart'))
        for page in ('horse<3>battery9 staple', 'x <b>horse<3>battery9</b> staple', 'h<i>orse<3>battery9</i> staple',
                     '<p>h<i>o</i>rse<3>bat<b>tery</b>9 staple'):
            with self.subTest(page=page):
                self.stub.token_fail = [(400, {}, page)]
                with self.assertRaises(ZaptecError) as caught:
                    z.installations()
                self.assertTrue(str(caught.exception).endswith('*** staple'), str(caught.exception)[-60:])
                self.assertNotRegex(str(caught.exception), 'orse|battery|tery')

    def test_a_token_kept_twice_is_kept_until_the_later_of_its_ends(self):
        z, token = self.new(cache_dir=os.path.join(self.tmp.name, 'twice')), 'tok.en-' + 'c' * 30
        z._keep_out(token, self.t.now.timestamp() + 60)
        z._keep_out(token, self.t.now.timestamp() + 3600)
        self.t.pass_(120)
        z._keep_out('another-token-' + 'd' * 20, self.t.now.timestamp() + 60)
        self.assertEqual(z._scrub(f'it said {token} here'), 'it said *** here')

    def test_a_code_that_is_no_number_is_called_that(self):
        self.assertRegex(client._command_outcome(200, '{"Code": true}')[1], 'no number')
        self.assertRegex(client._command_outcome(200, '{"Code": 404}')[1], 'its own code 404')

    def test_what_looks_like_a_tag_in_a_message_of_the_service_stays(self):
        self.stub.fail = [(400, {}, json.dumps({'detail': 'The value <none> is not valid for <Charger>'}))]
        with self.assertRaisesRegex(ZaptecError, 'The value <none> is not valid for <Charger>'):
            self.w.installations()
        self.stub.fail = [(400, {}, 'The value <none> is not valid for <Charger>')]
        with self.assertRaisesRegex(ZaptecError, 'The value is not valid for$'):
            self.w.installations()

    def test_an_answer_nobody_can_read_as_a_yes_is_kept_word_for_word(self):
        self.stub.command_answers = [(200, {}, '{"Result": "OK", "CommandId": 17}')]
        with self.assertRaisesRegex(client.ZaptecUnconfirmed, 'CommandId'):
            self.w.restart(self.w.prepare_restart('P02'))
        self.assertIn('"CommandId": 17', self.lines()[-1]['error'])

    def test_a_log_that_fails_after_the_send_is_said_with_the_outcome(self):
        for answer, kind in (((403, {}, '{"detail": "no"}'), ZaptecError), ((500, {}, 'down'), client.ZaptecUnconfirmed)):
            with self.subTest(answer=answer):
                w = self.new(writes=True, verify=0)
                plan, log, lines = w.prepare_restart('P02'), w._log, []

                def once(entry, zone=None, *rest):
                    lines.append(entry['state'])
                    if len(lines) > 1:
                        raise OSError(28, 'No space left on device')
                    log(entry, zone, *rest)

                self.stub.command_answers = [answer]
                with mock.patch.object(w, '_log', side_effect=once), self.assertRaisesRegex(kind, 'log of changes .* still says sending'):
                    w.restart(plan)

    def test_an_outcome_nobody_knows_stays_mentioned_when_the_clock_is_set_back(self):
        self.stub.command_answers = ['drop']
        with self.assertRaises(client.ZaptecUnconfirmed):
            self.w.restart(self.w.prepare_restart('P02'))
        self.t.now -= datetime.timedelta(seconds=120)
        self.assertEqual(self.w.prepare_restart('P02')['earlier']['state'], 'unknown')

    def test_a_charger_that_does_not_say_what_it_is_doing_gets_a_note(self):
        states = self.stub.site['states'][uid(102)]
        states[:] = [s for s in states if s.get('stateId') != 710]
        self.assertRegex(' '.join(self.w.prepare_restart('P02')['notes']), 'not known')
        states[:] = []
        self.assertRegex(' '.join(self.w.prepare_restart('P02')['notes']), 'not known')

    def test_of_two_reports_of_the_same_value_the_newer_counts(self):
        at = self.t.now
        stamp = lambda seconds: (at + datetime.timedelta(seconds=seconds)).isoformat()      # noqa: E731
        before = [{'id': 820, 'value': '100', 'at': stamp(-9000)}, {'id': 820, 'value': '10', 'at': stamp(-60)}]
        after = [{'id': 820, 'value': '75', 'at': stamp(30)}, {'id': 820, 'value': '100', 'at': stamp(-9000)}]
        self.assertIsNone(client._restarted(before, after, at))
        self.assertEqual(client._restarted(before, [{'id': 820, 'value': '100', 'at': stamp(-9000)}, {'id': 820, 'value': '0.1', 'at': stamp(30)}], at),
                         at + datetime.timedelta(seconds=30))

    def test_a_secret_is_blanked_in_the_rarer_spellings_too(self):
        password = "Lösen/ord+1 &'x'"
        z = self.new(password=password, cache_dir=os.path.join(self.tmp.name, 'rare'))
        every = ''.join(f'%{b:02X}' for b in password.encode())
        spelled = [every, every.lower(), ''.join(f'&#{ord(c)};' for c in password), ''.join(f'&#x{ord(c):X}' for c in password),
                   ''.join(f'\\u{ord(c):04x}' for c in password), "L&ouml;sen&sol;ord&plus;1 &AMP;&apos;x&apos;", "L&ouml;sen/ord+1&nbsp;&amp&#39x&#39",
                   "L%F6sen/ord+1 &'x'", "Lösen/ord+1 &#00000038;&#x00000027;x'", '%4Cösen/ord+1 &\'x\'']
        for text in spelled:
            with self.subTest(text=text):
                self.stub.token_fail = [(400, {}, f'no user with {text} here')]
                with self.assertRaises(ZaptecError) as caught:
                    z.installations()
                self.assertTrue(str(caught.exception).endswith('no user with *** here'), str(caught.exception))

    def test_a_secret_is_blanked_inside_a_list_of_errors(self):
        z = self.new(password="pa'ss \"word\"", cache_dir=os.path.join(self.tmp.name, 'list'))
        self.stub.token_fail = [(400, {}, json.dumps({'errors': {'password': ["The value 'pa'ss \"word\"' is not valid"]}}))]
        with self.assertRaises(ZaptecError) as caught:
            z.installations()
        self.assertIn('***', str(caught.exception))
        for part in ("pa'", 'ss', 'word'):
            self.assertNotIn(part, str(caught.exception).replace('password', ''))

    def test_a_secret_with_tags_inside_its_words_is_blanked_too(self):
        z = self.new(password='correct horse battery', cache_dir=os.path.join(self.tmp.name, 'inside'))
        token = 'tok.en-' + 'b' * 40
        z._keep_out(token, self.t.now.timestamp() + 60)
        pages = ['cor<b>rect</b> horse<br>bat<i>tery</i> staple', '<p>correct<br/>horse <br> battery</p> staple',
                 'c<x>o<x>r<x>rect horse battery staple', f'correct<br>horse<br>battery and {token[:20]}<wbr>{token[20:]} staple',
                 '<td>' * 3000 + token[:5] + '<b>' + token[5:] + '</b> staple']
        for page in pages:
            with self.subTest(page=page[:60]):
                self.stub.token_fail = [(400, {}, page)]
                with self.assertRaises(ZaptecError) as caught:
                    z.installations()
                said = str(caught.exception)
                self.assertTrue(said.endswith('*** staple'), said[-80:])
                for part in ('correct', 'horse', 'battery', 'rect', token[:5], 'bbbb'):
                    self.assertNotIn(part, said)
        self.stub.token_fail = [(400, {}, 'one<br>two <b>three</b>four')]
        with self.assertRaisesRegex(ZaptecError, 'one two three four$'):
            z.installations()

    def test_a_secret_cut_in_two_by_tags_far_into_a_page_is_blanked_whole(self):
        z = self.new(password='correct horse battery', cache_dir=os.path.join(self.tmp.name, 'far'))
        for pad in range(4040, 4100, 3):
            with self.subTest(pad=pad):
                self.stub.token_fail = [(400, {}, '<' + 'a' * pad + '>correct<br>horse<br>battery staple')]
                with self.assertRaises(ZaptecError) as caught:
                    z.installations()
                self.assertTrue(str(caught.exception).endswith('*** staple'), str(caught.exception)[-60:])
                self.stub.token_fail = [(400, {}, 'x' * 290 + ' <' + 'a' * (pad - 292) + '>correct<br>horse<br>battery staple')]
                with self.assertRaises(ZaptecError) as caught:
                    z.installations()
                self.assertTrue(str(caught.exception).endswith('x *** stapl'), str(caught.exception)[-60:])

    def test_a_log_that_fails_when_the_send_is_called_off_is_said_too(self):
        path = os.path.join(self.tmp.name, 'switch.env')
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write('ZAPTEC_WRITES=1\n')
        os.chmod(path, 0o600)
        w = self.new(writes=False, switch_files=(path,))
        plan, log, lines = w.prepare_restart('P02'), w._log, []

        def once_then_off(entry, zone=None, *rest):
            lines.append(entry['state'])
            if len(lines) > 1:
                raise OSError(28, 'No space left on device')
            log(entry, zone, *rest)
            os.remove(path)

        with mock.patch.object(w, '_log', side_effect=once_then_off), \
                self.assertRaisesRegex(ZaptecError, 'not sent.*log of changes.*still says sending'):
            w.restart(plan)
        self.assertEqual(lines, ['sending', 'not_sent'])
        self.assertEqual(self.commands_sent(), [])

    def test_an_answer_that_breaks_off_is_not_read_as_if_it_were_whole(self):
        self.stub.fail = [('cut', 200, json.dumps([{'id': uid(1), 'name': 'Half'}] * 20), 40)]
        with self.assertRaisesRegex(ZaptecError, 'broke off'):
            self.new(cache_dir=os.path.join(self.tmp.name, 'cut')).installations()

    def spelled(self, secret):
        """The ways a service may write a secret back."""
        quoted = urllib.parse.quote(secret, safe='')
        return [secret, quoted, re.sub(r'%[0-9A-F]{2}', lambda m: m.group().lower(), quoted), urllib.parse.quote_plus(secret),
                urllib.parse.quote(secret, safe="!'()*"), json.dumps(secret)[1:-1], json.dumps(secret)[1:-1].replace('/', '\\/'),
                json.dumps(secret, ensure_ascii=False)[1:-1].replace('/', '\\/'),
                ''.join(c if c.isalnum() and c.isascii() else f'\\u{ord(c):04X}' for c in secret), html.escape(secret),
                html.escape(secret).replace('&#x27;', '&#39;'), html.escape(secret).replace('&#x27;', '&#0039;').replace('&amp;', '&#X26;')]

    def test_the_password_is_blanked_however_the_service_spells_it(self):
        password = "Lösen/ord+1 &'x'"
        z = self.new(password=password, cache_dir=os.path.join(self.tmp.name, 'spell'))
        for spelled in self.spelled(password) + ['y' * (300 - len(password) - 12) + password]:
            with self.subTest(spelled=spelled):
                self.stub.token_fail = [(400, {}, f'no user with {spelled} here')]
                with self.assertRaises(ZaptecError) as caught:
                    z.installations()
                self.assertIn('***', str(caught.exception))
                for part in ('sen', 'ord', "'x", '%27x', 'u0027x', '#x27;x'):
                    self.assertNotIn(part, str(caught.exception).replace('password', ''))

    def test_a_login_token_is_blanked_however_the_service_spells_it(self):
        token = 'tok+en/With=chars.' + 'a' * 20
        self.stub.token_fail = [(200, {}, json.dumps({'access_token': token, 'expires_in': 86399}))]
        self.stub.tokens.add(token)
        w = self.new(writes=True, verify=0, cache_dir=os.path.join(self.tmp.name, 'spell'))
        for spelled in self.spelled(token) + ['y' * (300 - len(token) - 12) + token]:
            with self.subTest(spelled=spelled):
                plan = w.prepare_restart('P02')
                self.stub.command_answers = [(400, {}, f'bad request: {spelled} is odd')]
                with self.assertRaises(ZaptecError) as caught:
                    w.restart(plan)
                with open(self.log, encoding='utf-8') as fh:
                    text = str(caught.exception) + fh.read()
                for part in ('With', 'chars', 'aaaaa'):
                    self.assertNotIn(part, text)

    def test_the_programs_own_words_in_the_log_are_never_blanked(self):
        w = self.new(writes=True, verify=0, password='restart')
        w._log({'event': 'restart', 'state': 'sending', 'charger': 'restart', 'error': 'no restart for you'}, None)
        self.assertEqual([(e['event'], e['charger'], e['error']) for e in self.lines()], [('restart', 'restart', 'no *** for you')])

    def test_no_login_is_made_while_the_charger_is_watched(self):
        self.stub.restart_lag = None
        self.uptime(uid(102), '212.5')

        def sleep(seconds):
            self.t.sleep(seconds)
            if seconds >= 10:
                self.stub.expire_tokens()
                self.stub.token_fail = [(429, {'Retry-After': '30'}, '')] * 2

        w = self.new(sleep=sleep, writes=True, verify=0)
        plan, logins = w.prepare_restart('P02'), len(self.stub.token_calls)
        out = w.restart(plan, wait=30)
        self.assertEqual((out['seen'], out['waited_s'], len(self.stub.token_calls)), (False, 30.0, logins))

    def test_no_look_starts_after_the_wait_is_over(self):
        self.stub.restart_lag = None
        self.uptime(uid(102), '212.5')
        w = self.new(sleep=lambda seconds: self.t.sleep(seconds + (15 if seconds >= 10 else 0)), writes=True, verify=0)
        plan = w.prepare_restart('P02')
        looks = self.stub.count(f'/api/chargers/{uid(102)}/state')
        w.restart(plan, wait=20)
        self.assertEqual(self.stub.count(f'/api/chargers/{uid(102)}/state') - looks, 1)       # the one before the send

    def test_a_watch_that_is_interrupted_still_says_the_restart_was_accepted(self):
        self.uptime(uid(102), '212.5')

        def sleep(seconds):
            if seconds >= 10:
                raise KeyboardInterrupt
            self.t.sleep(seconds)

        w = self.new(sleep=sleep, writes=True, verify=0)
        out = w.restart(w.prepare_restart('P02'), wait=30)
        self.assertEqual(out['state'], 'accepted')
        self.assertRegex(out['note'], 'interrupted')

    def test_an_interrupt_while_the_answer_is_awaited_is_an_outcome_nobody_knows(self):
        plan, exchange = self.w.prepare_restart('P02'), self.w._exchange

        def interrupted(method, path, *args, **kwargs):
            if '/sendCommand/' in path:
                raise KeyboardInterrupt
            return exchange(method, path, *args, **kwargs)

        with mock.patch.object(self.w, '_exchange', side_effect=interrupted), \
                self.assertRaisesRegex(client.ZaptecUnconfirmed, 'interrupted'):
            self.w.restart(plan)
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'unknown'])
        self.assertEqual(self.w.prepare_restart('P02')['earlier']['state'], 'unknown')

    def test_a_log_path_that_is_not_text_is_still_shown_as_text(self):
        w = self.new(log=os.path.join(self.tmp.name, 'w\udcff.jsonl'))
        json.dumps(w.write_log(), ensure_ascii=False).encode('utf-8')

    def test_a_pause_between_requests_is_never_negative(self):
        slept = []
        z = self.new(sleep=slept.append)
        z._last = 100.0
        with mock.patch.object(z, '_monotonic', side_effect=[100.05, 100.5, 100.5, 100.5]):
            z._pace()
        self.assertEqual([s for s in slept if s < 0], [])

    def test_an_answer_too_large_to_take_in_is_an_error_and_no_crash(self):
        with mock.patch.object(client, 'fold_keys', side_effect=MemoryError), self.assertRaisesRegex(ZaptecError, 'memory'):
            self.new(cache_dir=os.path.join(self.tmp.name, 'big')).installations()

    def test_a_switch_taken_out_after_the_line_was_written_stops_the_send_and_says_so(self):
        path = os.path.join(self.tmp.name, 'switch.env')
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write('ZAPTEC_WRITES=1\n')
        os.chmod(path, 0o600)
        w = self.new(writes=False, switch_files=(path,))
        plan, line = w.prepare_restart('P02'), w._log_or_stop

        def line_then_off(entry, zone, *rest):
            line(entry, zone, *rest)
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write('#ZAPTEC_WRITES=1\n')

        with mock.patch.object(w, '_log_or_stop', side_effect=line_then_off), self.assertRaisesRegex(ZaptecError, 'not sent'):
            w.restart(plan)
        self.assertEqual(self.commands_sent(), [])
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'not_sent'])

    def test_the_next_preview_tells_of_a_restart_that_went_through_with_a_note(self):
        self.w.restart(self.w.prepare_restart('P02'))
        self.assertRegex(' '.join(self.w.prepare_restart('P02')['notes']), 'was sent from here')

    def test_a_token_that_is_about_to_run_out_is_replaced_before_the_line_and_the_send(self):
        self.stub.token_ttl = 400
        w = self.new(writes=True, verify=0, cache_dir=os.path.join(self.tmp.name, 'other'))
        plan = w.prepare_restart('P02')
        self.t.pass_(200)
        self.stub.token_fail = [(500, {}, 'down')]
        with self.assertRaisesRegex(ZaptecError, 'login') as caught:
            w.restart(plan)
        self.assertNotIsInstance(caught.exception, client.ZaptecUnconfirmed)
        self.assertEqual(self.commands_sent(), [])
        self.assertFalse(os.path.exists(self.log))

    def test_a_charger_that_changed_since_the_preview_needs_a_new_preview(self):
        plan = self.w.prepare_restart('P02')
        self.mode(uid(102), '3')
        with self.assertRaisesRegex(ZaptecError, 'new preview'):
            self.w.restart(plan)
        self.assertEqual(self.commands_sent(), [])
        self.assertFalse(os.path.exists(self.log))

    def test_only_the_plan_of_a_preview_is_taken(self):
        for plan in (None, 'P02', {}, {'command': 'restart'}, {'command': 'restart', 'id': 'nonsense'}, {'command': 'restart', 'id': uid(102)},
                     {**self.w.prepare_restart('P02'), 'command': 'pause'}):
            with self.subTest(plan=plan), self.assertRaises(ZaptecError):
                self.w.restart(plan)
        for wait in (-1, 'long', float('nan'), 10 ** 6, True):
            with self.subTest(wait=wait), self.assertRaisesRegex(ZaptecError, 'wait'):
                self.w.restart(self.w.prepare_restart('P02'), wait=wait)
        self.assertEqual(self.commands_sent(), [])

    def test_a_restart_is_seen_when_the_uptime_starts_over(self):
        self.uptime(uid(102), '212.5')
        w = self.new(writes=True, verify=90)
        out = w.restart(w.prepare_restart('P02'))
        self.assertEqual((out['state'], out['seen'], out['waited_s']), ('accepted', True, 30.0))
        self.assertRegex(out['restarted_at'], r'^2026-12-09T19:45:2\d\+01:00$')
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'accepted', 'seen'])
        self.assertEqual(self.stub.count(f'/api/chargers/{uid(102)}/state'), 4)      # preview, before the send, two looks after

    def test_a_report_of_a_longer_uptime_is_not_a_restart(self):
        self.uptime(uid(102), '212.5')
        self.stub.restart_uptime = '212.6'
        w = self.new(writes=True, verify=45)
        out = w.restart(w.prepare_restart('P02'))
        self.assertEqual((out['state'], out['seen'], out['waited_s']), ('accepted', False, 45.0))
        self.assertEqual(self.lines()[-1]['state'], 'not_seen')
        self.assertRegex(out['note'], 'no proof')

    def test_a_lower_uptime_counts_only_when_it_was_reported_later(self):
        def state(value, at):
            return [{'id': 820, 'value': value, 'at': at}]

        before, sent = state('212.5', '2026-12-09T08:00:00Z'), datetime.datetime(2026, 12, 9, 8, 30, tzinfo=datetime.timezone.utc)
        self.assertIsNotNone(client._restarted(before, state('0.002', '2026-12-09T08:30:40Z'), sent))
        for after in (state('0.002', '2026-12-09T08:00:00Z'), state('0.002', '2026-12-09T07:00:00Z'), state('0.002', None),
                      state('0.002', '2026-12-09T08:29:50Z'),                       # a start from before the send is not this restart
                      state('soon', '2026-12-09T09:00:00Z'), state('212.5', '2026-12-09T09:00:00Z'), []):
            with self.subTest(after=after):
                self.assertIsNone(client._restarted(before, after, sent))
        ahead = state('212.5', '2026-12-09T09:00:00Z')          # a report stamped later than this machine's clock says it is
        self.assertIsNone(client._restarted(ahead, state('0.002', '2026-12-09T08:45:00Z'), sent))

    def test_a_line_that_did_not_reach_the_disk_is_no_line(self):
        plan = self.w.prepare_restart('P02')
        with mock.patch.object(client.os, 'fsync', side_effect=OSError(5, 'Input/output error')), \
                self.assertRaisesRegex(ZaptecError, 'nothing is sent'):
            self.w.restart(plan)
        self.assertEqual(self.commands_sent(), [])

    def test_a_restart_that_was_refused_is_not_mentioned_in_the_next_preview(self):
        self.stub.command_answers = [(403, {}, '')]
        with self.assertRaises(ZaptecError):
            self.w.restart(self.w.prepare_restart('P02'))
        self.assertNotIn('earlier', self.w.prepare_restart('P02'))

    def test_a_line_that_says_sending_with_nothing_after_it_is_an_outcome_nobody_knows(self):
        plan = self.w.prepare_restart('P02')
        with mock.patch.object(self.w, '_send_command', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.w.restart(plan)
        self.assertEqual([e['state'] for e in self.lines()], ['sending'])
        self.assertEqual(self.w.prepare_restart('P02')['earlier']['state'], 'unknown')

    def test_without_an_uptime_from_before_there_is_nothing_to_watch_for(self):
        w = self.new(writes=True, verify=45)
        out = w.restart(w.prepare_restart('P02'))
        self.assertEqual((out['state'], out['seen'], out['waited_s']), ('accepted', False, 0.0))
        self.assertRegex(out['note'], 'no uptime')
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'accepted'])       # not watched: no line says not seen
        self.assertEqual(self.stub.count(f'/api/chargers/{uid(102)}/state'), 2)      # the preview and the look before the send
        self.assertEqual([s for s in self.t.slept if s >= 10], [])

    def test_the_same_uptime_again_is_not_a_restart(self):
        self.uptime(uid(102), '0.002')
        w = self.new(writes=True, verify=30)
        self.assertFalse(w.restart(w.prepare_restart('P02'))['seen'])

    def test_a_restart_that_never_shows_is_said_so_and_is_no_error(self):
        self.stub.restart_lag = None
        self.uptime(uid(102), '212.5')
        out = self.w.restart(self.w.prepare_restart('P02'), wait=30)
        self.assertEqual((out['state'], out['seen'], out['waited_s']), ('accepted', False, 30.0))

    def test_a_wait_of_zero_does_not_watch(self):
        out = self.w.restart(self.w.prepare_restart('P02'))
        self.assertNotIn('seen', out)
        self.assertEqual(self.stub.count(f'/api/chargers/{uid(102)}/state'), 2)      # the preview and the look before the send
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'accepted'])

    def test_a_charger_that_cannot_be_read_while_it_restarts_is_waited_for(self):
        pauses = []

        def sleep(seconds):
            self.t.sleep(seconds)
            if seconds >= 10:
                pauses.append(seconds)
                (self.stub.forbidden.add if len(pauses) == 1 else self.stub.forbidden.discard)(uid(102))

        self.uptime(uid(102), '212.5')
        w = self.new(sleep=sleep, writes=True, verify=90)
        out = w.restart(w.prepare_restart('P02'))
        self.assertEqual((out['seen'], out['waited_s']), (True, 30.0))

    def test_the_next_preview_tells_of_a_restart_whose_outcome_is_unknown(self):
        self.stub.command_answers = ['drop']
        with self.assertRaises(client.ZaptecUnconfirmed):
            self.w.restart(self.w.prepare_restart('P02'))
        self.t.pass_(600)
        plan = self.w.prepare_restart('P02')
        self.assertEqual(plan['earlier']['state'], 'unknown')
        self.assertRegex(plan['earlier']['at'], r'^2026-12-09T19:45:0\d\+01:00$')
        self.assertRegex(' '.join(plan['notes']), 'unknown')
        self.assertNotIn('earlier', self.w.prepare_restart('P04'))
        self.t.pass_(25 * 3600)
        self.assertNotIn('earlier', self.w.prepare_restart('P02'))

    def test_the_next_preview_tells_of_a_restart_that_went_through(self):
        self.w.restart(self.w.prepare_restart('P02'))
        plan = self.w.prepare_restart('P02')
        self.assertEqual(plan['earlier']['state'], 'accepted')
        self.assertNotRegex(' '.join(plan['notes']), 'unknown')

    def test_the_log_is_read_whatever_is_in_it(self):
        self.w.restart(self.w.prepare_restart('P02'))
        self.assertNotIn('older_entries', self.w.write_log())
        with open(self.log, 'ab') as fh:               # one line longer than what is read of the log, then lines that are no entries
            fh.write(b'{"event": "x", "state": "x", "pad": "' + b'a' * 400000 + b'"}\nnot json\n{"state": 5}\n[1]\n\xff\xfe\n'
                     b'{"event": "restart", "state": "seen", "charger": ["P09"], "extra": "kept out", "error": "' + b'e' * 5000 + b'"}\n')
        self.w.restart(self.w.prepare_restart('P04'))
        out = self.w.write_log()
        self.assertEqual([(e['state'], e.get('charger')) for e in out['entries']], [('seen', None), ('sending', 'P04'), ('accepted', 'P04')])
        self.assertEqual((len(out['entries'][0]['error']), 'extra' in out['entries'][0]), (300, False))
        self.assertEqual(out['older_entries'], 'not shown')
        self.assertEqual([e['state'] for e in self.w.write_log(limit=1)['entries']], ['accepted'])
        self.assertEqual(out['log'], self.log)
        self.assertEqual(self.w.prepare_restart('P04')['earlier']['state'], 'accepted')

    def test_a_log_that_is_a_device_or_is_missing_is_not_read(self):
        self.assertEqual(self.new(log='/dev/zero').write_log()['entries'], [])
        self.assertEqual(self.z.write_log()['entries'], [])


class FirmwareHistoryTest(Base):
    def stamp(self, cid, at):
        next(o for o in self.stub.site['states'][cid] if o['stateId'] == 911)['timestamp'] = at

    def test_the_summary_says_since_when_the_firmware_is_the_same(self):
        self.stamp(uid(101), '2025-03-14T08:26:53Z')
        self.assertEqual(self.z.state('P01')['summary']['firmware_since'], '2025-03-14T09:26:53+01:00')

    def test_the_firmware_list_does_not_read_the_chargers_unless_asked(self):
        out = self.z.firmware('garage')
        self.assertNotIn('since', out['chargers'][0])
        self.assertEqual(self.stub.count('/api/chargers'), 1)       # the list of chargers, no state

    def test_with_history_every_charger_says_since_when(self):
        self.stamp(uid(101), '2025-03-14T08:26:53Z')
        out = self.z.firmware('garage', history=True)
        self.assertEqual([(r['charger'], r.get('since')) for r in out['chargers']],
                         [('P01', '2025-03-14T09:26:53+01:00'), ('P02', '2026-12-09T19:40:05+01:00'),
                          ('P03', '2026-12-01T04:00:00+01:00'), ('P04', '2026-12-09T19:40:05+01:00')])
        self.assertEqual(self.stub.count('/api/chargers'), 5)
        self.assertNotIn('since_unknown', out)
        self.assertNotIn('since', self.z.firmware('garage')['chargers'][0])     # the kept list is not written on

    def test_a_charger_whose_state_cannot_be_read_is_named(self):
        self.stub.forbidden.add(uid(102))
        out = self.z.firmware('garage', history=True)
        self.assertEqual(out['since_unknown'], ['P02'])
        self.assertNotIn('since', out['chargers'][1])
        self.assertIn('since', out['chargers'][0])


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = os.path.join(self.tmp.name, '.config', 'zaptec-portal')
        os.makedirs(self.folder)

    def write(self, name, text, mode=0o600):
        path = os.path.join(self.folder, name)
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(text)
        os.chmod(path, mode)
        return path

    def load(self, **env):
        return client.load_config(environ={'HOME': self.tmp.name, **env})

    def test_login_from_the_secrets_file_and_the_rest_by_default(self):
        self.write('secrets.env', 'ZAPTEC_USER=a@example.com\nZAPTEC_PASSWORD="p w"\n')
        cfg = self.load()
        self.assertEqual((cfg.user, cfg.password, cfg.url, cfg.list_cache, cfg.state_cache), ('a@example.com', 'p w', 'https://api.zaptec.com', 3600.0, 60.0))
        self.assertEqual(cfg.cache_dir, os.path.join(self.tmp.name, '.cache', 'zaptec-portal'))

    def test_a_secrets_file_others_can_read_is_refused(self):
        self.write('secrets.env', 'ZAPTEC_USER=a@example.com\nZAPTEC_PASSWORD=p\n', mode=0o644)
        with self.assertRaisesRegex(ZaptecError, 'chmod 600'):
            self.load()

    def test_the_password_does_not_belong_in_the_settings_file(self):
        self.write('settings.env', 'ZAPTEC_PASSWORD=p\n', mode=0o644)
        with self.assertRaisesRegex(ZaptecError, 'secrets file'):
            self.load(ZAPTEC_USER='a@example.com')

    def test_the_environment_wins_and_missing_settings_are_named(self):
        self.write('secrets.env', 'ZAPTEC_USER=a@example.com\nZAPTEC_PASSWORD=p\n')
        self.write('settings.env', 'ZAPTEC_TZ=Europe/Oslo\nZAPTEC_STATE_CACHE=120\n', mode=0o644)
        cfg = self.load(ZAPTEC_USER='b@example.com')
        self.assertEqual((cfg.user, cfg.tz_name, cfg.state_cache), ('b@example.com', 'Europe/Oslo', 120.0))
        os.remove(os.path.join(self.folder, 'secrets.env'))
        with self.assertRaisesRegex(ZaptecError, 'ZAPTEC_PASSWORD'):
            self.load(ZAPTEC_USER='b@example.com')

    @unittest.skipUnless(os.path.exists('/proc/self/environ'), 'needs /proc')
    def test_the_environment_alone_cannot_switch_changes_on(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = {'HOME': self.tmp.name, 'PATH': os.environ.get('PATH', ''), 'ZAPTEC_USER': 'a@example.com', 'ZAPTEC_PASSWORD': 'p',
               'ZAPTEC_WRITES': '1', 'ANYTHING': 'x\nZAPTEC_WRITES=1\n', 'ZAPTEC_SETTINGS': '/proc/self/environ'}
        code = ('from zaptec_portal import client\n'
                'print(client._switch(["/proc/self/environ"]))\n'
                'try:\n'
                '    c = client.load_config(); print(c.writes, client.Zaptec(c).writes_allowed())\n'
                'except client.ZaptecError as e:\n'
                '    print("stopped:", "/proc/self/environ cannot be read as a settings file" in str(e))\n')
        ran = subprocess.run([sys.executable, '-W', 'error', '-c', code], env=env, cwd=root, capture_output=True, text=True, timeout=60)
        self.assertEqual(ran.stdout.split(), ['False', 'stopped:', 'True'], ran.stderr)    # what the system makes up is no settings file
        del env['ZAPTEC_SETTINGS']                                                      # and the variable itself counts for nothing
        code = 'from zaptec_portal import client; c = client.load_config(); print(c.writes, client.Zaptec(c).writes_allowed())'
        ran = subprocess.run([sys.executable, '-W', 'error', '-c', code], env=env, cwd=root, capture_output=True, text=True, timeout=60)
        self.assertEqual(ran.stdout.split(), ['False', 'False'], ran.stderr)

    @unittest.skipUnless(hasattr(os, 'memfd_create'), 'needs memfd_create')
    def test_a_file_that_is_on_no_disk_cannot_hold_the_switch(self):
        fd = os.memfd_create('switch')
        self.addCleanup(os.close, fd)
        os.write(fd, b'ZAPTEC_WRITES=1\n')
        os.fchmod(fd, 0o600)
        for path in (f'/proc/self/fd/{fd}', f'/dev/fd/{fd}'):
            with self.subTest(path=path):
                self.assertFalse(client._switch([path]))
        empty = self.write('empty.env', '')
        with mock.patch.object(client, 'read_env_file', return_value={'ZAPTEC_WRITES': '1'}):
            self.assertFalse(client._switch([empty]))           # text that can be read from a file without a size is on no disk

    def test_a_file_that_does_not_count_takes_the_yes_away_wherever_it_stands(self):
        on = self.write('secrets.env', 'ZAPTEC_WRITES=1\n')
        gone = os.path.join(self.folder, 'not-there.env')
        self.assertTrue(client._switch([on]))
        self.assertTrue(client._switch([on, gone]))                     # a file that is not there says nothing
        self.assertTrue(client._switch([gone, on]))
        self.assertTrue(client._switch([self.write('wide.env', 'ZAPTEC_TZ=UTC\n', 0o664), on]))   # it does not name the switch
        with open(os.path.join(self.folder, 'odd.env'), 'wb') as fh:
            fh.write(b'ZAPTEC_USER=\xff\n')
        pipe = os.path.join(self.folder, 'a-pipe.env')
        os.mkfifo(pipe, 0o600)
        spoiled = [self.write('off.env', 'ZAPTEC_WRITES=0\n', 0o664), self.write('also.env', 'ZAPTEC_WRITES=1\n', 0o664),
                   os.path.join(self.folder, 'odd.env'),                # a file that cannot be read
                   self.folder, pipe]                                   # a folder and a pipe are no settings files
        for path in spoiled:
            with self.subTest(path=path):
                self.assertFalse(client._switch([on, path]))
                self.assertFalse(client._switch([path, on]))

    def test_an_off_is_an_off_however_it_is_written(self):
        on = self.write('secrets.env', 'ZAPTEC_WRITES=1\n')
        offs = ('\ufeffZAPTEC_WRITES=0\n', 'export\tZAPTEC_WRITES=0\n', 'set ZAPTEC_WRITES=0\n', 'ZAPTEC_WRITES: 0\n', 'zaptec_writes=0\n',
                'ZAPTEC_WRITES = 0\n', ' ZAPTEC_WRITES=off\n', 'ZAPTEC_WRITES\n', 'ZAPTEC_WRITES=1 # on\n', 'ZAPTEC_WRITES=1\nZAPTEC_WRITES=0\n',
                'ZAPTEC_WRITES=0\nZAPTEC_WRITES=1\n', 'ZAPTEC_WRITES=1\rZAPTEC_WRITES=0\n', 'NOTE=ZAPTEC_WRITES is off here\n')
        for n, text in enumerate(offs):
            with self.subTest(text=text):
                self.assertFalse(client._switch([on, self.write(f'off{n}.env', text)]))
                self.assertFalse(client._switch([self.write(f'off{n}.env', text), on]))
        yes = ('\ufeffZAPTEC_WRITES=1\n', 'export ZAPTEC_WRITES=1\n', 'export\tZAPTEC_WRITES="1"\n', "ZAPTEC_WRITES = '1'\n",
               '# ZAPTEC_WRITES=0 was here\nZAPTEC_WRITES=1\r\n', '  #ZAPTEC_WRITES=0\nZAPTEC_WRITES=1')
        for n, text in enumerate(yes):
            with self.subTest(text=text):
                self.assertTrue(client._switch([self.write(f'yes{n}.env', text)]))
        self.assertTrue(client._switch([on, self.write('quiet.env', '# ZAPTEC_WRITES=0 was here\nZAPTEC_TZ=Europe/Stockholm\n')]))

    def test_who_may_write_a_file_is_asked_of_the_file_that_is_read(self):
        safe = self.write('safe.env', 'ZAPTEC_TZ=UTC\n')
        wide = self.write('wide.env', 'ZAPTEC_WRITES=1\n', 0o666)
        path, opened = os.path.join(self.folder, 'settings.env'), os.open
        os.symlink(safe, path)

        def swap(name, *args, **kwargs):                                # only while it is opened the name stands for another file
            if name != path:
                return opened(name, *args, **kwargs)
            os.unlink(path)
            os.symlink(wide, path)
            try:
                return opened(name, *args, **kwargs)
            finally:
                os.unlink(path)
                os.symlink(safe, path)

        ignored = []
        with mock.patch.object(client.os, 'open', swap):
            self.assertFalse(client._switch([path], ignored))
        self.assertEqual(os.path.realpath(path), safe)
        self.assertEqual(len(ignored), 1)
        self.assertIn('others than its owner can write it', ignored[0])
        self.assertTrue(client._switch([self.write('good.env', 'ZAPTEC_WRITES=1\n')]))

    def test_a_file_that_is_no_text_is_not_read_as_one(self):
        on, wide = self.write('secrets.env', 'ZAPTEC_WRITES=1\n'), os.path.join(self.folder, 'wide-letters.env')
        with open(wide, 'wb') as fh:
            fh.write('ZAPTEC_WRITES=0\n'.encode('utf-16-le'))           # two bytes a letter and no mark that says so
        os.chmod(wide, 0o600)
        self.assertFalse(client._switch([on, wide]))
        self.assertFalse(client._switch([wide, on]))
        with self.assertRaisesRegex(ZaptecError, 'cannot be read'):
            client.load_config(settings_file=wide, environ={'HOME': self.folder, 'ZAPTEC_USER': 'u', 'ZAPTEC_PASSWORD': 'p'})

    def test_a_path_that_is_none_is_an_off_and_no_fault(self):
        on = self.write('secrets.env', 'ZAPTEC_WRITES=1\n')
        for paths in ([None], [None, on], [on, None], [on, 7.5]):
            with self.subTest(paths=paths):
                self.assertFalse(client._switch(paths))

    def test_a_settings_file_too_large_to_be_one_is_not_read(self):
        on, big = self.write('secrets.env', 'ZAPTEC_WRITES=1\n'), os.path.join(self.folder, 'big.env')
        with open(big, 'wb') as fh:
            fh.truncate(64 * 1024 * 1024)                               # all holes: it costs no disk
        os.chmod(big, 0o600)
        self.assertFalse(client._switch([on, big]))
        with self.assertRaisesRegex(ZaptecError, 'cannot be read'):
            client.load_config(settings_file=big, environ={'HOME': self.folder, 'ZAPTEC_USER': 'u', 'ZAPTEC_PASSWORD': 'p'})

    def test_a_pipe_is_not_waited_for_even_by_the_reader_itself(self):
        pipe, seen = os.path.join(self.folder, 'pipe.env'), []
        os.mkfifo(pipe, 0o600)

        def read():
            try:
                client.read_env_file(pipe)
            except OSError as e:
                seen.append(e)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        reader.join(5)
        self.assertFalse(reader.is_alive())
        self.assertEqual(len(seen), 1)

    def test_a_pipe_in_the_place_of_a_settings_file_is_not_waited_for(self):
        on, pipe = self.write('secrets.env', 'ZAPTEC_WRITES=1\n'), os.path.join(self.folder, 'pipe.env')
        os.mkfifo(pipe, 0o600)
        proc = '/proc/self/status'              # a plain file to stat, and yet no file on a disk
        with mock.patch.object(client, '_env_file',
                               side_effect=lambda path: self.fail('read') if path in (pipe, proc) else ('ZAPTEC_WRITES=1\n', os.stat(on))) as read:
            self.assertFalse(client._switch([on, pipe]))
            self.assertFalse(client._switch([on, proc]))
            self.assertTrue(client._switch([on]))
        self.assertEqual([c.args for c in read.call_args_list], [(on,)] * 3)       # the reader of the switch is the one that was watched

    def test_settings_that_cannot_be_read_are_an_error_that_names_the_file(self):
        folder = os.path.join(self.folder, 'a-folder')
        os.mkdir(folder)
        odd = os.path.join(self.folder, 'odd.env')
        with open(odd, 'wb') as fh:
            fh.write(b'ZAPTEC_USER=\xff\n')
        os.chmod(odd, 0o600)
        for path in (folder, odd):
            with self.subTest(path=path), self.assertRaisesRegex(ZaptecError, 'cannot be read') as caught:
                client.load_config(secrets_file=path, environ={'HOME': self.folder})
        self.assertIn(odd, str(caught.exception))
        with self.assertRaisesRegex(ZaptecError, 'ZAPTEC_TIMEOUT'):
            client.load_config(environ={'HOME': self.folder, 'ZAPTEC_USER': 'u', 'ZAPTEC_PASSWORD': 'p', 'ZAPTEC_TIMEOUT': '0'})

    def test_a_switch_that_does_not_count_is_named_with_the_reason(self):
        self.write('secrets.env', 'ZAPTEC_USER=a@example.com\nZAPTEC_PASSWORD=p\n')
        path = self.write('settings.env', 'ZAPTEC_WRITES=1\n', mode=0o664)
        z = client.Zaptec(self.load())
        with self.assertRaises(ZaptecError) as caught:
            z.writes_on()
        self.assertIn(path, str(caught.exception))
        self.assertIn('others than its owner can write it', str(caught.exception))

    def test_a_switch_in_a_file_others_can_write_does_not_count(self):
        self.write('secrets.env', 'ZAPTEC_USER=a@example.com\nZAPTEC_PASSWORD=p\n')
        path = self.write('settings.env', 'ZAPTEC_WRITES=1\n', mode=0o666)
        self.assertFalse(self.load().writes)
        os.chmod(path, 0o664)
        self.assertFalse(self.load().writes)
        os.chmod(path, 0o644)
        self.assertTrue(self.load().writes)

    def test_the_switch_is_read_from_its_file_again_whenever_it_is_asked_for(self):
        self.write('secrets.env', 'ZAPTEC_USER=a@example.com\nZAPTEC_PASSWORD=p\n')
        self.write('settings.env', 'ZAPTEC_WRITES=1\n', mode=0o644)
        z = client.Zaptec(self.load())
        self.assertTrue(z.writes_allowed())
        self.write('settings.env', '#ZAPTEC_WRITES=1\n', mode=0o644)
        self.assertFalse(z.writes_allowed())
        with self.assertRaisesRegex(ZaptecError, 'ZAPTEC_WRITES=1'):
            z.writes_on()
        self.write('secrets.env', 'ZAPTEC_USER=a@example.com\nZAPTEC_PASSWORD=p\nZAPTEC_WRITES=1\n')
        self.assertTrue(z.writes_allowed())

    def test_changes_are_switched_on_in_a_file_and_never_by_the_environment(self):
        self.write('secrets.env', 'ZAPTEC_USER=a@example.com\nZAPTEC_PASSWORD=p\n')
        self.assertEqual((self.load().writes, self.load().verify), (False, 150.0))
        self.assertFalse(self.load(ZAPTEC_WRITES='1').writes)
        self.assertEqual(self.load().log, os.path.join(self.tmp.name, '.local', 'state', 'zaptec-portal', 'writes.jsonl'))
        self.write('settings.env', 'ZAPTEC_WRITES=1\nZAPTEC_VERIFY=45\nZAPTEC_WRITE_LOG=/somewhere/else.jsonl\n', mode=0o644)
        cfg = self.load(ZAPTEC_WRITES='0')
        self.assertEqual((cfg.writes, cfg.verify, cfg.log), (True, 45.0, '/somewhere/else.jsonl'))

    def test_an_unknown_time_zone_is_refused(self):
        with self.assertRaisesRegex(ZaptecError, 'ZAPTEC_TZ'):
            client.Config(user='u', password='p', tz_name='Mars/Olympus')


class CommandLineTest(Base):
    def run_cli(self, *argv):
        env = {'HOME': self.tmp.name, 'ZAPTEC_URL': self.stub.url, 'ZAPTEC_USER': USER, 'ZAPTEC_PASSWORD': PASSWORD}
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch('sys.stdout', out), mock.patch('sys.stderr', err):
            code = client.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_a_reading_as_json(self):
        code, out, _ = self.run_cli('chargers', 'garage')
        self.assertEqual(code, 0)
        self.assertEqual([c['name'] for c in json.loads(out)['chargers']], ['P01', 'P02', 'P03', 'P04'])

    def test_sessions_of_a_month(self):
        code, out, _ = self.run_cli('sessions', '--month', '2026-11', '--installation', 'garage', '--limit', '1')
        self.assertEqual((code, json.loads(out)['totals']), (0, {'sessions': 6, 'kwh': 72.0}))

    def test_usage_per_charger(self):
        code, out, _ = self.run_cli('usage', '--month', '2026-11', '--installation', 'garage', '--by', 'charger')
        self.assertEqual((code, json.loads(out)['grouped_by']), (0, 'charger'))

    def test_an_error_is_one_line_and_a_failure(self):
        code, out, err = self.run_cli('state', 'nope')
        self.assertEqual((code, out), (1, ''))
        self.assertTrue(err.startswith('zaptec: '))
        self.assertEqual(err.count('\n'), 1)

    def test_an_answer_that_cannot_be_read_is_one_line_too(self):
        self.stub.fail = [(200, {}, json.dumps({'pages': 1, 'data': [{'id': uid(1), 'name': 'x', 'zipCode': 5, 'city': 6}]}))]
        with mock.patch.object(client, '_installation_row', side_effect=TypeError('boom')):
            code, out, err = self.run_cli('installations')
        self.assertEqual((code, out, err.count('\n')), (1, '', 1))
        self.assertTrue(err.startswith('zaptec: '))

    def settings(self, text):
        folder = os.path.join(self.tmp.name, '.config', 'zaptec-portal')
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, 'settings.env'), 'w', encoding='utf-8') as fh:
            fh.write(text)
        os.chmod(os.path.join(folder, 'settings.env'), 0o600)

    def commands_sent(self):
        return [c for c in self.stub.calls if '/sendCommand/' in c['path']]

    def test_a_result_that_cannot_be_printed_goes_to_stderr(self):
        class Gone(io.StringIO):
            def write(self, text):
                raise BrokenPipeError(32, 'Broken pipe')

        self.settings('ZAPTEC_WRITES=1\nZAPTEC_VERIFY=0\n')
        env = {'HOME': self.tmp.name, 'ZAPTEC_URL': self.stub.url, 'ZAPTEC_USER': USER, 'ZAPTEC_PASSWORD': PASSWORD}
        err = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch('sys.stdout', Gone()), mock.patch('sys.stderr', err), \
                mock.patch.object(client, '_terminal', return_value=True), mock.patch.object(client, '_typed', return_value='yes'):
            code = client.main(['restart', 'P02', '--send'])
        self.assertEqual((code, json.loads(err.getvalue().rsplit('send it: ', 1)[1])['state']), (0, 'accepted'))

    def test_an_interrupt_is_one_line_too(self):
        with mock.patch.object(client.Zaptec, 'chargers', side_effect=KeyboardInterrupt):
            code, out, err = self.run_cli('chargers')
        self.assertEqual((code, out, err.strip()), (130, '', 'zaptec: interrupted'))

    def test_without_a_stdout_only_the_result_of_a_send_goes_to_stderr(self):
        self.settings('ZAPTEC_WRITES=1\nZAPTEC_VERIFY=0\n')
        env = {'HOME': self.tmp.name, 'ZAPTEC_URL': self.stub.url, 'ZAPTEC_USER': USER, 'ZAPTEC_PASSWORD': PASSWORD}
        for argv, key in ((['chargers'], None), (['restart', 'P02'], None), (['restart', 'P02', '--send'], 'sent_at')):
            err = io.StringIO()
            with self.subTest(argv=argv), mock.patch.dict(os.environ, env, clear=True), mock.patch('sys.stdout', None), \
                    mock.patch('sys.stderr', err), mock.patch.object(client, '_terminal', return_value=True), \
                    mock.patch.object(client, '_typed', return_value='yes'):
                code = client.main(argv)
                self.assertEqual(code, 0, err.getvalue())
                if key is None:                                 # what was read is not poured into whatever collects errors
                    self.assertEqual(err.getvalue(), '')
                else:
                    self.assertIn(key, json.loads(err.getvalue().rsplit('send it: ', 1)[-1]))

    def test_an_interrupt_while_the_answer_is_written_is_one_line_too(self):
        with mock.patch.object(client, '_emit', side_effect=KeyboardInterrupt):
            code, out, err = self.run_cli('chargers')
        self.assertEqual((code, out, err.strip()), (130, '', 'zaptec: interrupted'))
        with mock.patch.object(argparse.ArgumentParser, 'parse_args', side_effect=KeyboardInterrupt):
            code, out, err = self.run_cli('chargers')
        self.assertEqual((code, out, err.strip()), (130, '', 'zaptec: interrupted'))

    def test_a_fault_in_the_program_is_one_line_too(self):
        with mock.patch.object(client.Zaptec, 'chargers', side_effect=RuntimeError('boom')):
            code, out, err = self.run_cli('chargers')
        self.assertEqual((code, out, len(err.strip().splitlines())), (4, '', 1))
        self.assertIn('RuntimeError', err)

    def test_a_charger_without_a_name_or_a_serial_number_goes_by_its_id(self):
        self.settings('ZAPTEC_WRITES=1\nZAPTEC_VERIFY=0\n')
        self.stub.site['chargers'][1].update(name=None, deviceId=None)
        with mock.patch.object(client, '_terminal', return_value=True), mock.patch.object(client, '_typed', return_value='yes'):
            code, out, err = self.run_cli('restart', uid(102), '--send')
        self.assertEqual((code, json.loads(out)['charger']), (0, uid(102)), err)

    def test_restart_without_send_is_a_preview(self):
        self.settings('ZAPTEC_WRITES=1\nZAPTEC_VERIFY=0\n')
        code, out, _ = self.run_cli('restart', 'P02')
        self.assertEqual((code, json.loads(out)['command'], json.loads(out)['writes']), (0, 'restart', 'on'))
        self.assertEqual(self.commands_sent(), [])

    def test_send_takes_a_person_at_a_terminal_who_types_yes(self):
        self.settings('ZAPTEC_WRITES=1\nZAPTEC_VERIFY=0\n')
        code, out, err = self.run_cli('restart', 'P02', '--send')              # not at a terminal
        self.assertEqual((code, out), (1, ''))
        self.assertIn('terminal', err)
        with mock.patch.object(client, '_terminal', return_value=True), mock.patch.object(client, '_typed', return_value='y'):
            code, out, err = self.run_cli('restart', 'P02', '--send')
        self.assertEqual((code, out), (1, ''))
        self.assertIn('not sent', err)
        self.assertEqual(self.commands_sent(), [])
        with mock.patch.object(client, '_terminal', return_value=True), mock.patch.object(client, '_typed', return_value='yes'):
            code, out, err = self.run_cli('restart', 'P02', '--send')
        self.assertEqual((code, json.loads(out)['state']), (0, 'accepted'))
        self.assertIn('P02', err)                                               # the preview and the question went to the person
        self.assertEqual(self.stub.commands, [(uid(102), 102)])
        code, out, _ = self.run_cli('log')
        self.assertEqual([e['state'] for e in json.loads(out)['entries']], ['sending', 'accepted'])

    def test_an_interrupt_during_the_watch_still_gives_the_result_and_ends_well(self):
        self.settings('ZAPTEC_WRITES=1\n')
        self.stub.site['states'][uid(102)].append({'chargerId': uid(102), 'stateId': 820, 'stateName': None, 'valueAsString': '212.5',
                                                   'timestamp': '2026-12-09T08:00:00Z'})
        with mock.patch.object(client, '_terminal', return_value=True), mock.patch.object(client, '_typed', return_value='yes'), \
                mock.patch.object(client.Zaptec, '_watch', side_effect=KeyboardInterrupt) as watch:
            code, out, err = self.run_cli('restart', 'P02', '--send')
        self.assertEqual(watch.call_count, 1)
        self.assertEqual((code, json.loads(out)['state']), (0, 'accepted'))
        self.assertIn('interrupted', json.loads(out)['note'])
        self.assertEqual(self.stub.commands, [(uid(102), 102)])

    def test_send_while_changes_are_off_says_so_before_it_asks(self):
        with mock.patch.object(client, '_terminal', return_value=True), mock.patch.object(client, '_typed', side_effect=AssertionError('asked')):
            code, _, err = self.run_cli('restart', 'P02', '--send')
        self.assertEqual(code, 1)
        self.assertIn('ZAPTEC_WRITES=1', err)

    def test_an_outcome_nobody_knows_has_its_own_exit_code(self):
        self.settings('ZAPTEC_WRITES=1\nZAPTEC_VERIFY=0\n')
        self.stub.command_answers = ['drop']
        with mock.patch.object(client, '_terminal', return_value=True), mock.patch.object(client, '_typed', return_value='yes'):
            code, out, err = self.run_cli('restart', 'P02', '--send')
        self.assertEqual((code, out), (3, ''))
        self.assertIn('may or may not', err)

    def test_a_result_is_printed_whatever_the_terminal_can_show(self):
        self.settings('ZAPTEC_WRITES=1\nZAPTEC_VERIFY=0\n')
        self.stub.site['chargers'][1]['name'] = 'Gäst 2'
        env = {'HOME': self.tmp.name, 'ZAPTEC_URL': self.stub.url, 'ZAPTEC_USER': USER, 'ZAPTEC_PASSWORD': PASSWORD}
        raw = io.BytesIO()
        out = io.TextIOWrapper(raw, encoding='ascii')
        with mock.patch.dict(os.environ, env, clear=True), mock.patch('sys.stdout', out), mock.patch('sys.stderr', io.StringIO()), \
                mock.patch.object(client, '_terminal', return_value=True), mock.patch.object(client, '_typed', return_value='yes'):
            code = client.main(['restart', 'Gäst 2', '--send'])
            out.flush()
        self.assertEqual((code, json.loads(raw.getvalue())['charger']), (0, 'Gäst 2'))
        self.assertEqual(self.stub.commands, [(uid(102), 102)])

    def test_no_terminal_at_all_is_no_terminal(self):
        with mock.patch('sys.stdin', None):
            self.assertFalse(client._terminal())

    def test_firmware_with_history(self):
        code, out, _ = self.run_cli('firmware', 'garage', '--history')
        self.assertEqual((code, 'since' in json.loads(out)['chargers'][0]), (0, True))

    def test_forget_removes_the_kept_token(self):
        self.run_cli('installations')
        token = os.path.join(self.tmp.name, '.cache', 'zaptec-portal', 'token.json')
        self.assertTrue(os.path.exists(token))
        self.assertEqual(self.run_cli('forget')[0], 0)
        self.assertFalse(os.path.exists(token))


if __name__ == '__main__':
    unittest.main()
