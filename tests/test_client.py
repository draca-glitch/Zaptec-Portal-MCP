"""The client against the stand-in for the Zaptec API (stub_api.py) and the made-up site."""
import datetime
import email.utils
import io
import json
import math
import os
import stat
import sys
import tempfile
import unittest
import urllib.parse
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
        self.t = FakeTime()
        self.z = self.new()

    def new(self, **changes):
        settings = {'url': self.stub.url, 'user': USER, 'password': PASSWORD, 'cache_dir': self.cache, **changes}
        return client.Zaptec(client.Config(**settings), clock=self.t.clock, sleep=self.t.sleep, monotonic=self.t.monotonic)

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
                        'temperature_c': 31.5, 'firmware': '4.2.1'}})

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

    def test_forget_removes_the_kept_token(self):
        self.run_cli('installations')
        token = os.path.join(self.tmp.name, '.cache', 'zaptec-portal', 'token.json')
        self.assertTrue(os.path.exists(token))
        self.assertEqual(self.run_cli('forget')[0], 0)
        self.assertFalse(os.path.exists(token))


if __name__ == '__main__':
    unittest.main()
