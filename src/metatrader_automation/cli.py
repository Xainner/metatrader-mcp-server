"""
Command line: ``python -m metatrader_automation <command>``.

    export-data  bars from the terminal to CSV (read-only)
    backtest     strategy on a CSV: metrics, walk-forward, random baseline
    lab          every candidate strategy against fixed pass criteria
    round-close  close the current round of the demo account by hand
    check        connect and show what the runner would use (no orders)
    run          the runner loop (shadow or demo, per configuration)
    report       journal + broker deals per strategy
"""

import argparse
import json
import logging
import logging.handlers
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .backtest import AccountModel, CostModel, random_baseline, run_backtest, walk_forward
from .config import RunnerConfig
from .filters import EntryFilters
from .strategies import REGISTRY, build_strategy

logger = logging.getLogger("metatrader_automation")


def _setup_logging(log_file: str = None, verbose: bool = False) -> None:
    handlers = [logging.StreamHandler(sys.stderr)]
    if log_file:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(log_file, maxBytes=5_000_000, backupCount=5, encoding="utf-8"))
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def _parse_date(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc) if "T" in text or len(text) > 10 \
        else datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)


def _client(cfg: RunnerConfig):
    import MetaTrader5 as mt5

    from metatrader_client import MT5Client

    # Attach to the terminal's logged-in session without credentials (like the
    # demo adapter); the client then finds it initialized and does not log in.
    args = [cfg.terminal_path] if cfg.terminal_path else []
    if not mt5.initialize(*args, timeout=15000):
        raise RuntimeError(f"MetaTrader 5 terminal not reachable: {mt5.last_error()}")
    config = {"risk": cfg.core_risk()}
    if cfg.terminal_path:
        config["path"] = cfg.terminal_path
    if cfg.state_db:
        config["state_db"] = cfg.state_db
    client = MT5Client(config=config)
    client.connect()
    return client


def cmd_export(args) -> int:
    from .data import export_from_terminal, save_csv

    bars = export_from_terminal(symbol=args.symbol, timeframe=args.timeframe, start=_parse_date(args.start),
                                end=_parse_date(args.end) if args.end else None, terminal_path=args.terminal_path,
                                server_utc_offset_seconds=args.offset)
    save_csv(bars, args.out)
    first = bars.index[0].isoformat() if len(bars) else None
    last = bars.index[-1].isoformat() if len(bars) else None
    print(json.dumps({"bars": len(bars), "first": first, "last": last, "out": args.out,
                      "median_spread_points": float(bars["spread"].median()) if len(bars) else None}, indent=2))
    return 0


def cmd_backtest(args) -> int:
    from .data import load_csv

    bars = load_csv(args.data)
    spec = {"type": args.strategy, "timeframe": args.timeframe, "params": json.loads(args.params) if args.params else {}}
    strategy = build_strategy(spec)
    filters = RunnerConfig.load(args.config).filters if args.config else EntryFilters(max_spread_points=args.max_spread)
    costs = CostModel(point=args.point, commission_per_lot=args.commission, extra_slippage_points=args.slippage)
    kwargs = dict(costs=costs, filters=filters, max_trades_per_day=args.max_trades_per_day, risk_pct=args.risk_pct)
    account = None
    if args.balance:
        account = AccountModel(initial_balance=args.balance, risk_pct=args.risk_pct,
                               min_lot_max_risk_pct=args.min_lot_max_risk, ruin_balance_pct=args.ruin_pct)
    result = run_backtest(strategy, bars, account=account, **kwargs)
    out = result.as_dict(include_trades=args.trades)
    if args.folds:
        out["walk_forward"] = walk_forward(strategy, bars, folds=args.folds, **kwargs)
    if args.baseline_seeds:
        out["random_baseline"] = random_baseline(strategy, bars, seeds=args.baseline_seeds, **kwargs)
    text = json.dumps(out, indent=2, default=str)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


def cmd_lab(args) -> int:
    from .lab import LabSettings, run_lab, write_reports

    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    settings = LabSettings(balance=args.balance, risk_pct=args.risk_pct, min_lot_max_risk_pct=args.min_lot_max_risk,
                           ruin_pct=args.ruin_pct)
    if args.config:
        cfg = RunnerConfig.load(args.config)
        settings.filters = cfg.filters
        settings.max_trades_per_day = cfg.risk.max_trades_per_day
    results = run_lab(plan, settings, base_dir=args.base_dir)
    paths = write_reports(results, settings, args.out)
    for r in results:
        m = r.get("metrics") or {}
        print(f"{r['verdict']:<16} {r['strategy_id']:<22} {r['timeframe']:<4} trades={m.get('trades')} "
              f"E[R]={m.get('expectancy_r')} PF={m.get('profit_factor')}")
    print(json.dumps(paths))
    return 0


