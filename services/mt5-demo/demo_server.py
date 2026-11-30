"""Versioned XAUUSDm deployment: native 0.7 tools plus research adapters.

MIT for this deployment; loaded research functions retain their AGPL license.
Real accounts require an explicit profile and an exact server match.
No rules or orders are created on startup.
"""
import argparse
import asyncio
from contextlib import asynccontextmanager
import functools
import importlib.util
from importlib.metadata import version
import inspect
import json
import os
from pathlib import Path
import sys
import threading

import MetaTrader5 as mt5
from mcp.server.fastmcp import FastMCP, Context
from mcp.types import ToolAnnotations
from metatrader_client import MT5Client
from metatrader_mcp import server as upstream
from metatrader_mcp.bridge import Bridge
from metatrader_mcp.logging_config import configure_logging

ROOT = Path(os.environ.get('MT5_DEMO_HOME', Path(__file__).resolve().parents[3]))
CORE_COMMIT = '207496cb29111720c0eefaf613982a5febac0863'
SYMBOL = 'XAUUSDm'
LOCK = threading.RLock()
BOUND_ACCOUNT = None
SESSION_CONFIG = None
CONFIG_PATH = None
LAUNCH_OPTIONS = {}
CHECK_ONLY = False
REAL_ORDER_SEND = mt5.order_send


def configuration():
    """Load private deployment settings, retaining environment risk limits."""
    path = CONFIG_PATH or ROOT/'demo-config.json'
    config = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    if CONFIG_PATH and not path.exists():
        raise ValueError('No existe el archivo de configuración solicitado')
    config.update(LAUNCH_OPTIONS)
    config.setdefault('account_mode', 'demo')
    if config['account_mode'] not in ('demo', 'real'):
        raise ValueError('account_mode debe ser demo o real')
    if config.get('expected_server') == 'MT5Real11':
        config['expected_server'] = 'Exness-MT5Real11'
    if config['account_mode'] == 'real' and not config.get('expected_server'):
        raise ValueError('Una cuenta real requiere expected_server explícito')
    if config.get('expected_server') is not None and (not isinstance(config['expected_server'], str) or not config['expected_server'].strip()):
        raise ValueError('expected_server debe ser un nombre de servidor exacto')
    if config.get('expected_login') is not None and (type(config['expected_login']) is not int or config['expected_login'] <= 0):
        raise ValueError('expected_login debe ser un número de cuenta positivo')
    config.setdefault('terminal_path', r'C:\Program Files\MetaTrader 5\terminal64.exe')
    state_name = 'state-real.sqlite3' if config['account_mode'] == 'real' else 'state.sqlite3'
    config.setdefault('state_db', str(ROOT/'data'/state_name))
    config.setdefault('supervisor_enabled', config['account_mode'] == 'demo')
    config.setdefault('duplicate_window_seconds', 3.0)
    if config['duplicate_window_seconds'] != 3.0:
        raise ValueError('This deployment preserves the owner-selected 3-second duplicate window')
    return config


def ensure_account(*, writing=False):
    """Enforce account mode, configured server/login and session identity."""
    config = SESSION_CONFIG if SESSION_CONFIG is not None else configuration()
    account, terminal = mt5.account_info(), mt5.terminal_info()
    if account is None or terminal is None or not terminal.connected:
        raise RuntimeError('MT5 no está conectado a una cuenta')
    expected_mode = mt5.ACCOUNT_TRADE_MODE_REAL if config['account_mode'] == 'real' else mt5.ACCOUNT_TRADE_MODE_DEMO
    if account.trade_mode != expected_mode:
        raise RuntimeError('La cuenta MT5 no corresponde al modo '+config['account_mode'].upper())
    if config.get('expected_server') and account.server != config['expected_server']:
        raise RuntimeError('El servidor MT5 no coincide con expected_server')
    if config.get('expected_login') is not None and account.login != config['expected_login']:
        raise RuntimeError('La cuenta MT5 no coincide con expected_login')
    if BOUND_ACCOUNT is not None and (account.login, account.server) != BOUND_ACCOUNT:
        raise RuntimeError('La cuenta MT5 cambió; reconecta el MCP para vincularla de nuevo')
    if writing and (not terminal.trade_allowed or terminal.tradeapi_disabled or
                    not account.trade_allowed or not account.trade_expert):
        raise RuntimeError('MT5/cuenta bloquea trading algorítmico o la API Python')
    return account, terminal


def ensure_demo(*, writing=False):
    """Compatibility name for research adapters; applies the configured mode."""
    return ensure_account(writing=writing)


def checked_order_send(request):
    """Check configured account binding and permissions at the final send boundary."""
    with LOCK:
        ensure_demo(writing=True)
        return REAL_ORDER_SEND(request)


class DemoBridge(Bridge):
    def _call(self, tool, stage, function, ticket):
        def guarded():
            with LOCK:
                ensure_demo()
                return function()
        return super()._call(tool, stage, guarded, ticket)


