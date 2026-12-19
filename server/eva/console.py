import os

import numpy as np
import soundfile as sf

from .config import ROOT


def text_loop(core, cfg, play=False):
    out_dir = os.path.join(ROOT, "scratch")
    os.makedirs(out_dir, exist_ok=True)
    wav_path = os.path.join(out_dir, "last_reply.wav")
    print("Текстовый режим «Ева». Введите вопрос или «выход».")
    while True:
        try:
            line = input("Вы: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        if line.lower() in ("выход", "exit", "quit"):
            break
        result = core.process_text(line, wake_required=False)
        if result.get("ignored"):
            print("Ева: (пропущено)")
            continue
        reply = result.get("reply") or ""
        print("Ева:", reply if reply else "(без ответа)")
        for action in result.get("actions", []):
            print("  действие:", action)
        if not reply:
            continue
        pcm = core.synthesize(reply)
        sf.write(wav_path, pcm, core.tts.sample_rate, subtype="PCM_16")
        print("  TTS: %.1f с, файл %s" % (len(pcm) / core.tts.sample_rate, wav_path))
        if play and len(pcm):
            import sounddevice as sd
            sd.play(pcm.astype(np.float32) / 32768.0, core.tts.sample_rate)
            sd.wait()
