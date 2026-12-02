"""What each stage's server can run, and managing speaches models.

`--list-models`: STT and TTS come from speaches (installed models, and with
`all` the TTS models it can download), the LLM from llama-server. TTS rows show
voices per language, the sample rate, and which [tts.<engine>] table (if any)
uses the model, so a listing answers "what can I pass to --tts / --voice?".

`--install-model` / `--remove-model`: download a model into speaches or delete
it — TTS models on the [tts] server, Whisper models on the [stt] server.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping

from mowca.speech import fetch_speaches_models

Fetch = Callable[[str], list[dict]]
VOICES_SHOWN = 8  # per language; a --language filter shows them all


def fetch_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=10) as response:
        return json.load(response)


def fetch_llm_models(base_url: str) -> list[dict]:
    return fetch_json(f"{base_url.rstrip('/')}/models")["data"]


def fetch_tts_registry(base_url: str) -> list[dict]:
    return fetch_json(f"{base_url.rstrip('/')}/registry?task=text-to-speech")["data"]


def fetch_registry(base_url: str, task: str) -> list[dict]:
    return fetch_json(f"{base_url.rstrip('/')}/registry?task={task}")["data"]


def http_call(method: str, url: str) -> tuple[int, str]:
    """(status, body) — errors are returned, not raised, so they can be explained."""
    request = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(request, timeout=900) as response:  # downloads take a while
            return response.status, response.read().decode(errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(errors="replace")


def _base(language: str) -> str:
    return str(language).split("-")[0].lower()  # "en-gb" -> "en"


def _voices_by_language(model: Mapping) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for voice in model.get("voices") or []:
        grouped.setdefault(str(voice.get("language", "?")), []).append(voice["name"])
    return grouped


def _speaks(model: Mapping, language: str | None) -> bool:
    if language is None:
        return True
    tags = [v.get("language", "") for v in model.get("voices") or []] + list(
        model.get("language") or [])
    return any(_base(tag) == language for tag in tags)


def _tts_rows(models: list[dict], tables: Mapping[str, str], preferred: str,
              language: str | None) -> list[str]:
    rows = []
    for model in models:
        if not _speaks(model, language):
            continue
        table = tables.get(model["id"])
        label = f"[{table}]{'*' if table == preferred else ''}" if table else ""
        rows.append(f"  {model['id']:<46} {label:<10} {model.get('sample_rate') or '?'} Hz")
        for tag, names in sorted(_voices_by_language(model).items()):
            if language is not None and _base(tag) != language:
                continue
            shown = names if language else names[:VOICES_SHOWN]
            more = f" … (+{len(names) - len(shown)})" if len(names) > len(shown) else ""
            rows.append(f"      {tag}: {' '.join(shown)}{more}")
    return rows or ["  (none)"]


def render(
    config: Mapping,
    *,
    scope: str = "installed",
    language: str | None = None,
    fetch_speaches: Fetch = fetch_speaches_models,
    fetch_llm: Fetch = fetch_llm_models,
    fetch_registry: Fetch = fetch_tts_registry,
) -> str:
    """The listing as text. Never raises for a server that is down: that
    section says so and the rest still prints."""
    stt, llm, tts = (config.get(k, {}) for k in ("stt", "llm", "tts"))
    tables = {t["model"]: name for name, t in tts.items()
              if isinstance(t, Mapping) and "model" in t}
    lang = f", language {language}" if language else ""
    out: list[str] = []

    def section(title: str, url: str, fetch: Fetch, rows: Callable[[list[dict]], list[str]]):
        out.append(f"{title}  @ {url}")
        try:
            out.extend(rows(fetch(url)))
        except (OSError, ValueError, KeyError) as exc:
            out.append(f"  unreachable: {exc}")
        out.append("")

    def stt_rows(models):
        rows = [f"  {m['id']}{'   <- [stt] model' if m['id'] == stt.get('model') else ''}"
                for m in models if m.get("task") == "automatic-speech-recognition"
                and _speaks({"language": m.get("language")}, language)]
        return rows or ["  (none)"]

    def llm_rows(models):
        return [f"  {m['id']}   (served; llama-server ignores the name in [llm] model)"
                for m in models] or ["  (none)"]

    installed_tts: list[dict] = []

    def tts_installed_rows(models):
        installed_tts.extend(m for m in models if m.get("task") == "text-to-speech")
        rows = _tts_rows(installed_tts, tables, tts.get("engine"), language)
        missing = [f"  [{name}] {model}   (in config.toml, NOT installed)"
                   for model, name in tables.items()
                   if model not in {m["id"] for m in installed_tts}]
        return rows + missing

    def tts_registry_rows(models):
        have = {m["id"] for m in installed_tts}
        return _tts_rows([m for m in models if m["id"] not in have], tables,
                         tts.get("engine"), language)

    section(f"STT — installed on speaches{lang}", stt.get("base_url", "?"),
            fetch_speaches, stt_rows)
    section("LLM — served by llama-server", llm.get("base_url", "?"), fetch_llm, llm_rows)
    section(f"TTS — installed on speaches{lang}  (use with --tts; [table]* = [tts] engine)",
            tts.get("base_url", "?"), fetch_speaches, tts_installed_rows)
    if scope == "all":
        section(f"TTS — downloadable, not installed{lang}  "
                "(install: curl -X POST <url>/models/<id>)",
                tts.get("base_url", "?"), fetch_registry, tts_registry_rows)
    else:
        out.append("More TTS models can be downloaded: --list-models all "
                   "(add --language CODE to filter).")
    return "\n".join(out).rstrip() + "\n"


# ------------------------------------------------------------ install / remove ----

TASKS = (("text-to-speech", "tts"), ("automatic-speech-recognition", "stt"))


def _resolve(query: str, ids: list[str]) -> str | None:
    """Exact id, else the short form without the owner; several owners -> speaches-ai's."""
    if query in ids:
        return query
    matches = [m for m in ids if m.split("/")[-1] == query]
    if len(matches) > 1:
        preferred = [m for m in matches if m.startswith("speaches-ai/")]
        if len(preferred) != 1:
            raise ValueError(f"{query!r} is ambiguous: {', '.join(matches)} — give the full id")
        return preferred[0]
    return matches[0] if matches else None


