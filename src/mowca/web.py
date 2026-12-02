"""The web, for "think this through": the Spark searches and reads pages itself.

"Who's the president of Poland?" — the Spark, thinking, knew Duda's term had ended but
not who followed ("I don't have internet access"); Open WebUI on the same
Spark answers it, by giving the model two tools and letting it decide. So does Mowca now:

- `search_web(query)`: DuckDuckGo (`[sources.duckduckgo]` in external.toml) — its HTML
  page by POST, the lite page if that fails (a GET to the HTML page meets a bot check,
  and the lite page blocks after ~3 searches in a row): titles, links and
  snippets of the first results;
- `fetch_url(url)`: one page's main text, cut to PAGE_CHARS. Any public page (decided
  the allow-list is for APIs, not every page a search finds) — but never an
  address inside the LAN or the machine (the Spark picks the URLs; a redirect is
  checked again), only text and HTML, robots.txt respected, every fetch logged;
- `wikipedia(topic)` (encyclopedia.py): the house's own copy of Wikipedia
  on gpubox, else Wikipedia online — told to look there first for anything an
  encyclopedia covers (history, science, geography, people), and to search the web only
  for what it does not settle or what is newer.

The Spark decides when to search: anything that may have changed since it was trained
(who holds an office, results, prices, recent events) or that it does not know; not
what it knows for sure. At most WEB_STEPS tool calls, inside [deep] timeout_s. What it
found is kept for the longer "know more" answer. The queries are the Spark's own,
from the question — nothing private goes to the deep path's web tools.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import ipaddress
import json
import re
import socket
import time
import urllib.parse
import urllib.request
import urllib.robotparser
from collections.abc import Callable
from html.parser import HTMLParser

from mowca import llmstream

SOURCE = "duckduckgo"
RESULTS = 6                  # search results shown to the Spark
PAGE_CHARS = 3500            # of a page's text
WIKI_CHARS = 9000            # of a Wikipedia article: its lead and sections, headed
MAX_BYTES = 1_500_000        # read of a page at most
FETCH_TIMEOUT_S = 10.0
WEB_STEPS = 6                # tool calls per question
USER_AGENT = "Mowca/0.1 (home voice assistant; reads a page when asked)"
_TYPES = ("text/html", "text/plain", "application/xhtml+xml")


class WebError(Exception):
    pass


# --------------------------------------------------------------------- search ----

def parse_lite(body: str, count: int = RESULTS) -> list[dict]:
    """DuckDuckGo lite's results: [{title, link, snippet}]."""
    links = re.findall(r"<a[^>]*?(?:href=\"([^\"]+)\"[^>]*class=['\"]result-link['\"]|"
                       r"class=['\"]result-link['\"][^>]*href=\"([^\"]+)\")[^>]*>(.*?)</a>",
                       body, re.S)
    snippets = re.findall(r"class=['\"]result-snippet['\"][^>]*>(.*?)</td>", body, re.S)
    out = []
    for (h1, h2, title), snippet in zip(links, snippets, strict=False):
        href = h1 or h2
        m = re.search(r"uddg=([^&]+)", href)
        link = urllib.parse.unquote(m.group(1)) if m else html.unescape(href)
        if link.startswith("//"):
            link = "https:" + link
        out.append({"title": _clean(title), "link": link, "snippet": _clean(snippet)})
        if len(out) >= count:
            break
    return out


