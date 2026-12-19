"""Offline inference. Each pipeline is used by only one worker at a time."""
import os
import re
import unicodedata
from pathlib import Path
from time import perf_counter
import wave

import numpy as np
import hw_profile
from ollama_mt import MiLMMTranslator, QwenPolisher
from french import key, normalize_idiom, review
import story_cards

BASE = Path(__file__).resolve().parent
os.environ["OPENVINO_TELEMETRY_DISABLED"] = "1"


def has_ov_gpu():
    try:
        import openvino as ov
        return any(d.startswith("GPU") for d in ov.Core().available_devices)
    except Exception:
        return False


def gpu_name():
    import openvino as ov
    core = ov.Core()
    if not any(d.startswith("GPU") for d in core.available_devices):
        raise RuntimeError("OpenVINO 未找到核显。请检查 Intel 显卡驱动，或手动选择 CPU。")
    return core.get_property("GPU", "FULL_DEVICE_NAME")


def read_sample():
    with wave.open(str(BASE / "test_fr.wav")) as f:
        assert (f.getframerate(), f.getsampwidth(), f.getnchannels()) == (16000, 2, 1)
        return np.frombuffer(f.readframes(f.getnframes()), dtype="<i2").astype("f") / 32768


def configured_story_text():
    """Only an explicitly selected card is used by Qwen4; never auto-select one."""
    chosen = os.environ.get("CINEFR_STORY", "").strip()
    if not chosen or chosen.lower() in ("off", "none", "0"):
        return ""
    try:
        card = story_cards.load_card(chosen)
        return story_cards.prompt_text(card) if card else ""
    except (OSError, ValueError):
        return ""


def remove_overlap(previous, current):
    """Only called when adjacent windows shared audio."""
    words = current.split()
    prior = previous.split()
    def key(seq):
        return re.sub(r"[^\wÀ-ÿ]", "", " ".join(seq).casefold())
    for n in range(min(len(prior), len(words), 8), 0, -1):
        suffix = key(prior[-n:])
        if len(suffix) >= 4 and suffix == key(words[:n]):
            return " ".join(words[n:])
    return current


_LABEL = r"sous[\s‐‑‒–—-]*titr(?:ages?|es?)"
_CREDIT = re.compile(
    rf"(?<!\w){_LABEL}\s*[:：‐‑‒–—-]?\s*(?:(?:par|de)\s+)?(?:la\s+)?"
    r"(?:soci[ée]t[ée]\s+)?radio[\s‐‑‒–—-]*canada\b[.。…!]*", re.I)
_CREDIT_ONLY = re.compile(
    rf"{_LABEL}(?:\s*[:：‐‑‒–—-]?\s*(?:"
    r"(?:réalisés?|réalisées?|créés?)?\s*par\s+.{1,75}|"
    r"(?:la\s+)?communauté\s+d['’]amara\.org|"
    r"(?:fr|français|france télévisions|soci[ée]t[ée])"
    r"))?[\s.?!…:：-]*", re.I)


def clean_transcript(text, lang="fr"):
    text = unicodedata.normalize("NFC", text).strip(' \t\r\n«»"')
    if lang == "fr":
        text = _CREDIT.sub("",text).strip(' \t\r\n«»"')
        if _CREDIT_ONLY.fullmatch(text):
            return ""
    if re.fullmatch(r"[\[(].*?[\])]|[♪♫…\s.‐‑‒–—-]*",text):
        return ""
    # Truncated audio can cause Whisper to emit the same long clause several times.
    return re.sub(r"(?i)^(.{18,}?)(?:\s+\1)+[.?!…]?$", r"\1", text)


class SpeechGate:
    """Check each candidate clip locally before it can seed Whisper's context."""
    def __init__(self):
        import openvino as ov
        path = BASE / "models/vad/silero_vad_16k_sequence.onnx"
        self.net = ov.Core().compile_model(str(path),"CPU",{"INFERENCE_NUM_THREADS":1})

    def accepts(self, audio):
        if len(audio)<1024:
            return False
        # Silero expects 32 ms frames with 4 ms of left context at 16 kHz.
        x = np.pad(np.asarray(audio,dtype=np.float32),(64,(-len(audio))%512))
        frames = np.ascontiguousarray(np.lib.stride_tricks.sliding_window_view(x,576)[::512])
        zeros = np.zeros((1,1,128),dtype=np.float32)
        scores = self.net([frames,zeros,zeros])[0].ravel()
        # Allow brief words. A single high-scoring transient isn't sufficient.
        return bool(scores.max()>=.62 and np.count_nonzero(scores>=.40)>=3)


