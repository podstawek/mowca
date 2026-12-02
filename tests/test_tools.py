"""LLM tool calling: the fixed tool set, its results and its errors (mowca/tools.py)."""

from __future__ import annotations

import asyncio
import json

from mowca import house, lan_jobs, tools


def run(tool, **arguments):
    return asyncio.run(tools.call(tool, arguments))


def by_name(toolset):
    return {t.name: t for t in toolset}


def test_calc_tools_answer_and_errors_are_sayable():
    t = by_name(tools.calc_tools())
    assert run(t["calculate"], expression="17*23") == {"result": "17 × 23 = 391"}
    assert run(t["calculate"], expression="15% of 80")["result"].endswith("= 12")
    assert run(t["convert_units"], value=1, from_unit="pint", to_unit="ml")["result"] \
        == "1 pint = about 568.3 ml"
    assert "Tokyo" in run(t["world_time"], place="Tokyo")["result"]
    assert "Halloween" in run(t["time_until"], target="Halloween")["result"]
    assert run(t["date_after"], amount=3, unit="weeks")["result"].startswith("3 weeks")
    bad = run(t["calculate"], expression="the meaning of life")
    assert "error" in bad and "do not guess" in bad["error"]
    assert "error" in run(t["world_time"], place="Narnia")
    assert "error" in run(t["convert_units"], value=1, from_unit="kg", to_unit="km")
    assert "error" in run(t["calculate"], nonsense="x")          # wrong arguments


def test_empty_optional_arguments_are_dropped():
    t = by_name(tools.calc_tools())
    assert "result" in run(t["time_until"], target="midnight", unit="")
    assert "result" in run(t["world_time"], place="Warsaw", time=None, from_place="")


def test_house_tool_filters_by_host_and_topic():
    hosts = {"pi": house.Host("pi", "Mowca's Pi"),
             "bb": house.Host("bb", "gpubox", ssh="bb")}
    facts = [house.Fact("pi.temp", "pi", "true", "vcgencmd_temp"),
             house.Fact("bb.disk", "bb", "true", "df")]
    store = house.HouseStore(hosts, facts)
    outputs = {"pi": "temp=47.0'C",
               "bb": "Filesystem 1024-blocks Used Available Capacity Mounted on\n"
                     "/dev/x 100 50 50 50% /"}

    async def runner(host, command):
        return 0, outputs[host.name]

    collector = house.Collector(store, log=lambda m: None, runner=runner)
    tool = tools.house_tool(store, collector, fresh_s=90, budget_s=1.0)
    assert tool.properties["host"]["enum"] == ["bb", "pi"]
    assert run(tool, host="pi")["result"] == "Mowca's Pi: 47 degrees"
    assert "disk 50% used" in run(tool, topic="disk")["result"]
    assert run(tool, host="pi", topic="disk")["result"] == "no such reading"


def test_job_tool_is_honest_when_nothing_is_known():
    store = lan_jobs.JobStore(None)
    assert run(tools.job_tool(store, True))["result"] == "no scheduled job has reported yet"
    assert run(tools.job_tool(store, False))["result"] == "LAN jobs are switched off in Mowca"
    from datetime import datetime, timedelta

    ran = datetime.now().astimezone() - timedelta(hours=2)   # a fixed date went overdue
    store.update("home/jobs/gpubox/backup/status", json.dumps(
        {"state": "ok", "started": ran.isoformat(),
         "finished": (ran + timedelta(minutes=10)).isoformat(), "every_s": 86400}))
    assert run(tools.job_tool(store, True), job="backup")["result"] == "backup: ok"
    assert run(tools.job_tool(store, True), job="gutenberg")["result"] == \
        "no such job has reported"


def test_battery_tool_says_whose_battery():
    class Watch:
        asked_n = 0

        def poll(self):
            pass

        def asked(self):
            self.asked_n += 1

        def digest(self):
            return "80 percent"

    w = Watch()
    assert run(tools.battery_tool(w))["result"] == \
        "Mowca's own battery (say 'my battery'): 80 percent"
    assert w.asked_n == 1                                   # shows the display gauge too


def test_schemas_match_the_handlers_and_register_logs_each_call():
    toolset = tools.calc_tools()
    schema = tools.schemas(toolset)
    names = [f.name for f in schema.standard_tools]
    assert names == [t.name for t in toolset]

    registered, logs = {}, []

    class FakeLLM:
        def register_function(self, name, handler):
            registered[name] = handler

    tools.register(FakeLLM(), toolset, log=logs.append)
    assert set(registered) == set(names)

    got = {}

    class Params:
        def __init__(self):
            self.arguments = {"expression": "2+2"}

        async def result_callback(self, result):
            got.update(result)

    asyncio.run(registered["calculate"](Params()))
    assert got == {"result": "2 + 2 = 4"}
    assert logs[0].startswith("tools: calculate(expression='2+2') -> ")


def test_a_call_written_as_plain_text_is_run_not_said():
    """the LLM said "[show_text] 17:50" aloud."""
    plain = {"show_text": "text"}
    names = {"show_text", "weather"}
    assert tools.written_call("[show_text] 17:50", names, plain) is True
    assert tools.parse_call("[show_text] 17:50", names, plain) == ("show_text", {"text": "17:50"})
    assert tools.written_call("[show_text] ", names, plain) is None          # still coming
    assert tools.written_call("[laugh] ha", names, plain) is False
    assert tools.written_call("[weather] Cork", names, plain) is False       # not a text tool
    assert tools.parse_call('[show_text] {"text": "a"}', names, plain) == ("show_text",
                                                                           {"text": "a"})