def _clean(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def parse_html(body: str, count: int = RESULTS) -> list[dict]:
    """DuckDuckGo's HTML page's results: [{title, link, snippet}]."""
    links = re.findall(r"<a[^>]*class=\"result__a\"[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>",
                       body, re.S)
    snippets = re.findall(r"<a[^>]*class=\"result__snippet\"[^>]*>(.*?)</a>", body, re.S)
    out = []
    for (href, title), snippet in zip(links, snippets, strict=False):
        m = re.search(r"uddg=([^&]+)", href)
        link = urllib.parse.unquote(m.group(1)) if m else html.unescape(href)
        if link.startswith("//"):
            link = "https:" + link
        if "duckduckgo.com/y.js" in link:            # an advert
            continue
        out.append({"title": _clean(title), "link": link, "snippet": _clean(snippet)})
        if len(out) >= count:
            break
    return out


def _blocked(body: str, marker: str) -> bool:
    return marker not in body and bool(re.search(r"anomaly|captcha|unusual traffic|"
                                                 r"bots? use", body, re.I))


RETRY_S = 3.0                # both pages blocked: once more after this long


def search(ext, query: str, count: int = RESULTS, retry: bool = True) -> list[dict]:
    """The HTML page by POST first; the lite page if it fails — the lite page blocked
    after ~3 searches in a row ("JakoJako"); both blocked: once more, a few
    seconds later (the block lifted within seconds)."""
    try:
        return _search(ext, query, count)
    except WebError:
        if not retry:
            raise
        time.sleep(RETRY_S)
        return _search(ext, query, count)


def _search(ext, query: str, count: int) -> list[dict]:
    tried = []
    try:
        body = ext.post_form(SOURCE, "html", {"q": query})
        if not _blocked(body, "result__a"):
            return parse_html(body, count)
        tried.append("html: a bot check")
    except Exception as exc:  # unreachable: the other page may answer
        tried.append(f"html: {exc}")
    body, _ = ext.get_text(SOURCE, "lite", fallback=False, cache=False, polite=False,
                           q=query)
    if _blocked(body, "result-link"):
        raise WebError("DuckDuckGo asked for a bot check (" + "; ".join([*tried, "lite"]) + ")")
    return parse_lite(body, count)


# ---------------------------------------------------------------------- fetch ----

def public(host: str) -> bool:
    """Every address the host resolves to is on the public Internet — never the LAN, the
    machine itself, or link-local (the Spark chooses the URLs)."""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    addresses = {info[4][0] for info in infos}
    for a in addresses:
        ip = ipaddress.ip_address(a.split("%")[0])
        if not ip.is_global or ip.is_multicast:
            return False
    return bool(addresses)


class _Checked(urllib.request.HTTPRedirectHandler):
    """A redirect is checked like the first URL: http(s), and a public host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urllib.parse.urlsplit(newurl)
        if u.scheme not in ("http", "https") or not u.hostname or not public(u.hostname):
            raise WebError(f"a redirect to {u.hostname or newurl} was refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_Checked)
_ROBOTS: dict[str, urllib.robotparser.RobotFileParser | None] = {}


def allowed(url: str) -> bool:
    """robots.txt says Mowca may read it (unreadable robots.txt: yes)."""
    u = urllib.parse.urlsplit(url)
    root = f"{u.scheme}://{u.netloc}"
    if root not in _ROBOTS:
        rp = urllib.robotparser.RobotFileParser()
        try:
            req = urllib.request.Request(root + "/robots.txt",
                                         headers={"User-Agent": USER_AGENT})
            with _OPENER.open(req, timeout=4) as r:
                rp.parse(r.read(200_000).decode("utf-8", "replace").splitlines())
            _ROBOTS[root] = rp
        except Exception:  # no robots.txt, or unreachable: no rules
            _ROBOTS[root] = None
    rp = _ROBOTS[root]
    return rp is None or rp.can_fetch("Mowca", url)


class _Text(HTMLParser):
    """A page's readable text: headings, paragraphs, list items — not scripts, menus,
    headers, footers or forms."""

    SKIP = frozenset({"script", "style", "noscript", "nav", "header", "footer", "aside",
                      "form", "svg", "button", "select", "template", "iframe"})
    BLOCK = frozenset({"p", "li", "h1", "h2", "h3", "h4", "td", "th", "blockquote", "pre",
                       "dd", "dt", "figcaption", "br", "div", "section", "article", "tr"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.title = ""
        self._in_title = False
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.skip:
            self.parts.append(data)


def page_text(markup: str, limit: int = PAGE_CHARS) -> tuple[str, str]:
    """(title, readable text) — lines of a few words dropped (menus, buttons)."""
    p = _Text()
    with contextlib.suppress(Exception):     # broken HTML: what was read so far
        p.feed(markup)
    lines = [" ".join(x.split()) for x in "".join(p.parts).split("\n")]
    text = "\n".join(x for x in lines if len(x) >= 40 or (x and x[-1:] in ".:?!"))
    return " ".join(p.title.split()), text[:limit]


def fetch(url: str, limit: int = PAGE_CHARS) -> dict:
    """One page: {title, url, text}; WebError when it can't or mustn't be read."""
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise WebError("only http and https pages")
    if not public(u.hostname):
        raise WebError(f"{u.hostname} is not a public address")
    if not allowed(url):
        raise WebError(f"{u.hostname}'s robots.txt does not allow it")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "text/html,text/plain;q=0.9"})
    from mowca.activity import BOARD  # the strip's outside-LAN bar

    what = f"reading a web page on {u.hostname}"
    BOARD.begin("outside", what=what)
    try:
        with _OPENER.open(req, timeout=FETCH_TIMEOUT_S) as r:
            kind = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if kind and kind not in _TYPES:
                raise WebError(f"not a page of text ({kind})")
            raw = r.read(MAX_BYTES)
            charset = r.headers.get_content_charset() or "utf-8"
    finally:
        BOARD.end("outside", what=what)
    markup = raw.decode(charset, errors="replace")
    if kind == "text/plain":
        return {"title": "", "url": url, "text": markup[:limit]}
    title, text = page_text(markup, limit)
    return {"title": title, "url": url, "text": text or "(no readable text on the page)"}


# ----------------------------------------------------------------- the Spark ----

ONLINE = "the Spark searching the web for its answer"   # the board's words for the red bar
TODAY = " Today is {today}; your own knowledge stops some time before that."
ENCYCLOPEDIA = (
    " You can look things up in Wikipedia (wikipedia: the house's own copy, else Wikipedia "
    "online — the article's lead). For anything an encyclopedia covers — history, science, "
    "nature, geography, people, places, the arts, how things work, what a term means — look "
    "there FIRST, before any web search, and answer from it; search the web only for what it "
    "does not settle or what is newer than it.")
ENCYCLOPEDIA_ONLY = (
    " You can look things up in Wikipedia (wikipedia: the house's own copy, else Wikipedia "
    "online — the article's lead). Use it for anything an encyclopedia covers — history, "
    "science, nature, geography, people, places, the arts, how things work, what a term "
    "means — and for what you are not sure of; at most {steps} calls. Answer from what you "
    "found; if it did not settle the question, say so plainly.")
RESEARCH = (
    " You can search the web (search_web) and read pages (fetch_url). Today is {today}; "
    "your own knowledge stops some time before that. Search for anything that may have "
    "changed since you were trained — who holds an office, results, prices, recent events, "
    "anything 'current' or 'latest' — and for what you don't know; not for what you know "
    "for sure and what cannot change. Search with a few plain words; read the one or two "
    "best pages when the snippets aren't enough; at most {steps} tool calls. Answer from "
    "what you found, never from a guess; if the web didn't settle it, say so plainly. "
    "Don't name sources or web sites unless asked.")


WEB_TOOLS = ("search_web", "fetch_url")       # the ones that light the red bar


def tools(ext, notes: list[str], log: Callable[[str], None] = print,
          encyclopedia=None, web: bool = True) -> list:
    """search_web and fetch_url for a Spark asker (the researcher, the investigator) —
    unless `web` is off; wikipedia with an encyclopedia desk; what they found is added
    to notes."""
    from mowca.tools import Tool

    def search_web(query: str) -> str:
        started = time.monotonic()
        try:
            results = search(ext, query)
        except Exception as exc:
            log(f"web: search {query!r} failed — {exc}")
            return json.dumps({"error": str(exc)})
        log(f"web: search {query!r} -> {len(results)} result(s) "
            f"({(time.monotonic() - started) * 1000:.0f} ms)")
        notes.append(f"search {query!r}: " + " | ".join(
            f"{r['title']} ({r['link']}): {r['snippet']}" for r in results))
        return json.dumps(results, ensure_ascii=False)

    def fetch_url(url: str) -> str:
        started = time.monotonic()
        try:
            page = fetch(url)
        except Exception as exc:
            log(f"web: fetch {url} refused or failed — {exc}")
            return json.dumps({"error": str(exc)})
        log(f"web: fetched {url} ({len(page['text'])} chars, "
            f"{(time.monotonic() - started) * 1000:.0f} ms)")
        notes.append(f"page {page['url']} ({page['title']}): {page['text'][:1500]}")
        return json.dumps(page, ensure_ascii=False)

    def wikipedia(topic: str, language: str = "en", section: str = "") -> str:
        from mowca import encyclopedia as enc

        started = time.monotonic()
        lang = language if language in enc.LANGS else "en"
        try:
            article, checked = encyclopedia.lookup(topic.strip(), lang)
        except Exception as exc:
            log(f"web: wikipedia {topic!r} failed — {exc}")
            return json.dumps({"error": str(exc)})
        if article is None:
            why = "Wikipedia is not reachable" if not checked else \
                f"no Wikipedia article on {topic!r} ({' and '.join(checked)} checked)"
            return json.dumps({"error": why})
        out = {"title": article.title, "source": article.where}
        if section:
            found = article.section(section)
            if found is None:
                return json.dumps({**out, "error": f"no section {section!r}",
                                   "sections": article.headings}, ensure_ascii=False)
            out["section"], text = found[0], found[1][:WIKI_CHARS]
        else:
            text = article.body(WIKI_CHARS)
            if article.choices:
                text += " It lists: " + "; ".join(article.items[:enc.MAX_ITEMS])
            out["sections"] = article.headings
        log(f"web: wikipedia {topic!r} -> \"{article.title}\" ({article.where}, "
            f"{len(text)} chars, {(time.monotonic() - started) * 1000:.0f} ms)")
        notes.append(f"Wikipedia \"{article.title}\" ({article.where}): {text[:1500]}")
        return json.dumps({**out, "text": text}, ensure_ascii=False)

    kit = []
    if web:
        kit += [Tool("search_web", "Search the public web. Returns titles, links and "
                     "snippets of the first results.",
                     {"query": {"type": "string", "description": "a few plain words"}},
                     ["query"], lambda query: asyncio.to_thread(search_web, query)),
                Tool("fetch_url", "Read one web page found by search_web: its title and "
                     "main text.", {"url": {"type": "string"}}, ["url"],
                     lambda url: asyncio.to_thread(fetch_url, url))]
    if encyclopedia is not None:
        kit.append(Tool("wikipedia", "Look a topic up in Wikipedia (the house's own copy, "
                        "else online): the article's lead and its sections, headed, up to a "
                        "page; a section's full text with section set. First choice for "
                        "anything an encyclopedia covers.",
                        {"topic": {"type": "string", "description": "the subject, as an "
                                                                    "article title would put it"},
                         "language": {"type": "string", "enum": ["en", "pl"],
                                      "description": "en unless the question is in Polish"},
                         "section": {"type": "string", "description": "one of the section "
                                                                      "names returned before"}},
                        ["topic"],
                        lambda topic, language="en", section="": asyncio.to_thread(
                            wikipedia, topic, language, section)))
    return kit


def researcher(cfg: dict, ext, language_name: str, steps: int = WEB_STEPS,
               log: Callable[[str], None] = print,
               clock: Callable[[], float] = time.time, encyclopedia=None,
               web: bool = True):
    """(ask, ask_full) for deep.DeepDesk: the Spark with search_web and fetch_url (`web`),
    and wikipedia (an encyclopedia desk) — either or both; the longer answer is given
    what the short one found."""
    from mowca import deep
    from mowca.tools import call, openai_specs

    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    found: dict[str, str] = {}             # the question's text -> what the web gave

    def system(full: bool) -> str:
        base = deep.SPARK_SYSTEM.format(language=language_name,
                                        length=deep.FULL_LENGTH if full else deep.SHORT_LENGTH)
        today = time.strftime("%A %-d %B %Y", time.localtime(clock()))
        if web:
            base += RESEARCH.format(today=today, steps=steps)
            if encyclopedia is not None:
                base += ENCYCLOPEDIA
        elif encyclopedia is not None:
            base += TODAY.format(today=today) + ENCYCLOPEDIA_ONLY.format(steps=steps)
        return base

    async def ask(messages: list[dict]) -> str:
        from mowca.activity import BOARD  # the strip's red outside-LAN bar

        deadline = time.monotonic() + cfg["timeout_s"]
        notes: list[str] = []
        online = False          # the red bar, from the first search to the answer: each
        # request alone lasts 0.3-0.9 s and only flashed it
        kit = tools(ext, notes, log, encyclopedia, web)
        chat = [{"role": "system", "content": system(False)}, *messages]
        body = {"model": cfg["model"], "max_tokens": 4096, "messages": chat,
                "tools": openai_specs(kit)}
        if not cfg.get("thinking", True):
            body["chat_template_kwargs"] = {"enable_thinking": False}
        by_name = {t.name: t for t in kit}
        used = 0
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 5:
                    raise TimeoutError
                if used >= steps:
                    body.pop("tools", None)
                    chat.append({"role": "user", "content": "[No more searching: answer now "
                                                            "with what you found.]"})
                message = await llmstream.chat(url, body, remaining)
                calls = message.get("tool_calls") or []
                if not calls or "tools" not in body:
                    text = message.get("content") or ""
                    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
                chat.append({"role": "assistant", "content": message.get("content") or "",
                             "tool_calls": calls})
                if not online and any(c.get("function", {}).get("name") in WEB_TOOLS
                                      for c in calls):
                    BOARD.begin("outside", what=ONLINE)   # the web: not the house's copy
                    online = True
                for c in calls:
                    used += 1
                    fn = c.get("function", {})
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except ValueError:
                        args = {}
                    tool = by_name.get(fn.get("name"))
                    result = (await call(tool, args)) if tool else {"error": "no such tool"}
                    chat.append({"role": "tool", "tool_call_id": c.get("id", ""),
                                 "content": json.dumps(result, ensure_ascii=False)})
        finally:
            if online:
                BOARD.end("outside", what=ONLINE)
            if messages:
                from mowca import provenance
                provenance.research(messages[-1]["content"], notes)   # for its record
            if notes and messages:
                found[messages[-1]["content"]] = "\n".join(notes)[:8000]
                while len(found) > 8:
                    found.pop(next(iter(found)))

    async def ask_full(messages: list[dict]) -> str:
        """The longer answer: the Spark without tools, given what the short one found."""
        key = messages[-3]["content"] if len(messages) >= 3 else ""
        web = found.get(key, "")
        extra = ([{"role": "user", "content": "[What your searches found, for the longer "
                   "answer:\n" + web + "]"}] if web else [])
        body = {"model": cfg["model"], "max_tokens": 4096,
                "messages": [{"role": "system", "content": system(True)}, *messages[:-1],
                             *extra, messages[-1]],
                "chat_template_kwargs": {"enable_thinking": False}}
        message = await llmstream.chat(url, body, cfg["timeout_s"])
        return re.sub(r"<think>.*?</think>", "", message.get("content") or "", flags=re.S)

    return ask, ask_full
