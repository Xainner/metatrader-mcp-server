"""Deployment contracts; no terminal connection or broker send is performed."""
import asyncio
import importlib.util
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import patch, Mock


@unittest.skipUnless(os.name == 'nt', 'Windows deployment')
class DemoAdapterTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('demo_adapter_test', Path(__file__).resolve().parents[1]/'demo_server.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.account = SimpleNamespace(login=1, server='demo', trade_mode=0, trade_allowed=True, trade_expert=True)
        self.terminal = SimpleNamespace(connected=True, trade_allowed=True, tradeapi_disabled=False)

    def test_native_schemas_are_preserved_and_context_is_hidden(self):
        async def check():
            tools = {t.name: t for t in await self.module.mcp.list_tools()}
            self.assertEqual(len(tools), 52)
            self.assertIn('account_status', tools)
            self.assertTrue(tools['get_strategy_runner_report'].annotations.readOnlyHint)
            self.assertIn('type', tools['preview_order'].inputSchema['required'])
            self.assertNotIn('direction', tools['preview_order'].inputSchema['properties'])
            self.assertIn('symbol', tools['get_trading_snapshot'].inputSchema['required'])
            for tool in tools.values():
                self.assertNotIn('ctx', tool.inputSchema['properties'])
            for name in self.module.RESEARCH_TOOLS:
                self.assertTrue(tools[name].annotations.readOnlyHint)
        asyncio.run(check())

    def test_last_send_boundary_rejects_live_switched_and_disabled_accounts(self):
        mod = self.module
        send = Mock(return_value='mock-only')
        with patch.object(mod.mt5, 'account_info', return_value=self.account), patch.object(mod.mt5, 'terminal_info', return_value=self.terminal), patch.object(mod, 'REAL_ORDER_SEND', send):
            mod.BOUND_ACCOUNT = (1, 'demo')
            self.account.trade_mode = mod.mt5.ACCOUNT_TRADE_MODE_REAL
            with self.assertRaises(RuntimeError): mod.checked_order_send({})
            self.account.trade_mode = mod.mt5.ACCOUNT_TRADE_MODE_DEMO
            self.account.login = 2
            with self.assertRaises(RuntimeError): mod.checked_order_send({})
            self.account.login = 1
            self.terminal.tradeapi_disabled = True
            with self.assertRaises(RuntimeError): mod.checked_order_send({})
            send.assert_not_called()
            self.terminal.tradeapi_disabled = False
            self.assertEqual(mod.checked_order_send({}), 'mock-only')
            send.assert_called_once()

    def test_real_profile_pins_server_and_account_at_send_boundary(self):
        mod = self.module
        self.account.trade_mode = mod.mt5.ACCOUNT_TRADE_MODE_REAL
        self.account.server = 'Exness-MT5Real11'
        mod.SESSION_CONFIG = {'account_mode':'real','expected_server':'Exness-MT5Real11','expected_login':1}
        mod.BOUND_ACCOUNT = (1,'Exness-MT5Real11')
        send=Mock(return_value='mock-only')
        with patch.object(mod.mt5,'account_info',return_value=self.account), patch.object(mod.mt5,'terminal_info',return_value=self.terminal), patch.object(mod,'REAL_ORDER_SEND',send):
            self.assertEqual(mod.checked_order_send({}), 'mock-only')
            self.account.server='Exness-MT5Real12'
            with self.assertRaisesRegex(RuntimeError,'servidor'): mod.checked_order_send({})
            self.account.server='Exness-MT5Real11'
            self.account.login=2
            with self.assertRaisesRegex(RuntimeError,'expected_login'): mod.checked_order_send({})
            self.account.login=1
            self.account.trade_mode=mod.mt5.ACCOUNT_TRADE_MODE_DEMO
            with self.assertRaisesRegex(RuntimeError,'modo REAL'): mod.checked_order_send({})
            self.account.trade_mode=mod.mt5.ACCOUNT_TRADE_MODE_REAL
            self.terminal.tradeapi_disabled=True
            with self.assertRaisesRegex(RuntimeError,'bloquea'): mod.checked_order_send({})
            send.assert_called_once()

    def test_real_configuration_is_explicit_and_has_separate_state(self):
        mod=self.module
        with tempfile.TemporaryDirectory() as tmp, patch.object(mod,'ROOT',Path(tmp)):
            self.assertEqual(mod.configuration()['account_mode'],'demo')
            mod.LAUNCH_OPTIONS={'account_mode':'real'}
            with self.assertRaisesRegex(ValueError,'expected_server'): mod.configuration()
            mod.LAUNCH_OPTIONS={'account_mode':'real','expected_server':'MT5Real11'}
            settings=mod.configuration()
            self.assertEqual(settings['expected_server'],'Exness-MT5Real11')
            self.assertTrue(settings['state_db'].endswith('state-real.sqlite3'))
            self.assertFalse(settings['supervisor_enabled'])
            mod.LAUNCH_OPTIONS={'account_mode':'invalid'}
            with self.assertRaises(ValueError): mod.configuration()
            mod.LAUNCH_OPTIONS={}
            mod.CONFIG_PATH=Path(tmp)/'missing.json'
            with self.assertRaises(ValueError): mod.configuration()

    def test_real_lifespan_enables_core_guard_and_check_never_starts_rules(self):
        async def check():
            mod=self.module
            self.account.trade_mode=mod.mt5.ACCOUNT_TRADE_MODE_REAL
            self.account.server='Exness-MT5Real11'
            config={'account_mode':'real','expected_server':'Exness-MT5Real11','terminal_path':'fake-terminal',
                    'state_db':'fake-real-state','supervisor_enabled':True}
            client=SimpleNamespace(connect=Mock(),disconnect=Mock(),connection=SimpleNamespace())
            mod.CHECK_ONLY=True
            with patch.object(mod,'configuration',return_value=config), patch.object(mod.mt5,'initialize',return_value=True), patch.object(mod.mt5,'account_info',return_value=self.account), patch.object(mod.mt5,'terminal_info',return_value=self.terminal), patch.object(mod,'MT5Client',return_value=client) as factory, patch('metatrader_client.supervisor.PositionSupervisor') as supervisor:
                async with mod.lifespan(mod.mcp) as app:
                    self.assertIsNone(app.supervisor)
                    self.assertTrue(factory.call_args.kwargs['config']['risk']['allow_live_trading'])
                    self.assertEqual(factory.call_args.kwargs['config']['state_db'],'fake-real-state')
                supervisor.assert_not_called()
                self.assertIsNone(mod.SESSION_CONFIG)
                client.disconnect.assert_called_once()
        asyncio.run(check())

    def test_status_does_not_label_real_account_as_demo(self):
        async def check():
            from metatrader_client.risk import RiskConfig
            mod=self.module
            self.account.trade_mode=mod.mt5.ACCOUNT_TRADE_MODE_REAL
            self.account.server='Exness-MT5Real11'
            mod.SESSION_CONFIG={'account_mode':'real','expected_server':'Exness-MT5Real11'}
            async def run(tool,stage,function): return function()
            app=SimpleNamespace(bridge=SimpleNamespace(run=run),supervisor=None,client=SimpleNamespace(connection=SimpleNamespace(
                store=SimpleNamespace(path='fake-real-state'),risk_guard=SimpleNamespace(config=RiskConfig.from_sources({'allow_live_trading':True,'duplicate_window_seconds':3})))) )
            ctx=SimpleNamespace(request_context=SimpleNamespace(lifespan_context=app))
            with patch.object(mod.mt5,'account_info',return_value=self.account),patch.object(mod.mt5,'terminal_info',return_value=self.terminal):
                result=await mod.demo_status(ctx)
                self.assertFalse(result['account_is_demo'])
                self.assertTrue(result['account_is_real'])
                self.assertEqual(result['account_mode'],'real')
                self.assertEqual(result['account_server'],'Exness-MT5Real11')
        asyncio.run(check())

    def test_research_network_does_not_occupy_mt5_worker(self):
        async def check():
            mod = self.module
            entered, release = threading.Event(), threading.Event()
            bridge = mod.DemoBridge(None)
            ctx = SimpleNamespace(request_context=SimpleNamespace(lifespan_context=SimpleNamespace(bridge=bridge)))
            def analyze(context):
                entered.set()
                if not release.wait(3): raise RuntimeError('test timed out')
                return {'status': 'ok'}
            with patch.object(mod, 'ensure_demo'), patch.dict(mod.legacy, get_market_context=lambda **kw: {}), patch.object(mod.research, 'analyze_market_context', analyze):
                task = asyncio.create_task(mod.get_gold_research(ctx))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    self.assertEqual(await asyncio.wait_for(bridge.run('read_probe', 'read', lambda: 7), .5), 7)
                finally:
                    release.set()
                    await task
                    bridge.shutdown()
        asyncio.run(check())
