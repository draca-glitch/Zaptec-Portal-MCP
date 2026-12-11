"""Pausing and resuming a charge, and the available current of an installation, against the
stand-in for the Zaptec API: the client, the command line and the MCP tools."""
import io
import errno
import json
import math
import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_client  # noqa: E402
import test_server  # noqa: E402
from site_data import GARAGE, GUESTS, uid  # noqa: E402
from zaptec_portal import client, server  # noqa: E402
from zaptec_portal.client import ZaptecError  # noqa: E402


class Changes(test_client.Base):
    def setUp(self):
        super().setUp()
        self.w = self.new(writes=True, verify=0)

    def lines(self):
        with open(self.log, encoding='utf-8') as fh:
            return [json.loads(line) for line in fh]

    def commands_sent(self):
        return [c for c in self.stub.calls if '/sendCommand/' in c['path']]

    def updates_sent(self):
        return [c for c in self.stub.calls if c['method'] == 'POST' and c['path'].endswith('/update')]

    def observe(self, cid, number, value):
        next(o for o in self.stub.site['states'][cid] if o['stateId'] == number)['valueAsString'] = value

    def garage(self):
        return next(r for r in self.stub.site['installations'] if r['id'] == GARAGE)


class PauseTest(Changes):
    def test_a_preview_sends_nothing_and_says_what_a_pause_does(self):
        plan = self.w.prepare_pause('P01')
        self.assertEqual((plan['command'], plan['charger'], plan['device_id'], plan['id']), ('pause', 'P01', 'ZPR000101', uid(101)))
        self.assertEqual((plan['now']['mode'], plan['now']['online'], plan['now']['final_stop'], plan['writes']),
                         ('charging', True, False, 'on'))
        self.assertRegex(' '.join(plan['notes']), 'resume')
        self.assertEqual(self.commands_sent(), [])
        self.assertFalse(os.path.exists(self.log))

    def test_a_pause_is_only_for_a_charger_that_is_charging(self):
        for charger in ('P02', 'P04', 'P03'):               # disconnected, paused already, offline and disconnected
            with self.subTest(charger=charger), self.assertRaisesRegex(ZaptecError, 'not charging'):
                self.w.prepare_pause(charger)
        self.assertEqual(self.commands_sent(), [])

    def test_a_pause_takes_the_name_of_the_charger_in_full(self):
        with self.assertRaisesRegex(ZaptecError, 'no charger'):
            self.w.prepare_pause('01')

    def test_a_pause_goes_out_once_without_a_body_and_is_logged_before_and_after(self):
        out = self.w.pause(self.w.prepare_pause('P01'))
        self.assertEqual([(c['method'], c['path'], c['body']) for c in self.commands_sent()],
                         [('POST', f'/api/chargers/{uid(101)}/sendCommand/506', None)])
        self.assertEqual(self.stub.commands, [(uid(101), 506)])
        self.assertEqual((out['state'], out['charger'], out['command']), ('accepted', 'P01', 'pause'))
        self.assertEqual([(e['state'], e['event'], e['charger'], e['charger_id']) for e in self.lines()],
                         [('sending', 'pause', 'P01', uid(101)), ('accepted', 'pause', 'P01', uid(101))])

    def test_nothing_is_sent_while_changes_are_switched_off(self):
        plan = self.z.prepare_pause('P01')
        self.assertRegex(plan['writes'], '^off')
        with self.assertRaisesRegex(ZaptecError, 'ZAPTEC_WRITES=1'):
            self.z.pause(plan)
        self.assertEqual(self.commands_sent(), [])
        self.assertFalse(os.path.exists(self.log))

    def test_a_pause_is_seen_when_the_charger_reports_the_stop(self):
        w = self.new(writes=True, verify=60)
        out = w.pause(w.prepare_pause('P01'))
        self.assertEqual((out['state'], out['seen'], out['waited_s']), ('accepted', True, 15.0))
        self.assertRegex(out['paused_at'], r'^2026-12-09T19:45:0\d\+01:00$')
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'accepted', 'seen'])
        self.assertEqual(w.state('P01')['summary']['mode'], 'connected, finished')      # what is kept of before is not shown

    def test_a_pause_that_never_shows_is_said_so_and_is_no_error(self):
        self.stub.command_lag = None
        w = self.new(writes=True, verify=30)
        out = w.pause(w.prepare_pause('P01'))
        self.assertEqual((out['state'], out['seen'], out['waited_s']), ('accepted', False, 30.0))
        self.assertRegex(out['note'], 'no proof')
        self.assertNotIn('paused_at', out)
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'accepted', 'not_seen'])

    def test_a_charger_that_stopped_charging_since_the_preview_needs_a_new_preview(self):
        plan = self.w.prepare_pause('P01')
        self.observe(uid(101), 710, '5')
        with self.assertRaisesRegex(ZaptecError, 'new preview'):
            self.w.pause(plan)
        self.assertEqual(self.commands_sent(), [])

    def test_the_plan_of_one_change_is_not_taken_for_another(self):
        for make, send in ((self.w.prepare_restart, self.w.pause), (self.w.prepare_pause, self.w.restart),
                           (self.w.prepare_pause, self.w.resume), (self.w.prepare_pause, self.w.set_current)):
            with self.subTest(send=send.__name__), self.assertRaisesRegex(ZaptecError, 'takes the plan'):
                send(make('P01'))
        self.assertEqual(self.commands_sent() + self.updates_sent(), [])

    def test_a_plan_whose_command_was_changed_on_the_way_counts_for_nothing(self):
        plan = self.w.prepare_pause('P01')
        with self.assertRaisesRegex(ZaptecError, 'as it gave it'):
            self.w.restart({**plan, 'command': 'restart'})
        self.assertEqual(self.commands_sent(), [])

    def test_what_the_charger_refuses_is_refused_and_not_unknown(self):
        plan = self.w.prepare_pause('P01')
        self.stub.command_answers = [(500, {}, '{"Code": 528, "Details": "The device rejected the command"}')]
        with self.assertRaisesRegex(ZaptecError, 'refused') as caught:
            self.w.pause(plan)
        self.assertNotIsInstance(caught.exception, client.ZaptecUnconfirmed)
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'refused'])
        self.assertEqual(self.stub.commands, [])

    def test_an_answer_that_never_arrives_is_unknown_and_is_not_sent_again(self):
        self.stub.command_answers = ['drop']
        with self.assertRaisesRegex(client.ZaptecUnconfirmed, 'may or may not') as caught:
            self.w.pause(self.w.prepare_pause('P01'))
        self.assertNotIn('uptime', str(caught.exception))       # what to look for afterwards is said for this change
        self.assertIn('final stop', str(caught.exception))
        self.assertEqual(len(self.commands_sent()), 1)
        self.assertEqual([(e['state'], e['event']) for e in self.lines()], [('sending', 'pause'), ('unknown', 'pause')])

    def test_the_next_preview_tells_of_a_pause_whose_outcome_is_unknown(self):
        self.stub.command_answers = ['drop']
        with self.assertRaises(client.ZaptecUnconfirmed):
            self.w.pause(self.w.prepare_pause('P01'))
        plan = self.w.prepare_pause('P01')
        self.assertEqual(plan['earlier']['state'], 'unknown')
        self.assertRegex(' '.join(plan['notes']), 'pause of charging .* unknown')
        self.assertNotIn('earlier', self.w.prepare_restart('P01'))      # a restart is told of restarts

    def test_only_the_commands_of_this_program_leave(self):
        token = self.w._bearer()
        for number in (201, 10000, 501, 502, 708, '506', True):
            with self.subTest(number=number), self.assertRaisesRegex(ZaptecError, 'does not send'):
                self.w._send_command(uid(102), number, token, {'event': 'other'}, None, 'the other')
        self.assertEqual(self.commands_sent(), [])