def cmd_check(args) -> int:
    from .broker import MT5Broker

    cfg = RunnerConfig.load(args.config)
    client = _client(cfg)
    try:
        broker = MT5Broker(client, server_utc_offset_seconds=cfg.server_utc_offset_seconds)
        account = broker.account()
        report = {"mode": cfg.mode, "account": {k: account[k] for k in ("mode", "server", "currency", "balance", "equity")},
                  "would_send": cfg.mode == "demo" and account["mode"] == "demo",
                  "quote": broker.quote(cfg.symbol), "strategies": []}
        for s in cfg.build_strategies():
            bars = broker.closed_bars(cfg.symbol, s.timeframe, s.warmup + 50)
            report["strategies"].append({**s.describe(), "bars": len(bars),
                                         "last_closed_bar": bars.index[-1].isoformat() if len(bars) else None,
                                         "own_positions": broker.own_positions(cfg.symbol, s.strategy_id)})
        report["core_risk"] = client.order.get_risk_limits()
        print(json.dumps(report, indent=2, default=str))
    finally:
        client.disconnect()
    return 0


def cmd_run(args) -> int:
    from .broker import MT5Broker
    from .journal import Journal
    from .notify import build_notifier
    from .runner import Runner

    cfg = RunnerConfig.load(args.config)
    strategy_ids = [s.strategy_id for s in cfg.build_strategies()]
    logger.info("runner starting: mode=%s symbol=%s strategies=%s", cfg.mode, cfg.symbol, strategy_ids)
    notifier = build_notifier(None if args.once else cfg.notify, label=cfg.symbol)
    reason = "detenido"
    try:
        client = _client(cfg)
    except Exception as exc:
        notifier.error(f"no se pudo conectar con MT5: {exc}")
        notifier.flush()
        raise
    journal = Journal(cfg.journal_db)
    try:
        broker = MT5Broker(client, server_utc_offset_seconds=cfg.server_utc_offset_seconds)
        runner = Runner(cfg, broker, journal, notifier=notifier)
        if args.once:
            print(json.dumps(runner.run_once(), indent=2, default=str))
        else:
            notifier.started(mode=cfg.mode, account=broker.account(), strategies=strategy_ids)
            runner.loop()
    except KeyboardInterrupt:
        logger.info("runner stopped by user")
        reason = "Detenido desde la consola (Ctrl+C)."
    except Exception as exc:
        reason = f"Se detuvo por un error: {exc}"
        raise
    finally:
        if not args.once:
            notifier.stopped(reason)
            notifier.flush()
        journal.close()
        client.disconnect()
    return 0


def cmd_notify_stop(args) -> int:
    """Announce a manual stop: Telegram message and a 'stopped' heartbeat so the watchdog does not alarm."""
    from .notify import build_notifier

    cfg = RunnerConfig.load(args.config)
    notifier = build_notifier(cfg.notify, label=cfg.symbol)
    if notifier.heartbeat is not None:
        notifier.heartbeat.send({"status": "stopped", "sent_at": time.time(), "reason": args.reason, "mode": cfg.mode})
    notifier.stopped(args.reason)
    notifier.flush()
    return 0


def cmd_round_close(args) -> int:
    """Close the current round by hand (goal reached, pause...); the runner starts the next one."""
    from .journal import Journal
    from .notify import build_notifier
    from .runner import Runner

    cfg = RunnerConfig.load(args.config)
    notifier = build_notifier({k: v for k, v in (cfg.notify or {}).items() if k != "heartbeat"} or None, label=cfg.symbol)
    journal = Journal(cfg.journal_db)
    try:
        done = Runner(cfg, None, journal, strategies=[], notifier=notifier).end_round(args.reason)
    finally:
        journal.close()
    notifier.flush()
    print(json.dumps(done, default=str) if done else "no open round")
    return 0


def cmd_notify_setup(args) -> int:
    """Find the chat id from the messages sent to the bot, store it in the secrets file and send a test."""
    from .notify import TelegramClient

    with open(args.secrets, encoding="utf-8-sig") as fh:
        secrets = json.load(fh)
    client = TelegramClient(secrets.get("bot_token", ""))
    me = client.call("getMe")
    chats = {}
    for update in client.call("getUpdates") or []:
        message = update.get("message") or update.get("edited_message") or {}
        chat = message.get("chat") or {}
        if chat.get("type") == "private":
            chats[chat["id"]] = chat.get("first_name") or chat.get("username") or ""
    print(json.dumps({"bot": "@" + me.get("username", ""), "private_chats": [{"id": k, "name": v} for k, v in chats.items()]}, indent=2))
    if len(chats) != 1:
        print("Send one message to the bot from your Telegram account and run this again (exactly one private chat is needed).")
        return 1
    secrets["chat_id"] = next(iter(chats))
    with open(args.secrets, "w", encoding="utf-8") as fh:
        json.dump(secrets, fh, indent=2)
    client.chat_id = secrets["chat_id"]
    client.send("✅ <b>Aurum Sentinel</b> conectado. Aquí llegarán los avisos del runner de XAUUSDm.")
    print("chat_id stored and test message sent")
    return 0


