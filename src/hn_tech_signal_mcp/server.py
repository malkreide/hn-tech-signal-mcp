"""HN Tech Signal MCP Server – 8 Tools for Tech & AI Intelligence.

Aggregates signals from four complementary sources:
  - HackerNews  (community discourse, broad tech)
  - arXiv       (AI/ML research frontier: cs.AI / cs.LG / cs.CL)
  - Lobste.rs   (curated tech signal, higher quality filter)
  - GitHub      (what is actually being built)

No API key required for any source.
Optional: GITHUB_TOKEN for higher GitHub rate limits (5,000 req/h vs 60).

Architecture:
  FRONTIER  →  arXiv API          (cs.AI / cs.LG / cs.CL / cs.CV / stat.ML)
  DISCOURSE →  HackerNews API     (top / best / new / ask / show / job feeds,
                                   plus comment threads via hn_discussion)
               Lobste.rs JSON API (curated tech community)
  PRACTICE  →  GitHub Search API  (trending repos by topic)
  AGGREGATE →  tech_signal_digest (all sources, one call)
"""

import asyncio
import html
import inspect
import json
import logging
import os
import random
import re
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Annotated, Any, Optional
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element as _XmlElement

import httpx
from defusedxml import ElementTree as _DefusedET
from mcp.server.caching import CacheableMethod, CacheHint
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from . import __version__
from .outputs import (
    ArxivLatestOutput,
    ArxivSearchOutput,
    GithubTrendingOutput,
    HnDiscussionOutput,
    HnSearchOutput,
    HnTopStoriesOutput,
    LobstersHotOutput,
    TechSignalDigestOutput,
)

logger = logging.getLogger("hn-tech-signal-mcp")


