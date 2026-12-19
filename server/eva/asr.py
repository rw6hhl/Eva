import numpy as np
import torch
import gigaam
from scipy.signal import resample_poly


class Asr:
    """GigaAM v3 на процессоре. Принимает float32 mono 16 кГц, возвращает текст."""

    def __init__(self, model_name="v3_e2e_ctc", device="cpu"):
        self.model = gigaam.load_model(model_name, device=device)

    def transcribe(self, audio, sample_rate=16000):
        audio = np.asarray(audio, dtype=np.float32)
        if sample_rate != 16000:
            audio = resample_poly(audio, 16000, sample_rate).astype(np.float32)
        if audio.size < 1600:
            return ""
        wav = torch.from_numpy(np.ascontiguousarray(audio))
        wav = wav.to(self.model._device, dtype=torch.float32).unsqueeze(0)
        length = torch.full([1], wav.shape[-1], device=self.model._device)
        with torch.inference_mode():
            encoded, encoded_len = self.model.forward(wav, length)
            text, _ = self.model._decode(encoded, encoded_len, length)[0]
        return text.strip()