def cmd_report(args) -> int:
    from .broker import MT5Broker
    from .journal import Journal
    from .report import build_report

    cfg = RunnerConfig.load(args.config)
    journal = Journal(cfg.journal_db)
    since = datetime.now(timezone.utc) - timedelta(days=args.days)
    client = None
    try:
        broker = account = None
        if not args.offline:
            client = _client(cfg)
            broker = MT5Broker(client, server_utc_offset_seconds=cfg.server_utc_offset_seconds)
            account = broker.account()
        report = build_report(journal=journal, broker=broker, strategy_ids=[s.strategy_id for s in cfg.build_strategies()],
                              since=since, account=account)
        print(json.dumps(report, indent=2, default=str))
    finally:
        journal.close()
        if client is not None:
            client.disconnect()
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="metatrader-strategy-runner", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--log-file", default=None)
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("round-close", help="close the current round (the next pass starts a new one)")
    p.add_argument("--config", default="runner-config.json")
    p.add_argument("--reason", default="cierre manual")
    p.set_defaults(func=cmd_round_close)

    p = sub.add_parser("lab", help="run the strategy lab: every candidate against fixed pass criteria")
    p.add_argument("--plan", required=True, help="JSON with data paths per timeframe and candidate specs")
    p.add_argument("--base-dir", default=".", help="directory the plan's data paths are relative to")
    p.add_argument("--config", default=None, help="runner config: entry filters and max trades per day")
    p.add_argument("--balance", type=float, default=100.0)
    p.add_argument("--risk-pct", type=float, default=2.0)
    p.add_argument("--min-lot-max-risk", type=float, default=10.0)
    p.add_argument("--ruin-pct", type=float, default=20.0)
    p.add_argument("--out", default="reports/lab")
    p.set_defaults(func=cmd_lab)

    p = sub.add_parser("export-data", help="export bars from the terminal to CSV (read-only)")
    p.add_argument("--symbol", default="XAUUSDm")
    p.add_argument("--timeframe", default="M15")
    p.add_argument("--start", required=True, help="YYYY-MM-DD (UTC)")
    p.add_argument("--end", default=None)
    p.add_argument("--out", required=True)
    p.add_argument("--terminal-path", default=None)
    p.add_argument("--offset", type=int, default=0, help="server UTC offset in seconds (Exness: 0)")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("backtest", help="backtest one strategy on a CSV")
    p.add_argument("--data", required=True)
    p.add_argument("--strategy", required=True, choices=sorted(REGISTRY))
    p.add_argument("--params", default=None, help='JSON, e.g. {"reward_risk": 1.5}')
    p.add_argument("--timeframe", default=None, help="run the strategy on another timeframe (the CSV must match)")
    p.add_argument("--balance", type=float, default=None, help="simulate an account in money with this starting balance")
    p.add_argument("--min-lot-max-risk", type=float, default=None,
                   help="with --balance: trade the minimum lot when its loss at the stop is at most this %% of balance")
    p.add_argument("--ruin-pct", type=float, default=20.0, help="with --balance: stop below this %% of the start")
    p.add_argument("--config", default=None, help="take entry filters from a runner config")
    p.add_argument("--max-spread", type=float, default=None)
    p.add_argument("--point", type=float, default=0.001)
    p.add_argument("--commission", type=float, default=0.0, help="round trip per lot")
    p.add_argument("--slippage", type=float, default=0.0, help="extra points per fill")
    p.add_argument("--risk-pct", type=float, default=0.5)
    p.add_argument("--max-trades-per-day", type=int, default=2)
    p.add_argument("--folds", type=int, default=4)
    p.add_argument("--baseline-seeds", type=int, default=20)
    p.add_argument("--trades", action="store_true", help="include every trade in the output")
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_backtest)

    for name, func, text in (("check", cmd_check, "connect and show runner inputs; no orders"),
                             ("run", cmd_run, "run the strategy loop")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--config", required=True)
        if name == "run":
            p.add_argument("--once", action="store_true", help="one pass, then exit")
        p.set_defaults(func=func)

    p = sub.add_parser("notify-stop", help="announce a manual stop (Telegram + stopped heartbeat)")
    p.add_argument("--config", required=True)
    p.add_argument("--reason", default="Detenido manualmente (Stop-Runner).")
    p.set_defaults(func=cmd_notify_stop)

    p = sub.add_parser("notify-setup", help="store the Telegram chat id and send a test message")
    p.add_argument("--secrets", required=True)
    p.set_defaults(func=cmd_notify_setup)

    p = sub.add_parser("report", help="journal and broker results per strategy")
    p.add_argument("--config", required=True)
    p.add_argument("--days", type=float, default=7)
    p.add_argument("--offline", action="store_true", help="journal only, no terminal")
    p.set_defaults(func=cmd_report)

    args = parser.parse_args(argv)
    _setup_logging(args.log_file, args.verbose)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
