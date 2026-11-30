"""
LLM narratives for reports, outside the order path.

The runner computes every figure; the model only turns those facts into a
short text. The text is checked before sending: a number that does not
appear in the facts discards the narrative instead of passing on an
invented figure. Calls run in the notifier's background thread, after the
trading pass, and never change orders, limits or configuration.

OpenAI-compatible endpoint (OpenCode Go by default). Secrets file::

    {"api_key": "...", "base_url": "https://opencode.ai/inference/go/openai/v1"}

The Go plan requires an ``x-opencode-session`` header; one stable id per
report kind also lets the provider reuse its prompt cache.
"""

import json
import logging
import re
import urllib.error
import urllib.request
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "Eres el analista de un bot de trading automático de oro (XAUUSD) en una cuenta DEMO. "
    "Escribes en español, claro y breve, para el dueño del bot. "
    "Usa SOLO las cifras del JSON que recibes; no calcules cifras nuevas, no estimes, no redondees distinto. "
    "No des consejos de inversión ni predicciones de precio. "
    "Describe qué hizo cada estrategia, qué funcionó, qué no, y los motivos de descarte más frecuentes. "
    "Si hay pocos datos, dilo. Máximo 900 caracteres, sin tablas, sin markdown."
)

_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:[.,]\d+)?")


class LLMClient:
    def __init__(self, api_key: str, base_url: str, model: str, *, session_prefix: str = "ses_aurum_sentinel",
                 timeout: float = 90.0):
        if not api_key:
            raise ValueError("api_key missing")
        self._key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.session_prefix = session_prefix
        self.timeout = timeout

    @classmethod
    def from_settings(cls, settings: Dict[str, Any]) -> "LLMClient":
        with open(settings["secrets_file"], encoding="utf-8-sig") as fh:
            secrets = json.load(fh)
        return cls(secrets.get("api_key", ""), settings.get("base_url") or secrets.get("base_url", ""),
                   settings.get("model", "glm-5.3-flash"), timeout=float(settings.get("timeout_seconds", 90)))

    def chat(self, system: str, user: str, *, scope: str, max_tokens: int = 700) -> str:
        body = json.dumps({"model": self.model, "max_tokens": max_tokens, "temperature": 0.2,
                           "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}).encode()
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json",
                   "x-opencode-session": f"{self.session_prefix}_{re.sub(r'[^A-Za-z0-9_-]', '_', scope)[:60]}",
                   # The endpoint sits behind Cloudflare, which rejects the default Python agent.
                   "User-Agent": "aurum-sentinel/0.1"}
        req = urllib.request.Request(f"{self.base_url}/chat/completions", data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"LLM HTTP {exc.code}: {exc.read().decode()[:200]}") from exc
        content = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        return content.strip()


def _fact_numbers(value: Any, out: Set[float]) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        out.add(round(float(value), 6))
    elif isinstance(value, str):
        for token in _NUMBER.findall(value):
            out.add(round(float(token.replace(",", ".")), 6))
    elif isinstance(value, dict):
        for k, v in value.items():
            _fact_numbers(k, out)
            _fact_numbers(v, out)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _fact_numbers(v, out)


def unknown_numbers(text: str, facts: Dict[str, Any]) -> List[str]:
    """Numbers in ``text`` that do not match a fact (same value, or the fact rounded to 0-2 decimals)."""
    known: Set[float] = set()
    _fact_numbers(facts, known)
    variants = set(known)
    for k in known:
        variants.update({round(k), round(k, 1), round(k, 2), abs(k), round(abs(k), 1), round(abs(k), 2)})
    bad = []
    for token in _NUMBER.findall(text):
        value = float(token.replace(",", "."))
        if value in variants or abs(value) in variants or (value.is_integer() and 0 <= value <= 10):
            continue  # small integers ("2 estrategias", "1 operación") are wording, not figures
        bad.append(token)
    return bad


def narrate(client: LLMClient, facts: Dict[str, Any], *, kind: str) -> Tuple[Optional[str], List[str]]:
    """(text, unknown numbers). ``text`` is None when the narrative failed the number check."""
    user = (f"Informe {kind}. Datos calculados por el sistema (JSON):\n"
            f"{json.dumps(facts, ensure_ascii=False, default=str)}\n"
            "Escribe el informe.")
    text = client.chat(SYSTEM_PROMPT, user, scope=f"report_{kind}")
    bad = unknown_numbers(text, facts)
    if bad:
        logger.warning("LLM %s report discarded, numbers not in facts: %s", kind, bad[:10])
        return None, bad
    return text, []
