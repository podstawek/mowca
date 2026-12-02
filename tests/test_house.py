"""House facts: the tools.toml allow-list -> readings, answers, unprompted warnings."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime

from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import house

NOW = datetime(2026, 9, 28, 12, 0).timestamp()

UPTIME_LINUX = " 12:00:59 up 12 days,  5:10,  8 users,  load average: 0.14, 0.06, 0.01"
UPTIME_MAC = "12:00  up 28 days, 17:49, 2 users, load averages: 1.27 1.17 1.30"
UPTIME_HOURS = " 12:00:59 up  5:14,  4 users,  load average: 0.10, 0.46, 0.51"
DF = """Filesystem     1024-blocks     Used Available Capacity Mounted on
/dev/mmcblk0p2   245393724 52896204 182452896      23% /"""
DF_FULL = """Filesystem 1024-blocks Used Available Capacity Mounted on
/dev/sda1 100000000 93000000 7000000 93% /"""
DF_MAC = """Filesystem     1024-blocks      Used  Available Capacity  Mounted on
/dev/disk3s5    1948455240 178922500 1745746888    10%    /System/Volumes/Data"""


def fact(name="x.f", host="x", parse="uptime", warn=None, words=(), every_s=60.0, label=None):
    return house.Fact(name, host, "true", parse, every_s, warn, tuple(words), label)


def parse(parser, out, warn=None):
    return house.PARSERS[parser](out, fact(parse=parser, warn=warn))


# ------------------------------------------------------------------ parsers ----


def test_uptime_on_linux_and_mac():
    assert parse("uptime", UPTIME_LINUX) == ("up 12 days, load 0.1", None)
    assert parse("uptime", UPTIME_MAC) == ("up 28 days, load 1.3", None)
    assert parse("uptime", UPTIME_HOURS)[0] == "up 5 h 14 min, load 0.1"


def test_df_speaks_percent_and_free_space_and_warns():
    assert parse("df", DF, warn=90) == ("disk 23% used, 174 GB free", None)
    assert parse("df", DF_MAC)[0] == "disk 10% used, 1.6 TB free"
    _text, problem = parse("df", DF_FULL, warn=90)
    assert problem == ("full", "disk 93% full, 6.7 GB free")


DF_GPUBOX = """Filesystem 1024-blocks Used Available Capacity Mounted on
/dev/mapper/boschappl332BA--vg-root 1915585088 503052572 1315152372 28% /
/dev/nvme0n1p2 1417580 466597 875209 35% /boot
/dev/sdb1 15501593116 3449156228 11271126632 24% /home/pi/archivedisk
/dev/nvme0n1p1 523248 164 523084 1% /boot/efi
bigpool 30953245312 19079305728 11873939584 62% /home/pi/bigpool
/dev/mapper/bigdisk_crypt 3843525680 3600000000 243525680 94% /home/pi/bigdisk
/dev/mapper/smalldisk_crypt 478079752 450000000 28079752 95% /home/pi/smalldisk"""


def test_df_lists_every_disk_but_the_system_mounts_and_warns_on_the_fullest():
    text, problem = parse("df", DF_GPUBOX, warn=90)
    assert text == ("system disk 28% used, 1.2 TB free; archivedisk 24% used, 10 TB free; "
                    "bigpool 62% used, 11 TB free; bigdisk 94% used, 232 GB free; "
                    "smalldisk 95% used, 27 GB free")
    assert problem == ("full", "smalldisk 95% full, 27 GB free")
    with_boot = DF + "\n/dev/mmcblk0p1 516204 69454 446751 14% /boot/firmware"
    assert parse("df", with_boot) == ("disk 23% used, 174 GB free", None)   # /boot is no disk


def test_nvidia_tolerates_unavailable_fields_and_warns_when_hot():
    assert parse("nvidia", "0, 14558, 24564, 41", warn=85) == (
        "GPU 0% busy, 14.2 of 24.0 GB memory used, 41 degrees", None)
    assert parse("nvidia", "3, [N/A], [N/A], 50")[0] == "GPU 3% busy, 50 degrees"
    assert parse("nvidia", "99, 1, 2, 88", warn=85)[1] == ("hot", "GPU hot, 88 degrees")
    named = house.parse_nvidia("0, 1024, 2048, 40", fact(parse="nvidia", label="RTX 4090 GPU"))
    assert named[0].startswith("RTX 4090 GPU 0% busy")


def test_zpool_health_and_capacity():
    assert parse("zpool", "bigpool\tONLINE\t61%", warn=90) == (
        "pool bigpool healthy, 61% full", None)
    assert parse("zpool", "bigpool\tDEGRADED\t61%", warn=90)[1] == (
        "health", "pool bigpool is DEGRADED")
    assert parse("zpool", "bigpool\tONLINE\t95%", warn=90)[1] == ("full", "pool bigpool 95% full")


def test_pi_temperature():
    assert parse("vcgencmd_temp", "temp=46.6'C", warn=80) == ("47 degrees", None)
    assert parse("vcgencmd_temp", "temp=82.0'C", warn=80)[1][0] == "hot"
    assert parse("vcgencmd_temp", "garbage") == (None, None)


# ------------------------------------------------------------------ registry ----


def test_shipped_allow_list_loads_and_every_fact_has_a_known_parser():
    hosts, facts = house.load_registry(house.REPO / "tools.toml")
    assert {"pi", "gpubox"} <= set(hosts) and hosts["pi"].ssh is None
    assert hosts["gpubox"].watch_down and hosts["spark"].watch_down
    assert {f.label for f in facts if f.parse == "nvidia"} == {"RTX 4090 GPU", "GB10 GPU"}
    assert all(f.parse in house.PARSERS and f.host in hosts for f in facts)
    assert len({f.name for f in facts}) == len(facts)


def shipped_store() -> house.HouseStore:
    return house.HouseStore(*house.load_registry(house.REPO / "tools.toml"))


def test_selection_is_narrow():
    store = shipped_store()
    names = lambda q: sorted(f.name for f in store.select(q) or [])  # noqa: E731
    assert names("How full is bigpool?") == ["gpubox.disk", "gpubox.pool"]  # + free space
    assert names("How much space is left on bigdisk?") == ["gpubox.disk"]
    assert names("Is gpubox up?") == sorted(f.name for f in store.facts
                                             if f.host == "gpubox")
    assert "gpubox.gpu" in names("What's the GPU doing?")
    assert all(n.endswith(".disk") for n in names("Ile miejsca na dysku?"))
    assert len(names("How are the machines?")) == len(store.facts)
    # "check my LAN if everything is healthy" got a promise and no readings
    assert len(names("Can you check my LAN if everything is healthy?")) == len(store.facts)
    assert len(names("Is everything healthy on the network?")) == len(store.facts)
    for unrelated in ("What's the temperature outside?", "Tell me a joke", "I am full",
                      "Can you help me?", "What time is it?"):
        assert store.select(unrelated) is None, unrelated


# ------------------------------------------------------------------ store ----


def small_store(tmp_path=None, watch_down=True):
    hosts = {"pi": house.Host("pi", "Mowca's Pi"),
             "bb": house.Host("bb", "gpubox", ssh="bb", words=("gpubox",),
                              watch_down=watch_down)}
    facts = [fact("pi.temp", "pi", "vcgencmd_temp", warn=80, words=("overheat*",)),
             fact("bb.disk", "bb", "df", warn=90, words=("disk*",))]
    return house.HouseStore(hosts, facts, tmp_path / "a.json" if tmp_path else None), facts


def test_problem_needs_two_readings_and_is_told_once(tmp_path):
    store, (_temp, disk) = small_store(tmp_path)
    store.record(disk, 0, DF_FULL, NOW)
    assert store.unannounced(NOW) == []                      # one reading: maybe a blip
    store.record(disk, 0, DF_FULL, NOW + 300)
    (key, line), = store.unannounced(NOW)
    assert line == "gpubox: disk 93% full, 6.7 GB free"
    store.mark_announced([key])
    store.record(disk, 0, DF_FULL, NOW + 600)
    assert store.unannounced(NOW) == []                      # same problem, told already
    again, _ = small_store(tmp_path)                         # restart, still full
    again.record(disk, 0, DF_FULL, NOW + 900)
    again.record(disk, 0, DF_FULL, NOW + 1200)
    assert again.unannounced(NOW) == []                       # not told twice
    store.record(disk, 0, DF, NOW + 900)                      # fixed...
    store.record(disk, 0, DF_FULL, NOW + 1200)                # ...and full again: new news
    store.record(disk, 0, DF_FULL, NOW + 1500)
    assert len(store.unannounced(NOW)) == 1


def test_unreachable_host_digest_and_warning():
    store, (_temp, disk) = small_store()
    store.record(disk, 255, "ssh: connect to host bb port 22: No route to host", NOW)
    assert store.host_down("bb") is None                     # one failure: not yet
    store.record(disk, 255, "ssh: connect to host bb port 22: No route to host", NOW + 60)
    assert store.host_down("bb") == NOW
    assert store.digest([disk], NOW + 120) == (
        "gpubox: not reachable — no connection since today 12:00, last tried today 12:01 "
        "(ssh: connect to host bb port 22: No route to host)")
    (key, line), = store.unannounced(NOW)
    assert line == "gpubox is not answering" and key == "house/bb/down"
    store.mark_announced([key])
    store.record(disk, 0, DF, NOW + 180)                      # back
    assert store.host_down("bb") is None and store.unannounced(NOW) == []
    for t in (NOW + 240, NOW + 300):                          # down again: news again
        store.record(disk, 255, "No route to host", t)
    assert store.unannounced(NOW) == [(key, line)]


def test_unwatched_host_down_is_answered_but_not_announced():
    store, (_temp, disk) = small_store(watch_down=False)
    for t in (NOW, NOW + 60):
        store.record(disk, 255, "Host key verification failed.", t)
    assert "not reachable" in store.digest([disk], NOW + 60)
    assert store.unannounced(NOW) == []


def test_digest_groups_by_host_and_marks_stale_readings():
    store, (temp, disk) = small_store()
    store.record(temp, 0, "temp=46.6'C", NOW)
    store.record(disk, 0, DF, NOW - 3600)
    assert store.digest([temp, disk], NOW) == (
        "Mowca's Pi: 47 degrees | gpubox: disk 23% used, 174 GB free (as of today 11:00)")
    fresh, _ = small_store()
    assert fresh.digest(fresh.facts, NOW) == "Mowca's Pi: no reading yet | gpubox: no reading yet"


# ------------------------------------------------------------------ running ----


def test_run_command_locally_with_timeout():
    pi = house.Host("pi", "pi")
    assert asyncio.run(house.run_command(pi, "echo hello")) == (0, "hello\n")
    assert asyncio.run(house.run_command(pi, "sleep 5", timeout=0.1)) == (124, "timed out")


def test_lookup_budget_does_not_wait_for_a_slow_host():
    store, (temp, _disk) = small_store()

    async def slow_runner(host, command):
        await asyncio.sleep(0.3)
        return 0, "temp=50.0'C" if host.name == "pi" else DF

    async def scenario():
        collector = house.Collector(store, runner=slow_runner, log=lambda m: None)
        started = time.monotonic()
        await collector.lookup([temp], fresh_s=90, budget_s=0.05)
        waited = time.monotonic() - started
        missing = "pi.temp" not in store.readings
        await asyncio.sleep(0.4)                              # it finishes in the background
        return waited, missing

    waited, missing = asyncio.run(scenario())
    assert waited < 0.2 and missing and store.readings["pi.temp"].text == "50 degrees"


def test_injector_appends_readings_only_for_machine_questions():
    store, (temp, disk) = small_store()
    store.record(temp, 0, "temp=46.6'C", time.time())
    store.record(disk, 0, DF, time.time())
    collector = house.Collector(store, log=lambda m: None)
    context = LLMContext(messages=[{"role": "user", "content": "how is the gpubox disk?"}])
    asyncio.run(run_test(house.HouseInjector(store, collector),
                         frames_to_send=[LLMContextFrame(context=context)]))
    content = context.get_messages()[0]["content"]
    assert "[House machines" in content and "gpubox: disk 23% used" in content
    assert "Mowca's Pi" not in content
    other = LLMContext(messages=[{"role": "user", "content": "tell me a joke"}])
    asyncio.run(run_test(house.HouseInjector(store, collector),
                         frames_to_send=[LLMContextFrame(context=other)]))
    assert other.get_messages()[0]["content"] == "tell me a joke"


def test_open_house_off_and_with_a_bad_registry(tmp_path):
    assert house.open_house({"enabled": False}) == (None, None)
    bad = tmp_path / "tools.toml"
    bad.write_text('[hosts.a]\n[[facts]]\nname="f"\nhost="a"\ncommand="x"\nparse="nope"\n')
    logs = []
    assert house.open_house({"enabled": True, "tools": str(bad)}, log=logs.append) == (None, None)
    assert "no parser 'nope'" in logs[0]


def test_a_host_just_tried_is_not_retried_per_question():
    store, (_temp, disk) = small_store()
    calls = []

    async def failing_runner(host, command):
        calls.append(host.name)
        await asyncio.sleep(0.01)
        return 255, "Host key verification failed."

    async def scenario():
        collector = house.Collector(store, runner=failing_runner, log=lambda m: None)
        await collector.lookup([disk], fresh_s=90, budget_s=0.5)
        started = time.monotonic()
        await collector.lookup([disk], fresh_s=90, budget_s=0.5)
        return time.monotonic() - started

    assert asyncio.run(scenario()) < 0.01 and calls == ["bb"]


def test_the_number_pi_is_not_the_pi():
    """"And what's the number Pi?" got the Pi's temperature and free disk."""
    store = shipped_store()
    assert store.select("And what's the number Pi?") is None
    assert store.select("How hot is the Pi?")