def _now_iso() -> str:
    """Timezone-aware UTC timestamp string."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

HN_BASE_URL = "https://hacker-news.firebaseio.com/v0"
HN_ALGOLIA_URL = "https://hn.algolia.com/api/v1"
ARXIV_BASE_URL = "https://export.arxiv.org/api/query"
LOBSTERS_BASE_URL = "https://lobste.rs"
GITHUB_BASE_URL = "https://api.github.com"

DEFAULT_TIMEOUT = 20.0
ARXIV_AI_CATEGORIES = ["cs.AI", "cs.LG", "cs.CL", "cs.CV", "cs.NE", "stat.ML"]

# Topics the digest sweeps on GitHub. One search per topic, never
# "topic:llm OR topic:ai-agents OR topic:mcp": GitHub answers that form with
# HTTP 422, which is what made tech_signal_digest return an error string on
# every single call until 2026-08-14. The single-topic form is what
# github_trending_ai uses and it is accepted. See _fetch_digest_github.
DIGEST_GITHUB_TOPICS = ("llm", "ai-agents", "mcp")
DIGEST_GITHUB_MIN_STARS = 100

# HN story feeds. The Firebase API exposes one endpoint per feed following the
# pattern "<feed>stories.json". 'job' is included but yields items of type
# "job", not "story" — see _fetch_hn_stories.
HN_FEEDS = ("top", "best", "new", "ask", "show", "job")

# Retry policy for all upstream HTTP calls: 3 retries after the initial attempt,
# waiting 2s / 4s / 8s. Retried on network errors, 5xx and 429; other 4xx fail
# fast because they will not resolve themselves.
RETRY_ATTEMPTS = 4
RETRY_BASE_DELAY = 2.0


class UpstreamUnavailableError(Exception):
    """No request was attempted — the budget was gone before the first try.

    A named type rather than ``RuntimeError``: a caller can branch on this,
    and cannot tell a bare ``RuntimeError`` apart from a bug in this server's
    own code. Raised only when there is no upstream exception to re-raise.
    """


# --- Retry policy ------------------------------------------------------------
# Adopted from the mcp-data-source-probe reference template (repaired
# 2026-08-07). Three questions: *what* is retried, *how fast*, and *how long*.
# The first is settled in the retry loop (4xx except 429 fails fast); these
# settle the other two.


# Ceiling on the WHOLE call — every attempt and every wait together. An attempt
# count is not a bound: four attempts against an upstream that takes 30s to time
# out is two minutes inside one tool call, and the number never says so. The
# anchor is measured, not guessed: the Python MCP SDK ships
# MCP_DEFAULT_TIMEOUT = 30.0, so 25s leaves headroom for framing and parsing.
RETRY_TOTAL_BUDGET = 25.0

# Ceiling for a single wait. Bounds the exponential ladder, and bounds a
# `Retry-After` the source may send but we are not obliged to sit through.
RETRY_MAX_DELAY = 20.0

# Jitter spread. Without it every client that hit the same outage retries in
# lockstep, and the load returns as a wave exactly when the source recovers —
# the retry storm extends the outage it was meant to bridge.
RETRY_JITTER_SPREAD = 0.5  # exponential delays land in [0.5x, 1.5x]

# On a `Retry-After`, deliberately one-sided: the source said when to come back,
# so coming back later is fine and coming back earlier is not.
RETRY_AFTER_JITTER = 0.25  # lands in [1.0x, 1.25x]

# Statuses that carry a meaningful `Retry-After` (RFC 9110 section 10.2.3).
RETRY_AFTER_STATUSES = frozenset({429, 503})


def parse_retry_after(resp: httpx.Response | None) -> float | None:
    """Seconds to wait per the response's ``Retry-After``, or ``None``.

    RFC 9110 section 10.2.3 allows two forms — delta-seconds (``120``) and an
    HTTP-date (``Wed, 21 Oct 2026 07:28:00 GMT``). Both appear in the wild, so
    both are read. Anything unparseable yields ``None`` and the caller falls
    back to its own curve: a malformed header must not become a crash on the
    error path, which is the one path already going badly.
    """
    if resp is None or resp.status_code not in RETRY_AFTER_STATUSES:
        return None
    raw = (resp.headers.get("retry-after") or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        return float(raw)
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:  # RFC 9110 dates are GMT; a naive one means UTC
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def compute_delay(attempt: int, last_error: Exception | None) -> float:
    """Seconds to wait before ``attempt`` (1-based for the first retry).

    The source's own answer beats our guess: a ``Retry-After`` on a 429 or 503
    wins over the exponential curve. Everything is spread, then capped.

    The cap wraps the jitter and not the other way round. ``min(cap, base) *
    jitter`` and ``min(cap, base * jitter)`` both contain a cap and a jitter;
    only the second is bounded — a value capped at 20s and then multiplied by
    up to 1.5 lands at 30s, and the constant would claim a ceiling it does not
    hold.
    """
    hinted = parse_retry_after(getattr(last_error, "response", None))
    if hinted is not None:
        return min(
            hinted * (1.0 + random.random() * RETRY_AFTER_JITTER),
            RETRY_MAX_DELAY,
        )
    return min(
        RETRY_BASE_DELAY
        * 2 ** (attempt - 1)
        * (1.0 - RETRY_JITTER_SPREAD + random.random() * 2 * RETRY_JITTER_SPREAD),
        RETRY_MAX_DELAY,
    )


# The HN item endpoint is one request per item, so a single tool call fans out
# to dozens of requests. Bound the concurrency so we neither hammer the upstream
# nor exhaust the connection pool.
HN_MAX_CONCURRENCY = 12

# Connection pool sizing for the shared client. Slightly above the HN fan-out
# limit to leave headroom for the parallel sources in tech_signal_digest.
_POOL_LIMITS = httpx.Limits(max_connections=20, max_keepalive_connections=10)

# In-memory TTL cache, LRU-bounded to prevent unbounded growth in long-running HTTP mode.
_CACHE_MAX_ENTRIES = 512
_cache: "OrderedDict[str, tuple[float, Any]]" = OrderedDict()
CACHE_TTL: dict[str, int] = {
    "hn_top": 600,
    "hn_search": 300,
    "hn_discussion": 300,
    "arxiv": 1800,
    "lobsters": 900,
    "github": 1800,
    "digest": 600,
}


def _cache_get(key: str, ttl_type: str) -> Optional[Any]:
    if key not in _cache:
        return None
    ts, data = _cache[key]
    if time.time() - ts > CACHE_TTL.get(ttl_type, 600):
        del _cache[key]
        return None
    _cache.move_to_end(key)
    return data


def _cache_set(key: str, data: Any) -> None:
    if key in _cache:
        _cache.move_to_end(key)
    _cache[key] = (time.time(), data)
    while len(_cache) > _CACHE_MAX_ENTRIES:
        _cache.popitem(last=False)


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _lifespan(_server: MCPServer) -> AsyncIterator[None]:
    """Close the shared HTTP client on shutdown so sockets are released cleanly."""
    try:
        yield
    finally:
        await _aclose_shared_client()


# SEP-2549, Spec 2026-07-28: die auflistenden Methoden tragen `ttlMs` und
# `cacheScope`. Das SDK setzt beides auf «sofort veraltet, nie geteilt» — ein
# Server ohne `cache_hints` verhaelt sich also nicht neutral, sondern laesst
# jeden Client bei jeder Verbindung neu auflisten, fuer Verzeichnisse, die beim
# Import feststehen und sich zur Laufzeit des Prozesses nicht aendern koennen.
#
# `public` folgt aus der Sache, nicht aus Bequemlichkeit: die 8 Tools werden
# per Dekorator beim Import registriert, es gibt keine Filterung nach Aufrufer.
# Sobald eine Liste vom Aufrufer abhaengt, muss der Scope im selben Commit auf
# `private` wechseln.
#
# `prompts/list` und `resources/list` bleiben ungesetzt: dieser Server
# registriert weder Prompts noch Ressourcen, und ein Hinweis darauf beschriebe
# eine Flaeche, die es nicht gibt.
LIST_CACHE_TTL_MS = 300_000

# Annotiert, nicht inferiert: `MCPServer` nimmt
# `Mapping[CacheableMethod, CacheHint]`, und ein Dict-Literal ohne Annotation
# inferiert mypy als `str`. Zur Laufzeit stimmt beides — ein `mypy src/`-Gate
# meldet den Unterschied, die Tests nicht.
CACHE_HINTS: dict[CacheableMethod, CacheHint] = {
    "tools/list": CacheHint(ttl_ms=LIST_CACHE_TTL_MS, scope="public"),
    "server/discover": CacheHint(ttl_ms=LIST_CACHE_TTL_MS, scope="public"),
}

# Spec 2026-07-28: ohne `initialize` gibt es kein `InitializeResult.serverInfo`
# mehr — der Server stempelt sich stattdessen in das `_meta` JEDER Antwort
# (`io.modelcontextprotocol/serverInfo`). `version` defaultet im SDK auf "",
# und genau das stand bis hierhin auf jeder Antwort beider Aeren: ein Client,
# der nach Version unterscheidet, sah einen Server ohne Version. Aus
# `__version__`, nie als Literal — `check_version_sync.py` haelt `src/` frei.
server = MCPServer(
    "hn_tech_signal_mcp",
    title="HN Tech Signal",
    version=__version__,
    website_url="https://github.com/malkreide/hn-tech-signal-mcp",
    cache_hints=CACHE_HINTS,
    instructions=(
        "Tech & AI intelligence server aggregating signals from HackerNews, arXiv, "
        "Lobste.rs and GitHub. No API keys required. "
        "Use tech_signal_digest for a full briefing in a single call, "
        "and hn_discussion to read the actual argument thread under a story."
    ),
    lifespan=_lifespan,
)


# ---------------------------------------------------------------------------
# Structured output
# ---------------------------------------------------------------------------
#
# Die acht Werkzeuge bauen ihr Ergebnis als JSON-Text, und dabei bleibt es:
# Cache, Unit-Tests, Live-Tests und `scripts/classify_live_run.py` lesen genau
# diesen Text, und die Fehler-Envelopes aus `_handle_error` sind daran
# verankert. Umgebaut wird nur, was auf den Draht geht.
#
# Vorher meldete jedes Werkzeug ein `outputSchema` von `{"result": string}` —
# das SDK leitet es aus der Annotation `-> str` ab. `structuredContent` war
# damit ein Objekt mit einem einzigen Feld, in dem der eigentliche JSON-Text
# als String steckte, und ein Fehler kam mit `isError: false` an: fuer den
# Client ein Erfolg, dessen Inhalt zufaellig mit «Error:» beginnt.
#
# Jetzt registriert `_tool` beim SDK einen Adapter mit
# `Annotated[CallToolResult, <Modell>]`: das Modell wird zum `outputSchema`,
# das geparste Objekt zu `structuredContent`, der Text bleibt Byte fuer Byte
# derselbe. Die Python-Funktion selbst bleibt unveraendert im Modul stehen —
# wer sie direkt aufruft, bekommt weiter den Text.


def _as_call_result(text: str, output: type[BaseModel] | None = None) -> CallToolResult:
    """Text eines Werkzeugs → `CallToolResult`.

    Die Unterscheidung haengt an einer Zusicherung, die dieser Server ohnehin
    einhaelt und `test_structured_output.py` festhaelt: ein Erfolg ist IMMER
    ein JSON-Objekt, ein Fehler NIE — `_handle_error` gibt eine nackte Zeile
    zurueck, und `hn_discussion` meldet eine unbekannte oder falsche ID als
    Satz. Alles, was sich nicht als Objekt lesen laesst, ist also ein Fehler,
    den das Modell sehen und korrigieren soll: `isError: true`, ohne
    `structuredContent` (die Spec verlangt es nur fuer Erfolge).

    Mit `output` wird vorab gegen das Modell geprueft. Das SDK taete es auch,
    aber es meldete einen Verstoss als rohe Pydantic-Ausgabe samt der
    beanstandeten WERTE — Daten der Quelle im Fehlertext. Hier stehen nur die
    Feldpfade, und das Log sagt, welches Werkzeug es war.
    """
    content = [TextContent(type="text", text=text)]
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return CallToolResult(content=content, is_error=True)
    if output is not None:
        try:
            output.model_validate(data)
        except ValidationError as exc:
            felder = sorted({".".join(str(p) for p in err["loc"]) for err in exc.errors()})
            logger.warning("Output of %s violates its schema at %s", output.__name__, felder)
            return CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text=(
                            "Error: the response did not match this tool's outputSchema "
                            f"(fields: {', '.join(felder)}). This is a server defect, "
                            "not a source outage — retrying will not help."
                        ),
                    )
                ],
                is_error=True,
            )
    return CallToolResult(content=content, structured_content=data)


_ToolFn = Callable[[Any], Awaitable[str]]


def _tool(
    *, name: str, annotations: dict[str, Any], output: type[BaseModel]
) -> Callable[[_ToolFn], _ToolFn]:
    """Wie `@server.tool`, aber mit echtem `outputSchema` und `isError`.

    Der Adapter uebernimmt Namen, Docstring und Parameter der Funktion; nur die
    Rueckgabe-Annotation ersetzt er. Ueber `__signature__` statt ueber
    `functools.wraps`: `wraps` setzt `__wrapped__`, und `inspect.signature`
    folgte dann wieder der Original-Annotation `-> str`.
    """

    def register(fn: _ToolFn) -> _ToolFn:
        async def adapter(params: Any) -> CallToolResult:
            return _as_call_result(await fn(params), output)

        adapter.__name__ = fn.__name__
        adapter.__qualname__ = fn.__qualname__
        adapter.__doc__ = fn.__doc__
        adapter.__signature__ = inspect.signature(fn).replace(  # type: ignore[attr-defined]
            return_annotation=Annotated[CallToolResult, output]
        )
        server.add_tool(adapter, name=name, annotations=ToolAnnotations(**annotations))
        return fn

    return register


# ---------------------------------------------------------------------------
# Shared HTTP helpers
# ---------------------------------------------------------------------------

_BASE_HEADERS = {
    "Accept": "application/json",
    # Derived from __version__, never a literal: a hardcoded string here went
    # stale at the 0.4.0 bump and misreported the version on every request.
    "User-Agent": f"hn-tech-signal-mcp/{__version__}",
}


def _headers_for(url: str) -> dict[str, str]:
    headers = dict(_BASE_HEADERS)
    if url.startswith(GITHUB_BASE_URL):
        token = os.environ.get("GITHUB_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
    return headers


_client: Optional[httpx.AsyncClient] = None


def _get_client() -> httpx.AsyncClient:
    """Lazily create the process-wide AsyncClient.

    One client for the whole server, so connections are pooled and reused. The
    previous implementation opened a fresh client per request, which meant a
    full TCP + TLS handshake for every single HN item in a fan-out.
    """
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, limits=_POOL_LIMITS)
    return _client


async def _aclose_shared_client() -> None:
    """Close the shared client. Idempotent; safe to call when never created."""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


def _is_retryable(exc: Exception) -> bool:
    """Network errors and transient server responses are worth another attempt."""
    if isinstance(exc, httpx.RequestError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return code == 429 or 500 <= code < 600
    return False


async def _request_with_retry(url: str, params: Optional[dict] = None) -> httpx.Response:
    """GET with exponential backoff (2s / 4s / 8s) on transient failures.

    4xx other than 429 are raised immediately — a malformed query or a missing
    item will not fix itself by waiting.
    """
    client = _get_client()
    last_error: Exception | None = None
    deadline = time.monotonic() + RETRY_TOTAL_BUDGET
    attempts = 0

    for attempt in range(RETRY_ATTEMPTS):
        if attempt > 0:
            delay = compute_delay(attempt, last_error)
            # A wait that outlasts the budget is a wait for nobody: the caller
            # has given up by the time it ends. Stop instead of sleeping.
            if delay >= deadline - time.monotonic():
                break
            await asyncio.sleep(delay)

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        attempts += 1
        try:
            # httpx bounds each operation and restarts its read timeout with
            # every chunk, so a slowly trickling response outlives a
            # per-operation limit without any single read expiring.
            # `asyncio.timeout` is the wall-clock deadline the budget promises.
            async with asyncio.timeout(remaining):
                r = await client.get(url, params=params, headers=_headers_for(url))
                r.raise_for_status()
                return r
        except TimeoutError as exc:  # the budget is gone, not just this try
            last_error = exc
            break
        except (httpx.HTTPStatusError, httpx.RequestError) as exc:
            if not _is_retryable(exc):
                raise
            last_error = exc
            # The TYPE, not just the exception: `httpx.ConnectTimeout`,
            # `ReadTimeout` and `ConnectError` carry an EMPTY `str()`, and they
            # are the only errors a real outage produces — a `%s` alone leaves
            # the line ending in nothing.
            logger.debug(
                "Retryable upstream failure (attempt %d/%d) for %s: %s: %s",
                attempt + 1,
                RETRY_ATTEMPTS,
                url,
                type(exc).__name__,
                str(exc) or "no further detail",
            )

    if last_error is None:
        raise UpstreamUnavailableError(
            f"no attempt made: the {RETRY_TOTAL_BUDGET:g}s budget was already "
            f"spent (host={urlsplit(url).hostname})"
        )
    # Re-raised, not wrapped — which this function already had right. The caller
    # keeps the type and `.response`; a wrapper takes both away.
    logger.warning(
        "Upstream unreachable after %d attempt(s), %s: %s (host=%s)",
        attempts,
        "all attempts used" if attempts >= RETRY_ATTEMPTS else "time budget spent",
        type(last_error).__name__,
        urlsplit(url).hostname,
    )
    raise last_error


async def _get(url: str, params: Optional[dict] = None) -> Any:
    return (await _request_with_retry(url, params)).json()


async def _get_text(url: str, params: Optional[dict] = None) -> str:
    return (await _request_with_retry(url, params)).text


# Wie viel vom Antwortkoerper einer abgewiesenen Anfrage ins Log geht.
UPSTREAM_BODY_LOG_CHARS = 300


def _koerper_fuers_log(e: Exception) -> str:
    """Der Anfang des Antwortkoerpers, einzeilig — nur fuers Log, nie fuers Modell.

    Am 1.12.2026 antwortete arXiv dem Runner mit 403, einmal und nie wieder.
    Das Log nannte den Status und sonst nichts; ob arXiv eine Sperre begruendet
    hatte, war danach nicht mehr zu klaeren. Die Antwort an das Modell bleibt
    beim Status (siehe CLAUDE.md, «Ein 4xx ist kein Nein»): Ein fremder
    Fehlertext im Werkzeugergebnis liest sich wie eine Anweisung. Ins Log
    gehoert er, gekuerzt und auf eine Zeile gebracht, damit er keine
    Logzeilen vortaeuschen kann.
    """
    if not isinstance(e, httpx.HTTPStatusError):
        return ""
    try:
        text = e.response.text
    except httpx.ResponseNotRead:
        return ""
    return " ".join(text.split())[:UPSTREAM_BODY_LOG_CHARS]


def _handle_error(e: Exception, source: str = "") -> str:
    koerper = _koerper_fuers_log(e)
    logger.warning(
        "Upstream error from %s: %s: %s%s",
        source or "unknown",
        type(e).__name__,
        str(e)[:200],
        f" | body: {koerper}" if koerper else "",
    )
    prefix = f"[{source}] " if source else ""
    # Der Token-Hinweis gilt GitHub und sonst niemandem. Er stand vorher an
    # jedem 429 und 403, also auch an denen von arXiv, HackerNews und
    # Lobste.rs — am 13.9.2026 wörtlich «[arXiv] Error: Rate limit exceeded.
    # For GitHub, set GITHUB_TOKEN for higher limits.» Ein Rat, der auf die
    # falsche Quelle zeigt, ist teurer als gar keiner: Er schickt den Leser
    # eine Einstellung suchen, die an arXiv nichts ändert, und verdeckt, dass
    # arXiv schlicht drosselt. Kein Token hebt dort ein Limit.
    github_hinweis = " For GitHub, set GITHUB_TOKEN." if source.lower() == "github" else ""
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        if code == 429:
            return f"{prefix}Error: Rate limit exceeded.{github_hinweis}"
        if code == 403:
            return f"{prefix}Error: Forbidden (HTTP 403).{github_hinweis}"
        return f"{prefix}Error: HTTP {code}"
    # `TimeoutError` neben `httpx.TimeoutException`, und das ist kein Gürtel
    # mit Hosenträger: Die beiden sind NICHT verwandt. Das Zeitbudget in
    # `_request_with_retry` kommt von `asyncio.timeout`, und das wirft den
    # eingebauten `TimeoutError` — httpx hat damit nichts zu tun. Am 13.9.2026
    # stand deshalb im Live-Lauf wörtlich `[arXiv] Error: TimeoutError: ` am
    # Modell an: der generische Zweig darunter, mit dem leeren `str(e)`, vor
    # dem die Retry-Schleife zwanzig Zeilen weiter oben schon warnt. Ein
    # abgelaufenes Budget ist ein Timeout, ganz gleich wer die Uhr hielt.
    if isinstance(e, (httpx.TimeoutException, TimeoutError, UpstreamUnavailableError)):
        return f"{prefix}Error: Request timed out. Try again in a moment."
    # `str(e)` ist bei genau den Ausnahmen leer, die ein echter Ausfall
    # erzeugt. Ohne den Rückfalltext endet die Meldung nach dem Doppelpunkt
    # im Nichts und sieht aus wie ein abgeschnittener Text.
    return f"{prefix}Error: {type(e).__name__}: {str(e)[:200] or 'no further detail'}"


def _ts_to_iso(ts: Optional[int]) -> str:
    if not ts:
        return "unknown"
    from datetime import timezone

    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ---------------------------------------------------------------------------
# HackerNews helpers
# ---------------------------------------------------------------------------


# Item types accepted as a "story" for feed purposes. The jobstories feed
# returns items of type "job", which the previous story-only filter silently
# dropped — the feed would have come back empty.
_FEED_ITEM_TYPES = {"story", "job"}


async def _fetch_hn_item(item_id: int) -> Optional[dict]:
    """Fetch a single HN item.

    Returns None both for fetch failures and for the API's null response.
    Note: the Firebase API answers unknown IDs with HTTP 200 and a body of
    `null` rather than a 404, so a missing item is not an error here.
    """
    try:
        item = await _get(f"{HN_BASE_URL}/item/{item_id}.json")
    except Exception as e:
        logger.debug("HN item %s fetch failed: %s", item_id, e)
        return None
    return item if isinstance(item, dict) else None


async def _fetch_hn_stories(story_type: str, limit: int) -> list[dict]:
    ids: list[int] = await _get(f"{HN_BASE_URL}/{story_type}stories.json")
    ids = ids[: min(limit * 3, 120)]

    sem = asyncio.Semaphore(HN_MAX_CONCURRENCY)

    async def fetch_item(item_id: int) -> Optional[dict]:
        async with sem:
            return await _fetch_hn_item(item_id)

    items = await asyncio.gather(*[fetch_item(i) for i in ids])
    stories = [i for i in items if i and i.get("type") in _FEED_ITEM_TYPES and i.get("title")]
    return stories[:limit]


def _format_hn_story(s: dict) -> dict:
    item_id = s.get("id")
    hn_link = f"https://news.ycombinator.com/item?id={item_id}"
    return {
        "id": item_id,
        "type": s.get("type", "story"),
        "title": s.get("title", ""),
        # Ask HN posts carry no 'url' — the discussion itself is the content.
        "url": s.get("url") or hn_link,
        "score": s.get("score") or 0,
        # Job posts carry no 'descendants'.
        "comments": s.get("descendants") or 0,
        "by": s.get("by", ""),
        "posted": _ts_to_iso(s.get("time")),
        "hn_link": hn_link,
    }


# ---------------------------------------------------------------------------
# HackerNews comment threads
# ---------------------------------------------------------------------------

_TAG_RE = re.compile(r"<[^>]+>")


def _clean_hn_text(raw: Optional[str], max_chars: int) -> str:
    """Turn HN's HTML comment markup into plain text for an LLM to read.

    HN serves comment bodies as a small HTML subset (`<p>`, `<i>`, `<pre>`,
    `<a href>`) with entity-escaped content. This is a readability conversion,
    not a sanitiser — the output is meant to be read, never re-rendered as HTML.
    """
    if not raw:
        return ""
    text = raw.replace("<p>", "\n\n").replace("</p>", "")
    text = _TAG_RE.sub("", text)
    text = html.unescape(text).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + "…"
    return text


def _format_hn_comment(c: dict, text_chars: int) -> dict:
    return {
        "id": c.get("id"),
        "by": c.get("by", ""),
        "posted": _ts_to_iso(c.get("time")),
        "text": _clean_hn_text(c.get("text"), text_chars),
        "reply_count": len(c.get("kids") or []),
        "replies": [],
    }


def _is_visible_comment(c: Optional[dict]) -> bool:
    """Deleted and dead (flagged/killed) comments carry no usable signal."""
    if not c or c.get("type") != "comment":
        return False
    return not (c.get("deleted") or c.get("dead"))


async def _fetch_comment_tree(
    root_kids: list[int], max_depth: int, max_comments: int, text_chars: int
) -> tuple[list[dict], int, bool]:
    """Breadth-first walk of a comment tree under a global node budget.

    Breadth-first on purpose: HN orders `kids` by rank, so the first IDs at
    each level are the ones a reader actually wants. A depth-first walk would
    sink the whole budget into the first thread.

    The budget is split across levels rather than consumed greedily. On a story
    with 285 top-level comments, a greedy walk spends every slot on level 1 and
    returns no replies at all — which defeats the point of reading a thread.
    Each level may therefore claim only `remaining // levels_left` nodes, with
    the last level taking whatever is left. Levels that are narrower than their
    share simply pass the remainder down.

    Returns (comments, fetched_count, truncated).
    """
    sem = asyncio.Semaphore(HN_MAX_CONCURRENCY)

    async def fetch(item_id: int) -> Optional[dict]:
        async with sem:
            return await _fetch_hn_item(item_id)

    roots: list[dict] = []
    # Each level: the parent nodes to attach to, and the IDs to fetch for them.
    level: list[tuple[Optional[dict], list[int]]] = [(None, list(root_kids))]
    fetched = 0
    truncated = False

    for depth in range(max_depth):
        remaining = max_comments - fetched
        if remaining <= 0:
            truncated = truncated or bool(level)
            break
        levels_left = max_depth - depth
        level_budget = remaining if levels_left == 1 else max(1, remaining // levels_left)

        # Round-robin across the parents of this level: one hot sub-thread must
        # not swallow the level's budget while its siblings get nothing.
        pending: list[tuple[Optional[dict], int]] = []
        slot = 0
        exhausted = False
        while len(pending) < level_budget and not exhausted:
            exhausted = True
            for parent, kid_ids in level:
                if slot >= len(kid_ids):
                    continue
                exhausted = False
                if len(pending) >= level_budget:
                    break
                pending.append((parent, kid_ids[slot]))
            slot += 1
        if len(pending) < sum(len(kid_ids) for _, kid_ids in level):
            truncated = True
        if not pending:
            break

        items = await asyncio.gather(*[fetch(kid_id) for _, kid_id in pending])
        next_level: list[tuple[Optional[dict], list[int]]] = []
        for (parent, _kid_id), item in zip(pending, items):
            if not _is_visible_comment(item):
                continue
            assert item is not None
            node = _format_hn_comment(item, text_chars)
            fetched += 1
            if parent is None:
                roots.append(node)
            else:
                parent["replies"].append(node)
            kids = item.get("kids") or []
            if kids:
                next_level.append((node, list(kids)))
        level = next_level
        if not level:
            break
    else:
        # Depth budget exhausted while replies were still unexplored.
        truncated = truncated or bool(level)

    return roots, fetched, truncated


# ---------------------------------------------------------------------------
# arXiv helpers
# ---------------------------------------------------------------------------


def _parse_arxiv_entry(entry: _XmlElement, ns: str) -> dict:
    def t(tag: str) -> str:
        el = entry.find(f"{ns}{tag}")
        return el.text.strip() if el is not None and el.text else ""

    authors = [
        a.find(f"{ns}name").text.strip()
        for a in entry.findall(f"{ns}author")
        if a.find(f"{ns}name") is not None
    ][:5]

    link_el = entry.find(f"{ns}link[@rel='alternate']")
    pdf_el = entry.find(f"{ns}link[@title='pdf']")
    cat_el = entry.find("{http://arxiv.org/schemas/atom}primary_category")

    # ALLE Kategorien, nicht bloss die primäre. `cat:cs.AI` trifft in arXiv
    # jedes Paper, das cs.AI irgendwo führt — auch als Nebenkategorie. Wer eine
    # OR-Abfrage nach der primären Kategorie gruppiert, ordnet ein Paper mit
    # primär cs.CL und Nebeneintrag cs.AI unter cs.CL ein, obwohl die
    # Einzelabfrage `cat:cs.AI` es zurückgegeben hätte. Ohne diese Liste ist die
    # Gruppierung deshalb nicht dieselbe Auswahl, nur schneller.
    alle_kategorien = [c.get("term", "") for c in entry.findall(f"{ns}category") if c.get("term")]

    return {
        "id": t("id").split("/abs/")[-1],
        "title": t("title").replace("\n", " "),
        "abstract": t("summary").replace("\n", " ")[:400] + "…",
        "authors": authors,
        "published": t("published")[:10],
        "category": cat_el.get("term", "") if cat_el is not None else "",
        "categories": alle_kategorien,
        "url": link_el.get("href", t("id")) if link_el is not None else t("id"),
        "pdf": pdf_el.get("href", "") if pdf_el is not None else "",
    }


# Wie viele Papers eine OR-Abfrage holt, um `limit` je Kategorie füllen zu
# können. Eine OR-Abfrage liefert `max_results` Papers INSGESAMT, nach
# Einreichungsdatum sortiert — nicht `limit` je Kategorie. Der Faktor kauft
# Spielraum für die kleinen Kategorien.
#
# Gemessen am 27.9.2026, eine Abfrage über alle sechs AI-Kategorien,
# `max_results=200`, Zuordnung über ALLE Kategorienennungen je Paper:
#
#   cs.AI 95   cs.LG 68   cs.CL 53   cs.CV 51   cs.NE 6   stat.ML 11
#
# Und null Papers ohne eine der angefragten Kategorien — die Gruppierung
# verliert also nichts. Das Verhältnis ist der Grund für beide Zahlen unten:
# Bei den grossen vier trägt schon ein kleines Fenster, cs.NE dagegen stellt
# rund 3 % der Neuzugänge. Ein `limit`, das darüber hinausgeht, ist aus einer
# Abfrage nicht zu füllen — deshalb weist `arxiv_latest` solche Kategorien als
# `incomplete_categories` aus, statt stillschweigend weniger zu liefern.
#
# Die Spec erlaubt bis 2000 je Aufruf («in slices of at most 2000 at a time»),
# die Obergrenze hier ist also eine Frage der Antwortgrösse, nicht der Quelle:
# 400 Einträge sind der Punkt, an dem eine Anfrage noch klar billiger ist als
# sechs, aber nicht ein Megabyte für drei angezeigte Papers herunterlädt.
ARXIV_OVERFETCH = 6
ARXIV_MAX_RESULTS = 400


def _arxiv_or_query(categories: list[str]) -> str:
    """Die Kategorien zu EINER Abfrage verbinden statt je eine zu schicken.

    arXiv nennt den Operator in seinem API-Handbuch («The following table lists
    the three possible Boolean operators. AND OR ANDNOT»), und
    `tech_signal_digest` fährt diese Form seit je — sie ist hier also erprobt
    und nicht neu.

    Der Grund für den Umbau steht im Gegenteil: `arxiv_latest` fächerte mit
    `asyncio.gather` eine Anfrage je Kategorie auf. Gemessen am 15.9.2026 hiess
    das für die dokumentierte Eingabe «alle sechs AI-Kategorien» sechs Anfragen
    zugleich — und die Antwort war «Rate limit exceeded» mit null Papers. arXiv
    bittet ausdrücklich um Abstand («we encourage you to play nice and
    incorporate a 3 second delay in your code»); sechs mal drei Sekunden passen
    aber nicht in das Zeitfenster, das der MCP-Client zugesteht. Eine Anfrage
    braucht keinen Abstand.
    """
    return " OR ".join(f"cat:{c}" for c in categories)


async def _fetch_arxiv(search_query: str, limit: int) -> list[dict]:
    xml_text = await _get_text(
        ARXIV_BASE_URL,
        {
            "search_query": search_query,
            "start": 0,
            "max_results": limit,
            "sortBy": "submittedDate",
            "sortOrder": "descending",
        },
    )
    root = _DefusedET.fromstring(xml_text)
    ns = "{http://www.w3.org/2005/Atom}"
    return [_parse_arxiv_entry(e, ns) for e in root.findall(f"{ns}entry")]


# ---------------------------------------------------------------------------
# Lobste.rs helpers
# ---------------------------------------------------------------------------


def _lobsters_submitter(item: dict) -> str:
    """Read the submitter name from either shape of `submitter_user`.

    Lobste.rs used to nest the submitter as an object (`{"username": ...}`)
    and now returns a bare username string. Accept both so a future flip back
    does not break the tool again.
    """
    user = item.get("submitter_user")
    if isinstance(user, dict):
        return user.get("username", "")
    return user or ""


# ---------------------------------------------------------------------------
# Input models
# ---------------------------------------------------------------------------


class HnTopStoriesInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    feed: str = Field(
        default="top",
        description=(
            "Feed type: 'top' (frontpage), 'best' (highest voted), 'new' (latest), "
            "'ask' (Ask HN questions), 'show' (Show HN projects), 'job' (YC job posts). "
            "Note: 'ask' and 'job' are short feeds (~30 items upstream)."
        ),
        pattern="^(top|best|new|ask|show|job)$",
    )
    limit: int = Field(default=10, description="Number of stories to return (1–30)", ge=1, le=30)
    min_score: int = Field(default=0, description="Minimum score filter (0 = no filter)", ge=0)


class HnDiscussionInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    story_id: int = Field(
        ...,
        description="HackerNews item ID, e.g. from hn_top_stories or hn_search results",
        gt=0,
    )
    max_depth: int = Field(
        default=2,
        description="Reply nesting levels to walk (1–4). 1 = top-level comments only.",
        ge=1,
        le=4,
    )
    max_comments: int = Field(
        default=25,
        description="Total comments to fetch across all levels (1–100)",
        ge=1,
        le=100,
    )
    text_chars: int = Field(
        default=600,
        description="Truncate each comment body to N characters (100–2000)",
        ge=100,
        le=2000,
    )


class HnSearchInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    query: str = Field(
        ...,
        description="Search query (e.g. 'Claude MCP', 'LLM agents')",
        min_length=1,
        max_length=200,
    )
    limit: int = Field(default=10, description="Number of results (1–20)", ge=1, le=20)
    days_back: int = Field(default=7, description="Look back N days (1–365)", ge=1, le=365)
    tags: Optional[str] = Field(
        default=None,
        description="HN tag filter: 'story', 'ask_hn', 'show_hn'. Leave empty for all.",
    )


class ArxivLatestInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    categories: list[str] = Field(
        default_factory=lambda: ["cs.AI", "cs.LG"],
        description=(
            "arXiv categories. Options: cs.AI, cs.LG, cs.CL, cs.CV, cs.NE, stat.ML. "
            "Default: ['cs.AI', 'cs.LG']"
        ),
    )
    limit: int = Field(default=10, description="Papers per category (1–20)", ge=1, le=20)

    @field_validator("categories")
    @classmethod
    def validate_categories(cls, v: list[str]) -> list[str]:
        valid = set(ARXIV_AI_CATEGORIES)
        for cat in v:
            if cat not in valid:
                raise ValueError(f"Invalid category '{cat}'. Valid: {sorted(valid)}")
        if not v:
            raise ValueError("At least one category required.")
        return v


class ArxivSearchInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    query: str = Field(
        ...,
        description="Search terms (e.g. 'large language models agents')",
        min_length=1,
        max_length=300,
    )
    category: Optional[str] = Field(
        default=None, description="Restrict to category (e.g. 'cs.AI'). Empty = all."
    )
    limit: int = Field(default=10, description="Number of papers (1–20)", ge=1, le=20)

    @field_validator("category")
    @classmethod
    def validate_category(cls, v: Optional[str]) -> Optional[str]:
        if v is None or v == "":
            return None
        if v not in ARXIV_AI_CATEGORIES:
            raise ValueError(f"Invalid category '{v}'. Valid: {sorted(ARXIV_AI_CATEGORIES)}")
        return v


class LobstersHotInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    limit: int = Field(default=10, description="Number of stories (1–25)", ge=1, le=25)
    tag_filter: Optional[str] = Field(
        default=None,
        description="Filter by tag keyword (e.g. 'ai', 'ml', 'security'). Case-insensitive.",
    )


class GithubTrendingAiInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    topic: str = Field(
        default="llm",
        description="GitHub topic (e.g. 'llm', 'mcp', 'ai-agents', 'rag', 'openai', 'anthropic')",
        min_length=1,
        max_length=100,
    )
    limit: int = Field(default=10, description="Number of repos (1–15)", ge=1, le=15)
    min_stars: int = Field(default=100, description="Minimum star count", ge=0)
    sort: str = Field(
        default="stars",
        description="Sort by: 'stars' (total stars) or 'updated' (recently active)",
        pattern="^(stars|updated)$",
    )


class TechSignalDigestInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    focus: Optional[str] = Field(
        default=None,
        description="Topic focus (e.g. 'MCP', 'agents', 'open source'). Empty = broad overview.",
        max_length=100,
    )
    hn_limit: int = Field(
        default=5, description="HackerNews stories to include (1–10)", ge=1, le=10
    )
    arxiv_limit: int = Field(default=5, description="arXiv papers to include (1–10)", ge=1, le=10)
    lobsters_limit: int = Field(
        default=5, description="Lobste.rs stories to include (1–10)", ge=1, le=10
    )
    github_limit: int = Field(default=5, description="GitHub repos to include (1–10)", ge=1, le=10)


# ---------------------------------------------------------------------------
# Tool 1: hn_top_stories
# ---------------------------------------------------------------------------


@_tool(
    name="hn_top_stories",
    output=HnTopStoriesOutput,
    annotations={
        "title": "HackerNews Top/Best/New Stories",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
)
async def hn_top_stories(params: HnTopStoriesInput) -> str:
    """Fetch stories from any of the six HackerNews front-page feeds.

    Feeds: 'top' (frontpage), 'best' (highest voted), 'new' (latest),
    'ask' (Ask HN — questions to the community), 'show' (Show HN — projects
    people are shipping), 'job' (YC company job posts).

    'show' is the strongest signal for what practitioners are actually
    building; 'ask' for what they are stuck on. Upstream, 'ask' and 'job'
    hold only ~30 items, so a large limit may return fewer results.

    Args:
        params (HnTopStoriesInput):
            - feed (str): 'top', 'best', 'new', 'ask', 'show', or 'job'
            - limit (int): Stories to return (1–30)
            - min_score (int): Minimum score filter (job posts score 1)

    Returns:
        str: JSON with feed, count, stories[]. Each story: id, type, title, url,
             score, comments, by, posted, hn_link.
    """
    cache_key = f"hn_top|{params.feed}|{params.limit}|{params.min_score}"
    if cached := _cache_get(cache_key, "hn_top"):
        return cached
    try:
        stories = await _fetch_hn_stories(params.feed, params.limit * 2)
        if params.min_score > 0:
            stories = [s for s in stories if s.get("score", 0) >= params.min_score]
        stories = stories[: params.limit]
        result = json.dumps(
            {
                "feed": params.feed,
                "fetched_at": _now_iso(),
                "count": len(stories),
                "stories": [_format_hn_story(s) for s in stories],
            },
            indent=2,
            ensure_ascii=False,
        )
        _cache_set(cache_key, result)
        return result
    except Exception as e:
        return _handle_error(e, "HackerNews")


# ---------------------------------------------------------------------------
# Tool 2: hn_search
# ---------------------------------------------------------------------------


@_tool(
    name="hn_search",
    output=HnSearchOutput,
    annotations={
        "title": "HackerNews Full-Text Search (Algolia)",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
)
async def hn_search(params: HnSearchInput) -> str:
    """Search HackerNews by keyword using the Algolia search API.

    Covers all historical HN content. Find discussions on specific
    technologies, papers, companies, or events.

    Args:
        params (HnSearchInput):
            - query (str): Search terms
            - limit (int): Results (1–20)
            - days_back (int): Recency window in days
            - tags (Optional[str]): 'story', 'ask_hn', 'show_hn', or empty

    Returns:
        str: JSON with query, total_found, count, hits[]. Each hit: id, title,
             url, score, comments, author, posted, hn_link, excerpt.
    """
    cache_key = f"hn_search|{params.query}|{params.limit}|{params.days_back}|{params.tags}"
    if cached := _cache_get(cache_key, "hn_search"):
        return cached
    try:
        cutoff = int(time.time()) - params.days_back * 86400
        algolia_params: dict[str, Any] = {
            "query": params.query,
            "hitsPerPage": params.limit,
            "numericFilters": f"created_at_i>{cutoff}",
        }
        if params.tags:
            algolia_params["tags"] = params.tags
        data = await _get(f"{HN_ALGOLIA_URL}/search", algolia_params)
        hits = [
            {
                "id": h.get("objectID"),
                "title": h.get("title") or h.get("story_title", ""),
                "url": h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}",
                "score": h.get("points", 0),
                "comments": h.get("num_comments", 0),
                "author": h.get("author", ""),
                "posted": h.get("created_at", ""),
                "hn_link": f"https://news.ycombinator.com/item?id={h.get('objectID')}",
                "excerpt": (h.get("story_text") or "")[:200],
            }
            for h in data.get("hits", [])
        ]
        result = json.dumps(
            {
                "query": params.query,
                "days_back": params.days_back,
                "total_found": data.get("nbHits", 0),
                "count": len(hits),
                "hits": hits,
            },
            indent=2,
            ensure_ascii=False,
        )
        _cache_set(cache_key, result)
        return result
    except Exception as e:
        return _handle_error(e, "HN Algolia")


# ---------------------------------------------------------------------------
# Tool 3: hn_discussion
# ---------------------------------------------------------------------------


@_tool(
    name="hn_discussion",
    output=HnDiscussionOutput,
    annotations={
        "title": "HackerNews Comment Thread",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
)
async def hn_discussion(params: HnDiscussionInput) -> str:
    """Read the comment thread under a HackerNews story.

    Where hn_top_stories and hn_search tell you *what* is being discussed,
    this tells you *what is actually being argued* — the counter-arguments,
    the practitioner caveats, the "we tried this in production" replies that
    carry the real signal. Algolia can search comment text but does not
    return thread structure, so this is the only way to see who replied
    to whom.

    Get a story_id from hn_top_stories or hn_search first.

    Comments are walked breadth-first, so the highest-ranked top-level
    comments come back first. Deleted and flagged comments are skipped.
    Popular threads run to several hundred comments and each one costs a
    request upstream, so both depth and total count are capped — check the
    'truncated' flag to see whether the thread was cut short.

    Args:
        params (HnDiscussionInput):
            - story_id (int): HackerNews item ID
            - max_depth (int): Reply nesting levels (1–4, default 2)
            - max_comments (int): Total comment budget (1–100, default 25)
            - text_chars (int): Per-comment text truncation (100–2000)

    Returns:
        str: JSON with story{}, total_comments (as reported by HN),
             fetched_comments, truncated, comments[]. Each comment: id, by,
             posted, text, reply_count, replies[] (same shape, nested).
    """
    cache_key = (
        f"hn_discussion|{params.story_id}|{params.max_depth}"
        f"|{params.max_comments}|{params.text_chars}"
    )
    if cached := _cache_get(cache_key, "hn_discussion"):
        return cached
    try:
        item = await _fetch_hn_item(params.story_id)
        if item is None:
            # The API answers unknown IDs with HTTP 200 and a null body, so
            # this is the only place a "not found" can surface.
            return (
                f"[HackerNews] No item found with ID {params.story_id}. "
                "IDs come from hn_top_stories or hn_search results."
            )
        if item.get("type") == "comment":
            parent = item.get("parent")
            hint = f" Its parent item is {parent}." if parent else ""
            return (
                f"[HackerNews] Item {params.story_id} is a comment, not a story."
                f"{hint} Pass a story ID to read its thread."
            )

        roots, fetched, truncated = await _fetch_comment_tree(
            item.get("kids") or [],
            params.max_depth,
            params.max_comments,
            params.text_chars,
        )

        result = json.dumps(
            {
                "fetched_at": _now_iso(),
                "story": _format_hn_story(item),
                "story_text": _clean_hn_text(item.get("text"), params.text_chars),
                "total_comments": item.get("descendants") or 0,
                "fetched_comments": fetched,
                "truncated": truncated,
                "comments": roots,
            },
            indent=2,
            ensure_ascii=False,
        )
        _cache_set(cache_key, result)
        return result
    except Exception as e:
        return _handle_error(e, "HackerNews")


# ---------------------------------------------------------------------------
# Tool 4: arxiv_latest
# ---------------------------------------------------------------------------


@_tool(
    name="arxiv_latest",
    output=ArxivLatestOutput,
    annotations={
        "title": "arXiv Latest AI/ML Papers by Category",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
)
async def arxiv_latest(params: ArxivLatestInput) -> str:
    """Fetch the most recently submitted papers from arXiv AI/ML categories.

    Papers appear hours before press coverage — the fastest signal of
    what is happening at the AI research frontier.

    Categories: cs.AI (Artificial Intelligence), cs.LG (Machine Learning),
    cs.CL (NLP), cs.CV (Computer Vision), cs.NE (Neural Computing), stat.ML.

    All categories are fetched in ONE query (`cat:A OR cat:B OR …`), so the
    result is the most recent papers across the requested categories, grouped
    per category. A paper cross-listed to several requested categories appears
    under each of them, matching how a single-category query would return it.

    Because one window is shared, a small category (cs.NE, stat.ML) can come
    back with fewer than `limit` papers even though arXiv holds more. Those
    categories are named in `incomplete_categories` — query a single category
    for full depth.

    Args:
        params (ArxivLatestInput):
            - categories (List[str]): arXiv category codes
            - limit (int): Max papers per category (1–20)

    Returns:
        str: JSON with categories, total_papers, distinct_papers, by_category
             dict, and — only when a category fell short — incomplete_categories
             plus an explanatory note.
             Each paper: id, title, abstract (400 chars), authors, published,
             category (primary), categories (all), url, pdf.
    """
    cache_key = f"arxiv_latest|{'_'.join(sorted(params.categories))}|{params.limit}"
    if cached := _cache_get(cache_key, "arxiv"):
        return cached
    try:
        # EINE Anfrage für alle Kategorien. Vorher eine je Kategorie, per
        # `asyncio.gather` gleichzeitig — siehe `_arxiv_or_query`.
        gefordert = min(ARXIV_MAX_RESULTS, params.limit * len(params.categories) * ARXIV_OVERFETCH)
        alle = await _fetch_arxiv(_arxiv_or_query(params.categories), gefordert)

        # Gruppiert nach ALLEN Kategorien eines Papers, nicht nach der primären:
        # `cat:cs.AI` hätte das Paper auch als Nebeneintrag zurückgegeben, und
        # ein Paper durfte schon vorher unter zwei Kategorien auftauchen.
        by_category = {
            cat: [p for p in alle if cat in p["categories"]][: params.limit]
            for cat in params.categories
        }

        # Die Fensterkante benennen, statt sie zu verschweigen. Eine OR-Abfrage
        # holt die neuesten N ÜBER ALLE Kategorien; eine kleine Kategorie kann
        # darin weniger als `limit` Treffer haben, obwohl arXiv mehr hätte. Wer
        # das nicht ausweist, liefert stillschweigend weniger als bestellt — und
        # das Modell hält die kurze Liste für den Bestand der Quelle.
        duenn = sorted(cat for cat, papers in by_category.items() if len(papers) < params.limit)
        nutzlast: dict[str, Any] = {
            "fetched_at": _now_iso(),
            "categories": params.categories,
            "total_papers": sum(len(p) for p in by_category.values()),
            "distinct_papers": len({p["id"] for p in alle}),
            "by_category": by_category,
        }
        if duenn:
            nutzlast["incomplete_categories"] = duenn
            nutzlast["note"] = (
                f"Fetched the {len(alle)} most recent papers across all requested "
                f"categories in one query. {', '.join(duenn)} returned fewer than "
                f"limit={params.limit} within that window — arXiv may hold more. "
                "Query a single category for full depth."
            )
        result = json.dumps(nutzlast, indent=2, ensure_ascii=False)
        _cache_set(cache_key, result)
        return result
    except Exception as e:
        return _handle_error(e, "arXiv")


# ---------------------------------------------------------------------------
# Tool 5: arxiv_search
# ---------------------------------------------------------------------------


@_tool(
    name="arxiv_search",
    output=ArxivSearchOutput,
    annotations={
        "title": "arXiv Full-Text Search",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
)
async def arxiv_search(params: ArxivSearchInput) -> str:
    """Search arXiv for papers matching a query, sorted by submission date.

    Searches title, abstract and author fields. Optionally restrict to a
    specific AI/ML category.

    Args:
        params (ArxivSearchInput):
            - query (str): Search terms (e.g. 'LLM agents tool use')
            - category (Optional[str]): arXiv category filter
            - limit (int): Papers to return (1–20)

    Returns:
        str: JSON with query, category, count, papers[].
             Each paper: id, title, abstract, authors, published, url, pdf.
    """
    cache_key = f"arxiv_search|{params.query}|{params.category}|{params.limit}"
    if cached := _cache_get(cache_key, "arxiv"):
        return cached
    try:
        if params.category:
            search_query = f"all:{params.query} AND cat:{params.category}"
        else:
            search_query = f"all:{params.query}"
        papers = await _fetch_arxiv(search_query, params.limit)
        result = json.dumps(
            {
                "query": params.query,
                "category": params.category,
                "fetched_at": _now_iso(),
                "count": len(papers),
                "papers": papers,
            },
            indent=2,
            ensure_ascii=False,
        )
        _cache_set(cache_key, result)
        return result
    except Exception as e:
        return _handle_error(e, "arXiv")


# ---------------------------------------------------------------------------
# Tool 6: lobsters_hot
# ---------------------------------------------------------------------------


@_tool(
    name="lobsters_hot",
    output=LobstersHotOutput,
    annotations={
        "title": "Lobste.rs Hottest Tech Stories",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
)
async def lobsters_hot(params: LobstersHotInput) -> str:
    """Fetch the hottest stories from Lobste.rs, a curated tech community.

    Lobste.rs is smaller and more technically focused than HackerNews.
    Invitation-only membership ensures higher signal-to-noise ratio.

    Args:
        params (LobstersHotInput):
            - limit (int): Stories to return (1–25)
            - tag_filter (Optional[str]): Tag substring filter (e.g. 'ai', 'ml')

    Returns:
        str: JSON with count, stories[]. Each story: title, url, score,
             comments, tags, submitter, submitted_at, lobsters_url.
    """
    cache_key = f"lobsters|{params.limit}|{params.tag_filter}"
    if cached := _cache_get(cache_key, "lobsters"):
        return cached
    try:
        data: list[dict] = await _get(f"{LOBSTERS_BASE_URL}/hottest.json")
        stories = []
        for item in data:
            if params.tag_filter:
                tags = item.get("tags", [])
                if not any(params.tag_filter.lower() in t.lower() for t in tags):
                    continue
            stories.append(
                {
                    "title": item.get("title", ""),
                    "url": item.get("url") or item.get("comments_url", ""),
                    "score": item.get("score", 0),
                    "comments": item.get("comment_count", 0),
                    "tags": item.get("tags", []),
                    "submitter": _lobsters_submitter(item),
                    "submitted_at": (item.get("created_at", "")[:16] or "").replace("T", " ")
                    + " UTC",
                    "lobsters_url": item.get("comments_url", ""),
                }
            )
            if len(stories) >= params.limit:
                break
        result = json.dumps(
            {
                "tag_filter": params.tag_filter,
                "fetched_at": _now_iso(),
                "count": len(stories),
                "stories": stories,
            },
            indent=2,
            ensure_ascii=False,
        )
        _cache_set(cache_key, result)
        return result
    except Exception as e:
        return _handle_error(e, "Lobste.rs")


# ---------------------------------------------------------------------------
# Tool 7: github_trending_ai
# ---------------------------------------------------------------------------


@_tool(
    name="github_trending_ai",
    output=GithubTrendingOutput,
    annotations={
        "title": "GitHub Trending AI/Tech Repos",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
)
async def github_trending_ai(params: GithubTrendingAiInput) -> str:
    """Search GitHub for trending repositories by topic.

    A surge of starred repos on a topic is a strong adoption signal.
    No auth required (60 req/h). Set GITHUB_TOKEN for 5,000 req/h.

    Args:
        params (GithubTrendingAiInput):
            - topic (str): GitHub topic tag (e.g. 'llm', 'mcp', 'ai-agents')
            - limit (int): Repos to return (1–15)
            - min_stars (int): Minimum stars filter
            - sort (str): 'stars' or 'updated'

    Returns:
        str: JSON with topic, total_found, count, repos[].
             Each repo: name, description, stars, forks, language, topics, updated_at, url.

             When GitHub stopped the search at its time limit, the JSON also
             carries incomplete_results: true and a note. count is then what
             GitHub found before it stopped — possibly 0 — and says nothing
             about how many repositories the topic really has.
    """
    cache_key = f"github|{params.topic}|{params.sort}|{params.min_stars}|{params.limit}"
    if cached := _cache_get(cache_key, "github"):
        return cached
    try:
        query = f"topic:{params.topic}"
        if params.min_stars > 0:
            query += f" stars:>={params.min_stars}"
        data = await _get(
            f"{GITHUB_BASE_URL}/search/repositories",
            {"q": query, "sort": params.sort, "order": "desc", "per_page": params.limit},
        )
        repos = [
            {
                "name": r["full_name"],
                "description": r.get("description", ""),
                "stars": r.get("stargazers_count", 0),
                "forks": r.get("forks_count", 0),
                "language": r.get("language", ""),
                "topics": r.get("topics", [])[:8],
                "updated_at": r.get("updated_at", "")[:10],
                "url": r.get("html_url", ""),
            }
            for r in data.get("items", [])
        ]
        nutzlast: dict[str, Any] = {
            "topic": params.topic,
            "sort": params.sort,
            "fetched_at": _now_iso(),
            "total_found": data.get("total_count", 0),
            "count": len(repos),
            "repos": repos,
        }
        # GitHub bricht eine Suche an seinem Zeitlimit ab, liefert dann die
        # bis dahin gefundenen Treffer — womoeglich keinen — mit HTTP 200 und
        # setzt `incomplete_results`. Ohne den Hinweis haelt das Modell eine
        # leere Liste fuer den Bestand des Topics. Am 29.10.2026 kam fuer
        # `topic:llm` eine leere Liste an, wo am Tag danach 5564 standen — ob
        # aus diesem Grund, ist nicht gemessen: das Feld wurde damals verworfen.
        abgeschnitten = bool(data.get("incomplete_results"))
        if abgeschnitten:
            nutzlast["incomplete_results"] = True
            nutzlast["note"] = (
                f"GitHub stopped this search at its time limit and returned only the "
                f"{len(repos)} match(es) found by then. This is not the size of the "
                f"topic '{params.topic}' — ask again for a complete list."
            )
        result = json.dumps(nutzlast, indent=2, ensure_ascii=False)
        # Eine abgeschnittene Antwort wird nicht gecacht: sie ueberlebte sonst
        # die Stoerung, die sie beschreibt — dieselbe Regel wie beim Digest.
        if not abgeschnitten:
            _cache_set(cache_key, result)
        return result
    except Exception as e:
        return _handle_error(e, "GitHub")


# ---------------------------------------------------------------------------
# Tool 8: tech_signal_digest
# ---------------------------------------------------------------------------


async def _fetch_digest_github(per_topic: int) -> tuple[list[dict], list[str]]:
    """Search GitHub once per topic and merge the hits.

    Returns the merged repositories and the topics that came back incomplete:
    those whose search failed, and those GitHub cut off at its search time
    limit (`incomplete_results`). A caller that drops the second half reports
    a short list as a complete one — the topics are the difference between
    "nothing new" and "we never asked" or "GitHub stopped looking".

    Raises the first error if every topic failed, so a total GitHub outage
    still surfaces as a failed source rather than an empty result set. A cut-off
    topic is not a failure: it answered, with what it found in time.
    """
    results = await asyncio.gather(
        *[
            _get(
                f"{GITHUB_BASE_URL}/search/repositories",
                {
                    "q": f"topic:{topic} stars:>={DIGEST_GITHUB_MIN_STARS}",
                    "sort": "updated",
                    "order": "desc",
                    "per_page": per_topic,
                },
            )
            for topic in DIGEST_GITHUB_TOPICS
        ],
        return_exceptions=True,
    )

    merged: dict[str, dict] = {}
    failed: list[str] = []
    incomplete: list[str] = []
    first_error: Optional[BaseException] = None

    for topic, result in zip(DIGEST_GITHUB_TOPICS, results):
        if isinstance(result, BaseException):
            failed.append(topic)
            incomplete.append(topic)
            first_error = first_error or result
            continue
        if result.get("incomplete_results"):
            incomplete.append(topic)
        for repo in result.get("items", []):
            # A repo carrying two of the topics arrives twice; the first hit
            # wins, which keeps the 'updated' order of the earlier topic.
            merged.setdefault(repo["full_name"], repo)

    if len(failed) == len(DIGEST_GITHUB_TOPICS) and first_error is not None:
        raise first_error

    return list(merged.values()), incomplete


@_tool(
    name="tech_signal_digest",
    output=TechSignalDigestOutput,
    annotations={
        "title": "Aggregated Tech & AI Signal Digest",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
)
async def tech_signal_digest(params: TechSignalDigestInput) -> str:
    """Aggregate tech & AI signals from all four sources in one call.

    The primary tool for a comprehensive daily or weekly tech intelligence
    briefing. Combines HackerNews, arXiv, Lobste.rs and GitHub into one
    structured JSON digest. Use 'focus' to filter for a specific topic.

    Args:
        params (TechSignalDigestInput):
            - focus (Optional[str]): Topic filter (e.g. 'MCP', 'agents')
            - hn_limit (int): HN stories (1–10)
            - arxiv_limit (int): arXiv papers (1–10)
            - lobsters_limit (int): Lobste.rs stories (1–10)
            - github_limit (int): GitHub repos (1–10)

    Returns:
        str: JSON digest with generated_at, focus, degraded_sources[] and
             sources{hn, arxiv, lobsters, github}. Each source has label,
             count and its items list.

             A source that could not be reached still appears, with count 0
             and an 'error' describing why, and its key is listed in
             degraded_sources — treat its absence as unknown, not as zero.
             The GitHub section may carry 'incomplete_topics' when part of
             the topic sweep failed or GitHub cut a topic's search off at its
             time limit. Only if all four sources fail does this
             tool return a plain error string instead of JSON.
    """
    focus_lower = params.focus.lower() if params.focus else None
    cache_key = (
        f"digest|{params.focus}|{params.hn_limit}|{params.arxiv_limit}"
        f"|{params.lobsters_limit}|{params.github_limit}"
    )
    if cached := _cache_get(cache_key, "digest"):
        return cached

    def _matches_focus(items: list[dict], *fields: str) -> list[dict]:
        if not focus_lower:
            return items
        return [
            item
            for item in items
            if focus_lower in " ".join(str(item.get(f, "")) for f in fields).lower()
        ]

    # One failing source used to take the other three with it: a single raise
    # inside the gather left the whole digest an error string. Each source is
    # now collected on its own and reported as failed in place.
    hn_raw, arxiv_raw, lob_raw, gh_raw = await asyncio.gather(
        _fetch_hn_stories("top", params.hn_limit * 4),
        # arXiv's own query language does support OR — unlike GitHub's, which
        # rejects it with 422. Do not "harmonise" these two.
        _fetch_arxiv("cat:cs.AI OR cat:cs.LG OR cat:cs.CL", params.arxiv_limit * 2),
        _get(f"{LOBSTERS_BASE_URL}/hottest.json"),
        _fetch_digest_github(params.github_limit * 2),
        return_exceptions=True,
    )

    # CancelledError and friends are not a source outage; let them through.
    for outcome in (hn_raw, arxiv_raw, lob_raw, gh_raw):
        if isinstance(outcome, BaseException) and not isinstance(outcome, Exception):
            raise outcome

    degraded: list[str] = []
    errors: list[str] = []

    def _section(key: str, outcome: Any, label: str, items_key: str, build: Any) -> dict:
        """Build one source section, or record why it is missing.

        A failed source reports count 0 *and* an error. Without the error a
        reader cannot tell an outage from a quiet day, and would summarise a
        broken digest as if it were complete.
        """
        if isinstance(outcome, Exception):
            degraded.append(key)
            message = _handle_error(outcome, f"digest.{key}")
            errors.append(message)
            return {"label": label, "count": 0, items_key: [], "error": message}
        items = build(outcome)
        return {"label": label, "count": len(items), items_key: items}

    def _build_hn(raw: list[dict]) -> list[dict]:
        return _matches_focus([_format_hn_story(s) for s in raw], "title")[: params.hn_limit]

    def _build_arxiv(raw: list[dict]) -> list[dict]:
        return _matches_focus(raw, "title", "abstract")[: params.arxiv_limit]

    def _build_lobsters(raw: list[dict]) -> list[dict]:
        return _matches_focus(
            [
                {
                    "title": s.get("title", ""),
                    "url": s.get("url") or s.get("comments_url", ""),
                    "score": s.get("score", 0),
                    "tags": s.get("tags", []),
                    "lobsters_url": s.get("comments_url", ""),
                }
                for s in raw
            ],
            "title",
            "tags",
        )[: params.lobsters_limit]

    def _build_github(raw: tuple[list[dict], list[str]]) -> list[dict]:
        repos, _ = raw
        return _matches_focus(
            [
                {
                    "name": r["full_name"],
                    "description": r.get("description", ""),
                    "stars": r.get("stargazers_count", 0),
                    "language": r.get("language", ""),
                    "topics": r.get("topics", [])[:5],
                    "url": r.get("html_url", ""),
                }
                for r in repos
            ],
            "name",
            "description",
        )[: params.github_limit]

    sources = {
        "hn": _section("hn", hn_raw, "HackerNews", "stories", _build_hn),
        "arxiv": _section("arxiv", arxiv_raw, "arXiv (cs.AI/cs.LG/cs.CL)", "papers", _build_arxiv),
        "lobsters": _section("lobsters", lob_raw, "Lobste.rs", "stories", _build_lobsters),
        "github": _section("github", gh_raw, "GitHub Trending", "repos", _build_github),
    }

    # Every source down is an outage, not a digest. Report it as one, the way
    # this tool did before it learned to tolerate partial failure.
    if len(degraded) == len(sources):
        return errors[0]

    # A GitHub sweep that lost some topics — failed, or cut off at GitHub's
    # search time limit — is short by however much those topics held. Saying
    # so is the difference between a thin digest and a wrong one.
    if not isinstance(gh_raw, BaseException):
        _, incomplete_topics = gh_raw
        if incomplete_topics:
            sources["github"]["incomplete_topics"] = incomplete_topics

    digest = {
        "generated_at": _now_iso(),
        "focus": params.focus or "broad tech & AI",
        "degraded_sources": degraded,
        "sources": sources,
    }

    result = json.dumps(digest, indent=2, ensure_ascii=False)
    # A degraded digest is not cached: it would outlive the outage it
    # describes and keep serving it after the source came back.
    if not degraded and not sources["github"].get("incomplete_topics"):
        _cache_set(cache_key, result)
    return result


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _resolve_http_bind() -> tuple[str, int]:
    """Resolve MCP_HOST/MCP_PORT and refuse public bind without bearer token.

    Default bind is 127.0.0.1. Non-loopback binds require MCP_BEARER_TOKEN
    to prevent accidental public exposure of the server.
    """
    host = os.environ.get("MCP_HOST", "127.0.0.1")
    port = int(os.environ.get("MCP_PORT", "8000"))
    loopback = {"127.0.0.1", "localhost", "::1"}
    if host not in loopback and not os.environ.get("MCP_BEARER_TOKEN"):
        raise RuntimeError(
            f"Refusing to bind streamable_http to non-loopback host '{host}' "
            "without MCP_BEARER_TOKEN. Set MCP_BEARER_TOKEN, or bind to "
            "127.0.0.1 and place an authenticating reverse proxy in front."
        )
    return host, port


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    logger.info("Starting hn-tech-signal-mcp transport=%s", transport)
    if transport == "streamable_http":
        host, port = _resolve_http_bind()
        # mcp 2.x: the bind address is a run() kwarg — MCPServer.settings no
        # longer carries host/port. The transport name is also corrected here:
        # "streamable_http" was never a valid value (the SDK accepts only
        # "stdio", "sse" and "streamable-http"), so this branch raised
        # ValueError on 1.x too and the HTTP path could never have started.
        server.run(transport="streamable-http", host=host, port=port)
    else:
        server.run()


if __name__ == "__main__":
    main()
