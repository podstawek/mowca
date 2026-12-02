"""Exploring the machines (mowca/explore.py) — through the real mowca-exec policy,
run in-process instead of over SSH."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from mowca import deep, explore, house, llmstream

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("mowca_exec",
                                               REPO / "deploy" / "hosts" / "mowca_exec.py")
mx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mx)

TOP = """\
    PID USER      PR  NI    VIRT    RES    SHR S  %CPU  %MEM     TIME+ COMMAND
   1316 alex      20   0 6051248 530592 132704 S  10.0   6.4  23:32.38 claude
      1 root      20   0   25680  15552  10416 S   0.0   0.2   0:02.02 systemd
--
    PID USER      PR  NI    VIRT    RES    SHR S  %CPU  %MEM     TIME+ COMMAND
   2211 alex      20   0 6051248 530592 132704 R  97.5   6.4  23:32.39 llama-server
   1316 alex      20   0 6051248 530592 132704 S   2.0   6.4  23:32.39 claude
"""
PS = """\
    PID USER       RSS COMMAND
   2211 alex     9830400 llama-server
   1316 alex     530592 claude
"""
MAC_TOP = """\
Processes: 612 total
PID    COMMAND          %CPU MEM
0      kernel_task      12.1 13M
PID    COMMAND          %CPU MEM
412    Final Cut Pro    88.4 2310M
0      kernel_task      9.7  13M
"""


@pytest.fixture
def tree(tmp_path):
    data = tmp_path / "bigpool"
    for sub in ("books/poems", "Photos/2024", "LightroomLibraries", "private/x"):
        (data / sub).mkdir(parents=True)
    (data / "books" / "poems" / "a.txt").write_bytes(b"x" * 300_000)
    (data / "Photos" / "2024" / "b.jpg").write_bytes(b"x" * 900_000)
    cfg = {"read": [str(data)], "deny": [], "index": [str(data)],
           "index_dir": str(tmp_path / "index"), "index_depth": 3, "timeout_s": 5,
           "long_timeout_s": 5, "log": str(tmp_path / "log")}
    os.chmod(data / "private", 0)
    try:
        mx.reindex(cfg)
    finally:
        os.chmod(data / "private", 0o755)
    return data, cfg



class _Desk(SimpleNamespace):
    """A desk of given jobs, with DeepDesk's own check of what is running."""
    running_within = deep.DeepDesk.running_within

def policy_runner(cfg, delay=0.0, seen=None):
    """house.run_restricted, but mowca-exec runs here, not over SSH."""
    async def run(host, command, timeout):
        if seen is not None:
            seen.append(command)
        if delay and command.startswith("du "):
            await asyncio.sleep(delay)
        if command == "mowca-info":
            return 0, json.dumps(mx.info(cfg)), ""
        try:
            stages = mx.check(command, cfg)
        except mx.Refused as exc:
            return house.REFUSED, "", f"mowca-exec: refused: {exc}\n"
        code, out, err = await asyncio.to_thread(mx.run, stages, timeout, "/")
        return code, out.decode(), err.decode()
    return run


def explorer(cfg, **kw) -> explore.Explorer:
    hosts = {"pi": house.Host("pi", "Mowca's Pi"),
             "bb": house.Host("bb", "gpubox", ssh="bb", account="mowca"),
             "mac": house.Host("mac", "macbox", ssh="mac")}
    store = house.HouseStore(hosts, [], None)
    return explore.Explorer(store, log=lambda m: None, runner=policy_runner(cfg, **kw))


def run(coro):
    return asyncio.run(coro)


def test_a_machine_is_ready_once_its_account_answers(tree):
    _data, cfg = tree
    ex = explorer(cfg)
    run(ex.probe())
    assert ex.ready() == ["bb"] and ex.hosts["bb"].exec_ready
    assert "gpubox" in ex.describe() and "mac: macbox — not available" in ex.describe()


