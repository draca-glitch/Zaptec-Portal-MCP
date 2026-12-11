"""The MCP server against the stand-in for the Zaptec API: tools, errors, JSON-RPC."""
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from site_data import SECRET, uid  # noqa: E402
from stub_api import PASSWORD, USER, StubApi  # noqa: E402
from zaptec_portal import __version__, client, server  # noqa: E402

TOOLS = ['zaptec_installations', 'zaptec_installation', 'zaptec_circuits', 'zaptec_chargers', 'zaptec_status',
         'zaptec_charger_state', 'zaptec_sessions', 'zaptec_usage', 'zaptec_firmware', 'zaptec_write_log']
EXAMPLES = {
    'zaptec_installations': {}, 'zaptec_installation': {'installation': 'garage', 'users': True},
    'zaptec_circuits': {'installation': 'garage'}, 'zaptec_chargers': {'installation': 'garage'},
    'zaptec_status': {'installation': 'garage'}, 'zaptec_charger_state': {'charger': 'P01', 'all': True},
    'zaptec_sessions': {'month': '2026-11', 'installation': 'garage', 'include_voided': True},
    'zaptec_usage': {'month': '2026-11', 'installation': 'garage', 'by': 'card'},
    'zaptec_firmware': {'installation': 'garage', 'history': True}, 'zaptec_write_log': {}}


