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

from site_data import SECRET  # noqa: E402
from stub_api import PASSWORD, USER, StubApi  # noqa: E402
from zaptec_portal import __version__, server  # noqa: E402

TOOLS = ['zaptec_installations', 'zaptec_installation', 'zaptec_circuits', 'zaptec_chargers', 'zaptec_status',
         'zaptec_charger_state', 'zaptec_sessions', 'zaptec_usage', 'zaptec_firmware']
EXAMPLES = {
    'zaptec_installations': {}, 'zaptec_installation': {'installation': 'garage', 'users': True},
    'zaptec_circuits': {'installation': 'garage'}, 'zaptec_chargers': {'installation': 'garage'},
    'zaptec_status': {'installation': 'garage'}, 'zaptec_charger_state': {'charger': 'P01', 'all': True},
    'zaptec_sessions': {'month': '2026-11', 'installation': 'garage', 'include_voided': True},
    'zaptec_usage': {'month': '2026-11', 'installation': 'garage', 'by': 'card'}, 'zaptec_firmware': {'installation': 'garage'}}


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

    def rpc(self, method, **params):
        return server.handle({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params})

    def tool(self, name, **args):
        res = self.rpc('tools/call', name=name, arguments=args)
        return res, res['content'][0]['text']


class ToolsTest(Base):
    def test_the_tools_there_are_and_none_changes_anything(self):
        tools = self.rpc('tools/list')['tools']
        self.assertEqual([t['name'] for t in tools], TOOLS)
        for t in tools:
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


class RpcTest(Base):
    def test_initialize(self):
        res = self.rpc('initialize', protocolVersion='2025-06-18')
        self.assertEqual((res['protocolVersion'], res['serverInfo']), ('2025-06-18', {'name': 'zaptec-portal', 'version': __version__}))
        self.assertIn('tools', res['capabilities'])
        self.assertIn('only reads', res['instructions'])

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