def test_logged_in_but_the_command_hangs_is_up_not_unreachable():
    """nasbox answered ping and took the key, then hung on "uptime" —
    Mowca said it had "gone dark since 07:03"."""
    store, (_temp, disk) = small_store()
    for t in (NOW, NOW + 60):
        store.record(disk, 255, "ssh: connect to host bb port 22: Connection timed out", t)
    assert store.host_down("bb") == NOW
    store.record(disk, 124, "", NOW + 300)
    assert store.host_down("bb") is None
    said = store.digest([disk], NOW + 310)
    assert "lets me log in" in said and "NOT unreachable" in said and "12:05" in said
    assert store.problems() == []                            # not "not answering" either
    store.record(disk, 0, DF_FULL, NOW + 400)
    assert "lets me log in" not in store.digest([disk], NOW + 410)


def test_try_again_checks_again_and_waits():
    store, _ = small_store()
    ran = []

    async def runner(host, command):
        ran.append(command)
        return 255, "ssh: connect to host bb port 22: Connection timed out"

    collector = house.Collector(store, log=lambda m: None, runner=runner)
    inj = house.HouseInjector(store, collector)
    stamp = "[Friday 30 October 2026, 07:08 GMT (UTC+00:00), voice: Alex] "

    async def ask(said):
        return await inj.note(stamp + said, [{"role": "user", "content": stamp + said}])

    import asyncio as aio
    aio.run(ask("Is gpubox up?"))
    aio.run(ask("Gpubox should be reachable. Try again."))      # not 90 s fresh: again
    assert len(ran) == 2
    assert "checked again just now" in aio.run(ask("Check gpubox again"))
