# Contributing

Mowca is a working home assistant first, so changes keep it fast, exact and private.
These rules apply to every change.

## Checks

```bash
pip install -e ".[dev]"
python -m pytest -q          # hardware is faked; no sound is played
ruff check src tests deploy/hotcache
```

## The rules

- **Latency is measured.** Any change to a rule before the LLM, the pipeline, the
  display, a background task, the system prompt or the tool list is followed by
  `python -m mowca.latency bench` (against the saved baseline), and, once there are new
  voice turns, `python -m mowca.latency report --since …`. Say the numbers in the pull
  request. `tests/test_rules_budget.py` holds the rules to a few milliseconds in every
  test run (docs/LATENCY.md).
- **Every setting is both a config key and a flag.** A setting of `python -m mowca` can
  be given in `config.toml` and as a flag; the flag wins for that run, and both fall back
  to the same default. Declare it once in `src/mowca/options.py` (`OPTIONS`: config key,
  flag, default, help) and document it in `config.sample.toml` with a `CLI:` note.
  `tests/test_options.py` fails on any drift. The only exemptions are `--config` and
  action flags such as `--list-models`.
- **`--help` stays true.** Flag help is generated from `OPTIONS`; the worked examples at
  its end are `EXAMPLES` in the same file. A changed flag updates `EXAMPLES` in the same
  commit; `tests/test_options.py` fails if an example no longer parses.
- **Context sources are listed.** A change to what Mowca adds to a question, which tools
  the LLM may call, or which model or sensor feeds a reply updates
  docs/CONTEXT_SOURCES.md in the same commit.
- **Timers are listed.** A new timer or threshold goes into TIME_COUNTERS.md.
- **Exact things are worked out in code.** Sums, units, dates, readings and outside
  facts come from code or a named source, given to the LLM as a note; the LLM only puts
  them into words.
- **Nothing new leaves the LAN** except through an entry in `external.toml`, with its
  host, URL templates and limits. Respect each source's terms, robots.txt and paywalls.
- **Nothing private in the repo.** Your addresses, host names, people's names and
  credentials go in `config.toml` (git-ignored), never in tracked files. Secrets live in
  files of mode 600, referred to by path. `python tools/leak_check.py` looks for the
  example markers you list in `.leakwords` (git-ignored) before you push.
