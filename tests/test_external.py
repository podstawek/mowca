"""The curated way out of the LAN (mowca/external.py, external.toml)."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from mowca import external

TOML = """
[sources.wiki]
title = "English Wikipedia"
hosts = ["en.wikipedia.org"]
timeout_s = 2.0
[sources.wiki.endpoints]
lead = "https://en.wikipedia.org/w/api.php?titles={title}"
[sources.off]
title = "Off"
hosts = ["example.org"]
enabled = false
[sources.off.endpoints]
x = "https://example.org/x"
"""


class Opener:
    def __init__(self, payload=None, fail=False):
        self.payload, self.fail, self.requests = payload or {"ok": 1}, fail, []

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        if self.fail:
            raise urllib.error.URLError("no route to host")
        return io.BytesIO(json.dumps(self.payload).encode())


def client(tmp_path, opener, contact="me@example.com"):
    path = tmp_path / "external.toml"
    path.write_text(TOML)
    return external.External(external.load_sources(path), {"wiki": contact},
                             cache_dir=tmp_path / "c", log=lambda m: None, opener=opener)


def test_shipped_allow_list_is_https_to_its_own_hosts():
    sources = external.load_sources(external.REPO / "external.toml")
    assert "wikipedia" in sources
    for s in sources.values():
        schemes = ("https://", "http://") if s.plain_http else ("https://",)
        assert s.hosts and all(u.startswith(schemes) for u in s.endpoints.values())
    # plain http only where said why: the house's own copy of Wikipedia (kiwix-serve on
    # gpubox, inside the LAN) and Met Éireann's point forecast (its https is a 404)
    assert [s.id for s in sources.values() if s.plain_http] == ["kiwix", "metpoint"]
    assert [s.id for s in sources.values() if s.lan] == ["kiwix"]


def test_plain_http_only_when_the_source_says_so(tmp_path):
    path = tmp_path / "x.toml"
    path.write_text('[sources.a]\nhosts = ["h.ie"]\n[sources.a.endpoints]\ne = "http://h.ie/x"\n')
    with pytest.raises(external.Refused):
        external.load_sources(path)
    path.write_text('[sources.a]\nhosts = ["h.ie"]\nplain_http = true\n'
                    '[sources.a.endpoints]\ne = "http://h.ie/x?lat={lat}"\n')
    c = external.External(external.load_sources(path), log=lambda m: None)
    assert c.url("a", "e", lat="52.14") == "http://h.ie/x?lat=52.14"


def test_url_is_built_from_the_template_and_encoded(tmp_path):
    c = client(tmp_path, Opener())
    assert c.url("wiki", "lead", title="2026 Bangkok floods") == \
        "https://en.wikipedia.org/w/api.php?titles=2026%20Bangkok%20floods"
    # a value cannot smuggle in another host or query
    assert "evil" not in c.url("wiki", "lead", title="x&host=evil.com").split("?")[0]


def test_anything_off_the_list_is_refused(tmp_path):
    c = client(tmp_path, Opener())
    with pytest.raises(external.Refused):
        c.url("nowhere", "lead")
    with pytest.raises(external.Refused):
        c.url("wiki", "not_an_endpoint")
    with pytest.raises(external.Refused):
        c.url("wiki", "lead")                                  # missing {title}
    bad = tmp_path / "bad.toml"
    bad.write_text('[sources.b]\nhosts = ["a.org"]\n[sources.b.endpoints]\n'
                   'x = "http://a.org/plain-http"\n')
    with pytest.raises(external.Refused):
        external.load_sources(bad)
    bad.write_text('[sources.b]\nhosts = ["a.org"]\n[sources.b.endpoints]\n'
                   'x = "https://other.org/"\n')
    with pytest.raises(external.Refused):
        external.load_sources(bad)


def test_user_agent_carries_the_contact_and_the_timeout_applies(tmp_path):
    opener = Opener()
    data, age = client(tmp_path, opener).get_json("wiki", "lead", title="X")
    request, timeout = opener.requests[0]
    assert data == {"ok": 1} and age == 0.0 and timeout == 2.0
    assert request.get_header("User-agent") == \
        "Mowca/0.1 (home voice assistant; me@example.com)"


def test_the_contact_goes_only_to_the_source_it_is_for():
    ext = external.External({}, {"wikipedia": "me@example.com"})
    assert ext.user_agent("wikipedia").endswith("; me@example.com)")
    assert ext.user_agent("weather") == "Mowca/0.1 (home voice assistant)"
    assert ext.user_agent("some_other_news") == "Mowca/0.1 (home voice assistant)"


def test_offline_falls_back_to_the_last_good_copy_or_says_unavailable(tmp_path):
    good = client(tmp_path, Opener({"v": 1}))
    good.get_json("wiki", "lead", title="X")
    offline = client(tmp_path, Opener(fail=True))
    data, age = offline.get_json("wiki", "lead", title="X")
    assert data == {"v": 1} and age >= 0
    with pytest.raises(external.Unavailable):
        offline.get_json("wiki", "lead", title="never fetched")
    with pytest.raises(external.Unavailable):
        offline.get_json("wiki", "lead", fallback=False, title="X")


def test_a_disabled_source_is_never_contacted(tmp_path):
    opener = Opener()
    with pytest.raises(external.Unavailable):
        client(tmp_path, opener).get_json("off", "x")
    assert opener.requests == []


def test_open_external_is_off_by_default():
    assert external.open_external({}) is None
    assert external.open_external({"enabled": False}) is None


def test_post_sends_the_body_as_json_and_keeps_nothing(tmp_path):
    opener = Opener({"audioContent": "UklGRg=="})
    ext = client(tmp_path, opener)
    assert ext.post_json("wiki", "lead", {"text": "Dia duit"}, title="X") == \
        {"audioContent": "UklGRg=="}
    request, _ = opener.requests[0]
    assert request.get_method() == "POST" and json.loads(request.data) == {"text": "Dia duit"}
    assert request.get_header("Content-type") == "application/json"
    opener.fail = True                                    # no last good copy to fall back on
    with pytest.raises(external.Unavailable):
        ext.post_json("wiki", "lead", {"text": "Dia duit"}, title="X")


def test_shipped_abair_source_is_https_to_abair_only():
    src = external.load_sources(external.REPO / "external.toml")["abair"]
    assert list(src.hosts) == ["api.abair.ie"] and src.endpoints["synthesis"].startswith("https://")
