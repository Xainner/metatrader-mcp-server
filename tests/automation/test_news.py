import json
from datetime import datetime, timedelta, timezone

import pytest

from metatrader_automation.config import RunnerConfig
from metatrader_automation.filters import EntryFilters
from metatrader_automation.journal import Journal
from metatrader_automation.news import NewsFilter, parse_events
from metatrader_automation.notify import Notifier
from metatrader_automation.runner import Runner

from .helpers import FakeBroker
from .test_runner import AlwaysBuy, _bars, _now

NO_FILTERS = EntryFilters(blocked_hours=[], friday_cutoff_hour=None, monday_start_hour=None)

FEED = [
    {"title": "Non-Farm Employment Change", "country": "USD", "date": "2026-01-06T08:30:00-05:00", "impact": "High",
     "forecast": "", "previous": ""},
    {"title": "German Factory Orders", "country": "EUR", "date": "2026-01-06T07:00:00+00:00", "impact": "High",
     "forecast": "", "previous": ""},
    {"title": "ISM Services PMI", "country": "USD", "date": "2026-01-06T10:00:00-05:00", "impact": "Medium",
     "forecast": "", "previous": ""},
]
NFP = datetime(2026, 1, 6, 13, 30, tzinfo=timezone.utc)


class FakeFeed:
    def __init__(self, data=FEED, fail=False):
        self.data, self.fail, self.calls = data, fail, 0

    def __call__(self, url, timeout):
        self.calls += 1
        if self.fail:
            raise OSError("HTTP Error 429: Too Many Requests")
        return self.data


def _filter(tmp_path, feed=None, **kw):
    return NewsFilter(cache_path=str(tmp_path / "news.json"), fetch=feed or FakeFeed(), **kw)


def test_parse_converts_offsets_to_utc():
    events = parse_events(FEED)
    nfp = next(e for e in events if e.title.startswith("Non-Farm"))
    assert nfp.time == NFP


def test_blocks_only_high_usd_inside_window(tmp_path):
    f = _filter(tmp_path)
    f.refresh(now=0)
    assert "Non-Farm" in f.check(NFP - timedelta(minutes=15))
    assert f.check(NFP + timedelta(minutes=15)) is not None
    assert f.check(NFP - timedelta(minutes=16)) is None
    assert f.check(NFP + timedelta(minutes=16)) is None
    assert f.check(datetime(2026, 1, 6, 7, 0, tzinfo=timezone.utc)) is None     # EUR event
    assert f.check(datetime(2026, 1, 6, 15, 0, tzinfo=timezone.utc)) is None    # Medium event


def test_refresh_is_cached_and_survives_failures(tmp_path):
    feed = FakeFeed()
    f = _filter(tmp_path, feed)
    f.refresh(now=1000)
    f.refresh(now=1000 + 30 * 60)
    assert feed.calls == 1
    feed.fail = True
    f.refresh(now=1000 + 61 * 60)
    assert feed.calls == 2 and f.available and "429" in f.last_error
    again = _filter(tmp_path, FakeFeed(fail=True))       # new process: reads the disk cache
    again.refresh(now=1000 + 62 * 60)
    assert again.available and again.check(NFP) is not None


def test_missing_calendar_policy(tmp_path):
    allow = _filter(tmp_path, FakeFeed(fail=True))
    allow.refresh(now=0)
    assert not allow.available and allow.check(NFP) is None
    block = _filter(tmp_path, FakeFeed(fail=True), on_missing="block")
    block.refresh(now=0)
    assert block.check(NFP) == "news calendar unavailable"


def test_config_rejects_bad_news_settings():
    with pytest.raises(ValueError):
        RunnerConfig.from_dict({"strategies": [], "news": {"on_missing": "maybe"}})
    with pytest.raises(TypeError):
        RunnerConfig.from_dict({"strategies": [], "news": {"before_minutez": 5}})


# ---------------------------------------------------------------- runner
class FakeTelegram:
    def __init__(self):
        self.texts = []

    def send(self, text):
        self.texts.append(text)


@pytest.fixture
def journal(tmp_path):
    j = Journal(str(tmp_path / "journal.sqlite3"))
    yield j
    j.close()


def _runner(journal, tmp_path, bars, feed=None):
    cfg = RunnerConfig.from_dict({"mode": "demo", "strategies": [], "news": {"cache_path": str(tmp_path / "n.json")}})
    cfg.filters = NO_FILTERS
    n = Notifier(FakeTelegram(), start_thread=False)
    runner = Runner(cfg, FakeBroker(bars), journal, strategies=[AlwaysBuy()], notifier=n)
    runner.news.fetch = feed or FakeFeed()
    return runner, n


def test_runner_skips_entries_around_news_and_announces_once(journal, tmp_path):
    bars = _bars()                                    # last bar 2026-01-06 09:00; signal at ~09:15
    feed = [dict(FEED[0], date="2026-01-06T09:20:00+00:00")]
    runner, n = _runner(journal, tmp_path, bars, FakeFeed(feed))
    decisions = runner.run_once(_now(bars))
    assert decisions[0]["action"] == "skipped" and decisions[0]["reason"].startswith("news: Non-Farm")
    assert runner.broker.orders == []
    runner._news_pass(_now(bars))
    n.flush()
    notices = [t for t in n.client.texts if "Noticia de alto impacto" in t]
    assert len(notices) == 1 and "09:20 UTC" in notices[0] and "09:05 a 09:35" in notices[0]


def test_runner_trades_when_no_news_is_near(journal, tmp_path):
    bars = _bars()
    runner, _ = _runner(journal, tmp_path, bars)      # NFP at 13:30, far from 09:15
    decisions = runner.run_once(_now(bars))
    assert decisions[0]["action"] == "sent" and len(runner.broker.orders) == 1