class ResumeTest(Changes):
    def test_a_resume_is_only_for_a_charge_that_was_paused(self):
        plan = self.w.prepare_resume('P04')
        self.assertEqual((plan['command'], plan['charger'], plan['now']['mode'], plan['now']['final_stop']),
                         ('resume', 'P04', 'connected, finished', True))
        for charger in ('P01', 'P02'):                      # charging, disconnected
            with self.subTest(charger=charger), self.assertRaisesRegex(ZaptecError, 'not paused'):
                self.w.prepare_resume(charger)
        self.observe(uid(104), 718, '0')                    # finished by itself: the car is full
        with self.assertRaisesRegex(ZaptecError, 'not paused'):
            self.w.prepare_resume('P04')
        self.assertEqual(self.commands_sent(), [])

    def test_a_resume_goes_out_once_and_is_seen_when_the_stop_is_lifted(self):
        w = self.new(writes=True, verify=60)
        out = w.resume(w.prepare_resume('P04'))
        self.assertEqual([(c['method'], c['path'], c['body']) for c in self.commands_sent()],
                         [('POST', f'/api/chargers/{uid(104)}/sendCommand/507', None)])
        self.assertEqual((out['state'], out['command'], out['seen'], out['waited_s']), ('accepted', 'resume', True, 15.0))
        self.assertRegex(out['resumed_at'], r'^2026-12-09T19:45:0\d\+01:00$')
        self.assertEqual([(e['state'], e['event']) for e in self.lines()],
                         [('sending', 'resume'), ('accepted', 'resume'), ('seen', 'resume')])

    def test_a_stop_that_was_lifted_since_the_preview_needs_a_new_preview(self):
        plan = self.w.prepare_resume('P04')
        self.observe(uid(104), 718, '0')
        with self.assertRaisesRegex(ZaptecError, 'new preview'):
            self.w.resume(plan)
        self.assertEqual(self.commands_sent(), [])

    def test_a_pause_and_then_a_resume(self):
        w = self.new(writes=True, verify=60)
        self.assertTrue(w.pause(w.prepare_pause('P01'))['seen'])
        self.assertTrue(w.resume(w.prepare_resume('P01'))['seen'])
        self.assertEqual(self.stub.commands, [(uid(101), 506), (uid(101), 507)])
        self.assertEqual(w.state('P01')['summary']['mode'], 'charging')


class CurrentTest(Changes):
    def test_a_preview_sends_nothing_and_shows_what_is_set_now(self):
        plan = self.w.prepare_current(32, 'garage')
        self.assertEqual((plan['command'], plan['installation'], plan['id'], plan['writes']), ('current', 'Brf Exempel garage', GARAGE, 'on'))
        self.assertEqual((plan['now']['available_current_a'], plan['now']['max_current_a'], plan['set']), (50.0, 63.0, {'available_current_a': 32}))
        self.assertRegex(' '.join(plan['notes']), '15 minutes')
        self.assertEqual(self.updates_sent(), [])
        self.assertFalse(os.path.exists(self.log))

    def test_the_installation_is_named_where_the_login_sees_more_than_one(self):
        with self.assertRaisesRegex(ZaptecError, 'which installation'):
            self.w.prepare_current(32)

    def test_a_current_is_a_number_from_zero_to_the_maximum_of_the_installation(self):
        for amps in (-1, 63.5, 1000, True, '32', None, math.nan, math.inf, [32]):
            with self.subTest(amps=amps), self.assertRaisesRegex(ZaptecError, 'from 0 to 63'):
                self.w.prepare_current(amps, 'garage')
        with self.assertRaisesRegex(ZaptecError, 'already'):
            self.w.prepare_current(50, 'garage')
        self.assertEqual(self.w.prepare_current(63, 'garage')['set'], {'available_current_a': 63})
        self.assertRegex(' '.join(self.w.prepare_current(0, 'garage')['notes']), 'no car charges')
        self.assertEqual(self.updates_sent(), [])

    def test_a_current_goes_out_once_as_json_and_is_read_back(self):
        out = self.w.set_current(self.w.prepare_current(32, 'garage'))
        self.assertEqual([(c['path'], c['body'], c['type']) for c in self.updates_sent()],
                         [(f'/api/installation/{GARAGE}/update', {'availableCurrent': 32}, 'application/json')])
        self.assertEqual(self.stub.updates, [(GARAGE, {'availableCurrent': 32})])
        self.assertEqual((out['state'], out['command'], out['installation'], out['set_a'], out['seen']),
                         ('accepted', 'current', 'Brf Exempel garage', 32, True))
        self.assertEqual(out['now']['available_current_a'], 32.0)
        self.assertEqual([(e['state'], e['event'], e['installation'], e['installation_id'], e.get('amps')) for e in self.lines()],
                         [('sending', 'current', 'Brf Exempel garage', GARAGE, 32), ('accepted', 'current', 'Brf Exempel garage', GARAGE, 32),
                          ('seen', 'current', 'Brf Exempel garage', GARAGE, 32)])
        self.assertEqual(self.w.installation('garage')['available_current_a'], 32.0)        # and what was kept is let go
        self.assertEqual(self.w.installations()['installations'][0]['available_current_a'], 32.0)

    def test_nothing_is_sent_while_changes_are_switched_off(self):
        plan = self.z.prepare_current(32, 'garage')
        self.assertRegex(plan['writes'], '^off')
        with self.assertRaisesRegex(ZaptecError, 'ZAPTEC_WRITES=1'):
            self.z.set_current(plan)
        self.assertEqual(self.updates_sent(), [])
        self.assertFalse(os.path.exists(self.log))

    def test_a_second_change_waits_fifteen_minutes(self):
        self.w.set_current(self.w.prepare_current(32, 'garage'))
        self.t.pass_(14 * 60)
        with self.assertRaisesRegex(ZaptecError, '15 minutes'):
            self.w.prepare_current(40, 'garage')
        self.assertEqual(self.w.prepare_current(10, 'gäst')['set'], {'available_current_a': 10})      # another installation
        self.t.pass_(61)
        self.w.set_current(self.w.prepare_current(40, 'garage'))
        self.assertEqual([b for _, b in self.stub.updates], [{'availableCurrent': 32}, {'availableCurrent': 40}])

    def test_the_fifteen_minutes_are_asked_again_at_the_send(self):
        plan = self.w.prepare_current(32, 'garage')
        other = self.new(writes=True, verify=0)
        other.set_current(other.prepare_current(40, 'garage'))
        self.garage().update({'availableCurrent': 50.0, 'availableCurrentPhase1': 50.0, 'availableCurrentPhase2': 50.0, 'availableCurrentPhase3': 50.0})
        with self.assertRaisesRegex(ZaptecError, '15 minutes'):
            self.w.set_current(plan)
        self.assertEqual(len(self.updates_sent()), 1)

    def test_a_change_whose_outcome_is_unknown_counts_for_the_fifteen_minutes(self):
        self.stub.update_answers = ['drop']
        with self.assertRaisesRegex(client.ZaptecUnconfirmed, 'may or may not') as caught:
            self.w.set_current(self.w.prepare_current(32, 'garage'))
        self.assertIn('available current', str(caught.exception))
        self.assertEqual(len(self.updates_sent()), 1)
        self.assertEqual([(e['state'], e['event']) for e in self.lines()], [('sending', 'current'), ('unknown', 'current')])
        with self.assertRaisesRegex(ZaptecError, '15 minutes'):
            self.w.prepare_current(40, 'garage')

    def test_a_change_that_was_refused_counts_for_the_fifteen_minutes_too(self):
        self.garage()['currentUserRoles'] = 1
        with self.assertRaisesRegex(ZaptecError, '403') as caught:
            self.w.set_current(self.w.prepare_current(32, 'garage'))
        self.assertNotIsInstance(caught.exception, client.ZaptecUnconfirmed)
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'refused'])
        with self.assertRaisesRegex(ZaptecError, '15 minutes'):
            self.w.prepare_current(40, 'garage')
        client._SENT_HERE.clear()                   # as another program sees it: by the log
        with self.assertRaisesRegex(ZaptecError, 'refused it.*15 minutes'):
            self.w.prepare_current(40, 'garage')
        self.t.pass_(901)
        self.assertEqual(self.w.prepare_current(40, 'garage')['set'], {'available_current_a': 40})

    def test_a_current_that_was_changed_since_the_preview_needs_a_new_preview(self):
        plan = self.w.prepare_current(32, 'garage')
        self.garage()['availableCurrent'] = 40.0
        with self.assertRaisesRegex(ZaptecError, 'new preview'):
            self.w.set_current(plan)
        self.assertEqual(self.updates_sent(), [])

    def test_a_plan_is_good_once_as_it_was_given_and_for_ten_minutes(self):
        plan = self.w.prepare_current(32, 'garage')
        with self.assertRaisesRegex(ZaptecError, 'as it gave it'):
            self.w.set_current({**plan, 'set': {'available_current_a': 60}})
        with self.assertRaisesRegex(ZaptecError, 'new preview'):       # the try above used it up
            self.w.set_current(plan)
        plan = self.w.prepare_current(32, 'garage')
        self.t.pass_(601)
        with self.assertRaisesRegex(ZaptecError, 'ten minutes'):
            self.w.set_current(plan)
        with self.assertRaisesRegex(ZaptecError, 'takes the plan'):
            self.w.set_current({'command': 'current', 'id': GARAGE, 'now': {}, 'set': {'available_current_a': 32}})
        self.assertEqual(self.updates_sent(), [])

    def test_a_yes_after_which_the_old_value_still_stands_is_said_so(self):
        self.stub.update_sticks = False
        out = self.w.set_current(self.w.prepare_current(32, 'garage'))
        self.assertEqual((out['state'], out['seen'], out['now']['available_current_a']), ('accepted', False, 50.0))
        self.assertRegex(out['note'], 'another system')
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'accepted', 'not_seen'])

    def test_a_fault_of_the_service_is_unknown_and_is_not_tried_again(self):
        self.stub.update_answers = [(503, {}, '')]
        with self.assertRaises(client.ZaptecUnconfirmed):
            self.w.set_current(self.w.prepare_current(32, 'garage'))
        self.assertEqual(len(self.updates_sent()), 1)

    def test_without_a_log_nothing_is_sent(self):
        plan = self.w.prepare_current(32, 'garage')
        os.makedirs(self.log)                               # a folder where the log should be
        with self.assertRaisesRegex(ZaptecError, 'log'):
            self.w.set_current(plan)
        self.assertEqual(self.updates_sent(), [])

    def test_an_installation_of_another_login_is_not_reached(self):
        self.assertEqual(self.w.prepare_current(10, GUESTS)['id'], GUESTS)
        with self.assertRaisesRegex(ZaptecError, 'no installation'):
            self.w.prepare_current(10, uid(3))


