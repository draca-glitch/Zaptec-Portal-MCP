"""A firmware upgrade, a stop with deauthorization, the priority of a session, the limits of a
charger and the settings of an installation, against the stand-in for the Zaptec API: the client
and the MCP tools."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_changes  # noqa: E402
import test_server  # noqa: E402
from site_data import GARAGE, LIVE, uid  # noqa: E402
from zaptec_portal import client  # noqa: E402
from zaptec_portal.client import ZaptecError  # noqa: E402


class More(test_changes.Changes):
    def posts(self, end):
        return [c for c in self.stub.calls if c['method'] == 'POST' and c['path'].endswith(end)]


class UpgradeTest(More):
    def test_a_preview_sends_nothing_and_names_the_version(self):
        plan = self.w.prepare_upgrade('P02')
        self.assertEqual((plan['command'], plan['charger'], plan['id'], plan['now']['firmware']), ('upgrade', 'P02', uid(102), '4.2.1'))
        self.assertNotIn('final_stop', plan['now'])
        self.assertRegex(' '.join(plan['notes']), 'Zaptec decides')
        self.assertEqual(self.commands_sent(), [])

    def test_an_upgrade_is_only_for_a_charger_no_car_is_connected_to(self):
        for charger in ('P01', 'P04'):                      # charging, connected and paused
            with self.subTest(charger=charger), self.assertRaisesRegex(ZaptecError, 'car connected'):
                self.w.prepare_upgrade(charger)
        self.assertEqual(self.commands_sent(), [])

    def test_an_upgrade_goes_out_once_as_command_200_and_is_logged(self):
        out = self.w.upgrade(self.w.prepare_upgrade('P02'))
        self.assertEqual([(c['path'], c['body']) for c in self.commands_sent()], [(f'/api/chargers/{uid(102)}/sendCommand/200', None)])
        self.assertEqual((out['state'], out['command']), ('accepted', 'upgrade'))
        self.assertEqual([(e['state'], e['event']) for e in self.lines()], [('sending', 'upgrade'), ('accepted', 'upgrade')])

    def test_an_upgrade_is_seen_when_the_charger_reports_another_version(self):
        w = self.new(writes=True, verify=60)
        out = w.upgrade(w.prepare_upgrade('P02'))
        self.assertEqual((out['seen'], out['waited_s']), (True, 30.0))
        self.assertIn('upgraded_at', out)
        self.assertEqual(w.state('P02')['summary']['firmware'], '9.9.9.9')

    def test_an_upgrade_that_does_not_show_in_the_wait_is_no_error(self):
        self.stub.upgrade_lag = None
        w = self.new(writes=True, verify=30)
        out = w.upgrade(w.prepare_upgrade('P02'))
        self.assertEqual((out['state'], out['seen']), ('accepted', False))
        self.assertRegex(out['note'], 'no proof')

    def test_a_plan_is_good_once(self):
        plan = self.w.prepare_upgrade('P02')
        self.w.upgrade(plan)
        with self.assertRaisesRegex(ZaptecError, 'new preview'):
            self.w.upgrade(plan)
        self.assertEqual(len(self.commands_sent()), 1)

    def test_a_plan_of_another_command_is_not_taken(self):
        with self.assertRaisesRegex(ZaptecError, 'prepare_upgrade'):
            self.w.upgrade(self.w.prepare_restart('P02'))
        self.assertEqual(self.commands_sent(), [])

    def test_nothing_is_sent_while_changes_are_switched_off(self):
        with self.assertRaisesRegex(ZaptecError, 'ZAPTEC_WRITES=1'):
            self.z.upgrade(self.z.prepare_upgrade('P02'))
        self.assertEqual(self.commands_sent(), [])


class DeauthorizeTest(More):
    def test_it_is_only_for_a_charger_with_a_car(self):
        with self.assertRaisesRegex(ZaptecError, 'no car connected'):
            self.w.prepare_deauthorize('P02')

    def test_it_goes_out_once_as_command_10001_and_the_end_of_the_charge_is_seen(self):
        w = self.new(writes=True, verify=60)
        out = w.deauthorize(w.prepare_deauthorize('P01'))
        self.assertEqual([c['path'] for c in self.commands_sent()], [f'/api/chargers/{uid(101)}/sendCommand/10001'])
        self.assertEqual((out['state'], out['seen']), ('accepted', True))
        self.assertIn('stopped_at', out)
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'accepted', 'seen'])

    def test_a_charger_that_was_not_charging_is_not_watched(self):
        w = self.new(writes=True, verify=60)
        out = w.deauthorize(w.prepare_deauthorize('P04'))
        self.assertEqual((out['state'], out['seen'], out['waited_s']), ('accepted', False, 0.0))
        self.assertEqual([s for s in self.t.slept if s >= 1], [])       # the pauses between requests are no watch

    def test_a_fault_as_the_answer_is_an_unknown_outcome_and_the_next_preview_tells_of_it(self):
        self.stub.command_answers = [(500, {}, '{"title": "Internal Server Error"}')]
        with self.assertRaises(client.ZaptecUnconfirmed):
            self.w.deauthorize(self.w.prepare_deauthorize('P01'))
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'unknown'])
        self.assertRegex(' '.join(self.w.prepare_deauthorize('P01')['notes']), 'outcome is unknown')


class PriorityTest(More):
    def test_a_preview_sends_nothing_and_names_the_session(self):
        plan = self.w.prepare_priority('P01', 10)
        self.assertEqual((plan['command'], plan['set'], plan['now']['session_id']),
                         ('priority', {'prioritized_current_a': 10, 'phases': 3}, LIVE))
        self.assertRegex(' '.join(plan['notes']), 'may get none')
        self.assertEqual(self.posts('/priority'), [])

    def test_a_priority_is_for_a_charger_with_a_session(self):
        for charger in ('P02', 'P04'):                      # nobody there; a car and no session id
            with self.subTest(charger=charger), self.assertRaisesRegex(ZaptecError, 'no session'):
                self.w.prepare_priority(charger, 10)

    def test_the_current_and_the_phases_are_checked(self):
        for amps, phases, said in ((5, 3, 'from 6 to 32'), (33, 3, 'from 6 to 32'), ('10', 3, 'from 6 to 32'), (True, 3, 'from 6 to 32'),
                                   (float('nan'), 3, 'from 6 to 32'), (10, 2, '1 or 3'), (10, '3', '1 or 3'), (10, True, '1 or 3')):
            with self.subTest(amps=amps, phases=phases), self.assertRaisesRegex(ZaptecError, said):
                self.w.prepare_priority('P01', amps, phases)
        self.assertEqual(self.posts('/priority'), [])

    def test_it_goes_out_once_to_the_session_of_the_preview_and_is_logged(self):
        out = self.w.set_priority(self.w.prepare_priority('P01', 10.5, 1))
        self.assertEqual([(c['path'], c['body']) for c in self.posts('/priority')],
                         [(f'/api/session/{LIVE}/priority', {'prioritizedPhases': 1, 'prioritizedCurrent': 10.5})])
        self.assertEqual((out['state'], out['session_id'], out['set']), ('accepted', LIVE, {'prioritized_current_a': 10.5, 'phases': 1}))
        self.assertNotIn('seen', out)
        self.assertEqual([(e['state'], e['event'], e['charger_id'], e.get('set')) for e in self.lines()],
                         [('sending', 'priority', uid(101), 'phases=1, prioritized_current_a=10.5'),
                          ('accepted', 'priority', uid(101), 'phases=1, prioritized_current_a=10.5')])

    def test_another_session_by_the_time_of_the_send_needs_a_new_preview(self):
        plan = self.w.prepare_priority('P01', 10)
        self.observe(uid(101), 721, uid(901))
        with self.assertRaisesRegex(ZaptecError, 'new preview'):
            self.w.set_priority(plan)
        self.assertEqual(self.posts('/priority'), [])

    def test_a_plan_changed_by_hand_is_not_taken(self):
        plan = self.w.prepare_priority('P01', 10)
        plan['set']['prioritized_current_a'] = 32
        with self.assertRaisesRegex(ZaptecError, 'as it gave it'):
            self.w.set_priority(plan)
        self.assertEqual(self.posts('/priority'), [])

    def test_a_refusal_is_said_and_nothing_is_tried_again(self):
        self.stub.update_answers = [(403, {}, '{"title": "Forbidden"}')]
        with self.assertRaisesRegex(ZaptecError, '403'):
            self.w.set_priority(self.w.prepare_priority('P01', 10))
        self.assertEqual(len(self.posts('/priority')), 1)
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'refused'])

    def test_a_lost_answer_is_an_unknown_outcome(self):
        self.stub.update_answers = ['drop']
        with self.assertRaises(client.ZaptecUnconfirmed):
            self.w.set_priority(self.w.prepare_priority('P01', 10))
        self.assertEqual(len(self.posts('/priority')), 1)
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'unknown'])

    def test_nothing_is_sent_while_changes_are_switched_off(self):
        with self.assertRaisesRegex(ZaptecError, 'ZAPTEC_WRITES=1'):
            self.z.set_priority(self.z.prepare_priority('P01', 10))
        self.assertEqual(self.posts('/priority'), [])
        self.assertFalse(os.path.exists(self.log))


class LimitsTest(More):
    def test_a_preview_sends_nothing_and_passes_on_the_warning_of_zaptec(self):
        plan = self.w.prepare_limits('P01', max_current_a=10, max_phases=1)
        self.assertEqual((plan['command'], plan['set']), ('limits', {'max_current_a': 10, 'max_phases': 1}))
        notes = ' '.join(plan['notes'])
        self.assertRegex(notes, 'should generally not be set')
        self.assertRegex(notes, 'max_phases is not among what it reports')
        self.assertRegex(notes, 'A car is charging here')
        self.assertEqual(self.posts('/update'), [])

    def test_at_least_one_limit_and_only_known_ones(self):
        with self.assertRaisesRegex(ZaptecError, 'at least one'):
            self.w.prepare_limits('P01')
        with self.assertRaisesRegex(ZaptecError, 'no limit cable_lock'):
            self.w.prepare_limits('P01', cable_lock=True)

    def test_values_are_checked(self):
        for limits, said in (({'max_current_a': 33}, 'from 0 to 32'), ({'min_current_a': -1}, 'from 0 to 32'),
                             ({'max_current_a': True}, 'from 0 to 32'), ({'max_phases': 2}, '1 or 3'),
                             ({'offline_current_a': -2}, 'or -1'), ({'offline_phases': 'both'}, 'one of'),
                             ({'offline_phases': 7}, 'one of'), ({'meter_interval_s': 1.5}, 'whole number'),
                             ({'meter_interval_s': -1}, 'whole number'), ({'min_current_a': 12, 'max_current_a': 10}, 'above')):
            with self.subTest(limits=limits), self.assertRaisesRegex(ZaptecError, said):
                self.w.prepare_limits('P01', **limits)
        self.assertEqual(self.posts('/update'), [])

    def test_it_goes_out_once_under_the_names_of_zaptec_and_is_read_back(self):
        out = self.w.set_limits(self.w.prepare_limits('P02', max_current_a=10, offline_current_a=-1, offline_phases='3',
                                                      meter_interval_s=1800))
        self.assertEqual([(c['path'], c['body']) for c in self.posts('/update')],
                         [(f'/api/chargers/{uid(102)}/update', {'maxChargeCurrent': 10, 'offlineChargeCurrent': -1,
                                                               'offlineChargePhase': 4, 'meterValueInterval': 1800})])
        self.assertEqual((out['state'], out['seen'], out['now']), ('accepted', True, {'max_current_a': 10, 'offline_current_a': -1}))
        self.assertEqual([(e['state'], e['event']) for e in self.lines()], [('sending', 'limits'), ('accepted', 'limits'), ('seen', 'limits')])

    def test_a_value_that_does_not_show_is_not_seen_and_is_no_error(self):
        self.stub.charger_update_sticks = False
        out = self.w.set_limits(self.w.prepare_limits('P02', max_current_a=10))
        self.assertEqual((out['state'], out['seen']), ('accepted', False))
        self.assertRegex(out['note'], 'in a while')

    def test_limits_that_cannot_be_read_back_say_nothing_of_seen(self):
        out = self.w.set_limits(self.w.prepare_limits('P02', max_phases=1))
        self.assertEqual(out['state'], 'accepted')
        self.assertNotIn('seen', out)

    def test_what_the_charger_shows_already_is_not_sent(self):
        self.w.set_limits(self.w.prepare_limits('P02', max_current_a=10))
        with self.assertRaisesRegex(ZaptecError, 'nothing to change'):
            self.w.prepare_limits('P02', max_current_a=10)
        self.assertEqual(len(self.posts('/update')), 1)

    def test_a_limit_that_changed_since_the_preview_needs_a_new_one(self):
        self.w.set_limits(self.w.prepare_limits('P02', max_current_a=10))
        plan = self.w.prepare_limits('P02', max_current_a=16)
        self.observe(uid(102), 510, '20')
        with self.assertRaisesRegex(ZaptecError, 'new preview'):
            self.w.set_limits(plan)
        self.assertEqual(len(self.posts('/update')), 1)

    def test_a_plan_changed_by_hand_is_not_taken(self):
        plan = self.w.prepare_limits('P02', max_current_a=10)
        plan['set']['max_current_a'] = 32
        with self.assertRaisesRegex(ZaptecError, 'as it gave it'):
            self.w.set_limits(plan)
        self.assertEqual(self.posts('/update'), [])

    def test_a_lost_answer_is_an_unknown_outcome(self):
        self.stub.update_answers = ['drop']
        with self.assertRaises(client.ZaptecUnconfirmed):
            self.w.set_limits(self.w.prepare_limits('P02', max_current_a=10))
        self.assertEqual(len(self.posts('/update')), 1)
        self.assertEqual([e['state'] for e in self.lines()], ['sending', 'unknown'])


class SettingsTest(More):
    def test_a_preview_sends_nothing(self):
        plan = self.w.prepare_settings('garage', phase_switch_current_a=8)
        self.assertEqual((plan['command'], plan['set'], plan['now']['phase_switch_current_a'], plan['now']['minimum_power_when_offline']),
                         ('settings', {'phase_switch_current_a': 8}, 6.0, False))
        self.assertEqual(self.updates_sent(), [])

    def test_values_are_checked(self):
        for settings, said in (({}, 'at least one'), ({'phase_switch_current_a': 64}, 'from 0 to 63'),
                               ({'phase_switch_current_a': True}, 'from 0 to 63'), ({'minimum_power_when_offline': 1}, 'true or false'),
                               ({'minimum_power_when_offline': 'on'}, 'true or false'), ({'max_current_a': 80}, 'no setting')):
            with self.subTest(settings=settings), self.assertRaisesRegex(ZaptecError, said):
                self.w.prepare_settings('garage', **settings)
        self.assertEqual(self.updates_sent(), [])

    def test_what_is_set_already_is_not_sent(self):
        with self.assertRaisesRegex(ZaptecError, 'nothing to change'):
            self.w.prepare_settings('garage', phase_switch_current_a=6, minimum_power_when_offline=False)

    def test_it_goes_out_once_under_the_names_of_zaptec_and_is_read_back(self):
        out = self.w.set_settings(self.w.prepare_settings('garage', phase_switch_current_a=8, minimum_power_when_offline=True))
        self.assertEqual([c['body'] for c in self.updates_sent()], [{'threeToOnePhaseSwitchCurrent': 8, 'minPowerOfflineMode': True}])
        self.assertEqual(self.stub.updates[0][0], GARAGE)
        self.assertEqual((out['state'], out['seen'], out['now']['phase_switch_current_a'], out['now']['minimum_power_when_offline']),
                         ('accepted', True, 8.0, True))
        self.assertEqual([(e['state'], e['event'], e['installation_id']) for e in self.lines()],
                         [('sending', 'settings', GARAGE), ('accepted', 'settings', GARAGE), ('seen', 'settings', GARAGE)])

    def test_it_does_not_count_as_a_change_of_the_available_current(self):
        self.w.set_settings(self.w.prepare_settings('garage', phase_switch_current_a=8))
        self.w.set_current(self.w.prepare_current(32, 'garage'))
        self.assertEqual(len(self.updates_sent()), 2)

    def test_a_setting_that_changed_since_the_preview_needs_a_new_one(self):
        plan = self.w.prepare_settings('garage', phase_switch_current_a=8)
        self.garage()['threeToOnePhaseSwitchCurrent'] = 10.0
        with self.assertRaisesRegex(ZaptecError, 'new preview'):
            self.w.set_settings(plan)
        self.assertEqual(self.updates_sent(), [])

    def test_a_value_that_does_not_show_is_not_seen(self):
        self.stub.update_sticks = False
        out = self.w.set_settings(self.w.prepare_settings('garage', minimum_power_when_offline=True))
        self.assertEqual((out['state'], out['seen']), ('accepted', False))


class MoreToolTest(test_server.RestartToolTest):
    def ask(self, name, **args):
        res, text = self.tool(name, **args)
        self.assertNotIn('isError', res, text)
        return json.loads(text)

    def posts(self):
        return [c for c in self.stub.calls if c['method'] == 'POST' and '/oauth/' not in c['path']]

    def test_without_the_switch_a_preview_carries_no_token(self):
        for name, args in (('zaptec_upgrade_firmware', {'charger': 'P02'}), ('zaptec_stop_and_deauthorize', {'charger': 'P01'}),
                           ('zaptec_prioritize_session', {'charger': 'P01', 'amps': 10}),
                           ('zaptec_set_charger_limits', {'charger': 'P02', 'max_current_a': 10}),
                           ('zaptec_set_installation_settings', {'installation': 'garage', 'phase_switch_current_a': 8})):
            with self.subTest(tool=name):
                out = self.ask(name, **args)
                self.assertEqual(out['sent'], False)
                self.assertNotIn('confirm_token', out)
        self.assertEqual(self.posts(), [])

    def test_each_change_takes_a_preview_and_then_its_token(self):
        self.on()
        for name, args, path in (
                ('zaptec_upgrade_firmware', {'charger': 'P02'}, f'/api/chargers/{uid(102)}/sendCommand/200'),
                ('zaptec_stop_and_deauthorize', {'charger': 'P01'}, f'/api/chargers/{uid(101)}/sendCommand/10001'),
                ('zaptec_set_charger_limits', {'charger': 'P02', 'max_current_a': 10, 'offline_phases': 'all'}, f'/api/chargers/{uid(102)}/update'),
                ('zaptec_set_installation_settings', {'installation': 'garage', 'minimum_power_when_offline': True}, f'/api/installation/{GARAGE}/update')):
            with self.subTest(tool=name):
                before = len(self.posts())
                token = self.ask(name, **args)['confirm_token']
                self.assertEqual(len(self.posts()), before)
                out = self.ask(name, **args, confirm_token=token)
                self.assertEqual(out['state'], 'accepted')
                self.assertEqual([c['path'] for c in self.posts()[before:]], [path])
                res, text = self.tool(name, **args, confirm_token=token)
                self.assertTrue(res.get('isError'), text)
                self.assertEqual(len(self.posts()), before + 1)

    def test_a_priority_takes_a_preview_and_then_its_token(self):
        self.on()
        token = self.ask('zaptec_prioritize_session', charger='P01', amps=10)['confirm_token']
        out = self.ask('zaptec_prioritize_session', charger='P01', amps=10, confirm_token=token)
        self.assertEqual((out['state'], out['set']), ('accepted', {'prioritized_current_a': 10, 'phases': 3}))
        self.assertEqual([(c['path'], c['body']) for c in self.posts()],
                         [(f'/api/session/{LIVE}/priority', {'prioritizedPhases': 3, 'prioritizedCurrent': 10})])

    def test_a_token_is_for_what_its_preview_named(self):
        self.on()
        cases = (('zaptec_prioritize_session', {'charger': 'P01', 'amps': 10}, {'charger': 'P01', 'amps': 16}),
                 ('zaptec_prioritize_session', {'charger': 'P01', 'amps': 10}, {'charger': 'P01', 'amps': 10, 'phases': 1}),
                 ('zaptec_set_charger_limits', {'charger': 'P02', 'max_current_a': 10}, {'charger': 'P02', 'max_current_a': 32}),
                 ('zaptec_set_charger_limits', {'charger': 'P02', 'max_current_a': 10}, {'charger': 'P02', 'max_current_a': 10, 'max_phases': 1}),
                 ('zaptec_set_charger_limits', {'charger': 'P02', 'max_current_a': 10}, {'charger': 'P01', 'max_current_a': 10}),
                 ('zaptec_set_installation_settings', {'installation': 'garage', 'minimum_power_when_offline': True},
                  {'installation': 'garage', 'minimum_power_when_offline': 1}),
                 ('zaptec_set_installation_settings', {'installation': 'garage', 'phase_switch_current_a': 8},
                  {'installation': 'garage', 'phase_switch_current_a': 10}))
        for name, shown, sent in cases:
            with self.subTest(tool=name, sent=sent):
                token = self.ask(name, **shown)['confirm_token']
                res, text = self.tool(name, **sent, confirm_token=token)
                self.assertTrue(res.get('isError'), text)
        self.assertEqual(self.posts(), [])

    def test_the_token_of_one_change_does_not_send_another(self):
        self.on()
        token = self.ask('zaptec_restart_charger', charger='P02')['confirm_token']
        res, text = self.tool('zaptec_upgrade_firmware', charger='P02', confirm_token=token)
        self.assertTrue(res.get('isError'), text)
        self.assertEqual(self.posts(), [])

    def test_an_argument_the_tool_does_not_have_runs_nothing(self):
        self.on()
        res, text = self.tool('zaptec_set_charger_limits', charger='P02', cable_lock=True)
        self.assertTrue(res.get('isError'))
        self.assertRegex(text, 'no argument cable_lock')
        self.assertEqual(self.posts(), [])


def load_tests(loader, standard, pattern):
    """Only what this file adds: the tests of the classes it builds on run from their own files."""
    suite = unittest.TestSuite()
    for case in (UpgradeTest, DeauthorizeTest, PriorityTest, LimitsTest, SettingsTest):
        suite.addTests(loader.loadTestsFromTestCase(case))
    suite.addTests(MoreToolTest(n) for n in loader.getTestCaseNames(MoreToolTest) if n in vars(MoreToolTest))
    return suite
