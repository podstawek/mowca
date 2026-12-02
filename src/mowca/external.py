"""External sources: the only way out of the LAN.

Everything Mowca fetches from outside the house network goes through here, and
only to what `external.toml` lists — the curated allow-list:

- a request names a source and one of its endpoints; the URL comes from that
  endpoint's template, filled with URL-encoded values Mowca produced itself
  (never a URL or host from the LLM), and must be https to one of the source's
  hosts — anything else is refused;
- requests carry a User-Agent; a contact is added only for the source it is set
  for (Wikimedia's API policy asks for one: `[external] wikipedia_contact`,
  sent to Wikipedia and nowhere else);
- background requests to a source keep its `min_interval_s` apart (a site's
  robots.txt crawl delay); a request the person is waiting for goes at once;
- timeouts per source; the last good answer of every request is kept on disk
  (~/.mowca/cache/external/), so a dropped connection can still be answered
  "as of 08:00" — or honestly "not reachable right now";
- every request is logged: `external: wikipedia.current_events 200 in 256 ms (9 KB)`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mowca.announce import MOWCA_DIR

REPO = Path(__file__).resolve().parents[2]
USER_AGENT = "Mowca/0.1 (home voice assistant{contact})"
MAX_BYTES = 4 * 1024 * 1024    # a response is cut here (a news page is ~400 KB)
_PLACEHOLDER = re.compile(r"\{(\w+)\}")


class Unavailable(RuntimeError):
    """The source could not be reached (and, for fallback=True, nothing cached)."""


class Refused(ValueError):
    """Not on the allow-list: unknown source/endpoint, or a URL off its hosts."""


@dataclass(frozen=True)
class Source:
    id: str
    title: str
    purpose: str
    attribution: str
    licence: str
    hosts: tuple[str, ...]
    endpoints: dict[str, str]
    timeout_s: float = 5.0
    refresh_s: float = 0.0
    enabled: bool = True
    feeds: tuple[str, ...] = ()        # RSS/Atom endpoints, for sources read as feeds
    min_interval_s: float = 0.0        # background requests at least this far apart
    plain_http: bool = False           # public data a service only serves over http (said why)
    lan: bool = False                  # a service inside the house (kiwix-serve on gpubox):
    # never the strip's red outside-LAN bar
    meta: dict = field(default_factory=dict, hash=False, compare=False)  # the rest: what
    # the source's user needs (newsarchive.py: kind, region, read_articles, …)


_KNOWN = {"title", "purpose", "attribution", "licence", "hosts", "endpoints", "timeout_s",
          "refresh_s", "enabled", "feeds", "min_interval_s", "plain_http", "lan"}


def load_sources(path: Path) -> dict[str, Source]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    sources = {}
    for sid, s in data.get("sources", {}).items():
        endpoints = dict(s.get("endpoints", {}))
        hosts = tuple(s.get("hosts", ()))
        plain = bool(s.get("plain_http", False))
        for name, template in endpoints.items():
            host = urllib.parse.urlsplit(template.replace("{", "").replace("}", "")).hostname
            secure = template.startswith("https://") or (plain and template.startswith("http://"))
            if not secure or host not in hosts:
                raise Refused(f"{path}: {sid}.{name} is not https to one of {hosts}")
        sources[sid] = Source(sid, s.get("title", sid), s.get("purpose", ""),
                              s.get("attribution", s.get("title", sid)), s.get("licence", ""),
                              hosts, endpoints, float(s.get("timeout_s", 5.0)),
                              float(s.get("refresh_s", 0.0)), bool(s.get("enabled", True)),
                              tuple(s.get("feeds", ())), float(s.get("min_interval_s", 0.0)),
                              plain, bool(s.get("lan", False)),
                              {k: v for k, v in s.items() if k not in _KNOWN})
        unknown = set(sources[sid].feeds) - set(endpoints)
        if unknown:
            raise Refused(f"{path}: {sid} feeds {sorted(unknown)} are not endpoints")
    return sources


def sources_path(cfg: dict) -> Path:
    path = Path(cfg.get("sources", "external.toml")).expanduser()
    return path if path.is_absolute() or path.exists() else REPO / path


class External:
    """The allow-listed HTTP client. get_json() blocks; aget_json() is its async twin."""

    def __init__(self, sources: dict[str, Source], contacts: dict[str, str] | None = None,
                 cache_dir: Path | None = None, log: Callable[[str], None] = print,
                 opener: Callable[..., Any] = urllib.request.urlopen):
        self.sources, self._log, self._open = sources, log, opener
        self._contacts = {sid: c for sid, c in (contacts or {}).items() if c}
        self._cache = cache_dir if cache_dir is not None else MOWCA_DIR / "cache" / "external"
        self._last: dict[str, float] = {}     # source -> when its last request started
        self._polite = threading.Lock()

    def source(self, sid: str) -> Source:
        src = self.sources.get(sid)
        if src is None:
            raise Refused(f"{sid!r} is not in external.toml")
        return src

    def url(self, sid: str, endpoint: str, **params: str) -> str:
        src = self.source(sid)
        template = src.endpoints.get(endpoint)
        if template is None:
            raise Refused(f"{sid}.{endpoint} is not in external.toml")
        missing = set(_PLACEHOLDER.findall(template)) - set(params)
        if missing:
            raise Refused(f"{sid}.{endpoint} needs {sorted(missing)}")
        url = _PLACEHOLDER.sub(
            lambda m: urllib.parse.quote(str(params[m.group(1)]), safe=":/"), template)
        parts = urllib.parse.urlsplit(url)
        schemes = ("https", "http") if src.plain_http else ("https",)
        if parts.scheme not in schemes or parts.hostname not in src.hosts:
            raise Refused(f"{url} is not https to one of {src.hosts}")
        return url

    def user_agent(self, sid: str) -> str:
        """Mowca's User-Agent; the contact only for the source it was given for."""
        contact = self._contacts.get(sid)
        return USER_AGENT.format(contact=f"; {contact}" if contact else "")

    def _cache_file(self, url: str) -> Path:
        return self._cache / (hashlib.sha256(url.encode()).hexdigest()[:24] + ".json")

    def get_json(self, sid: str, endpoint: str, fallback: bool = True,
                 **params: str) -> tuple[Any, float]:
        """(data, age in seconds: 0 when fresh). On failure the last good copy, if
        fallback and there is one — else Unavailable."""
        return self._get(sid, endpoint, params, "application/json", json.loads,
                         fallback=fallback, cache=True, polite=False)

    def get_text(self, sid: str, endpoint: str, fallback: bool = True, cache: bool = True,
                 polite: bool = True, **params: str) -> tuple[str, float]:
        """An RSS feed or a web page, as text. polite: wait out the source's
        min_interval_s (background work); False for what the person waits for."""
        return self._get(sid, endpoint, params,
                         "application/rss+xml, application/xml, text/html;q=0.9",
                         lambda raw: raw.decode("utf-8", errors="replace"),
                         fallback=fallback, cache=cache, polite=polite)

    def get_bytes(self, sid: str, endpoint: str, max_bytes: int = MAX_BYTES,
                  **params: str) -> bytes:
        """A file, as bytes — a dictionary download (japanese.py): never cached here,
        never a fallback; `max_bytes` for what is bigger than a page."""
        data, _ = self._get(sid, endpoint, params, "application/octet-stream, */*",
                            lambda raw: raw, fallback=False, cache=False, polite=True,
                            max_bytes=max_bytes)
        return data

    def _wait_turn(self, src: Source, polite: bool) -> None:
        with self._polite:
            now = time.monotonic()
            due = self._last.get(src.id, -1e9) + src.min_interval_s
            start = max(now, due) if polite else now
            self._last[src.id] = max(start, self._last.get(src.id, -1e9))
        if start > now:
            time.sleep(start - now)

    def post_json(self, sid: str, endpoint: str, body: dict, **params: str) -> Any:
        """A JSON request answered with JSON (a speech service: abair.ie), never cached —
        each answer is for its own text."""
        data, _age = self._get(sid, endpoint, params, "application/json", json.loads,
                               fallback=False, cache=False, polite=False,
                               body=json.dumps(body).encode())
        return data

    def post_form(self, sid: str, endpoint: str, form: dict, **params: str) -> str:
        """A form POST answered with a page (DuckDuckGo's HTML search: its GET answers
        with a bot check), never cached."""
        data, _age = self._get(sid, endpoint, params, "text/html",
                               lambda raw: raw.decode("utf-8", errors="replace"),
                               fallback=False, cache=False, polite=False,
                               body=urllib.parse.urlencode(form).encode(),
                               content_type="application/x-www-form-urlencoded")
        return data

    async def apost_json(self, sid: str, endpoint: str, body: dict, **params: str) -> Any:
        return await asyncio.to_thread(lambda: self.post_json(sid, endpoint, body, **params))

    def _get(self, sid: str, endpoint: str, params: dict, accept: str,
             parse: Callable[[bytes], Any], fallback: bool, cache: bool,
             polite: bool, body: bytes | None = None,
             content_type: str = "application/json",
             max_bytes: int = MAX_BYTES) -> tuple[Any, float]:
        src = self.source(sid)
        if not src.enabled:
            raise Unavailable(f"{src.title} is switched off in external.toml")
        url = self.url(sid, endpoint, **params)
        self._wait_turn(src, polite)
        started = time.monotonic()
        from mowca.activity import BOARD  # the strip's outside-LAN bar, live
        q = params.get("q")               # a search: its words ("what are you checking?")
        what = (f"a {src.title} for \"{str(q)[:80]}\"" if q
                else f"{src.title} ({endpoint.replace('_', ' ')})")
        if not src.lan:
            BOARD.begin("outside", what=what)
        try:
            headers = {"User-Agent": self.user_agent(sid), "Accept": accept}
            if body is not None:
                headers["Content-Type"] = content_type
            request = urllib.request.Request(url, data=body, headers=headers)
            with self._open(request, timeout=src.timeout_s) as response:
                raw = response.read(max_bytes)
            data = parse(raw)
            self._log(f"external: {sid}.{endpoint} 200 in "
                      f"{(time.monotonic() - started) * 1000:.0f} ms ({len(raw) // 1024} KB)"
                      + (" — on the LAN" if src.lan else ""))   # mowca.watch: not red
            if cache:
                try:
                    self._cache.mkdir(parents=True, exist_ok=True)
                    self._cache_file(url).write_text(json.dumps({"at": time.time(),
                                                                 "data": data}))
                except OSError:
                    pass
            return data, 0.0
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            self._log(f"external: {sid}.{endpoint} failed after "
                      f"{(time.monotonic() - started) * 1000:.0f} ms ({exc})"
                      + (" — on the LAN" if src.lan else ""))
            if fallback and cache:
                try:
                    cached = json.loads(self._cache_file(url).read_text())
                    return cached["data"], time.time() - float(cached["at"])
                except (OSError, ValueError, KeyError):
                    pass
            raise Unavailable(f"{src.title} is not reachable right now") from exc
        finally:
            if not src.lan:
                BOARD.end("outside", what=what)

    async def aget_json(self, sid: str, endpoint: str, fallback: bool = True,
                        **params: str) -> tuple[Any, float]:
        return await asyncio.to_thread(self.get_json, sid, endpoint, fallback, **params)

    async def aget_text(self, sid: str, endpoint: str, fallback: bool = True,
                        cache: bool = True, polite: bool = True,
                        **params: str) -> tuple[str, float]:
        return await asyncio.to_thread(lambda: self.get_text(sid, endpoint, fallback, cache,
                                                             polite, **params))


def open_external(cfg: dict, log: Callable[[str], None] = print) -> External | None:
    """[external] -> the client, or None when off or external.toml is broken."""
    if not cfg.get("enabled", False):
        return None
    path = sources_path(cfg)
    try:
        sources = load_sources(path)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        log(f"external: cannot load {path} ({exc}); no external sources")
        return None
    wiki = sources.get("wikipedia")
    if wiki is not None and wiki.enabled and not cfg.get("wikipedia_contact"):
        log("external: [external] wikipedia_contact is empty — Wikimedia asks API clients for "
            "contact details (an email or URL) in the User-Agent; please set it")
    return External(sources, {"wikipedia": cfg.get("wikipedia_contact", "")}, log=log)