@asynccontextmanager
async def lifespan(server):
    global BOUND_ACCOUNT, SESSION_CONFIG
    config = configuration()
    client = None
    bridge = None
    supervisor = None
    try:
        SESSION_CONFIG = config
        if not mt5.initialize(config['terminal_path'], timeout=15000):
            raise RuntimeError('No se pudo conectar con el terminal MT5')
        account, _ = ensure_demo()
        BOUND_ACCOUNT = (account.login, account.server)
        client = MT5Client(config={
            'path': config['terminal_path'], 'state_db': config['state_db'],
            'risk': {'duplicate_window_seconds': 3.0, 'allow_live_trading': config['account_mode'] == 'real'},
        })
        client.connect()
        ensure_demo()
        mt5.order_send = checked_order_send
        bridge = DemoBridge(client)
        if config['supervisor_enabled'] and not CHECK_ONLY:
            from metatrader_client.supervisor import PositionSupervisor
            supervisor = PositionSupervisor(client.connection)
            loop = asyncio.get_running_loop()
            supervisor.start(lambda cycle: asyncio.run_coroutine_threadsafe(
                bridge.run('position_supervisor', 'send', cycle), loop).result())
        yield upstream.AppContext(client=client, bridge=bridge, supervisor=supervisor)
    finally:
        if supervisor is not None:
            await asyncio.to_thread(supervisor.stop)
        if bridge is not None:
            bridge.shutdown()
        mt5.order_send = REAL_ORDER_SEND
        BOUND_ACCOUNT = None
        SESSION_CONFIG = None
        if client is not None:
            client.disconnect()
        else:
            mt5.shutdown()


mcp = FastMCP('metatrader-demo', lifespan=lifespan, log_level='WARNING', instructions=(
    'Centro XAUUSDm, cuenta y servidor vinculados al iniciar. Primero account_status. '
    'El modo demo o real se configura explícitamente; comprueba account_mode y account_server. '
    'Herramientas nativas 0.7: snapshots y previews devuelven error/message/data; '
    'preview_order requiere symbol="XAUUSDm" y type="BUY"/"SELL", con volume o risk_amount. '
    'Usa send_with.arguments con preview_id y un request_id estable por intención. '
    'No reintentes resultados inciertos: consulta get_request_status/reconcile_request y posiciones. '
    'El riesgo/reservas coordina conexiones que usan el mismo state_db. No hay presupuestos automáticos elegidos. '
    'Bulk requiere scope explícito; primero dry_run. Crear una regla autoriza al supervisor a ejecutarla: '
    'hazlo solo bajo mandato del propietario. No se crean reglas ni se abre nada al arrancar. '
    'get_gold_research captura datos reales de MT5 y analiza en server2; no reconstruyas ni renueves timestamps. '
    'Las señales de WhatsApp/Telegram se consultan por gold-research; no son permisos de ejecución. '
    'Consulta gold-research.get_research_status para comprobar sesión y recepción de FXTradingVision; no asumirlas. '
    'La conexión y sus comprobaciones no prueban ejecución; no envíes órdenes como prueba de conexión.'
))

WRITE_TOOLS = {
    'place_market_order','place_pending_order','modify_position','modify_pending_order',
    'close_position','cancel_pending_order','close_all_positions','close_all_positions_by_symbol',
    'close_all_profitable_positions','close_all_losing_positions','cancel_all_pending_orders',
    'cancel_pending_orders_by_symbol','resolve_request','disable_new_entries','create_position_rule',
    'pause_position_rule','resume_position_rule','remove_position_rule',
}

# Retain the upstream functions and schemas. Each MT5 call goes through DemoBridge.
for tool in upstream.mcp._tool_manager.list_tools():
    mcp.add_tool(tool.fn, name=tool.name, description=tool.description,
                 annotations=ToolAnnotations(readOnlyHint=tool.name not in WRITE_TOOLS,
                                             destructiveHint=tool.name in WRITE_TOOLS),
                 structured_output=False)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def account_status(ctx: Context) -> dict:
    """Read actual account mode/server, deployment version and durable execution settings."""
    app = ctx.request_context.lifespan_context
    def read():
        account, terminal = ensure_demo()
        return {
            'account_is_demo': account.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO,
            'account_is_real': account.trade_mode == mt5.ACCOUNT_TRADE_MODE_REAL,
            'account_mode': (SESSION_CONFIG or configuration())['account_mode'],
            'account_server': account.server,
            'connected': terminal.connected,
            'ready_to_trade': bool(terminal.trade_allowed and not terminal.tradeapi_disabled and
                                   account.trade_allowed and account.trade_expert),
            'algorithmic_trading_enabled': terminal.trade_allowed,
            'python_trading_disabled': terminal.tradeapi_disabled,
            'package_version': version('metatrader-mcp-server'), 'installed_commit': CORE_COMMIT,
            'requested_symbol': SYMBOL, 'transport': 'stdio',
            'market_order_sl_tp_supported': True, 'pending_order_preserves_sl_tp': True,
            'upstream_fixes_pending': False, 'demo_execution_validation_pending': True,
            'duplicate_window_seconds': app.client.connection.risk_guard.config.duplicate_window_seconds,
            'reservation_ttl_seconds': 60,
            'risk_guard_scope': 'connections_and_processes_sharing_state_db_and_account',
            'state_database': str(app.client.connection.store.path),
            'supervisor_running': app.supervisor is not None,
            'research_tools': sorted(RESEARCH_TOOLS),
            'numeric_risk_limits': app.client.connection.risk_guard.config.as_dict(),
        }
    return await app.bridge.run('account_status','read',read)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def demo_status(ctx: Context) -> dict:
    """Compatibility alias for account_status; reports the ACTUAL mode, including real accounts."""
    return await account_status(ctx)


