"""The web for "think this through" (mowca/web.py): search, read a page, never the LAN —
"Who's the president of Poland?" answered from the web."""

from __future__ import annotations

import asyncio
import json

import pytest

from mowca import web

LITE = """<table><tr><td><a rel="nofollow" href="https://en.wikipedia.org/wiki/Karol_Nawrocki"
class='result-link'>Karol Nawrocki - Wikipedia</a></td></tr>
<tr><td class='result-snippet'>Nawrocki has been <b>President of Poland</b> since 6 August
2025.</td></tr>
<tr><td><a rel="nofollow"
href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.president.pl%2F&amp;rut=x"
class='result-link'>President.pl</a></td></tr>
<tr><td class='result-snippet'>The official website.</td></tr></table>"""


def test_search_results_are_parsed():
    results = web.parse_lite(LITE)
    assert results[0] == {"title": "Karol Nawrocki - Wikipedia",
                          "link": "https://en.wikipedia.org/wiki/Karol_Nawrocki",
                          "snippet": "Nawrocki has been President of Poland since 6 August 2025."}
    assert results[1]["link"] == "https://www.president.pl/"      # the redirect unwrapped


def test_a_bot_check_is_an_error():
    class Ext:
        def get_text(self, *a, **k):
            return "<html>unusual traffic — anomaly</html>", 0.0

    with pytest.raises(web.WebError):
        web.search(Ext(), "president of Poland", retry=False)


@pytest.mark.parametrize("host,ok", [
    ("192.168.1.10", False), ("127.0.0.1", False), ("localhost", False), ("10.0.0.1", False),
    ("169.254.1.1", False), ("::1", False), ("8.8.8.8", True),
])
def test_only_public_addresses(host, ok):
    assert web.public(host) == ok


def test_never_the_lan():
    for url in ("http://192.168.1.10:8000/v1/models", "file:///etc/passwd",
                "ftp://example.com/x", "http://localhost/"):
        with pytest.raises(web.WebError):
            web.fetch(url)


def test_page_text_keeps_the_reading_drops_the_furniture():
    title, text = web.page_text(
        "<html><head><title>Karol Nawrocki</title><script>var x = 1;</script></head><body>"
        "<nav>Home | About | Contact</nav><p>Karol Nawrocki is a Polish historian and "
        "politician who has been President of Poland since 2025.</p><footer>© 2026 all "
        "rights reserved and more words here</footer></body></html>")
    assert title == "Karol Nawrocki"
    assert "President of Poland since 2025." in text
    assert "var x" not in text and "Contact" not in text and "rights reserved" not in text


def test_the_spark_searches_then_answers_and_the_long_answer_gets_the_findings(monkeypatch):
    replies = [
        {"tool_calls": [{"id": "1", "function": {"name": "search_web", "arguments":
                                                 json.dumps({"query": "president of Poland"})}}]},
        {"content": "Karol Nawrocki is the president of Poland."},
        {"content": "The longer answer."},
    ]
    bodies = []

    def fake_post(req, timeout=None):
        bodies.append(json.loads(req.data))
        reply = replies.pop(0)

        class R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"choices": [{"message": reply}]}).encode()

        return R()

    monkeypatch.setattr(web.urllib.request, "urlopen", fake_post)
    monkeypatch.setattr(web, "search", lambda ext, q, count=web.RESULTS: [
        {"title": "Karol Nawrocki", "link": "https://x", "snippet": "President since 2025"}])
    logs = []
    ask, ask_full = web.researcher({"base_url": "http://spark", "model": "m",
                                    "timeout_s": 60}, None, "English", log=logs.append)
    q = [{"role": "user", "content": "[17:29] Who's the president of Poland?"}]
    assert asyncio.run(ask(q)) == "Karol Nawrocki is the president of Poland."
    assert "search_web" in json.dumps(bodies[0]["tools"]) and "fetch_url" in json.dumps(
        bodies[0]["tools"])
    assert "Today is" in bodies[0]["messages"][0]["content"]
    assert any("web: search 'president of Poland'" in m for m in logs)
    from mowca.activity import BOARD

    assert BOARD._active["outside"] == 0               # lit while it searched, off after
    full = asyncio.run(ask_full([*q, {"role": "assistant", "content": "Nawrocki."},
                                 {"role": "user", "content": "the thorough version"}]))
    assert full == "The longer answer."
    assert "President since 2025" in json.dumps(bodies[-1]["messages"])   # the findings


def test_its_own_question_names_the_job():
    """"Think this through: why is the sky blue?" was labelled with the question before."""
    from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: F401

    from mowca import deep

    started = []

    class Desk:
        def pending(self):
            return []

        def start(self, question, messages, **kw):
            started.append(question)

            class Job:
                id = 1
            return Job()

    inj = deep.DeepInjector(Desk())
    msgs = [{"role": "user", "content": "[17:00] Who won the Champions League?"},
            {"role": "assistant", "content": "I'll think it through."},
            {"role": "user", "content": "[17:05] Think this through: why is the sky blue?"}]
    asyncio.run(inj.note(msgs[-1]["content"], msgs))
    msgs2 = [*msgs, {"role": "assistant", "content": "Sure."},
             {"role": "user", "content": "[17:06] Can you think this through, please?"}]
    asyncio.run(inj.note(msgs2[-1]["content"], msgs2))
    assert "sky blue" in started[0]
    assert "sky blue" in started[1]                        # bare: the question before it


HTML = """<div class="result"><a rel="nofollow" class="result__a"
href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fen.wikipedia.org%2Fwiki%2FJakoJako&amp;rut=x">
<b>JakoJako</b> - Wikipedia</a><a class="result__snippet" href="x">German electronic music
producer and modular synthesist.</a></div>
<div class="result"><a class="result__a" href="https://duckduckgo.com/y.js?ad=1">Ad</a>
<a class="result__snippet" href="x">an advert</a></div>"""


def test_html_results_are_parsed_and_adverts_dropped():
    assert web.parse_html(HTML) == [{"title": "JakoJako - Wikipedia",
                                     "link": "https://en.wikipedia.org/wiki/JakoJako",
                                     "snippet": "German electronic music producer and modular "
                                                "synthesist."}]


def test_the_html_page_first_the_lite_page_when_it_fails():
    """The lite page blocked after ~3 searches in a row ("JakoJako")."""
    class Ext:
        def __init__(self, html_body):
            self.html_body, self.lite_asked = html_body, 0

        def post_form(self, *a, **k):
            return self.html_body

        def get_text(self, *a, **k):
            self.lite_asked += 1
            return LITE, 0.0

    ok = Ext(HTML)
    assert web.search(ok, "JakoJako")[0]["link"] == "https://en.wikipedia.org/wiki/JakoJako"
    assert ok.lite_asked == 0
    blocked = Ext("<html>If this persists, our bots use anomaly detection</html>")
    assert web.search(blocked, "president of Poland")[0]["title"] == "Karol Nawrocki - Wikipedia"
    assert blocked.lite_asked == 1