def test_folder_size_by_name_from_the_index(tree):
    data, cfg = tree
    ex = explorer(cfg)
    books = run(ex.folder_size("books"))
    assert books.startswith(f"{data}/books on bb: ") and "as of today" in books
    assert run(ex.folder_size("lightroom libraries")).startswith(f"{data}/LightroomLibraries")
    assert run(ex.folder_size("the photo folder", host="bb")).startswith(f"{data}/Photos on")
    assert "private — Mowca's account cannot look inside" in run(ex.folder_size("private"))


def test_unknown_folders_list_what_there_is(tree):
    _data, cfg = tree
    answer = run(explorer(cfg).folder_size("music"))
    assert "no folder called 'music'" in answer and "books" in answer and "Photos" in answer


def test_a_path_is_measured_live_and_outside_paths_are_refused(tree, tmp_path):
    data, cfg = tree
    (data / "new").mkdir()
    ex = explorer(cfg)
    assert "measured now" in run(ex.folder_size(str(data / "new")))
    assert "outside the folders" in run(ex.folder_size(str(tmp_path)))


def test_a_slow_measurement_is_told_later(tree, monkeypatch):
    data, cfg = tree
    monkeypatch.setattr(explore, "QUICK_BUDGET_S", 0.05)
    ex = explorer(cfg, delay=0.3)
    started = []

    class Desk:
        def start(self, question, messages, ask=None, by=""):
            started.append((question, by, ask))
            return object()

    ex.desk = Desk()

    (data / "new_since_the_index").mkdir()                       # not in the index: du

    async def scenario():
        now = await ex.folder_size(str(data / "new_since_the_index"))
        answer = await started[0][2]([])
        return now, answer

    now, later = run(scenario())
    assert "takes a while" in now and started[0][1] == "the measurement"
    assert later.startswith(f"{data}/new_since_the_index on bb: ") and "measured now" in later


def test_processes_now_not_since_boot():
    assert explore.parse_processes(TOP, False, "cpu") == [
        "llama-server (pid 2211, alex) 97.5% CPU, 6.4% memory",
        "claude (pid 1316, alex) 2.0% CPU, 6.4% memory"]           # the second sample
    assert explore.parse_processes(PS, False, "memory")[0] == \
        "llama-server (pid 2211, alex) 9.4 GB"
    assert explore.parse_processes(MAC_TOP, True, "cpu")[0] == \
        "Final Cut Pro (pid 412) 88.4% CPU, 2310M"


def test_top_processes_goes_through_the_policy(tree):
    _data, cfg = tree
    seen = []
    ex = explorer(cfg, seen=seen)
    answer = run(ex.top_processes("bb", "cpu", 3))
    assert answer.startswith(("bb, busiest by cpu (over one second, now): ",
                              "bb: nothing is busy right now"))      # a real top, here
    assert any(c.startswith("top -b -n 2") for c in seen)


def test_pings_slowest_first(tree, monkeypatch):
    _data, cfg = tree

    async def pinger(addresses, count=3):
        return {a: ({"avg": float(a.split(".")[-1]), "loss": 0.0} if a != "192.168.1.20"
                    else None) for a in addresses}

    async def address(alias):
        return {"bb": "192.168.1.10", "mac": "192.168.1.20"}.get(alias)

    monkeypatch.setattr(explore, "ssh_address", address)
    ex = explorer(cfg)
    ex._ping = pinger
    async def mine():
        return {"127.0.0.1", "192.168.1.43"}

    monkeypatch.setattr(explore, "local_addresses", mine)
    answer = run(ex.ping_hosts("house"))
    assert answer == ("pings from Mowca's Pi (Wi-Fi), slowest first: bb (192.168.1.10) 10.0 ms. "
                      "Not answering: mac (192.168.1.20). " + explore.ADDRESS_HINT)
    # the addresses, lowest first — the real ones, never invented
    assert run(ex.addresses()) == ("addresses, lowest first: bb (192.168.1.10); "
                                   "mac (192.168.1.20); pi (192.168.1.43). "
                                   + explore.ADDRESS_HINT)
    assert run(ex.addresses(host="bb")).startswith("bb 192.168.1.10.")
    ex.store._host_words["bb"] = house._words_re(["gpubox"])
    assert "bb 192.168.1.10" in inject(ex, "What's the IP address of gpubox?")
    assert "bb 192.168.1.10" in inject(ex, "What's the IP of gpubox?")