def _describe(model: Mapping) -> str:
    voices = ", ".join(f"{tag}: {' '.join(names[:VOICES_SHOWN])}"
                       for tag, names in sorted(_voices_by_language(model).items()))
    rate = f"{model['sample_rate']} Hz" if model.get("sample_rate") else ""
    return " | ".join(part for part in (rate, voices) if part)


def install_model(
    config: Mapping,
    query: str,
    *,
    fetch_speaches: Fetch = fetch_speaches_models,
    fetch_task_registry: Callable[[str, str], list[dict]] = fetch_registry,
    call: Callable[[str, str], tuple[int, str]] = http_call,
) -> str:
    """Download a TTS model (onto the [tts] server) or Whisper model (onto [stt])."""
    for task, stage in TASKS:
        url = config.get(stage, {}).get("base_url")
        if not url:
            continue
        registry = fetch_task_registry(url, task)
        model_id = _resolve(query, [m["id"] for m in registry])
        if model_id is None:
            continue
        meta = next(m for m in registry if m["id"] == model_id)
        if model_id in {m["id"] for m in fetch_speaches(url)}:
            return f"{model_id} is already installed on {url}\n  {_describe(meta)}\n"
        started = time.monotonic()
        status, body = call("POST", f"{url.rstrip('/')}/models/{model_id}")
        if status >= 300:
            raise ValueError(f"--install-model {query}: {url} answered HTTP {status}: {body[:200]}")
        took = time.monotonic() - started
        hint = f"python -m mowca --tts {model_id.split('/')[-1]}" if stage == "tts" \
            else f"python -m mowca --stt-model {model_id}"
        return (f"installed {model_id} on {url} ({took:.0f} s)\n  {_describe(meta)}\n"
                f"  try it: {hint}\n")
    raise ValueError(f"--install-model {query}: not in the speaches registry (browse with "
                     "--list-models all)")


def remove_model(
    config: Mapping,
    query: str,
    *,
    fetch_speaches: Fetch = fetch_speaches_models,
    call: Callable[[str, str], tuple[int, str]] = http_call,
) -> str:
    """Delete an installed model from speaches — never one this config uses."""
    in_use = {config.get("stt", {}).get("model"): "[stt] model"} | {
        t["model"]: f"[tts.{name}]" for name, t in config.get("tts", {}).items()
        if isinstance(t, Mapping) and "model" in t}
    for _task, stage in TASKS:
        url = config.get(stage, {}).get("base_url")
        if not url:
            continue
        model_id = _resolve(query, [m["id"] for m in fetch_speaches(url)])
        if model_id is None:
            continue
        if model_id in in_use:
            raise ValueError(f"--remove-model {query}: {model_id} is used by {in_use[model_id]} "
                             "in the config — change that first")
        status, body = call("DELETE", f"{url.rstrip('/')}/models/{model_id}")
        if status >= 300:
            raise ValueError(f"--remove-model {query}: {url} answered HTTP {status}: {body[:200]}")
        return f"removed {model_id} from {url}\n"
    raise ValueError(f"--remove-model {query}: not installed (see --list-models)")