class CheckedTest(Changes):
    """What an independent check of 0.3.0 found, each as the case that showed it."""

    def state_rows(self, cid, number, *pairs):
        rows = self.stub.site['states'][cid]
        rows[:] = [r for r in rows if r['stateId'] != number]
        rows += [{'chargerId': cid, 'stateId': number, 'stateName': None, 'valueAsString': v, 'timestamp': at} for v, at in pairs]

    def test_a_number_that_lies_about_itself_is_no_number_of_amperes(self):
        class Lying(float):
            __le__ = __ge__ = lambda s, o: True
            __lt__ = __eq__ = lambda s, o: False
            __hash__ = float.__hash__

        class Minus(int):
            __le__ = __ge__ = lambda s, o: True

        for amps in (Lying(1000.0), Minus(-5), True, '32', math.nan, math.inf, 10 ** 400, -1, 64):
            with self.subTest(amps=amps), self.assertRaisesRegex(ZaptecError, 'from 0 to 63'):
                self.w.prepare_current(amps, 'garage')
        self.assertEqual(self.updates_sent(), [])

    def test_minus_zero_is_sent_as_zero(self):
        self.w.set_current(self.w.prepare_current(-0.0, 'garage'))
        self.assertEqual([json.dumps(u[1]) for u in self.stub.updates], ['{"availableCurrent": 0.0}'])

    def test_the_number_of_a_refused_command_on_an_update_is_no_refusal(self):
        self.stub.update_answers = [(200, {}, '{"Code": 528}')]
        with self.assertRaises(client.ZaptecUnconfirmed):
            self.w.set_current(self.w.prepare_current(32, 'garage'))
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'unknown'])
        with self.assertRaisesRegex(ZaptecError, '15 minutes'):
            self.w.prepare_current(40, 'garage')

    def test_a_refused_update_speaks_of_the_installation(self):
        self.stub.update_answers = [(403, {}, '')]
        with self.assertRaisesRegex(ZaptecError, 'role on the installation'):
            self.w.set_current(self.w.prepare_current(32, 'garage'))

    def test_of_two_reports_of_the_mode_the_newest_counts(self):
        self.state_rows(uid(101), 710, ('5', '2026-12-09T18:44:00Z'), ('3', '2026-12-01T10:00:00Z'))
        with self.assertRaisesRegex(ZaptecError, 'not charging'):
            self.w.prepare_pause('P01')

    def test_a_mode_in_other_digits_is_no_mode(self):
        self.observe(uid(101), 710, '\u0663')
        with self.assertRaisesRegex(ZaptecError, 'not charging'):
            self.w.prepare_pause('P01')

    def test_a_stop_reported_before_the_send_gives_no_time_for_the_pause(self):
        sent = client.parse_time('2026-12-09T18:30:00Z')
        old = [{'id': 718, 'value': '1', 'at': '2020-01-01T00:00:00Z'}, {'id': 710, 'value': '5', 'at': '2026-12-09T18:31:00Z'}]
        self.assertIs(client._turned('pause', [{'id': 718, 'value': '0', 'at': None}], old, sent), True)
        self.assertIsNone(client._turned('pause', [{'id': 718, 'value': '0', 'at': '2026-12-09T18:00:00Z'}], old, sent))
        new = [{'id': 718, 'value': '1', 'at': '2026-12-09T18:30:05Z'}, {'id': 710, 'value': '5', 'at': '2026-12-09T18:30:05Z'}]
        self.assertEqual(client._turned('pause', [{'id': 718, 'value': '0', 'at': '2026-12-09T18:00:00Z'}], new, sent),
                         client.parse_time('2026-12-09T18:30:05Z'))

    def test_a_pause_is_not_seen_while_the_charger_still_charges(self):
        sent = client.parse_time('2026-12-09T18:30:00Z')
        after = [{'id': 718, 'value': '1', 'at': '2026-12-09T18:30:05Z'}, {'id': 710, 'value': '3', 'at': '2026-12-09T18:30:05Z'}]
        self.assertIsNone(client._turned('pause', [{'id': 718, 'value': '0', 'at': '2026-12-09T18:00:00Z'}], after, sent))

    def test_what_was_so_before_the_send_is_not_seen_as_done(self):
        before = [{'id': 718, 'value': '1', 'at': '2026-12-09T18:00:00Z'}, {'id': 710, 'value': '5', 'at': '2026-12-09T18:00:00Z'}]
        sent = client.parse_time('2026-12-09T18:30:00Z')
        self.assertIsNone(client._turned('pause', before, before, sent))
        after = [{'id': 718, 'value': '0', 'at': '2026-12-09T18:31:00Z'}, {'id': 718, 'value': '1', 'at': '2026-12-09T17:00:00Z'}]
        self.assertIsNone(client._turned('pause', [{'id': 718, 'value': '0', 'at': '2026-12-09T18:00:00Z'}], after, sent))

    def test_the_state_is_asked_anew_after_a_pause(self):
        self.w.pause(self.w.prepare_pause('P01'))
        calls = len(self.stub.calls)
        self.w.state('P01')
        self.assertGreater(len(self.stub.calls), calls)

    def test_a_current_that_one_phase_does_not_show_is_not_seen(self):
        self.stub.update_phases = False
        out = self.w.set_current(self.w.prepare_current(32, 'garage'))
        self.assertEqual((out['state'], out['seen']), ('accepted', False))

    def test_a_truth_value_from_the_service_is_no_current(self):
        self.garage()['availableCurrent'] = True
        plan = self.w.prepare_current(1, 'garage')
        self.stub.update_sticks = False
        self.assertIs(self.w.set_current(plan)['seen'], False)

    def test_the_fifteen_minutes_to_the_second(self):
        self.w.set_current(self.w.prepare_current(32, 'garage'))
        self.t.pass_(899)
        with self.assertRaisesRegex(ZaptecError, '15 minutes'):
            self.w.prepare_current(40, 'garage')
        self.t.pass_(2)
        self.w.prepare_current(40, 'garage')

    def test_a_line_that_only_says_sending_counts_for_the_fifteen_minutes(self):
        self.w.set_current(self.w.prepare_current(32, 'garage'))
        first = self.lines()[0]
        with open(self.log, 'w', encoding='utf-8') as fh:
            fh.write(json.dumps(first) + '\n')
        with self.assertRaisesRegex(ZaptecError, '15 minutes'):
            self.w.prepare_current(40, 'garage')

    def test_a_log_that_grew_past_what_is_read_does_not_free_the_fifteen_minutes(self):
        self.w.set_current(self.w.prepare_current(32, 'garage'))
        at = self.lines()[0]['at']
        with open(self.log, 'a', encoding='utf-8') as fh:
            for i in range(1300):
                fh.write(json.dumps({'at': at, 'event': 'restart', 'state': 'refused', 'id': '%08x' % i,
                                     'charger_id': uid(101), 'error': 'x' * 150}) + '\n')
        self.t.pass_(60)
        with self.assertRaisesRegex(ZaptecError, 'grew faster|15 minutes'):
            self.w.prepare_current(40, 'garage')
        self.assertEqual(len(self.updates_sent()), 1)

    def test_a_log_that_cannot_be_read_does_not_free_the_fifteen_minutes(self):
        plan = self.w.prepare_current(32, 'garage')
        os.makedirs(os.path.dirname(self.log), exist_ok=True)
        os.mkfifo(self.log)
        with self.assertRaisesRegex(ZaptecError, 'cannot be (read|opened)'):
            self.w.set_current(plan)
        self.assertEqual(self.updates_sent(), [])

    def test_two_senders_do_not_both_find_the_fifteen_minutes_free(self):
        a, b = self.new(writes=True, verify=0), self.new(writes=True, verify=0)
        pa, pb = a.prepare_current(32, 'garage'), b.prepare_current(40, 'garage')
        self.stub.update_sticks = False
        asked, inner = a._too_soon, []

        def meanwhile(*args):
            asked(*args)
            try:
                b.set_current(pb)
            except ZaptecError as e:
                inner.append(str(e))

        with mock.patch.object(a, '_too_soon', side_effect=meanwhile):
            a.set_current(pa)
        self.assertEqual([u[1] for u in self.stub.updates], [{'availableCurrent': 32}])
        self.assertRegex(inner[0], 'being sent from here right now')

    def test_the_switch_taken_out_after_the_line_stops_a_current_too(self):
        path = os.path.join(self.tmp.name, 'switch.env')
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write('ZAPTEC_WRITES=1\n')
        os.chmod(path, 0o600)
        w = self.new(writes=False, switch_files=(path,))
        plan, line = w.prepare_current(32, 'garage'), w._log_or_stop

        def line_then_off(entry, zone, *rest):
            line(entry, zone, *rest)
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write('#ZAPTEC_WRITES=1\n')

        with mock.patch.object(w, '_log_or_stop', side_effect=line_then_off), self.assertRaisesRegex(ZaptecError, 'not sent'):
            w.set_current(plan)
        self.assertEqual(self.updates_sent(), [])
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'not_sent'])

    def test_a_preview_or_a_login_that_runs_out_while_the_installation_is_read_sends_nothing(self):
        plan = self.w.prepare_current(32, 'garage')
        self.t.pass_(590)
        self.stub.fail = [(429, {'Retry-After': '20'}, '')]
        with self.assertRaisesRegex(ZaptecError, 'the preview ran out while .* nothing was sent'):
            self.w.set_current(plan)
        self.stub.token_ttl = 310
        w = self.new(writes=True, verify=0, cache_dir=os.path.join(self.tmp.name, 'other'))
        plan, now, logins = w.prepare_current(32, 'garage'), w._current_now, len(self.stub.token_calls)

        def slow(iid, row):
            out = now(iid, row)
            self.t.pass_(20)
            return out

        with mock.patch.object(w, '_current_now', side_effect=slow), self.assertRaisesRegex(ZaptecError, 'login ran out'):
            w.set_current(plan)
        self.assertEqual((self.updates_sent(), len(self.stub.token_calls)), ([], logins))

    def test_the_value_of_the_preview_is_what_is_sent_whatever_the_plan_handed_back_is(self):
        plan = self.w.prepare_current(32, 'garage')
        with self.assertRaisesRegex(ZaptecError, 'as it gave it'):
            self.w.set_current({**plan, 'set': {**plan['set'], 'available_current_a': 32.5}})
        self.assertEqual(self.updates_sent(), [])

    def test_an_installation_renamed_at_zaptec_needs_a_new_preview(self):
        plan = self.w.prepare_current(32, 'garage')
        self.garage()['name'] = 'Brf Exempel hus B'
        with self.assertRaisesRegex(ZaptecError, 'out of date'):
            self.w.set_current(plan)
        self.assertEqual(self.updates_sent(), [])

    def test_the_question_names_the_amperes_that_are_sent(self):
        self.assertEqual([client._amps(v) for v in (63, 32.0, 62.99999999, 0.5)], ['63', '32', '62.99999999', '0.5'])


