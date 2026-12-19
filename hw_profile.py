"""Hardware-aware web subtitle profiles: 12g / 8g / 6g NVIDIA tiers and cpu/OpenVINO fallback."""
from dataclasses import dataclass, asdict
import ctypes
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import subprocess

BASE = Path(__file__).resolve().parent
CONFIG_PATH = BASE / "cinefr_profile.json"

MILMMT_MODEL = "hf.co/mradermacher/MiLMMT-46-12B-v1.0-GGUF:Q4_K_M"
TG_MODEL = "translategemma:4b"
DEFAULT_POLISH_MODEL = "gemma4:e4b"

TIER_PRESETS = {
    "12g": {
        "asr_variant": "large", "asr_compute_type": "float16", "prefer_large": True,
        "mt_model": MILMMT_MODEL, "mt_num_ctx": 2048, "mt_num_gpu": None,
    },
    "8g": {
        "asr_variant": "turbo", "asr_compute_type": "float16", "prefer_large": False,
        "mt_model": TG_MODEL, "mt_num_ctx": 1024, "mt_num_gpu": None,
    },
    "6g": {
        "asr_variant": "turbo", "asr_compute_type": "int8_float16", "prefer_large": False,
        "mt_model": TG_MODEL, "mt_num_ctx": 1024, "mt_num_gpu": None,
    },
    "cpu": {
        "asr_variant": "turbo", "asr_compute_type": "int8_float16", "prefer_large": False,
        "mt_model": TG_MODEL, "mt_num_ctx": 1024, "mt_num_gpu": 0,
    },
}

TIER_ALIASES = {
    "high": "12g", "12gb": "12g", "12": "12g",
    "mid": "8g", "medium": "8g", "8gb": "8g", "8": "8g",
    "low": "6g", "6gb": "6g", "6": "6g",
    "openvino": "cpu", "igpu": "cpu", "none": "cpu",
}

_cached_vram = None
_cached_profile = None


def read_config():
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_config(_clear_keys=(), **values):
    data = read_config()
    for k in _clear_keys:
        data.pop(k, None)
    for k, v in values.items():
        if v is not None:
            data[k] = v
    tmp = CONFIG_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)
    return data


def normalize_tier(name):
    t = str(name or "auto").strip().lower()
    t = TIER_ALIASES.get(t, t)
    if t not in TIER_PRESETS and t != "auto":
        raise ValueError(f"未知显卡档位: {name}（可选 auto、12g、8g、6g、cpu）")
    return t


def detect_nvidia_vram_gb():
    global _cached_vram
    if _cached_vram is not None:
        return _cached_vram
    vram = 0.0
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            stderr=subprocess.DEVNULL, timeout=5, creationflags=flags, text=True)
        vals = [float(line.strip()) / 1024.0 for line in out.splitlines() if line.strip()]
        if vals:
            vram = max(vals)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    if vram <= 0 and os.name == "nt":
        try:
            drv = ctypes.WinDLL("nvcuda.dll")
            if drv.cuInit(0) == 0:
                dev = ctypes.c_int()
                if drv.cuDeviceGet(ctypes.byref(dev), 0) == 0:
                    mem = ctypes.c_size_t()
                    fn = getattr(drv, "cuDeviceTotalMem_v2", None) or drv.cuDeviceTotalMem
                    if fn(ctypes.byref(mem), dev) == 0:
                        vram = mem.value / (1024.0 ** 3)
        except (OSError, AttributeError):
            pass
    _cached_vram = round(vram, 3)
    return _cached_vram


def tier_from_vram(vram_gb):
    if vram_gb >= 10.0:
        return "12g"
    if vram_gb >= 7.0:
        return "8g"
    if vram_gb >= 4.8:
        return "6g"
    return "cpu"


@dataclass(frozen=True)
class Profile:
    tier: str
    vram_gb: float
    asr_variant: str
    asr_compute_type: str
    prefer_large: bool
    mt_model: str
    mt_num_ctx: int
    mt_num_gpu: int | None

    def to_dict(self):
        return asdict(self)


def get_profile(refresh=False):
    global _cached_profile
    if _cached_profile is not None and not refresh:
        return _cached_profile
    cfg = read_config()
    vram = detect_nvidia_vram_gb()
    tier = normalize_tier(os.environ.get("CINEFR_GPU_PROFILE") or cfg.get("gpu_profile") or "auto")
    if tier == "auto":
        tier = tier_from_vram(vram)
    preset = dict(TIER_PRESETS[tier])
    env_map = {
        "asr_variant": os.environ.get("CINEFR_ASR_VARIANT"),
        "asr_compute_type": os.environ.get("CINEFR_ASR_COMPUTE"),
        "mt_model": os.environ.get("CINEFR_OLLAMA_MODEL") or cfg.get("mt_model"),
        "mt_num_ctx": os.environ.get("CINEFR_MT_NUM_CTX"),
        "mt_num_gpu": os.environ.get("CINEFR_MT_NUM_GPU"),
    }
    for key, val in env_map.items():
        if val is None or val == "":
            continue
        if key in ("mt_num_ctx", "mt_num_gpu"):
            ival = int(val)
            preset[key] = None if (key == "mt_num_gpu" and ival < 0) else max(0, ival)
        else:
            preset[key] = str(val).strip()
    if preset["mt_num_ctx"] <= 0:
        preset["mt_num_ctx"] = 1024
    _cached_profile = Profile(tier=tier, vram_gb=vram, **preset)
    return _cached_profile


