"""Chatterbox Multilingual on macbox: Polish sentences, timed and saved, never played
(deploy/chatterbox/README.md, "Chatterbox Multilingual").

    HF_HUB_OFFLINE=1 .venv/bin/python bench_multilingual.py mlx-community/chatterbox-4bit \\
        --voices george gosia --cfg 0.5
"""

import argparse
import time
from pathlib import Path

import mlx.core as mx
import numpy as np
import soundfile as sf
from mlx_audio.tts.utils import load_model

SENTENCES = [
    "Jest za piętnaście czwarta.",
    "Jutro w Corku będzie wietrznie, z przelotnymi opadami deszczu.",
    "Dzień Babci wypada w czwartek, dwudziestego pierwszego stycznia.",
    "Znowu kawa? Dobrze, ale tylko jedna.",
    "Temperatura wyniesie od dziesięciu do dwunastu stopni, a wiatr będzie zachodni.",
    "Nie wiem, ale mogę to sprawdzić w Wikipedii.",
]
HOME = Path.home() / "mlx-tts"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("model")
    ap.add_argument("--voices", nargs="+", default=["george"])
    ap.add_argument("--cfg", type=float, default=0.5, help="cfg_weight (the model's 0.5)")
    ap.add_argument("--lang", default="pl")
    args = ap.parse_args()
    tag = args.model.split("/")[-1] + f"-cfg{args.cfg:g}"
    (HOME / "samples_multilingual").mkdir(exist_ok=True)
    t = time.perf_counter()
    model = load_model(args.model)
    print(f"{tag}: loaded in {time.perf_counter() - t:.1f} s", flush=True)
    for voice in args.voices:
        conds = model.prepare_conditionals(str(HOME / "voices_multilingual" / f"{voice}.wav"),
                                           model.sample_rate)
        for _ in model.generate(text="Rozgrzewka.", conds=conds, lang_code=args.lang):
            pass
        for i, text in enumerate(SENTENCES):
            t = time.perf_counter()
            audio = np.concatenate([
                np.asarray(r.audio, dtype=np.float32).reshape(-1)
                for r in model.generate(text=text, conds=conds, lang_code=args.lang,
                                        cfg_weight=args.cfg)])
            took = time.perf_counter() - t
            secs = len(audio) / model.sample_rate
            sf.write(HOME / "samples_multilingual" / f"{tag}_{voice}_{i}.wav", audio,
                     model.sample_rate)
            print(f"  {voice}: {took:5.2f} s for {secs:5.2f} s of audio ({secs / took:4.1f}x)"
                  f"  {text}", flush=True)
    mx.clear_cache()


if __name__ == "__main__":
    main()