class Collector:
    def tool(self, **kwargs):
        return lambda function: function


_research_path = Path(__file__).resolve().parents[1]/'gold-research/client/windows_tools.py'
_spec = importlib.util.spec_from_file_location('demo_research_07', _research_path)
research = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(research)
legacy = research.register(Collector(), mt5, LOCK, ensure_demo)
RESEARCH_TOOLS = {'get_symbol_specs','get_market_context','calculate_trade_risk','get_gold_research'}


def bridged_research(name, function):
    @functools.wraps(function)
    async def call(ctx: Context, *args, **kwargs):
        app = ctx.request_context.lifespan_context
        return await app.bridge.run(name, 'read', lambda: function(*args, **kwargs))
    call.__signature__ = inspect.Signature([
        inspect.Parameter('ctx', inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=Context),
        *inspect.signature(function).parameters.values()], return_annotation=dict)
    # FastMCP detects injected Context through annotations, before reading the signature.
    call.__annotations__ = {**getattr(function, '__annotations__', {}), 'ctx': Context}
    return call


for name in sorted(RESEARCH_TOOLS - {'get_gold_research'}):
    mcp.add_tool(bridged_research(name,legacy[name]),name=name,
                 annotations=ToolAnnotations(readOnlyHint=True),structured_output=False)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True,openWorldHint=True))
async def get_gold_research(ctx: Context, count: int = 160) -> dict:
    """Capture live XAUUSDm via the bridge, then analyze by SSH outside the MT5 worker."""
    app = ctx.request_context.lifespan_context
    context = await app.bridge.run('get_market_context','read',lambda: legacy['get_market_context'](count=count))
    return await asyncio.to_thread(research.analyze_market_context, context)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_strategy_runner_report(ctx: Context, days: float = 7.0) -> dict:
    """Strategy runner review: signals, skips with reasons, shadow/sent orders and rejections per strategy,
    plus the account's deals by strategy magic (net profit, closed trades, win rate). Read-only."""
    from datetime import datetime, timedelta, timezone
    from metatrader_automation.report import journal_report

    if not 0 < days <= 365:
        return {'error': True, 'message': 'days must be in (0, 365]', 'data': None}
    config = SESSION_CONFIG if SESSION_CONFIG is not None else configuration()
    path = Path(config.get('runner_journal_db') or ROOT/'data'/'runner-journal.sqlite3')
    if not path.exists():
        return {'error': False, 'message': 'The strategy runner has not written a journal yet', 'data': {'journal': str(path)}}
    since = datetime.now(timezone.utc) - timedelta(days=days)
    app = ctx.request_context.lifespan_context

    def read():
        ensure_demo()
        deals = mt5.history_deals_get(since, datetime.now(timezone.utc) + timedelta(days=1))
        return None if deals is None else [d._asdict() for d in deals]

    deals = await app.bridge.run('get_strategy_runner_report', 'read', read)
    return await asyncio.to_thread(journal_report, str(path), deals, since)


def main():
    global CONFIG_PATH, LAUNCH_OPTIONS, CHECK_ONLY
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--config', type=Path, help='Private JSON deployment profile')
    parser.add_argument('--account-mode', choices=['demo', 'real'])
    parser.add_argument('--server', help='Exact server name; MT5Real11 aliases Exness-MT5Real11')
    parser.add_argument('--login', type=int, help='Optional expected account number, without password')
    args = parser.parse_args()
    CONFIG_PATH = args.config
    LAUNCH_OPTIONS = {key: value for key, value in {
        'account_mode': args.account_mode, 'expected_server': args.server,
        'expected_login': args.login,
    }.items() if value is not None}
    CHECK_ONLY = args.check
    configuration()  # Reject invalid profiles before touching the terminal.
    os.environ['MCP_LOG_STDERR_LEVEL'] = 'off'
    os.environ.setdefault('MCP_LOG_FILE', str(ROOT/'logs/mcp-0.7.log'))
    os.environ.setdefault('MCP_BUILD_COMMIT',CORE_COMMIT)
    configure_logging()
    if args.check:
        from types import SimpleNamespace
        async def check():
            async with lifespan(mcp) as app:
                ctx=SimpleNamespace(request_context=SimpleNamespace(lifespan_context=app))
                print(json.dumps(await demo_status(ctx),indent=2))
        asyncio.run(check())
    else:
        mcp.run(transport='stdio')


if __name__ == '__main__':
    main()
