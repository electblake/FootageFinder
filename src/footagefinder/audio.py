"""FastVideoAssembly's unfused CLAP pipeline using NumPy and ONNX Runtime."""

import av
import numpy as np
from scipy.special import softmax

from .models import session

MODEL = "Xenova/clap-htsat-unfused"
REVISION = "c28f2883575e590e04d3146ff0713c2448d691ba"
RATE = 48000
WINDOW = 10 * RATE
BACKGROUND = ("environmental sounds", "silence")


def audio_windows(path):
    with av.open(str(path)) as video:
        if not video.streams.audio:
            return
        resampler = av.AudioResampler(format="flt", layout="mono", rate=RATE, frame_size=WINDOW)
        for frame in video.decode(audio=0):
            for output in resampler.resample(frame):
                yield output.to_ndarray()[0]
        for output in resampler.resample(None):
            yield output.to_ndarray()[0]


def mel_filters():
    # CLAP's unfused frontend uses 64 area-normalized Slaney bands, 50–14000 Hz.
    step = np.log(6.4) / 27
    mel = np.linspace(50 * 0.015, 15 + np.log(14) / step, 66)
    edges = np.where(mel < 15, mel / 0.015, 1000 * np.exp(step * (mel - 15)))
    freq = np.fft.rfftfreq(1024, 1 / RATE)[:, None]
    slopes = (freq - edges[:-1]) / np.diff(edges)
    triangles = np.maximum(0, np.minimum(slopes[:, :-1], 1 - slopes[:, 1:]))
    return triangles * (2 / (edges[2:] - edges[:-2]))


class Clap:
    def __init__(self, prompts):
        from huggingface_hub import hf_hub_download
        from tokenizers import Tokenizer

        self.prompts = prompts
        candidates = dict.fromkeys((*prompts, *BACKGROUND))
        tokenizer = Tokenizer.from_file(hf_hub_download(MODEL, "tokenizer.json", revision=REVISION))
        tokenizer.enable_padding(pad_id=tokenizer.token_to_id("<pad>"), pad_token="<pad>")
        tokens = tokenizer.encode_batch([f"This is a sound of {p}." for p in candidates])
        self.text = {
            "input_ids": np.array([t.ids for t in tokens], dtype=np.int64),
            "attention_mask": np.array([t.attention_mask for t in tokens], dtype=np.int64),
        }
        self.filters = mel_filters()
        self.window = np.hanning(1025)[:-1]
        self.model = session(hf_hub_download(MODEL, "onnx/model_fp16.onnx", revision=REVISION))

    def features(self, audio):
        # Repeat complete copies of short clips, then zero-pad the remainder.
        repeated = np.tile(audio, WINDOW // len(audio))
        samples = np.pad(repeated, (0, WINDOW - len(repeated)))
        frames = np.lib.stride_tricks.sliding_window_view(
            np.pad(samples, 512, mode="reflect"), 1024
        )[::480]
        power = np.abs(np.fft.rfft(frames * self.window)) ** 2
        db = 10 * np.log10(np.maximum(1e-10, power @ self.filters))
        return db.astype(np.float32)[None, None]

    def classify(self, windows):
        peaks = np.zeros(len(self.prompts))
        for audio in windows:
            logits, = self.model.run(
                ["logits_per_audio"], dict(self.text, input_features=self.features(audio))
            )
            peaks = np.maximum(peaks, softmax(logits[0])[:len(peaks)])
        return dict(zip(self.prompts, peaks.tolist()))
