"""
High-impact news filter: no new entries around scheduled releases.

Source: the public Forex Factory calendar export
(``https://nfs.faireconomy.media/ff_calendar_thisweek.json``: title, country,
ISO date with offset, impact). It covers the current week only and asks
clients not to poll it often, so the calendar is cached on disk and
refreshed at most every ``refresh_minutes``; a failed refresh keeps the
cache. When no calendar is available at all, ``on_missing`` decides:
``"allow"`` (default, the runner warns) or ``"block"``.

The filter only stops new entries. Positions already open keep their broker
stop and target, which can still fill with slippage during a release.
"""

import json
import logging
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

FEED_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"


@dataclass
class NewsEvent:
    title: str
    country: str
    impact: str
    time: datetime   # UTC

    def label(self) -> str:
        return f"{self.title} ({self.country}) {self.time:%a %H:%M} UTC"


def parse_events(raw: List[Dict[str, Any]]) -> List[NewsEvent]:
    events = []
    for item in raw:
        try:
            when = datetime.fromisoformat(str(item["date"])).astimezone(timezone.utc)
        except (KeyError, ValueError):
            continue
        events.append(NewsEvent(str(item.get("title", "")), str(item.get("country", "")), str(item.get("impact", "")), when))
    return sorted(events, key=lambda e: e.time)


def _download(url: str, timeout: float) -> List[Dict[str, Any]]:
    req = urllib.request.Request(url, headers={"User-Agent": "aurum-sentinel/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode())
    if not isinstance(data, list):
        raise ValueError("calendar feed did not return a list")
    return data


@dataclass
class NewsFilter:
    cache_path: str = "data/news-calendar.json"
    url: str = FEED_URL
    currencies: List[str] = field(default_factory=lambda: ["USD"])
    impacts: List[str] = field(default_factory=lambda: ["High"])
    before_minutes: int = 15
    after_minutes: int = 15
    refresh_minutes: int = 60
    announce_minutes: int = 60          # Telegram notice this long before each event
    on_missing: str = "allow"           # "allow" or "block" when no calendar can be read
    timeout_seconds: float = 10.0
    fetch: Callable[[str, float], List[Dict[str, Any]]] = field(default=_download, repr=False)
    _events: Optional[List[NewsEvent]] = field(default=None, init=False, repr=False)
    _loaded_at: float = field(default=0.0, init=False, repr=False)
    last_error: Optional[str] = field(default=None, init=False)

    @classmethod
    def from_dict(cls, raw: Optional[Dict[str, Any]]) -> Optional["NewsFilter"]:
        if not raw or not raw.get("enabled", True):
            return None
        raw = {k: v for k, v in raw.items() if k != "enabled"}
        flt = cls(**raw)
        if flt.on_missing not in ("allow", "block"):
            raise ValueError("news.on_missing must be 'allow' or 'block'")
        return flt

    # ------------------------------------------------------------------ calendar
    def _read_cache(self) -> Optional[List[NewsEvent]]:
        path = Path(self.cache_path)
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            self._loaded_at = float(payload.get("fetched_at", 0))
            return parse_events(payload.get("events", []))
        except (OSError, ValueError):
            logger.exception("news cache %s unreadable", path)
            return None

    def refresh(self, now: Optional[float] = None) -> None:
        """Download the calendar if the cache is older than ``refresh_minutes``; keep the cache on failure."""
        now = now if now is not None else time.time()
        if self._events is None:
            self._events = self._read_cache()
        if self._events is not None and now - self._loaded_at < self.refresh_minutes * 60:
            return
        try:
            raw = self.fetch(self.url, self.timeout_seconds)
        except Exception as exc:  # network, HTTP 429, bad JSON: keep what we have
            self.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("news calendar refresh failed: %s", self.last_error)
            self._loaded_at = now - max(0, self.refresh_minutes - 10) * 60  # retry in about 10 minutes
            return
        self.last_error = None
        self._events = parse_events(raw)
        self._loaded_at = now
        path = Path(self.cache_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"fetched_at": now, "source": self.url, "events": raw}, ensure_ascii=False),
                        encoding="utf-8")

    def relevant(self) -> List[NewsEvent]:
        return [e for e in (self._events or []) if e.country in self.currencies and e.impact in self.impacts]

    @property
    def available(self) -> bool:
        return self._events is not None

    # ------------------------------------------------------------------ checks
    def blocking_event(self, when: datetime) -> Optional[NewsEvent]:
        before, after = timedelta(minutes=self.before_minutes), timedelta(minutes=self.after_minutes)
        for e in self.relevant():
            if e.time - before <= when <= e.time + after:
                return e
        return None

    def check(self, when: datetime) -> Optional[str]:
        """Reason to skip an entry at ``when`` (UTC), or None."""
        if not self.available:
            return "news calendar unavailable" if self.on_missing == "block" else None
        event = self.blocking_event(when)
        if event is None:
            return None
        return (f"news: {event.title} ({event.country}) at {event.time:%H:%M} UTC, "
                f"no entries {self.before_minutes} min before to {self.after_minutes} min after")

    def upcoming(self, now: datetime, within_minutes: int) -> List[NewsEvent]:
        end = now + timedelta(minutes=within_minutes)
        return [e for e in self.relevant() if now <= e.time <= end]

    def as_dict(self) -> Dict[str, Any]:
        return {"source": self.url, "currencies": self.currencies, "impacts": self.impacts,
                "window_minutes": [self.before_minutes, self.after_minutes], "on_missing": self.on_missing}