class Base(unittest.TestCase):
    def setUp(self):
        self.stub = StubApi()
        self.addCleanup(self.stub.close)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = {'HOME': self.tmp.name, 'ZAPTEC_URL': self.stub.url, 'ZAPTEC_USER': USER, 'ZAPTEC_PASSWORD': PASSWORD}
        patcher = mock.patch.dict(os.environ, self.env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        server.reset()
        self.addCleanup(server.reset)
        client._SENT_HERE.clear()

    def rpc(self, method, **params):
        return server.handle({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params})

    def tool(self, name, **args):
        res = self.rpc('tools/call', name=name, arguments=args)
        return res, res['content'][0]['text']


class ToolsTest(Base):
    def test_the_tools_there_are_and_which_only_read(self):
        tools = self.rpc('tools/list')['tools']
        self.assertEqual(sorted(t['name'] for t in tools), sorted(TOOLS + ['zaptec_restart_charger', 'zaptec_pause_charging',
                                                                    'zaptec_resume_charging', 'zaptec_set_available_current',
                                                                    'zaptec_upgrade_firmware', 'zaptec_stop_and_deauthorize', 'zaptec_prioritize_session', 'zaptec_set_charger_limits', 'zaptec_set_installation_settings']))
        for t in tools:
            if t['name'] in TOOLS:
                self.assertEqual(t['annotations'], {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': True})
            self.assertEqual(t['inputSchema']['type'], 'object')
        self.assertEqual(sorted(EXAMPLES), sorted(TOOLS))

    def test_every_tool_answers_with_json(self):
        for name in TOOLS:
            res, text = self.tool(name, **EXAMPLES[name])
            self.assertNotIn('isError', res, text)
            self.assertIsInstance(json.loads(text), dict, name)
        self.assertEqual([c['method'] for c in self.stub.calls if c['method'] != 'GET'], ['POST'])

    def test_nothing_secret_and_no_password_in_any_answer(self):
        for name in TOOLS:
            _, text = self.tool(name, **EXAMPLES[name])
            self.assertNotIn(SECRET, text, name)
            self.assertNotIn(PASSWORD, text, name)

    def test_one_login_for_many_calls(self):
        for name in ('zaptec_installations', 'zaptec_chargers', 'zaptec_status'):
            self.tool(name, **EXAMPLES[name])
        self.assertEqual(len(self.stub.token_calls), 1)

    def test_status(self):
        out = json.loads(self.tool('zaptec_status', installation='garage')[1])
        self.assertEqual(out['counts'], {'charging': 1, 'connected': 1, 'free': 1, 'offline': 1})

    def test_the_state_of_a_charger_is_the_summary_unless_all_is_asked(self):
        self.assertNotIn('observations', json.loads(self.tool('zaptec_charger_state', charger='P01')[1]))
        self.assertIn('observations', json.loads(self.tool('zaptec_charger_state', charger='P01', all=True)[1]))

    def test_sessions_show_fifty_rows_unless_told_otherwise(self):
        row = self.stub.site['sessions'][2]
        for n in range(60):
            self.stub.site['sessions'].append({**row, 'id': f'00000000-0000-4000-8000-{7000 + n:012d}'})
        out = json.loads(self.tool('zaptec_sessions', month='2026-11', installation='garage')[1])
        self.assertEqual((len(out['sessions']), out['totals']['sessions'], out['not_shown']), (50, 66, 16))
        out = json.loads(self.tool('zaptec_sessions', month='2026-11', installation='garage', limit=3)[1])
        self.assertEqual(len(out['sessions']), 3)

    def test_usage_per_user_by_default(self):
        out = json.loads(self.tool('zaptec_usage', month='2026-11', installation='garage')[1])
        self.assertEqual((out['grouped_by'], out['totals']), ('user', {'sessions': 6, 'kwh': 72.0}))

    def test_an_error_of_the_service_or_of_the_question_is_an_error_result(self):
        res, text = self.tool('zaptec_charger_state', charger='nope')
        self.assertTrue(res['isError'])
        self.assertTrue(text.startswith('Zaptec error: '), text)
        res, text = self.tool('zaptec_charger_state')
        self.assertTrue(res['isError'])
        self.assertTrue(text.startswith('Zaptec error: '), text)

    def test_arguments_of_the_wrong_kind_are_refused_and_do_not_crash(self):
        for name, args in (('zaptec_installation', {'installation': 5}), ('zaptec_usage', {'month': '2026-11', 'installation': 'garage', 'by': ['user']}),
                           ('zaptec_sessions', {'month': 11, 'installation': 'garage'}), ('zaptec_sessions', {'month': '2026-11', 'installation': 'garage', 'limit': 'ten'}),
                           ('zaptec_sessions', {'since': {'a': 1}, 'until': '2026-11-02', 'installation': 'garage'}),
                           ('zaptec_charger_state', {'charger': ['P01']}), ('zaptec_chargers', {'installation': {'name': 'garage'}}),
                           ('zaptec_sessions', {'month': '0001-01', 'installation': 'garage'}), ('zaptec_usage', {'month': '9999-12', 'installation': 'garage'}),
                           ('zaptec_sessions', {'since': '0001-01-01T00:00:00+14:00', 'until': '2026-01-01', 'installation': 'garage'}),
                           ('zaptec_charger_state', {'charger': 'P01\ud800'}), ('zaptec_installation', {'installation': '\x00'})):
            res, text = self.tool(name, **args)
            self.assertTrue(res.get('isError'), (name, args))
            self.assertTrue(text.startswith('Zaptec error: '), (name, args, text))

    def test_missing_settings_are_an_error_result(self):
        with mock.patch.dict(os.environ, {'HOME': self.tmp.name}, clear=True):
            server.reset()
            res, text = self.tool('zaptec_installations')
        self.assertTrue(res['isError'])
        self.assertIn('ZAPTEC_PASSWORD', text)

    def test_a_service_in_trouble_is_said_as_such(self):
        self.stub.token_fail = [(500, {}, json.dumps({'error': 'server_error', 'error_description': 'An error occurred while executing the token hook.'}))]
        res, text = self.tool('zaptec_installations')
        self.assertTrue(res['isError'])
        self.assertIn('fault at their end', text)


class RestartToolTest(Base):
    def on(self):
        folder = os.path.join(self.tmp.name, '.config', 'zaptec-portal')
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, 'settings.env'), 'w', encoding='utf-8') as fh:
            fh.write('ZAPTEC_WRITES=1\nZAPTEC_VERIFY=0\n')
        os.chmod(os.path.join(folder, 'settings.env'), 0o600)
        server.reset()

    def sent(self):
        return [c for c in self.stub.calls if '/sendCommand/' in c['path']]

    def preview(self, charger='P02'):
        res, text = self.tool('zaptec_restart_charger', charger=charger)
        self.assertNotIn('isError', res, text)
        return json.loads(text)

    def test_the_restart_tool_is_marked_as_one_that_changes_things(self):
        tools = {t['name']: t for t in self.rpc('tools/list')['tools']}
        self.assertEqual(tools['zaptec_restart_charger']['annotations'],
                         {'readOnlyHint': False, 'destructiveHint': True, 'idempotentHint': False, 'openWorldHint': True})
        self.assertEqual(tools['zaptec_restart_charger']['inputSchema']['required'], ['charger'])

    def test_while_changes_are_off_there_is_a_preview_and_no_token(self):
        out = self.preview()
        self.assertEqual((out['sent'], out['preview']['charger'], out['preview']['command']), (False, 'P02', 'restart'))
        self.assertNotIn('confirm_token', out)
        self.assertIn('ZAPTEC_WRITES=1', out['next'])
        res, text = self.tool('zaptec_restart_charger', charger='P02', confirm_token='0123abcd')
        self.assertTrue(res['isError'])
        self.assertEqual(self.sent(), [])

    def test_the_environment_does_not_switch_changes_on(self):
        with mock.patch.dict(os.environ, {'ZAPTEC_WRITES': '1'}):
            server.reset()
            self.assertNotIn('confirm_token', self.preview())

    def test_two_calls_make_one_restart(self):
        self.on()
        first = self.preview()
        self.assertEqual((first['sent'], self.sent()), (False, []))
        res, text = self.tool('zaptec_restart_charger', charger='P02', confirm_token=first['confirm_token'])
        self.assertNotIn('isError', res, text)
        self.assertEqual((json.loads(text)['state'], self.stub.commands), ('accepted', [(uid(102), 102)]))
        res, text = self.tool('zaptec_restart_charger', charger='P02', confirm_token=first['confirm_token'])
        self.assertTrue(res['isError'])
        self.assertIn('confirm_token', text)
        self.assertEqual(len(self.sent()), 1)

    def test_a_token_is_for_the_charger_of_its_preview(self):
        self.on()
        token = self.preview('P02')['confirm_token']
        res, text = self.tool('zaptec_restart_charger', charger='P04', confirm_token=token)
        self.assertTrue(res['isError'])
        self.assertIn('another charger', text)
        self.assertEqual(self.sent(), [])
        res, text = self.tool('zaptec_restart_charger', charger='ZPR000102', confirm_token=token)     # the same charger by its serial number
        self.assertNotIn('isError', res, text)
        self.assertEqual(self.stub.commands, [(uid(102), 102)])

    def test_a_newer_preview_retires_the_older_token(self):
        self.on()
        old, new = self.preview()['confirm_token'], self.preview()['confirm_token']
        self.assertNotEqual(old, new)
        res, text = self.tool('zaptec_restart_charger', charger='P02', confirm_token=old)
        self.assertTrue(res['isError'])
        self.assertIn('confirm_token', text)                    # said in the words of the tool, not of the library under it
        self.assertEqual(self.sent(), [])
        res, text = self.tool('zaptec_restart_charger', charger='P02', confirm_token=new)
        self.assertNotIn('isError', res, text)

    def test_a_token_is_good_for_five_minutes(self):
        self.on()
        with mock.patch.object(server.time, 'monotonic', return_value=1000.0):
            token = self.preview()['confirm_token']
        with mock.patch.object(server.time, 'monotonic', return_value=1301.0):
            res, _ = self.tool('zaptec_restart_charger', charger='P02', confirm_token=token)
        self.assertTrue(res['isError'])
        self.assertEqual(self.sent(), [])

    def test_a_made_up_token_sends_nothing(self):
        self.on()
        self.preview()
        for token in ('deadbeef', '', 5, True, ['x'], {'a': 1}):
            with self.subTest(token=token):
                res, _ = self.tool('zaptec_restart_charger', charger='P02', confirm_token=token)
                self.assertTrue(res['isError'])
        self.assertEqual(self.sent(), [])

    def test_what_was_sent_can_be_read_back(self):
        self.on()
        self.tool('zaptec_restart_charger', charger='P02', confirm_token=self.preview()['confirm_token'])
        res, text = self.tool('zaptec_write_log')
        self.assertEqual([(e['state'], e['charger']) for e in json.loads(text)['entries']], [('sending', 'P02'), ('accepted', 'P02')])
        self.assertNotIn(PASSWORD, text)

    def test_the_switch_is_read_again_at_the_send(self):
        self.on()
        token = self.preview()['confirm_token']
        with open(os.path.join(self.tmp.name, '.config', 'zaptec-portal', 'settings.env'), 'w', encoding='utf-8') as fh:
            fh.write('#ZAPTEC_WRITES=1\n')
        res, text = self.tool('zaptec_restart_charger', charger='P02', confirm_token=token)
        self.assertTrue(res['isError'])
        self.assertIn('ZAPTEC_WRITES=1', text)
        self.assertEqual(self.sent(), [])
        self.assertNotIn('confirm_token', self.preview())

    def test_a_call_without_an_id_runs_nothing(self):
        self.on()
        token = self.preview()['confirm_token']
        res = server.handle({'jsonrpc': '2.0', 'method': 'tools/call',
                             'params': {'name': 'zaptec_restart_charger', 'arguments': {'charger': 'P02', 'confirm_token': token}}})
        self.assertIsNone(res)
        self.assertEqual(self.sent(), [])

    def test_the_preview_shows_nothing_that_only_the_program_needs(self):
        self.on()
        out = self.preview()
        self.assertEqual([k for k in out['preview'] if k.startswith('_')], [])
        self.assertEqual(len(out['confirm_token']), 16)

    def test_a_token_does_not_outlive_five_minutes_of_the_wall_clock_either(self):
        self.on()
        with mock.patch.object(server.time, 'time', return_value=5000.0):
            token = self.preview()['confirm_token']
        with mock.patch.object(server.time, 'time', return_value=5301.0):
            res, _ = self.tool('zaptec_restart_charger', charger='P02', confirm_token=token)
        self.assertTrue(res['isError'])
        self.assertEqual(self.sent(), [])

    def test_an_outcome_that_is_unknown_says_not_to_send_again(self):
        self.on()
        self.stub.command_answers = ['drop']
        res, text = self.tool('zaptec_restart_charger', charger='P02', confirm_token=self.preview()['confirm_token'])
        self.assertTrue(res['isError'])
        self.assertIn('may or may not', text)
        self.assertEqual(len(self.sent()), 1)


class RpcTest(Base):
    def test_initialize(self):
        res = self.rpc('initialize', protocolVersion='2025-06-18')
        self.assertEqual((res['protocolVersion'], res['serverInfo']), ('2025-06-18', {'name': 'zaptec-portal', 'version': __version__}))
        self.assertIn('tools', res['capabilities'])
        self.assertIn('confirm_token', res['instructions'])
        self.assertIn('Never confirm on your own judgment', res['instructions'])

    def test_ping_and_an_unknown_tool(self):
        self.assertEqual(self.rpc('ping'), {})
        res, text = self.tool('zaptec_start_charging')
        self.assertTrue(res['isError'])
        self.assertIn('unknown tool', text)

    def serve(self, *lines):
        out = io.StringIO()
        with mock.patch('sys.stdin', io.StringIO('\n'.join(lines) + '\n')), mock.patch('sys.stdout', out):
            server.serve()
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def test_the_loop_answers_requests_and_survives_what_is_not_one(self):
        answers = self.serve('not json', '[1, 2]', '"text"', '', json.dumps({'jsonrpc': '2.0', 'id': 7, 'method': 'ping'}),
                             json.dumps({'jsonrpc': '2.0', 'method': 'notifications/initialized'}),
                             json.dumps({'jsonrpc': '2.0', 'id': 8, 'method': 'resources/list'}),
                             json.dumps({'jsonrpc': '2.0', 'id': 9, 'method': 'tools/call', 'params': 'not an object'}))
        self.assertEqual(answers[0], {'jsonrpc': '2.0', 'id': 7, 'result': {}})
        self.assertEqual((answers[1]['id'], answers[1]['error']['code']), (8, -32601))
        self.assertEqual(answers[2]['id'], 9)
        self.assertEqual(len(answers), 3)

    def test_a_request_id_that_cannot_be_written_as_utf8_does_not_end_the_loop(self):
        raw = io.BytesIO()
        out = io.TextIOWrapper(raw, encoding='utf-8')
        lines = '{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}\n' + json.dumps({'jsonrpc': '2.0', 'id': 7, 'method': 'ping'}) + '\n'
        with mock.patch('sys.stdin', io.StringIO(lines)), mock.patch('sys.stdout', out):
            server.serve()
            out.flush()
        answers = [json.loads(line) for line in raw.getvalue().decode('utf-8').splitlines()]
        self.assertEqual([a['id'] for a in answers], ['\ud800', 7])

    def test_a_tool_answer_through_the_loop(self):
        answers = self.serve(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                         'params': {'name': 'zaptec_chargers', 'arguments': {'installation': 'gäst'}}}))
        rows = json.loads(answers[0]['result']['content'][0]['text'])['chargers']
        self.assertEqual([r['name'] for r in rows], ['G01'])


if __name__ == '__main__':
    unittest.main()
