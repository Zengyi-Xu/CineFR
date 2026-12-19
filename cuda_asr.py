"""Local CTranslate2 CUDA speech recognition. No network access at inference."""
import ctypes
import os
from pathlib import Path

if os.name == "nt":
    try:
        _system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
        for _dll in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
            ctypes.WinDLL(str(_system32 / _dll))
    except OSError:
        pass
import sys
import sysconfig

BASE = Path(__file__).resolve().parent
_dll_dirs = []


def cuda_name():
    if sys.platform != "win32":
        return None
    try:
        drv = ctypes.WinDLL("nvcuda.dll")
        count = ctypes.c_int()
        if drv.cuInit(0) or drv.cuDeviceGetCount(ctypes.byref(count)) or not count.value:
            return None
        label = ctypes.create_string_buffer(256)
        if not drv.cuDeviceGetName(label, len(label), 0):
            return label.value.decode(errors="replace")
    except (OSError, AttributeError):
        pass
    return None


def load_dlls():
    if _dll_dirs or sys.platform != "win32":
        return
    root = Path(sysconfig.get_path("purelib")) / "nvidia"
    bins = [root / name / "bin" for name in ("cuda_runtime", "cuda_nvrtc", "cublas", "cudnn")]
    for path in bins:
        if path.is_dir():
            _dll_dirs.append(os.add_dll_directory(str(path)))
            os.environ["PATH"] = str(path) + os.pathsep + os.environ["PATH"]
    for name in ("cublas64_12.dll","cudnn_ops64_9.dll","cudnn_cnn64_9.dll"):
        if not any((p/name).is_file() for p in bins):
            raise RuntimeError(f"缺少 {name}，请运行 setup_cuda.cmd")


class CudaSpeech:
    def __init__(self, variant, compute_type="float16"):
        load_dlls()
        from faster_whisper import WhisperModel
        if compute_type not in ("float16", "int8_float16", "int8"):
            raise ValueError(f"不支持的 compute_type: {compute_type}")
        model_dir = BASE / "models" / ("cuda_" + variant)
        if not (model_dir / "model.bin").is_file():
            raise RuntimeError(f"未安装 {variant} 模型，请运行 setup_web.ps1 或 setup_cuda.cmd")
        self.compute_type = compute_type
        self.model = WhisperModel(str(model_dir), device="cuda", device_index=0,
                                  compute_type=compute_type, cpu_threads=3,
                                  local_files_only=True, num_workers=1)

    def decode(self, audio, context=(), beams=1, lang="fr"):
        hint = " ".join(context[-2:])[-165:].strip() or None
        segments, _ = self.model.transcribe(
            audio, language=lang or "fr", task="transcribe", beam_size=beams, best_of=1,
            temperature=0., condition_on_previous_text=False, initial_prompt=hint,
            without_timestamps=True, vad_filter=False, max_new_tokens=80,
            word_timestamps=False)
        segments = list(segments)
        return " ".join(s.text.strip() for s in segments).strip()
