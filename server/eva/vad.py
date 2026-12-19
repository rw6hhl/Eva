from collections import deque

import numpy as np
import torch
from silero_vad import load_silero_vad

SAMPLE_RATE = 16000
FRAME = 512


class SpeechSegmenter:
    """Потоковый детектор речи: нарезает аудио на фразы по тишине."""

    def __init__(self, threshold=0.5, min_silence_ms=700, min_speech_ms=250, preroll_ms=200, max_speech_s=15.0):
        self.model = load_silero_vad(onnx=True)
        self.threshold = float(threshold)
        self.min_silence_frames = max(1, int(round(min_silence_ms / 1000 * SAMPLE_RATE / FRAME)))
        self.min_speech_frames = max(1, int(round(min_speech_ms / 1000 * SAMPLE_RATE / FRAME)))
        self.preroll_frames = max(1, int(round(preroll_ms / 1000 * SAMPLE_RATE / FRAME)))
        self.max_speech_frames = max(1, int(max_speech_s * SAMPLE_RATE / FRAME))
        self.reset()

    def reset(self):
        self.model.reset_states()
        self._rest = np.zeros(0, dtype=np.float32)
        self._pre = deque(maxlen=self.preroll_frames)
        self._frames = []
        self._active = False
        self._speech_frames = 0
        self._silence_frames = 0

    def feed(self, pcm):
        """pcm: float32 mono 16000 Гц. Возвращает события ('start', None) и ('end', audio)."""
        events = []
        data = np.concatenate([self._rest, np.asarray(pcm, dtype=np.float32)])
        n = len(data) // FRAME
        self._rest = data[n * FRAME:]
        for i in range(n):
            frame = data[i * FRAME:(i + 1) * FRAME]
            prob = float(self.model(torch.from_numpy(frame.copy()), SAMPLE_RATE).item())
            voiced = prob >= self.threshold
            if not self._active:
                if not voiced:
                    self._pre.append(frame)
                    continue
                self._active = True
                self._frames = list(self._pre) + [frame]
                self._speech_frames = 1
                self._silence_frames = 0
                events.append(("start", None))
                continue
            self._frames.append(frame)
            if voiced:
                self._speech_frames += 1
                self._silence_frames = 0
            else:
                self._silence_frames += 1
            if self._silence_frames >= self.min_silence_frames:
                if self._speech_frames >= self.min_speech_frames:
                    events.append(("end", np.concatenate(self._frames)))
                self._drop()
            elif len(self._frames) >= self.max_speech_frames:
                events.append(("end", np.concatenate(self._frames)))
                self._drop()
        return events

    def _drop(self):
        self._frames = []
        self._active = False
        self._speech_frames = 0
        self._silence_frames = 0
        self._pre.clear()