def test_the_investigator_runs_commands_then_answers(tree, monkeypatch):
    data, cfg = tree
    ex = explorer(cfg)
    run(ex.probe())
    replies = [
        {"content": "", "tool_calls": [{"id": "1", "function": {
            "name": "run_command", "arguments": json.dumps(
                {"host": "bb", "command": f"du -sk {data}/books"})}}]},
        {"content": "", "tool_calls": [{"id": "2", "function": {
            "name": "run_command", "arguments": json.dumps(
                {"host": "bb", "command": "rm -rf /"})}}]},
        {"content": "<think>ok</think>The books folder takes about 300 KB."},
    ]
    sent = []

    class Response:
        def __init__(self, message):
            self.message = message

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": self.message}]}).encode()

    def urlopen(request, timeout):
        sent.append(json.loads(request.data))
        return Response(replies[len(sent) - 1])

    monkeypatch.setattr(llmstream.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(explore.json, "load", lambda r: json.loads(r.read()))
    ask = explore.investigator({"base_url": "http://spark/v1", "model": "q", "timeout_s": 60},
                               ex, "English", max_steps=5, log=lambda m: None)
    answer = run(ask([{"role": "user", "content": "How big is the books folder?"}]))
    assert answer == "The books folder takes about 300 KB."
    assert "run_command" in {t["function"]["name"] for t in sent[0]["tools"]}
    results = [m["content"] for m in sent[-1]["messages"] if m["role"] == "tool"]
    assert "exit 0" in results[0] and "books" in results[0]
    assert "refused: rm is not one of the allowed programs" in results[1]
    assert "gpubox" in sent[0]["messages"][0]["content"]         # the machines described


def test_the_investigator_stops_calling_tools_at_the_limit(tree, monkeypatch):
    _data, cfg = tree
    ex = explorer(cfg)
    run(ex.probe())
    call = {"content": "", "tool_calls": [{"id": "1", "function": {
        "name": "run_command", "arguments": json.dumps({"host": "bb", "command": "uptime"})}}]}
    sent = []

    def post_json(body):
        sent.append(body)
        return call if "tools" in body else {"content": "Done."}

    class Response:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(llmstream.urllib.request, "urlopen",
                        lambda request, timeout: Response(json.loads(request.data)))
    monkeypatch.setattr(explore.json, "load",
                        lambda r: {"choices": [{"message": post_json(r.body)}]})
    ask = explore.investigator({"base_url": "http://spark/v1", "model": "q", "timeout_s": 60},
                               ex, "English", max_steps=2, log=lambda m: None)
    assert run(ask([{"role": "user", "content": "?"}])) == "Done."
    assert "tools" not in sent[-1] and len(sent) == 3



def test_the_investigator_searches_the_web_for_what_the_machines_cant_tell(tree, monkeypatch):
    """"Is ElevenLabs a model I can run on the server?" — the investigator without the
    web said it had no internet access."""
    from mowca import web

    _data, cfg = tree
    ex = explorer(cfg)
    run(ex.probe())
    replies = [{"content": "", "tool_calls": [{"id": "1", "function": {
                   "name": "search_web", "arguments": json.dumps(
                       {"query": "ElevenLabs self-hosted"})}}]},
               {"content": "ElevenLabs runs only in its own cloud."}]
    sent = []

    class Response:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def post_json(body):
        sent.append(body)
        return replies[len(sent) - 1]

    monkeypatch.setattr(llmstream.urllib.request, "urlopen",
                        lambda request, timeout: Response(json.loads(request.data)))
    monkeypatch.setattr(explore.json, "load",
                        lambda r: {"choices": [{"message": post_json(r.body)}]})
    monkeypatch.setattr(web, "search", lambda ext, q: [
        {"title": "ElevenLabs API", "link": "https://elevenlabs.io", "snippet": "cloud"}])
    ask = explore.investigator({"base_url": "http://spark/v1", "model": "q", "timeout_s": 60},
                               ex, "English", max_steps=2, log=lambda m: None,
                               ext=object(), web_steps=3)
    answer = run(ask([{"role": "user", "content": "Can I run ElevenLabs on the server?"}]))
    assert answer == "ElevenLabs runs only in its own cloud."
    names = {t["function"]["name"] for t in sent[0]["tools"]}
    assert {"run_command", "search_web", "fetch_url"} <= names
    system = sent[0]["messages"][0]["content"]
    assert "search the web" in system and "no Internet" not in system
    assert "ElevenLabs API" in next(m["content"] for m in sent[1]["messages"]
                                    if m["role"] == "tool")
    without = explore.investigator({"base_url": "http://spark/v1", "model": "q",
                                    "timeout_s": 60}, ex, "English", log=lambda m: None)
    sent.clear()
    replies[:] = [{"content": "Not about the machines."}]
    run(without([{"role": "user", "content": "?"}]))
    assert "no Internet" in sent[0]["messages"][0]["content"]
    assert "search_web" not in {t["function"]["name"] for t in sent[0]["tools"]}


STAMP = "[Wednesday 30 September 2026, 18:30 IST (UTC+01:00)] "


def inject(ex, text, start=None):
    from pipecat.frames.frames import LLMContextFrame
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.tests.utils import run_test

    context = LLMContext(messages=[{"role": "user", "content": STAMP + text}])
    asyncio.run(run_test(explore.ExploreInjector(ex, start),
                         frames_to_send=[LLMContextFrame(context=context)]))
    return context.get_messages()[-1]["content"][len(STAMP + text):].strip()


def test_rules_route_the_clear_cases(tree, monkeypatch):
    _data, cfg = tree
    ex = explorer(cfg)
    ex.store._host_words["bb"] = house._words_re(["gpubox"])
    started = []

    async def processes(host, by="cpu", count=5):
        return f"{host} by {by}: llama-server 97% CPU"

    async def pings(scope="house"):
        return f"pings ({scope}): gpubox 4.0 ms"

    monkeypatch.setattr(ex, "top_processes", processes)
    monkeypatch.setattr(ex, "ping_hosts", pings)
    assert "llama-server" in inject(ex, "What's the busiest process on gpubox?")
    assert "by memory" in inject(ex, "Which process uses the most memory on gpubox?")
    assert "(lan)" in inject(ex, "Which device on my network has the longest ping?")
    assert "(house)" in inject(ex, "Which machine has the worst ping?")
    note = inject(ex, "Can you find out which folder on gpubox grew this week?",
                  start=lambda q: started.append(q) or object())
    assert note.startswith("[Mowca sent this to its investigator")
    assert started == ["Can you find out which folder on gpubox grew this week?"]
    sizes = []

    async def folder_size(folder, host=None, wait=False):
        sizes.append(folder)
        return f"{folder}: 20 GB"

    monkeypatch.setattr(ex, "folder_size", folder_size)
    ex.info["bb"] = {"read": ["/home/pi/bigpool"]}
    assert "lightroom libraries: 20 GB" in inject(
        ex, "How much space do the Lightroom libraries take on bigpool?")
    assert "books: 20 GB" in inject(ex, "How big is the books folder on gpubox?")
    assert inject(ex, "How much space is left on gpubox?") == ""   # the disk readings
    assert sizes == ["lightroom libraries", "books"]
    ex.store.hosts["pi"] = house.Host("pi", "Mowca's Pi")
    assert "pi by cpu" in inject(ex, "What's your most intense process right now?")
    del ex.store.hosts["pi"]
    assert inject(ex, "What's the busiest process?") == ""       # no machine named: the LLM asks
    assert inject(ex, "Find out how my battery is doing", start=started.append) == ""


def kept(ex, question, reply, called=False):
    from pipecat.frames.frames import (
        FunctionCallFromLLM,
        FunctionCallsStartedFrame,
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.tests.utils import run_test

    started = []
    context = LLMContext(messages=[{"role": "user", "content": STAMP + question}])
    frames = [LLMFullResponseStartFrame()]
    if called:
        frames.append(FunctionCallsStartedFrame(function_calls=[FunctionCallFromLLM(
            function_name="investigate", tool_call_id="1", arguments={}, context=None)]))
    frames += [LLMTextFrame(reply), LLMFullResponseEndFrame()]
    keeper = explore.PromiseKeeper(context, lambda q: started.append(q) or object(), ex)
    asyncio.run(run_test(keeper, frames_to_send=frames))
    return started


def test_a_promise_to_look_into_it_is_kept(tree):
    _data, cfg = tree
    ex = explorer(cfg)
    q = "Which files in the books folder on bigpool are the biggest?"
    assert kept(ex, q, "I'll look into which files are the biggest.") == [q]
    assert kept(ex, q, "I'll look into it.", called=True) == []          # the tool did it
    assert kept(ex, q, "The biggest is a.txt.") == []                    # no promise
    assert kept(ex, "Tell me a joke", "I'll look into a good one!") == []  # not the machines
    ex.store.facts.append(house.Fact("bb.pool", "bb", "true", "zpool", words=("bigpool",)))
    ex.store._fact_words["bb.pool"] = house._words_re(["bigpool"])
    assert kept(ex, "What's been filling up bigpool lately?",
                "Let me check what's using space on it.") == \
        ["What's been filling up bigpool lately?"]
    assert kept(ex, q + "\n" + explore.ACK_NOTE, "I'll look into it.") == []  # sent already
    # the correction's own opener is not a promise ("is that correct?" about an Irish
    # phrase went to the investigator)
    assert kept(ex, q, "Hold on, let me check that again. The biggest is a.txt.") == []
    assert kept(ex, q, "Hold on — let me check that again. I'll look into it.") == [q]
    # "I'll check your LAN — one moment" named no machine word, and "I'll" came with a
    # curly apostrophe
    lan = "Can you check my LAN if everything is healthy?"
    assert kept(ex, lan, "I\u2019ll check your LAN — one moment.") == [lan]
    assert kept(ex, lan, "I'm checking the network now.") == [lan]
    # "Yes, but what is it?" while an investigation of "what's gpubox?" ran: a second
    # one on the same thing, and the answer told twice
    ex.desk = _Desk(pending=lambda: [SimpleNamespace(
        by="the investigator on the Spark", asked_at=ex._clock() - 5)], _clock=ex._clock)
    assert kept(ex, lan, "I'm checking the network now.") == []


def test_a_promise_after_yes_uses_the_question_before(tree):
    from pipecat.frames.frames import (
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.tests.utils import run_test

    _data, cfg = tree
    ex = explorer(cfg)
    ex.store._host_words["bb"] = house._words_re(["gpubox"])
    started = []
    context = LLMContext(messages=[
        {"role": "user", "content": STAMP + "What's filling up gpubox lately?"},
        {"role": "assistant", "content": "It's 62% full."},
        {"role": "user", "content": STAMP + "Yes please"}])
    keeper = explore.PromiseKeeper(context, lambda q: started.append(q) or object(), ex)
    asyncio.run(run_test(keeper, frames_to_send=[
        LLMFullResponseStartFrame(), LLMTextFrame("I'll look into it."),
        LLMFullResponseEndFrame()]))
    assert started == ["What's filling up gpubox lately?"]


def test_which_files_goes_to_the_investigator(tree):
    _data, cfg = tree
    started = []
    note = inject(explorer(cfg), "Which files in the books folder on bigpool are the biggest?",
                  start=lambda q: started.append(q) or object())
    assert note.startswith("[Mowca sent this to its investigator") and len(started) == 1


def test_yes_to_the_offer_to_look_into_it(tree):
    from pipecat.frames.frames import LLMContextFrame
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.tests.utils import run_test

    _data, cfg = tree
    ex = explorer(cfg)
    ex.store._host_words["bb"] = house._words_re(["gpubox"])
    started = []
    messages = [{"role": "user", "content": STAMP + "What's filling up gpubox lately?"},
                {"role": "assistant", "content": "Would you like me to look into what's "
                                                 "using space on it?"},
                {"role": "user", "content": STAMP + "Yes please"}]
    context = LLMContext(messages=messages)
    asyncio.run(run_test(explore.ExploreInjector(ex, lambda q: started.append(q) or object()),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert started == ["What's filling up gpubox lately?"]
    assert explore.ACK_NOTE in context.get_messages()[-1]["content"]


def test_folders_of_a_disk_biggest_first(tree):
    _data, cfg = tree
    ex = explorer(cfg)
    answer = run(ex.list_folders("bigpool"))
    assert answer.startswith("bigpool on bb, biggest first, as of today")
    assert answer.index("Photos") < answer.index("books")           # 900 KB before 300 KB
    assert "no readable disk called 'nothing'" in run(ex.list_folders("nothing"))


def test_listing_by_rule_and_as_a_follow_up(tree, monkeypatch):
    from pipecat.frames.frames import LLMContextFrame
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.tests.utils import run_test

    _data, cfg = tree
    ex = explorer(cfg)
    run(ex.probe())
    asked = []

    async def list_folders(disk=None, host=None):
        asked.append(disk)
        return f"{disk}: books 300 KB"

    monkeypatch.setattr(ex, "list_folders", list_folders)
    assert "books 300 KB" in inject(ex, "Can you tell me what folders are on bigpool?")
    context = LLMContext(messages=[
        {"role": "user", "content": STAMP + "What folders are on bigpool?"},
        {"role": "assistant", "content": "I can't list them."},
        {"role": "user", "content": STAMP + "List a few of them."}])
    asyncio.run(run_test(explore.ExploreInjector(ex, None),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert "books 300 KB" in context.get_messages()[-1]["content"]
    assert asked == ["bigpool", "bigpool"]


def test_a_follow_up_promise_goes_with_its_question(tree):
    _data, cfg = tree
    ex = explorer(cfg)
    ex.store._host_words["bb"] = house._words_re(["gpubox"])
    from pipecat.frames.frames import (
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.tests.utils import run_test

    started = []
    context = LLMContext(messages=[
        {"role": "user", "content": STAMP + "What folders are on gpubox?"},
        {"role": "assistant", "content": "Books, Photos …"},
        {"role": "user", "content": STAMP + "OK, check the one which has Lightroom backups."}])
    keeper = explore.PromiseKeeper(context, lambda q: started.append(q) or object(), ex)
    asyncio.run(run_test(keeper, frames_to_send=[
        LLMFullResponseStartFrame(), LLMTextFrame("I'll check the size of that folder."),
        LLMFullResponseEndFrame()]))
    assert started == ["OK, check the one which has Lightroom backups. (following on from: "
                       "What folders are on gpubox?)"]


def test_idle_machines_and_kernel_threads(tree, monkeypatch):
    _data, cfg = tree
    ex = explorer(cfg)
    run(ex.probe())
    out = """    PID USER      PR  NI    VIRT    RES    SHR S  %CPU  %MEM     TIME+ COMMAND
     60 root      20   0       0      0      0 S   1.0   0.0   0:02.02 migration/7
   2211 alex      20   0 6051248 530592 132704 S   1.0   6.4  23:32.39 uvicorn
   3000 mowca     20   0   10000   5000   3000 R   1.0   0.0   0:00.01 top
"""

    async def fake(host, command, timeout=70.0):
        return 0, out, ""

    monkeypatch.setattr(ex, "command", fake)
    assert run(ex.top_processes("bb")) == \
        "bb: nothing is busy right now — every process under 2% CPU"
    busy = out.replace("S   1.0   6.4", "R  55.0   6.4")
    monkeypatch.setattr(ex, "command", lambda *a, **k: asyncio.sleep(0, (0, busy, "")))
    answer = run(ex.top_processes("bb", count=3))
    assert "uvicorn (pid 2211, alex) 55.0% CPU" in answer and "migration" not in answer
    assert " top " not in answer


def test_private_folders_are_listed_as_private_and_follow_ups_find_listed_ones(tree):
    data, cfg = tree
    ex = explorer(cfg)
    answer = run(ex.list_folders("bigpool"))
    assert "private (size unknown): private" in answer and "private 4 KB" not in answer
    assert ex.listed["lightroomlibraries"] == ("bb", f"{data}/LightroomLibraries")
    note = inject(ex, "OK, check the one which has Lightroom backups.")
    assert note.startswith(f"[Machines, looked up now: {data}/LightroomLibraries on bb")
    assert "as of today" in note                                   # from the index, not du


def test_digging_into_the_machines_starts_an_investigation(tree):
    from pipecat.frames.frames import LLMContextFrame
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.tests.utils import run_test

    _data, cfg = tree
    started = []

    def ask(follow_up):
        ex = explorer(cfg)
        ex.store._host_words["bb"] = house._words_re(["gpubox"])
        context = LLMContext(messages=[
            {"role": "user", "content": STAMP + "What does a load of 2.1 on gpubox mean?"},
            {"role": "assistant", "content": "It's handling a moderate amount of work."},
            {"role": "user", "content": STAMP + follow_up}])
        asyncio.run(run_test(explore.ExploreInjector(ex, lambda q: started.append(q) or 1),
                             frames_to_send=[LLMContextFrame(context=context)]))
        return context.get_messages()[-1]["content"][len(STAMP + follow_up):].strip()

    assert ask("explain it in more detail") == explore.DRILL_NOTE
    assert started == ["explain it in more detail (following on from: What does a load of "
                       "2.1 on gpubox mean?)"]
    assert ask("Tell me more about the chess news") == ""          # the headlines' job
    assert ask("Why did you get that wrong?") == ""                 # about Mowca itself
    assert len(started) == 1


def test_one_investigation_for_one_line_of_questions(tree):

    _data, cfg = tree
    ex = explorer(cfg)
    job = SimpleNamespace(by="the investigator on the Spark", asked_at=ex._clock() - 30)
    ex.desk = _Desk(pending=lambda: [job], _clock=ex._clock)
    assert ex.investigating()
    job.asked_at -= 600
    assert not ex.investigating()                                  # an old one: start anew


def test_the_status_strip_is_not_drilled_into(tree):
    """16:56: "Colour bars on your status bar, please." after a question about
    the machines went to the investigator as a drill-down — legend.py answers it whole."""
    from pipecat.frames.frames import LLMContextFrame
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.tests.utils import run_test

    _data, cfg = tree
    ex = explorer(cfg)
    ex.store._host_words["bb"] = house._words_re(["gpubox"])
    ex.store.add(ex.store.hosts["bb"], [house.Fact("bb.up", "bb", "uptime", "uptime")])
    # "status" is one of the house's general words: with a reading, a machine question
    started = []
    for said in ("Can you explain the... Colour bars on your status bar, please.",   # as heard
                 "Colour bars on your status bar, please.",
                 "Can you explain the yellow bar in more detail?"):
        messages = [{"role": "user", "content": STAMP + "What's filling up gpubox lately?"},
                    {"role": "assistant", "content": "Bigpool, mostly."},
                    {"role": "user", "content": STAMP + said}]
        context = LLMContext(messages=messages)
        asyncio.run(run_test(explore.ExploreInjector(ex, lambda q: started.append(q) or object()),
                             frames_to_send=[LLMContextFrame(context=context)]))
        assert started == [], said
        assert context.get_messages()[-1]["content"] == STAMP + said