def vulkan_igpu_index():
    """Return Vulkan physical-device index of an integrated GPU (non-NVIDIA), or None."""
    if os.name != "nt":
        return None
    try:
        vk = ctypes.WinDLL("vulkan-1.dll")

        class VkApplicationInfo(ctypes.Structure):
            _fields_ = [("sType", w.UINT), ("pNext", ctypes.c_void_p),
                        ("pApplicationName", ctypes.c_char_p), ("applicationVersion", w.UINT),
                        ("pEngineName", ctypes.c_char_p), ("engineVersion", w.UINT),
                        ("apiVersion", w.UINT)]

        class VkInstanceCreateInfo(ctypes.Structure):
            _fields_ = [("sType", w.UINT), ("pNext", ctypes.c_void_p), ("flags", w.UINT),
                        ("pApplicationInfo", ctypes.POINTER(VkApplicationInfo)),
                        ("enabledLayerCount", w.UINT), ("ppEnabledLayerNames", ctypes.c_void_p),
                        ("enabledExtensionCount", w.UINT), ("ppEnabledExtensionNames", ctypes.c_void_p)]

        app = VkApplicationInfo(0, None, b"CineFR", 1, b"CineFR", 1, (1 << 22))
        info = VkInstanceCreateInfo(1, None, 0, ctypes.pointer(app), 0, None, 0, None)
        inst = ctypes.c_void_p()
        vk.vkCreateInstance.argtypes = [ctypes.POINTER(VkInstanceCreateInfo), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        vk.vkCreateInstance.restype = ctypes.c_int
        if vk.vkCreateInstance(ctypes.byref(info), None, ctypes.byref(inst)) != 0 or not inst.value:
            return None
        try:
            vk.vkEnumeratePhysicalDevices.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.UINT), ctypes.c_void_p]
            vk.vkEnumeratePhysicalDevices.restype = ctypes.c_int
            count = w.UINT(0)
            if vk.vkEnumeratePhysicalDevices(inst, ctypes.byref(count), None) != 0 or count.value == 0:
                return None
            arr = (ctypes.c_void_p * count.value)()
            if vk.vkEnumeratePhysicalDevices(inst, ctypes.byref(count), arr) not in (0, 5):
                return None
            vk.vkGetPhysicalDeviceProperties.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            fallback = None
            for idx in range(count.value):
                buf = ctypes.create_string_buffer(1024)
                vk.vkGetPhysicalDeviceProperties(arr[idx], buf)
                _, _, vendor_id, _, dev_type = __import__("struct").unpack_from("<IIIII", buf, 0)
                name = bytes(buf.raw[20:276]).split(b"\x00", 1)[0].decode("utf-8", errors="replace")
                if dev_type == 1 and vendor_id != 0x10DE:
                    return idx
                if fallback is None and vendor_id != 0x10DE and dev_type != 4:
                    fallback = idx
            return fallback
        finally:
            vk.vkDestroyInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            vk.vkDestroyInstance(inst, None)
    except (OSError, AttributeError):
        return None


def polish_model():
    return (os.environ.get("CINEFR_OLLAMA_POLISH_MODEL")
            or read_config().get("polish_model")
            or DEFAULT_POLISH_MODEL)


def mt_style(model):
    return "translategemma" if "translategemma" in str(model).lower() else "milmmt"


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="CineFR 显存档位配置工具")
    parser.add_argument("--json", action="store_true", help="输出当前档位 JSON")
    parser.add_argument("--print-tier", action="store_true", help="只打印档位名")
    parser.add_argument("--write-config", action="store_true", help="写入 cinefr_profile.json")
    parser.add_argument("--gpu-profile", default=None)
    parser.add_argument("--polish-model", default=None)
    parser.add_argument("--mt-model", default=None)
    args = parser.parse_args()
    if args.gpu_profile is not None and args.gpu_profile.strip().lower() != "auto":
        normalize_tier(args.gpu_profile)
    if args.write_config:
        vals = {"gpu_profile": normalize_tier(args.gpu_profile) if args.gpu_profile else None,
                "polish_model": args.polish_model, "mt_model": args.mt_model}
        clear = ("mt_model",) if (args.gpu_profile and not args.mt_model) else ()
        write_config(_clear_keys=clear, **vals)
    if args.print_tier:
        print(get_profile(refresh=True).tier)
    else:
        d = get_profile(refresh=True).to_dict()
        d["polish_model"] = polish_model()
        d["mt_style"] = mt_style(d["mt_model"])
        print(json.dumps(d, ensure_ascii=False))
