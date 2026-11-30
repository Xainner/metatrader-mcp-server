import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "aurum_watchdog", Path(__file__).resolve().parents[2] / "services" / "aurum-sentinel" / "watchdog.py")
wd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wd)

HB = {"status": "running", "mode": "shadow", "account_mode": "demo", "balance": 100.0, "consecutive_failures": 0}


def test_no_heartbeat_yet_is_quiet():
    assert wd.evaluate(None, None, 1000.0, {}, 300) == ([], {})


def test_alert_once_then_recover():
    msgs, state = wd.evaluate(HB, 0.0, 400.0, {}, 300)
    assert len(msgs) == 1 and "no da señales de vida" in msgs[0] and "6 min" in msgs[0]
    msgs, state = wd.evaluate(HB, 0.0, 900.0, state, 300)
    assert msgs == []                                   # no repeat while still stale
    msgs, state = wd.evaluate(HB, 890.0, 900.0, state, 300)
    assert len(msgs) == 1 and "volvió" in msgs[0]
    assert state["alerting"] is False


def test_announced_stop_does_not_alarm():
    msgs, state = wd.evaluate({"status": "stopped"}, 0.0, 10_000.0, {"alerting": False}, 300)
    assert msgs == [] and state["last_status"] == "stopped"


def test_fresh_heartbeat_is_quiet(tmp_path):
    path = tmp_path / "heartbeat.json"
    path.write_text('{"status": "running"}', encoding="utf-8")
    hb, mtime = wd.read_heartbeat(str(path))
    assert hb == {"status": "running"}
    assert wd.evaluate(hb, mtime, mtime + 30, {}, 300)[0] == []
    assert wd.read_heartbeat(str(tmp_path / "missing.json")) == (None, None)