class Models:
    def __init__(self, device, status=print, enhanced=True, background=False, prefer_large=False, profile=None):
        from concurrent.futures import ThreadPoolExecutor
        from cuda_asr import cuda_name, CudaSpeech
        self.profile = profile or hw_profile.get_profile()
        self.device = device
        self.enhanced = enhanced
        self.mt = self.polisher = self.gate = self.corrector = self.full = None
        self.mt_name = "MiLMMT-12B"
        self.review_error = ""
        self.corrector_name = ""
        self.review_window = 3.0
        self.story_text = configured_story_text()
        label = cuda_name() if device in ("AUTO","CUDA") else None
        if device == "CUDA" and not label:
            raise RuntimeError("CUDA 未检测到 NVIDIA 设备，检查设备管理器后重试。")
        self.actual = ("CUDA" if label else ("GPU" if has_ov_gpu() else "CPU")) if device=="AUTO" else device
        self.asr_name = "Whisper Turbo"
        self.pool = ThreadPoolExecutor(3, thread_name_prefix="cinefr-load")
        self.extra = None
        self.large_load = None
        try:
            self.ov_device = "CPU" if self.actual=="CPU" else "GPU"
            self.cache = BASE / "cache" / self.ov_device
            self.cache.mkdir(parents=True, exist_ok=True)
            self.mt_load = self.pool.submit(self._load_translation)
            if self.actual == "CUDA":
                try:
                    status(f"正在预热 CUDA · {label}")
                    if not enhanced:
                        variants = []
                        if prefer_large:
                            variants.append(("large", "float16"))
                        variants.append((self.profile.asr_variant, self.profile.asr_compute_type))
                        variants.append(("turbo", "int8_float16"))
                        seen, last_err = set(), None
                        self.speech = None
                        for vname, ctype in variants:
                            if (vname, ctype) in seen:
                                continue
                            seen.add((vname, ctype))
                            try:
                                self.speech = CudaSpeech(vname, compute_type=ctype)
                                self.speech.decode(read_sample(),beams=1)
                                self.asr_name = ("Whisper large-v3" if vname == "large" else "Whisper Turbo") + (
                                    "" if ctype == "float16" else " INT8")
                                break
                            except Exception as exc:
                                last_err = exc
                        if self.speech is None:
                            raise last_err or RuntimeError("无可用 CUDA 识别模型")
                    else:
                        self.speech = CudaSpeech("turbo")
                        self.speech.decode(read_sample(),beams=1)
                except Exception as exc:
                    if device != "AUTO":
                        raise
                    self.actual = "GPU" if has_ov_gpu() else "CPU"
                    status("CUDA 不可用，切换至核显/CPU · " + str(exc)[:100])
            target = self.actual
            self.name = label if target=="CUDA" else (gpu_name() if target=="GPU" else "CPU")
            if target!="CUDA":
                import openvino_genai as genai
                status(f"正在加载 Whisper large-v3-turbo · {self.name}")
                try:
                    self.speech = genai.WhisperPipeline(str(BASE/"models/turbo"),target,CACHE_DIR=str(self.cache))
                except (OSError,RuntimeError,ValueError):
                    self.asr_name = "备用 Whisper small"
                    self.speech = genai.WhisperPipeline(str(BASE/"models/speech"),target,CACHE_DIR=str(self.cache))
            try:
                self.gate = SpeechGate()
            except (ImportError, RuntimeError, OSError, ValueError):
                self.name += " · 仅基础人声检测"
            if target!="CUDA":
                self.recognize(read_sample())
            if enhanced:
                if target=="CUDA":
                    self.large_load = self.pool.submit(self._load_large)
                self.extra = self.pool.submit(self._load_review)
            if not background:
                self.wait_ready()
        except BaseException:
            self.close()
            raise

    def _load_translation(self):
        self.mt = MiLMMTranslator()
        mt_label = "TranslateGemma-4B" if self.mt.style == "translategemma" else "MiLMMT-12B"
        self.mt_name = mt_label
        self.mt.translate("Bonjour, comment allez-vous ?", lang="fr")
        try:
            polisher = QwenPolisher()
            self.polisher = polisher
            p_label = str(self.polisher.model).split(":")[0] + "润色"
            self.mt_name = f"{mt_label} + {p_label}"
        except Exception as exc:
            self.polisher = None
            self.review_error = "润色未就绪，暂用初译: " + str(exc)[:100]
            print(self.review_error, flush=True)

    def _load_large(self):
        try:
            from cuda_asr import CudaSpeech
            large = CudaSpeech("large")
            large.decode(read_sample(),beams=3)
            self.full = large
        except Exception as exc:
            self.review_error = str(exc)[:100]

    def _load_review(self):
        preference = os.environ.get("CINEFR_REVIEW", "auto").strip().lower()
        qwen4_error = ""
        if preference != "qwen3" and self.actual == "CUDA":
            try:
                # Let the second Whisper pass finish claiming its VRAM before
                # starting the much larger reviewer; concurrent loads can OOM.
                if getattr(self, "large_load", None) is not None:
                    self.large_load.result()
                from strata_review import StrataReview
                pipe = StrataReview()
                try:
                    review(pipe, "Bonsoir, comment allez-vous ?", "", ())
                    pipe.reserve_vram()
                except BaseException:
                    pipe.close()
                    raise
                self.corrector = pipe
                self.corrector_name = "Qwen4-35B-A3B IQ3_XXS"
                # A 35B prefill is slower than Qwen3; still accept a timely revision.
                self.review_window = 12.0
                return
            except Exception as exc:
                qwen4_error = str(exc)[:160]
                self.review_error = "Qwen4: " + qwen4_error
                if preference == "qwen4":
                    return
        try:
            import openvino_genai as genai
            pipe = genai.LLMPipeline(str(BASE/"models/review"),self.ov_device,CACHE_DIR=str(self.cache))
            review(pipe,"Bonsoir, comment allez-vous ?","",())
            self.corrector = pipe
            self.corrector_name = "Qwen3-4B"
            self.review_window = 3.0
        except Exception as exc:
            self.review_error = ((qwen4_error + " / ") if qwen4_error else "") + str(exc)[:160]

    def wait_ready(self):
        self.mt_load.result()
        if self.extra:
            self.extra.result()
        if self.large_load:
            self.large_load.result()

    def description(self):
        extra = ""
        if self.enhanced:
            loading = not self.extra.done() or (self.large_load and not self.large_load.done())
            extra = " · 复核预热中" if loading else ""
            if self.full:
                extra += " · large-v3"
            if self.corrector:
                extra += " · " + (self.corrector_name or "已加载复核")
            if not loading and not self.corrector:
                extra += " · 复核未启用"
            elif not loading and self.actual=="CUDA" and not self.full:
                extra += " · Turbo 复听"
        mt = self.mt_name if self.mt_load.done() else "翻译预热中"
        prefix = "CUDA · " if self.actual=="CUDA" else ""
        if self.device=="AUTO" and self.actual!="CUDA":
            prefix = ("自动选用核显 · " if self.actual == "GPU" else "自动选用CPU · ")
        return f"{prefix}{self.name} · {self.asr_name} · {mt}{extra}"

    def close(self):
        self.pool.shutdown(wait=True)
        mt, self.mt = self.mt, None
        if mt is not None:
            try:
                mt.close()
            except Exception:
                pass
        polisher, self.polisher = self.polisher, None
        if polisher is not None:
            try:
                polisher.close()
            except Exception:
                pass
        corrector, self.corrector = self.corrector, None
        if corrector is not None and hasattr(corrector, "close"):
            try:
                corrector.close()
            except Exception:
                pass
        self.speech = self.full = None

    def recognize(self, samples, context=(), second=False, preview=False, lang="fr"):
        buf = np.asarray(samples, dtype="f")
        peak = np.max(np.abs(buf), initial=0.)
        if peak < .001:
            return ""
        if not second and self.gate is not None and not self.gate.accepts(buf):
            return ""
        buf = buf * min(.85 / peak, 12.)
        if self.actual=="CUDA":
            if second:
                return clean_transcript((self.full or self.speech).decode(buf,beams=3,lang=lang), lang)
            return clean_transcript(self.speech.decode(buf,context,beams=1 if preview else 2,lang=lang), lang)
        opts = {}
        if second:
            opts["num_beams"] = 3
        elif context:
            opts["initial_prompt"] = " ".join(context[-2:])[-165:]
        result = self.speech.generate(buf.tolist(), language=f"<|{lang}|>", task="transcribe",
                                      max_new_tokens=80, return_timestamps=False, **opts)
        return clean_transcript(result.texts[0], lang) if result.texts else ""

    def correct(self, fr, second, context):
        if not self.corrector or len(key(fr).split()) < 3:
            return fr
        return clean_transcript(review(self.corrector,fr,normalize_idiom(second),context,self.story_text)) or fr

    def translate(self, sentence, previous="", story="", lang="fr", history_pairs=None):
        clean = clean_transcript(sentence, lang).replace("<|", "").replace("|>", "")
        if not clean.strip():
            return ""
        if getattr(self, "mt_load", None) is not None:
            self.mt_load.result()
        if self.mt is None:
            raise RuntimeError("初译模型未就绪")
        zh = self.mt.translate(clean, "", "", lang=lang)
        polisher = getattr(self, "polisher", None)
        if zh and polisher is not None:
            story_text = story if story is not None else getattr(self, "story_text", "")
            zh = polisher.polish(clean, zh, previous=previous, story=story_text, lang=lang, history_pairs=history_pairs)
        return zh


if __name__ == "__main__":
    import sys
    start = perf_counter()
    m = Models(sys.argv[1] if len(sys.argv)>1 else "GPU")
    print("load", round(perf_counter()-start, 3))
    for _ in range(2):
        t = perf_counter()
        fr = m.recognize(read_sample())
        mid = perf_counter()
        zh = m.translate(fr)
        print(fr, zh, "ASR %.3fs MT %.3fs" % (mid-t, perf_counter()-mid), flush=True)