SENDER = '''
import sys, time
sys.path.insert(0, sys.argv[1])
from zaptec_portal import client
url, user, password, cache, log, amps, start = sys.argv[2:9]
z = client.Zaptec(client.Config(url=url, user=user, password=password, cache_dir=cache, log=log, writes=True, verify=0))
plan = z.prepare_current(float(amps), 'garage')
asked = z._too_soon
def slow(*args, **kwargs):          # what a slow disk does: time between the look at the log and the line
    asked(*args, **kwargs)
    time.sleep(0.1)
z._too_soon = slow
time.sleep(max(0.0, float(start) - time.time()))
try:
    print('sent', z.set_current(plan)['state'])
except client.ZaptecError as e:
    print('error', e)
'''


class FifteenTest(Changes):
    """The 15 minutes between two changes of the available current: the lock, the log, the clocks."""

    def setUp(self):
        super().setUp()
        self.plan = self.w.prepare_current(32, 'garage')

    def write_log(self, *lines):
        os.makedirs(os.path.dirname(self.log), exist_ok=True)
        with open(self.log, 'a', encoding='utf-8') as fh:
            fh.write(''.join(lines))

    def sending(self, **changes):
        line = {'at': '2026-12-09T18:44:00+00:00', 'user': 'x', 'event': 'current', 'id': 'aaaa0001', 'installation': 'Brf Exempel garage',
                'installation_id': GARAGE, 'amps': 20, 'state': 'sending', **changes}
        return json.dumps({k: v for k, v in line.items() if v is not None}) + '\n'

    def written_at(self, seconds_ago):
        at = (self.t.now - client.datetime.timedelta(seconds=seconds_ago)).timestamp()
        os.utime(self.log, (at, at))

    def test_two_programs_send_one_change_however_they_name_the_log(self):
        os.makedirs(os.path.dirname(self.log))
        other = os.path.join(self.tmp.name, 'same-log.jsonl')
        self.stub.update_sticks = False             # so that only the log can keep the second program back
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = {'HOME': self.tmp.name, 'PATH': os.environ.get('PATH', ''), 'LANG': 'C.UTF-8'}
        for round_ in range(3):
            for name in (self.log, other):
                if os.path.exists(name):
                    os.remove(name)
            open(self.log, 'w').close()
            os.link(self.log, other)                # the same log under a second name
            before = len(self.updates_sent())
            start = client.time.time() + 2.0
            programs = [subprocess.Popen([sys.executable, '-c', SENDER, root, self.stub.url, test_client.USER, test_client.PASSWORD,
                                          os.path.join(self.tmp.name, f'cache-{round_}-{n}'), log, str(30 + n), str(start)],
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
                        for n, log in enumerate((self.log, other))]
            said = [p.communicate(timeout=60) for p in programs]
            with self.subTest(round=round_):
                self.assertEqual(len(self.updates_sent()) - before, 1, said)
                self.assertEqual(sorted((out.split() or ['nothing'])[0] for out, _ in said), ['error', 'sent'], said)
                self.assertEqual([e['state'] for e in self.lines()].count('sending'), 1)

    def test_the_lock_is_on_the_log_itself_and_no_other_file_is_made(self):
        b = self.new(writes=True, verify=0, log=os.path.join(self.tmp.name, 'also', 'writes.jsonl'))
        os.makedirs(os.path.dirname(self.log))
        open(self.log, 'w').close()
        os.symlink(os.path.dirname(self.log), os.path.dirname(b.config.log))
        pb, inner = b.prepare_current(40, 'garage'), []
        self.stub.update_sticks = False
        asked = self.w._too_soon

        def meanwhile(*args, **kwargs):
            asked(*args, **kwargs)
            try:
                b.set_current(pb)
            except ZaptecError as e:
                inner.append(str(e))

        with mock.patch.object(self.w, '_too_soon', side_effect=meanwhile):
            self.w.set_current(self.plan)
        self.assertEqual([u[1] for u in self.stub.updates], [{'availableCurrent': 32}])
        self.assertRegex(inner[0], 'being sent from here right now')
        self.assertEqual(os.listdir(os.path.dirname(self.log)), ['writes.jsonl'])

    def test_a_hard_link_to_the_log_is_the_same_log(self):
        os.makedirs(os.path.dirname(self.log))
        open(self.log, 'w').close()
        os.link(self.log, os.path.join(self.tmp.name, 'linked.jsonl'))
        b = self.new(writes=True, verify=0, log=os.path.join(self.tmp.name, 'linked.jsonl'))
        pb = b.prepare_current(40, 'garage')
        self.stub.update_sticks = False
        self.w.set_current(self.plan)
        with self.assertRaisesRegex(ZaptecError, '15 minutes'):
            b.set_current(pb)
        self.assertEqual(len(self.updates_sent()), 1)

    def test_a_log_that_is_a_link_is_not_followed(self):
        os.makedirs(os.path.dirname(self.log))
        elsewhere = os.path.join(self.tmp.name, 'elsewhere.jsonl')
        for target, said in ((elsewhere, 'cannot be opened .* nothing is sent'), (os.devnull, 'cannot be read .* not known')):
            with self.subTest(target=target):
                os.symlink(target, self.log)
                w = self.new(writes=True, verify=0)
                with self.assertRaisesRegex(ZaptecError, said):
                    w.set_current(w.prepare_current(32, 'garage'))
                self.assertFalse(os.path.exists(elsewhere))
                os.remove(self.log)
        self.assertEqual(self.updates_sent(), [])

    def test_without_fcntl_the_lock_of_windows_is_taken_on_the_log(self):
        calls = []

        class Msvcrt:
            LK_NBLCK, LK_UNLCK = 2, 0

            @staticmethod
            def locking(fd, mode, size):
                calls.append((os.fstat(fd).st_ino, mode, size, os.lseek(fd, 0, os.SEEK_CUR)))

        with mock.patch.object(client, 'fcntl', None), mock.patch.object(client, 'msvcrt', Msvcrt):
            self.w.set_current(self.plan)
        ino = os.stat(self.log).st_ino
        self.assertEqual([c[:3] for c in calls], [(ino, Msvcrt.LK_NBLCK, 1), (ino, Msvcrt.LK_UNLCK, 1)])
        self.assertEqual(calls[0][3], calls[1][3])
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'accepted', 'seen'])

        def held(fd, mode, size):
            raise PermissionError(13, 'Permission denied')

        Msvcrt.locking = staticmethod(held)
        self.t.pass_(901)
        plan = self.w.prepare_current(40, 'garage')
        with mock.patch.object(client, 'fcntl', None), mock.patch.object(client, 'msvcrt', Msvcrt), \
                self.assertRaisesRegex(ZaptecError, 'being sent from here right now'):
            self.w.set_current(plan)
        self.assertEqual(len(self.updates_sent()), 1)

    def test_where_no_lock_is_to_be_had_a_current_is_refused_and_says_why(self):
        with mock.patch.object(client, 'fcntl', None), mock.patch.object(client, 'msvcrt', None), \
                self.assertRaisesRegex(ZaptecError, 'no lock'):
            self.w.set_current(self.plan)
        self.assertEqual(self.updates_sent(), [])
        with mock.patch.object(client, 'fcntl', None), mock.patch.object(client, 'msvcrt', None):
            self.w.pause(self.w.prepare_pause('P01'))           # a command to a charger needs no lock
        self.assertEqual(self.stub.commands, [(uid(101), 506)])

    def test_a_lock_that_fails_for_another_reason_says_so(self):
        for number, said in ((errno.ENOLCK, 'cannot be locked .*ENOLCK'), (errno.EOPNOTSUPP, 'cannot be locked .*' + errno.errorcode[errno.EOPNOTSUPP]),
                             (errno.EBADF, 'cannot be locked .*EBADF'), (errno.EWOULDBLOCK, 'being sent from here right now'),
                             (errno.EACCES, 'being sent from here right now')):
            with self.subTest(number=errno.errorcode[number]):
                plan = self.w.prepare_current(32, 'garage')
                with mock.patch.object(client.fcntl, 'flock', side_effect=OSError(number, os.strerror(number))), \
                        self.assertRaisesRegex(ZaptecError, said) as caught:
                    self.w.set_current(plan)
                if number not in (errno.EWOULDBLOCK, errno.EACCES):
                    self.assertNotIn('right now', str(caught.exception))
        self.assertEqual(self.updates_sent(), [])

    def test_a_sending_line_that_cannot_be_written_stops_a_current(self):
        os.makedirs(os.path.dirname(self.log))
        open(self.log, 'w').close()
        with mock.patch.object(client.os, 'fsync', side_effect=OSError(errno.EIO, 'Input/output error')), \
                self.assertRaisesRegex(ZaptecError, 'cannot be written .* nothing is sent'):
            self.w.set_current(self.plan)
        self.assertEqual(self.updates_sent(), [])

    def test_an_id_in_other_letters_is_the_same_installation(self):
        lettered = 'abcdef00-0000-4000-8000-00000000000a'
        site = self.stub.site
        site['installations'][0]['id'] = lettered
        for c in site['chargers']:
            if c['installationId'] == GARAGE:
                c['installationId'] = lettered
        for k in ('users', 'circuits', 'firmware'):
            site[k][lettered] = site[k].pop(GARAGE)
        w = self.new(writes=True, verify=0, cache_dir=os.path.join(self.tmp.name, 'one'))
        w.set_current(w.prepare_current(20, 'garage'))
        real_installation, real_api = self.stub._installation, self.stub.api
        self.stub._installation = lambda iid: real_installation(iid.lower())

        def capitals(method, path, query, body):
            out = real_api(method, path, query, body)
            parts = path.strip('/').split('/')
            if method == 'GET' and parts[1] == 'installation' and len(parts) in (2, 3):
                out = json.loads(json.dumps(out))
                for row in out['data'] if 'data' in out else [out]:
                    row['id'] = row['id'].upper()
            return out

        self.stub.api = capitals
        client._SENT_HERE.clear()                   # so that only the log can tell
        w = self.new(writes=True, verify=0, cache_dir=os.path.join(self.tmp.name, 'two'))
        self.assertEqual(w.installation_id('garage'), lettered)
        with self.assertRaisesRegex(ZaptecError, '15 minutes'):
            w.prepare_current(25, 'garage')
        with open(self.log, encoding='utf-8') as fh:          # a log written with the id in capitals
            text = fh.read()
        with open(self.log, 'w', encoding='utf-8') as fh:
            fh.write(text.replace(lettered, lettered.upper()))
        client._SENT_HERE.clear()
        with self.assertRaisesRegex(ZaptecError, '15 minutes'):
            w.prepare_current(25, 'garage')
        entries = [{'event': 'restart', 'id': 'a1', 'charger_id': lettered.upper(), 'state': 'sending', 'at': '2026-12-09T18:40:00Z'}]
        self.assertEqual(client._earlier(entries, lettered, self.t.now)['state'], 'unknown')
        self.assertEqual(client._charger_row({'id': lettered.upper(), 'installationid': lettered.upper()}),
                         {'id': lettered, 'installation_id': lettered})

    def test_a_refusal_of_the_update_counts_and_shows_what_the_installation_has_now(self):
        class Taking(list):             # the service takes the value and answers with a refusal all the same
            def pop(inner, i):
                self.garage().update(availableCurrent=32.0, availableCurrentPhase1=32.0, availableCurrentPhase2=32.0,
                                     availableCurrentPhase3=32.0)
                return list.pop(inner, i)

        self.stub.update_answers = Taking([(400, {}, '{"title": "Bad Request"}')])
        with self.assertRaisesRegex(ZaptecError, 'refused') as caught:
            self.w.set_current(self.plan)
        said = str(caught.exception)
        self.assertNotIsInstance(caught.exception, client.ZaptecUnconfirmed)
        self.assertNotIn('nothing was done', said)
        self.assertIn('shows 32 A', said)
        self.assertIn('15 minutes', said)
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'refused'])
        with self.assertRaisesRegex(ZaptecError, '15 minutes'):
            self.w.prepare_current(40, 'garage')

    def test_a_429_on_the_update_is_the_limit_of_zaptec_with_its_wait(self):
        self.stub.update_answers = [(429, {'Retry-After': '840'}, '')]
        with self.assertRaisesRegex(ZaptecError, '429') as caught:
            self.w.set_current(self.plan)
        said = str(caught.exception)
        self.assertRegex(said, 'own limit')
        self.assertIn('840 s', said)
        self.assertNotIn('nothing was done', said)
        self.assertIn('shows 50 A', said)
        self.assertEqual(len(self.updates_sent()), 1)
        with self.assertRaisesRegex(ZaptecError, '15 minutes'):
            self.w.prepare_current(40, 'garage')

    def test_a_change_that_never_left_does_not_count(self):
        real = self.w._exchange

        def nobody(method, *args, **kwargs):
            if method == 'POST':
                raise client.ZaptecNotSent('nobody listened there')
            return real(method, *args, **kwargs)

        with mock.patch.object(self.w, '_exchange', side_effect=nobody), self.assertRaisesRegex(ZaptecError, 'not sent'):
            self.w.set_current(self.plan)
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'not_sent'])
        self.assertEqual(self.w.prepare_current(40, 'garage')['set'], {'available_current_a': 40})

    def test_a_change_from_this_program_counts_by_the_steady_clock(self):
        self.w.set_current(self.plan)
        self.t.now += client.datetime.timedelta(seconds=901)       # the wall clock set ahead, the steady clock not
        with self.assertRaisesRegex(ZaptecError, '15 minutes'):
            self.w.prepare_current(40, 'garage')
        os.remove(self.log)                                         # and the log gone
        with self.assertRaisesRegex(ZaptecError, '15 minutes'):
            self.new(writes=True, verify=0).prepare_current(40, 'garage')
        self.t.mono += 901
        self.w.prepare_current(40, 'garage')

    def test_a_change_dated_in_the_future_counts_as_just_now(self):
        self.write_log(self.sending(at='2026-12-09T23:44:00+00:00'))
        with self.assertRaisesRegex(ZaptecError, '15 minutes'):
            self.w.set_current(self.plan)
        self.assertEqual(self.updates_sent(), [])

    def test_a_sending_line_that_cannot_be_read_counts_when_the_log_was_written(self):
        torn = self.sending()[:120]
        for label, line in (('torn', torn + '\n'), ('no time', self.sending(at=None)), ('a time that is none', self.sending(at='yesterday')),
                            ('an id that is a number', self.sending(id=12345678)), ('in capitals', self.sending(installation_id=GARAGE.upper())),
                            ('no event', self.sending(event=None))):
            with self.subTest(line=label):
                if os.path.exists(self.log):
                    os.remove(self.log)
                self.write_log(line, json.dumps({'at': '2026-12-09T16:00:00+00:00', 'event': 'restart', 'state': 'sending',
                                                 'id': 'b1', 'charger_id': uid(101)}) + '\n')
                self.written_at(60)
                with self.assertRaisesRegex(ZaptecError, '15 minutes'):
                    self.w.prepare_current(40, 'garage')
                self.written_at(16 * 60)
                if label in ('torn', 'no time', 'a time that is none', 'no event'):
                    self.assertEqual(self.w.prepare_current(40, 'garage')['set'], {'available_current_a': 40})

    def test_a_line_of_another_kind_or_installation_does_not_count(self):
        self.write_log(self.sending(event='restart'), self.sending(installation_id=GUESTS), '{"at": "2026-12-09T18:44:00+00:00", "event": "pause", "st\n')
        self.written_at(60)
        self.assertEqual(self.w.prepare_current(40, 'garage')['set'], {'available_current_a': 40})

    def test_a_log_that_outgrew_what_is_read_with_no_time_in_it_refuses(self):
        line = json.dumps({'event': 'restart', 'state': 'refused', 'id': 'c1', 'charger_id': uid(101), 'error': 'x' * 200}) + '\n'
        self.write_log(line * (client.LOG_TAIL // len(line) + 10))
        self.written_at(3600)
        with self.assertRaisesRegex(ZaptecError, 'grew faster'):
            self.w.set_current(self.plan)
        self.assertEqual(self.updates_sent(), [])


class MutantTest(Changes):
    """One case for each planted fault an earlier run of the tests let pass."""

    def test_a_truth_value_or_one_phase_is_not_the_current(self):
        self.assertFalse(client._shows({'available_current_a': True}, 1))
        self.assertFalse(client._shows({'available_current_a': 32, 'available_current_per_phase_a': [32, 16, 16]}, 32))
        self.assertFalse(client._shows({'available_current_a': 32, 'available_current_per_phase_a': [32, True, 32]}, 32))
        self.assertTrue(client._shows({'available_current_a': 32, 'available_current_per_phase_a': [32, 32.0, 32]}, 32))

    def test_the_newest_report_counts_in_any_order_and_a_dated_one_beats_an_undated_one(self):
        S = client._summary
        self.assertEqual(S([{'id': 710, 'value': '3', 'at': '2026-12-09T18:00:00Z'}, {'id': 710, 'value': '1', 'at': '2026-12-09T18:00:05Z'}])['mode'],
                         'disconnected')
        self.assertEqual(S([{'id': 710, 'value': '3', 'at': None}, {'id': 710, 'value': '1', 'at': '2026-12-09T18:00:05Z'}])['mode'],
                         'disconnected')
        self.assertEqual(S([{'id': 710, 'value': '1', 'at': '2026-12-09T18:00:05Z'}, {'id': 710, 'value': '3', 'at': None}])['mode'],
                         'disconnected')

    def test_undated_reports_that_disagree_are_no_state(self):
        S = client._summary
        self.assertNotIn('mode', S([{'id': 710, 'value': '3', 'at': None}, {'id': 710, 'value': '1', 'at': None}]))
        self.assertNotIn('final_stop', S([{'id': 718, 'value': '0', 'at': None}, {'id': 718, 'value': '1', 'at': None}]))
        self.assertEqual(S([{'id': 710, 'value': '3', 'at': None}, {'id': 710, 'value': '3', 'at': None}])['mode'], 'charging')
        self.assertEqual(client._observed([{'id': 718, 'value': '0', 'at': None}, {'id': 718, 'value': '1', 'at': None}], 718), (None, None))
        rows = self.stub.site['states'][uid(101)]
        rows[:] = [r for r in rows if r['stateId'] != 710] + [
            {'chargerId': uid(101), 'stateId': 710, 'stateName': None, 'valueAsString': v, 'timestamp': None} for v in ('3', '5')]
        with self.assertRaisesRegex(ZaptecError, 'not charging .*mode unknown'):
            self.w.prepare_pause('P01')
        rows = self.stub.site['states'][uid(104)]
        rows[:] = [r for r in rows if r['stateId'] != 718] + [
            {'chargerId': uid(104), 'stateId': 718, 'stateName': None, 'valueAsString': v, 'timestamp': None} for v in ('1', '0')]
        with self.assertRaisesRegex(ZaptecError, 'not paused .*not known'):
            self.w.prepare_resume('P04')
        self.assertEqual(self.commands_sent(), [])

    def test_digits_of_another_script_are_no_number(self):
        for text in ('１２.５', '1٢.5', '12.٥', '１２'):
            self.assertIsNone(client._number(text), text)
        self.assertEqual(client._number('12.5'), 12.5)

    def test_a_stop_that_was_set_before_the_send_is_not_the_pause(self):
        sent = client.parse_time('2026-12-09T18:30:00Z')
        before = [{'id': 718, 'value': '1', 'at': '2026-12-09T18:00:00Z'}, {'id': 710, 'value': '5', 'at': '2026-12-09T18:00:00Z'}]
        after = [{'id': 718, 'value': '1', 'at': '2026-12-09T18:31:00Z'}, {'id': 710, 'value': '5', 'at': '2026-12-09T18:31:00Z'}]
        self.assertIsNone(client._turned('pause', before, after, sent))

    def test_another_value_under_the_same_time_is_no_new_report(self):
        sent = client.parse_time('2026-12-09T18:30:00Z')
        before = [{'id': 718, 'value': '0', 'at': '2026-12-09T18:31:00Z'}]
        after = [{'id': 718, 'value': '1', 'at': '2026-12-09T18:31:00Z'}, {'id': 710, 'value': '5', 'at': '2026-12-09T18:31:00Z'}]
        self.assertIsNone(client._turned('pause', before, after, sent))
        self.assertIsNone(client._turned('resume', [{'id': 718, 'value': '1', 'at': '2026-12-09T18:31:00Z'}],
                                         [{'id': 718, 'value': '0', 'at': '2026-12-09T18:31:00Z'}], sent))

    def test_a_pause_is_not_seen_without_a_mode_that_can_be_read(self):
        sent = client.parse_time('2026-12-09T18:30:00Z')
        before = [{'id': 718, 'value': '0', 'at': '2026-12-09T18:00:00Z'}]
        stop = {'id': 718, 'value': '1', 'at': '2026-12-09T18:31:00Z'}
        for mode in ('3.0', None, '', '0', 'charging', '4'):
            with self.subTest(mode=mode):
                after = [stop] + ([] if mode is None else [{'id': 710, 'value': mode, 'at': '2026-12-09T18:31:00Z'}])
                self.assertIsNone(client._turned('pause', before, after, sent))
        after = [stop, {'id': 710, 'value': '5', 'at': '2026-12-09T18:31:00Z'}]
        self.assertEqual(client._turned('pause', before, after, sent), client.parse_time('2026-12-09T18:31:00Z'))

    def test_zaptec_answering_about_another_installation_sends_nothing(self):
        real = self.stub.api

        def other(method, path, query, body):
            out = real(method, path, query, body)
            if method == 'GET' and path.rstrip('/').endswith(f'/installation/{GARAGE}'):
                out = {**out, 'id': GUESTS}
            return out

        plan = self.w.prepare_current(32, 'garage')
        self.stub.api = other
        with self.assertRaisesRegex(ZaptecError, 'answered about another'):
            self.w.set_current(plan)
        with self.assertRaisesRegex(ZaptecError, 'answered about another'):
            self.w.prepare_current(32, 'garage')
        self.assertEqual(self.updates_sent(), [])

    def test_a_rename_lets_go_of_the_kept_list(self):
        plan = self.w.prepare_current(32, 'garage')
        self.garage()['name'] = 'Brf Exempel hus B'
        with self.assertRaisesRegex(ZaptecError, 'out of date'):
            self.w.set_current(plan)
        self.assertEqual(self.w.prepare_current(32, 'hus B')['installation'], 'Brf Exempel hus B')

    def test_a_rename_seen_in_a_list_read_anew_needs_a_new_preview(self):
        plan = self.w.prepare_current(32, 'garage')
        self.garage()['name'] = 'Brf Exempel hus B'
        self.w._drop('installations')
        with self.assertRaisesRegex(ZaptecError, 'by now'):
            self.w.set_current(plan)
        self.assertEqual(self.updates_sent(), [])

    def test_a_maximum_of_zero_sets_nothing(self):
        self.garage()['maxCurrent'] = 0
        with self.assertRaisesRegex(ZaptecError, 'maximum current'):
            self.w.prepare_current(0, 'garage')


class CommandLineTest(test_client.CommandLineTest):
    def updates_sent(self):
        return [c for c in self.stub.calls if c['method'] == 'POST' and c['path'].endswith('/update')]

    def test_a_name_in_an_error_is_shown_as_the_terminal_can_show_it(self):
        error = ZaptecError('which installation? This login sees: Brf Exempel g\u00e4stparkering,\n and one more')
        with mock.patch('sys.stderr', io.TextIOWrapper(io.BytesIO(), encoding='utf-8')):
            self.assertEqual(client._one_line(error), 'which installation? This login sees: Brf Exempel g\u00e4stparkering, and one more')
        with mock.patch('sys.stderr', io.TextIOWrapper(io.BytesIO(), encoding='latin-1')):
            self.assertIn('g\u00e4stparkering', client._one_line(error))
        for stream in (io.TextIOWrapper(io.BytesIO(), encoding='ascii'), io.StringIO(), None):
            with mock.patch('sys.stderr', stream):
                self.assertIn('g\\xe4stparkering', client._one_line(error))

    def test_the_question_shows_names_as_the_terminal_can(self):
        self.settings('ZAPTEC_WRITES=1\nZAPTEC_VERIFY=0\n')
        self.stub.site['chargers'][0]['name'] = 'Plats \u00e51'           # P01: charging, so all three changes of a charger ask
        self.stub.site['chargers'][3]['name'] = 'Plats \u00f64'           # P04: paused
        for encoding, shown in (('utf-8', ('\u00e5', '\u00f6', 'g\u00e4st')), ('ascii', ('\\xe5', '\\xf6', 'g\\xe4st'))):
            for argv, name in ((('restart', 'Plats \u00e51', '--send'), 0), (('pause', 'Plats \u00e51', '--send'), 0),
                               (('resume', 'Plats \u00f64', '--send'), 1), (('current', '10', 'g\u00e4st', '--send'), 2)):
                with self.subTest(encoding=encoding, change=argv[0]):
                    err = io.TextIOWrapper(io.BytesIO(), encoding=encoding)
                    env = {'HOME': self.tmp.name, 'ZAPTEC_URL': self.stub.url, 'ZAPTEC_USER': test_client.USER, 'ZAPTEC_PASSWORD': test_client.PASSWORD}
                    with mock.patch.dict(os.environ, env, clear=True), mock.patch('sys.stdout', io.StringIO()), mock.patch('sys.stderr', err), \
                            mock.patch.object(client, '_terminal', return_value=True), mock.patch.object(client, '_typed', return_value='no'):
                        self.assertEqual(client.main(list(argv)), 1)
                    err.flush()
                    asked = err.buffer.getvalue().decode(encoding).split('\n')[-2]
                    self.assertIn('Type yes', asked)
                    self.assertIn(shown[name], asked)
                    self.assertNotIn('\\u00', asked)
        self.assertEqual(self.commands_sent() + self.updates_sent(), [])

    def test_pause_and_resume_without_send_are_previews(self):
        self.settings('ZAPTEC_WRITES=1\nZAPTEC_VERIFY=0\n')
        code, out, _ = self.run_cli('pause', 'P01')
        self.assertEqual((code, json.loads(out)['command'], json.loads(out)['writes']), (0, 'pause', 'on'))
        code, out, _ = self.run_cli('resume', 'P04')
        self.assertEqual((code, json.loads(out)['command']), (0, 'resume'))
        code, out, _ = self.run_cli('current', '32', 'garage')
        self.assertEqual((code, json.loads(out)['command'], json.loads(out)['set']), (0, 'current', {'available_current_a': 32.0}))
        self.assertEqual(self.commands_sent() + self.updates_sent(), [])

    def test_send_takes_a_person_at_a_terminal_who_types_yes(self):
        self.settings('ZAPTEC_WRITES=1\nZAPTEC_VERIFY=0\n')
        for argv in (('pause', 'P01', '--send'), ('current', '32', 'garage', '--send')):
            code, out, err = self.run_cli(*argv)                                # not at a terminal
            self.assertEqual((code, out), (1, ''))
            self.assertIn('terminal', err)
            with mock.patch.object(client, '_terminal', return_value=True), mock.patch.object(client, '_typed', return_value='no'):
                code, out, err = self.run_cli(*argv)
            self.assertEqual((code, out), (1, ''))
            self.assertIn('not sent', err)
        self.assertEqual(self.commands_sent() + self.updates_sent(), [])
        with mock.patch.object(client, '_terminal', return_value=True), mock.patch.object(client, '_typed', return_value='yes'):
            code, out, err = self.run_cli('pause', 'P01', '--send')
            self.assertEqual((code, json.loads(out)['state']), (0, 'accepted'))
            self.assertIn('Pause charging at "P01"', err)
            code, out, err = self.run_cli('current', '32', 'garage', '--send')
            self.assertEqual((code, json.loads(out)['state'], json.loads(out)['seen']), (0, 'accepted', True))
            self.assertIn('32', err)
        self.assertEqual(self.stub.commands, [(uid(101), 506)])
        self.assertEqual(self.stub.updates, [(GARAGE, {'availableCurrent': 32.0})])


class ToolTest(test_server.RestartToolTest):
    def updates_sent(self):
        return [c for c in self.stub.calls if c['method'] == 'POST' and c['path'].endswith('/update')]

    def ask(self, name, **args):
        res, text = self.tool(name, **args)
        self.assertNotIn('isError', res, text)
        return json.loads(text)

    def test_the_tools_that_change_things_are_marked(self):
        tools = {t['name']: t for t in self.rpc('tools/list')['tools']}
        changing = ['zaptec_restart_charger', 'zaptec_pause_charging', 'zaptec_resume_charging', 'zaptec_set_available_current',
                    'zaptec_upgrade_firmware', 'zaptec_stop_and_deauthorize', 'zaptec_prioritize_session', 'zaptec_set_charger_limits', 'zaptec_set_installation_settings']
        self.assertEqual(sorted(n for n, t in tools.items() if not t['annotations']['readOnlyHint']), sorted(changing))
        for name in changing:
            self.assertEqual(tools[name]['annotations'], {'readOnlyHint': False, 'destructiveHint': True, 'idempotentHint': False, 'openWorldHint': True})
        self.assertEqual(tools['zaptec_set_available_current']['inputSchema']['required'], ['amps'])

    def test_arguments_that_are_no_object_run_nothing(self):
        calls = len(self.stub.calls)
        res = self.rpc('tools/call', name='zaptec_installations', arguments='x')
        self.assertTrue(res.get('isError'))
        self.assertEqual(len(self.stub.calls), calls)

    def test_two_calls_make_one_pause_and_one_resume(self):
        self.on()
        first = self.ask('zaptec_pause_charging', charger='P01')
        self.assertEqual((first['sent'], first['preview']['command'], self.sent()), (False, 'pause', []))
        out = self.ask('zaptec_pause_charging', charger='P01', confirm_token=first['confirm_token'])
        self.assertEqual((out['state'], self.stub.commands), ('accepted', [(uid(101), 506)]))
        res, text = self.tool('zaptec_pause_charging', charger='P01', confirm_token=first['confirm_token'])
        self.assertTrue(res['isError'])
        first = self.ask('zaptec_resume_charging', charger='P04')
        out = self.ask('zaptec_resume_charging', charger='P04', confirm_token=first['confirm_token'])
        self.assertEqual((out['command'], self.stub.commands), ('resume', [(uid(101), 506), (uid(104), 507)]))

    def test_a_token_is_for_the_change_of_its_preview(self):
        self.on()
        token = self.ask('zaptec_restart_charger', charger='P01')['confirm_token']
        res, text = self.tool('zaptec_pause_charging', charger='P01', confirm_token=token)
        self.assertTrue(res['isError'])
        self.assertIn('confirm_token', text)
        token = self.ask('zaptec_pause_charging', charger='P01')['confirm_token']
        res, text = self.tool('zaptec_restart_charger', charger='P01', confirm_token=token)
        self.assertTrue(res['isError'])
        res, text = self.tool('zaptec_set_available_current', amps=32, installation='garage', confirm_token=token)
        self.assertTrue(res['isError'])
        self.assertEqual(self.sent() + self.updates_sent(), [])

    def test_two_calls_set_the_available_current(self):
        self.on()
        first = self.ask('zaptec_set_available_current', amps=32, installation='garage')
        self.assertEqual((first['sent'], first['preview']['set'], self.updates_sent()), (False, {'available_current_a': 32}, []))
        self.assertNotIn('_preview', first['preview'])
        for wrong in ({'amps': 40, 'installation': 'garage'}, {'amps': 32, 'installation': 'gäst'}):
            res, text = self.tool('zaptec_set_available_current', confirm_token=first['confirm_token'], **wrong)
            self.assertTrue(res['isError'], wrong)
            self.assertIn('confirm_token', text)
        self.assertEqual(self.updates_sent(), [])
        first = self.ask('zaptec_set_available_current', amps=32, installation='garage')
        out = self.ask('zaptec_set_available_current', amps=32, installation='garage', confirm_token=first['confirm_token'])
        self.assertEqual((out['state'], out['seen'], self.stub.updates), ('accepted', True, [(GARAGE, {'availableCurrent': 32})]))
        res, text = self.tool('zaptec_set_available_current', amps=32, installation='garage', confirm_token=first['confirm_token'])
        self.assertTrue(res['isError'])
        self.assertEqual(len(self.updates_sent()), 1)
        log = self.ask('zaptec_write_log')['entries']
        self.assertEqual([(e['event'], e['state'], e['amps']) for e in log], [('current', 'sending', 32), ('current', 'accepted', 32), ('current', 'seen', 32)])

    def test_arguments_that_are_a_list_or_text_run_nothing(self):
        calls = len(self.stub.calls)
        for arguments in ([], '', 0, False):
            with self.subTest(arguments=arguments):
                res = self.rpc('tools/call', name='zaptec_installations', arguments=arguments)
                self.assertTrue(res.get('isError'))
                self.assertIn('object of named values', res['content'][0]['text'])
        self.assertEqual(len(self.stub.calls), calls)

    def test_a_token_for_one_ampere_does_not_take_true(self):
        self.on()
        first = self.ask('zaptec_set_available_current', amps=1, installation='garage')
        res, text = self.tool('zaptec_set_available_current', amps=True, installation='garage', confirm_token=first['confirm_token'])
        self.assertTrue(res['isError'])
        self.assertIn('confirm_token', text)
        self.assertEqual(self.updates_sent(), [])

    def test_while_changes_are_off_the_new_tools_preview_and_give_no_token(self):
        for name, args in (('zaptec_pause_charging', {'charger': 'P01'}), ('zaptec_resume_charging', {'charger': 'P04'}),
                           ('zaptec_set_available_current', {'amps': 32, 'installation': 'garage'})):
            out = self.ask(name, **args)
            self.assertEqual(out['sent'], False)
            self.assertNotIn('confirm_token', out)
            self.assertIn('ZAPTEC_WRITES=1', out['next'])
            res, text = self.tool(name, confirm_token='0123abcd', **args)
            self.assertTrue(res['isError'])
        self.assertEqual(self.sent() + self.updates_sent(), [])

    def test_an_argument_a_tool_does_not_have_is_an_error_and_runs_nothing(self):
        self.on()
        token = self.ask('zaptec_restart_charger', charger='P02')['confirm_token']
        res, text = self.tool('zaptec_restart_charger', charger='P02', confirm_tokn=token)
        self.assertTrue(res['isError'])
        self.assertIn('confirm_tokn', text)
        self.assertIn('confirm_token', text)                # what it does take is named
        calls = len(self.stub.calls)
        res, text = self.tool('zaptec_installations', installation='garage')
        self.assertTrue(res['isError'])
        self.assertEqual(self.sent(), [])
        self.assertEqual(len(self.stub.calls), calls)
        for t in self.rpc('tools/list')['tools']:
            self.assertIs(t['inputSchema']['additionalProperties'], False)


def load_tests(loader, standard, pattern):
    """Only what this file adds: the tests of the classes it builds on run from their own files."""
    suite = unittest.TestSuite()
    for case in (PauseTest, ResumeTest, CurrentTest, CheckedTest, FifteenTest, MutantTest):
        suite.addTests(loader.loadTestsFromTestCase(case))
    for case, base in ((CommandLineTest, test_client.CommandLineTest), (ToolTest, test_server.RestartToolTest)):
        own = [n for n in loader.getTestCaseNames(case) if n in vars(case)]
        suite.addTests(case(n) for n in own)
    return suite
