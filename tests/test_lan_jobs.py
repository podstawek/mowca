"""LAN jobs: MQTT job statuses -> answers and unprompted problem reports."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import announce, lan_jobs

NOW = datetime(2026, 9, 28, 11, 0).timestamp()  # Monday 11:00


def iso(day: int, hh: int, mm: int = 0) -> str:
    return datetime(2026, 9, day, hh, mm).astimezone().isoformat(timespec="seconds")


def status(state, started, finished=None, every_s=86400, summary=""):
    return json.dumps({"job": "x", "source": "gpubox", "state": state, "started": started,
                       "finished": finished, "every_s": every_s, "summary": summary})


def store_with(*messages, tmp_path=None):
    s = lan_jobs.JobStore(tmp_path / "announced.json" if tmp_path else None)
    for topic, payload in messages:
        s.update(topic, payload)
    return s


T = "home/jobs/gpubox/{}/{}"


def test_ok_run_is_quiet_and_digested():
    s = store_with((T.format("wikipedia", "status"),
                    status("ok", iso(28, 3, 33), iso(28, 3, 37), summary="done")))
    assert s.unannounced(NOW) == []
    assert s.digest(NOW) == "wikipedia: ok today 03:37"


def test_failed_run_is_news_with_its_summary():
    s = store_with((T.format("gutenberg", "status"),
                    status("failed", iso(28, 6, 16), iso(28, 6, 20), summary="rsync exit 12")))
    (key, line), = s.unannounced(NOW)
    assert line == "gutenberg: FAILED today 06:20 — rsync exit 12"
    assert "gutenberg/failed" in key


def test_program_report_wins_for_the_same_run():
    s = store_with(
        (T.format("backup", "status"), status("ok", iso(27, 17), iso(27, 17, 4))),
        (T.format("backup", "report"), json.dumps({"state": "partial", "at": iso(27, 17, 4),
                                                   "summary": "Backup PARTIAL - run #412"})))
    (_, line), = s.unannounced(NOW)
    assert line.startswith("backup: PARTIAL yesterday 17:04 — Backup PARTIAL - run #412")


def test_wrapper_failure_beats_an_old_ok_report():
    s = store_with(
        (T.format("backup", "report"), json.dumps({"state": "ok", "at": iso(26, 17, 4)})),
        (T.format("backup", "status"), status("failed", iso(27, 17), iso(27, 17, 1),
                                              summary="Traceback …")))
    assert s.jobs()[0].state() == "failed"


def test_missed_run_is_overdue():
    s = store_with((T.format("wikipedia", "status"),
                    status("ok", iso(26, 3, 33), iso(26, 3, 37))))  # 2 days ago, daily job
    (key, line), = s.unannounced(NOW)
    assert line == "wikipedia: overdue — no run since Sat 03:37" and "overdue" in key


def test_run_stuck_since_long_is_overdue():
    s = store_with((T.format("dream", "status"), status("running", iso(26, 2, 45))))
    (_, line), = s.unannounced(NOW)
    assert "still running since Sat 02:45" in line


def test_weekly_job_is_not_overdue_after_two_days():
    s = store_with((T.format("archive.scan", "status"),
                    status("ok", iso(27, 5, 12), iso(27, 5, 30), every_s=7 * 86400)))
    assert s.unannounced(NOW) == []


def test_announced_once_and_remembered_across_restarts(tmp_path):
    msg = (T.format("gutenberg", "status"), status("failed", iso(28, 6), iso(28, 6, 5)))
    s = store_with(msg, tmp_path=tmp_path)
    s.mark_announced([k for k, _ in s.unannounced(NOW)])
    assert s.unannounced(NOW) == []
    again = store_with(msg, tmp_path=tmp_path)  # Mowca restarted
    assert again.unannounced(NOW) == []
    again.update(*(T.format("gutenberg", "status"),  # tomorrow's failure is new news
                   status("failed", iso(29, 6), iso(29, 6, 5))))
    assert len(again.unannounced(NOW + 86400)) == 1


def test_clear_removes_a_job():
    s = store_with((T.format("test.chain", "status"), status("ok", iso(28, 10), iso(28, 10))))
    s.update(T.format("test.chain", "status"), b"")
    assert s.jobs() == []


def test_foreign_topics_are_ignored():
    s = store_with(("home/other/thing", "{}"), ("home/jobs/gpubox/x/weird", "{}"),
                   (T.format("x", "status"), "not json"))
    assert s.jobs() == []


def test_when_is_spoken_friendly():
    assert announce.when(datetime(2026, 9, 28, 9, 5).timestamp(), NOW) == "today 09:05"
    assert announce.when(datetime(2026, 9, 27, 17, 4).timestamp(), NOW) == "yesterday 17:04"
    assert announce.when(datetime(2026, 9, 26, 3, 33).timestamp(), NOW) == "Sat 03:33"


def test_mentions_jobs_in_english_and_polish():
    for text in ("Did last night's backup work?", "any news?", "is the wikipedia download ok",
                 "Czy kopia zapasowa się udała?", "co nowego?"):
        assert lan_jobs.mentions_jobs(text), text
    for text in ("What's the weather like?", "Tell me a joke", "What time is it?"):
        assert not lan_jobs.mentions_jobs(text), text


def test_injector_appends_the_digest_once_and_only_when_jobs_are_mentioned():
    s = store_with((T.format("backup", "status"),
                    status("ok", iso(27, 17), iso(27, 17, 4))))
    said = "[Monday 28 September 2026, 11:00 IST] did the backup work?"
    context = LLMContext(messages=[{"role": "user", "content": said}])
    injector = lan_jobs.JobsInjector(s, clock=lambda: NOW)
    asyncio.run(run_test(injector, frames_to_send=[LLMContextFrame(context=context)]))
    content = context.get_messages()[0]["content"]
    assert content.count("[Scheduled jobs") == 1 and "backup: ok yesterday 17:04" in content
    asyncio.run(run_test(lan_jobs.JobsInjector(s, clock=lambda: NOW),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert context.get_messages()[0]["content"] == content  # not twice
    other = LLMContext(messages=[{"role": "user", "content": "tell me a joke"}])
    asyncio.run(run_test(lan_jobs.JobsInjector(s, clock=lambda: NOW),
                         frames_to_send=[LLMContextFrame(context=other)]))
    assert other.get_messages()[0]["content"] == "tell me a joke"


def test_prompts_carry_the_lines():
    lines = ["backup: FAILED today 17:04 — disk full"]
    assert "disk full" in announce.announcement_prompt(lines, lan_jobs.ABOUT)
    assert announce.announcement_prompt(lines, lan_jobs.ABOUT).startswith("[News from the house")
    assert "disk full" in announce.greeting_addendum(lines, lan_jobs.ABOUT)


def test_null_backend_has_a_store_but_no_subscriber(tmp_path, monkeypatch):
    monkeypatch.setattr(lan_jobs, "MOWCA_DIR", tmp_path)
    store, subscriber = lan_jobs.open_lan_jobs({"backend": "null"})
    assert subscriber is None and store.jobs() == []



def test_injector_says_when_nothing_is_known():
    """No reports yet, or LAN jobs off: say so, so the LLM does not invent results."""
    for injector, expected in ((lan_jobs.JobsInjector(lan_jobs.JobStore(None)),
                                "No job has reported"),
                               (lan_jobs.JobsInjector(lan_jobs.JobStore(None), enabled=False),
                                "switched off")):
        context = LLMContext(messages=[{"role": "user", "content": "did the backup work?"}])
        asyncio.run(run_test(injector, frames_to_send=[LLMContextFrame(context=context)]))
        assert expected in context.get_messages()[0]["content"]


def test_mentions_the_jobs_by_name():
    for text in ("did the backup job run?", "how did the mail refresh go", "notes distill ok?"):
        assert lan_jobs.mentions_jobs(text), text


def test_old_announced_file_is_migrated(tmp_path, monkeypatch):
    """~/.mowca/news-announced.json (before the rename) becomes lan-jobs-announced.json,
    so a restart does not announce the same problems again."""
    monkeypatch.setattr(lan_jobs, "MOWCA_DIR", tmp_path)
    (tmp_path / "news-announced.json").write_text('["gpubox/gutenberg/failed/1"]')
    lan_jobs.open_lan_jobs({"backend": "null"})
    assert (tmp_path / "lan-jobs-announced.json").exists()
    assert not (tmp_path / "news-announced.json").exists()


def test_wikipedia_news_is_not_the_wikipedia_download_job():
    assert not lan_jobs.mentions_jobs("What's in Wikipedia news?")
    assert not lan_jobs.mentions_jobs("Read me the Wikipedia headlines")
    assert lan_jobs.mentions_jobs("Did the Wikipedia download work?")
