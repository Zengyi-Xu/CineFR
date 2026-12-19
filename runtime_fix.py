"""Self-check and repair MSVC runtime DLLs for Ollama and bundled llama.cpp runtime.

Some OEM PC-management tools (e.g. HONOR PCManager) inject an old MSVCP140.dll into
new processes, which crashes llama-server / CTranslate2 CUDA and Vulkan backends with
0xc0000005. Keeping VS2022 14.3x+ DLLs beside the executables makes Windows load the
new local copy first, and survives Ollama auto-updates when re-checked at startup.
"""
import ctypes
from ctypes import wintypes as w
import os
from pathlib import Path
import shutil

BASE = Path(__file__).resolve().parent
DLL_NAMES = (
    "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
    "msvcp140_atomic_wait.dll", "msvcp140_codecvt_ids.dll",
    "vcruntime140.dll", "vcruntime140_1.dll", "vcruntime140_threads.dll",
)


class VS_FIXEDFILEINFO(ctypes.Structure):
    _fields_ = [
        ("dwSignature", w.DWORD), ("dwStrucVersion", w.DWORD),
        ("dwFileVersionMS", w.DWORD), ("dwFileVersionLS", w.DWORD),
        ("dwProductVersionMS", w.DWORD), ("dwProductVersionLS", w.DWORD),
        ("dwFileFlagsMask", w.DWORD), ("dwFileFlags", w.DWORD),
        ("dwFileOS", w.DWORD), ("dwFileType", w.DWORD), ("dwFileSubtype", w.DWORD),
        ("dwFileDateMS", w.DWORD), ("dwFileDateLS", w.DWORD),
    ]


def file_version(path):
    if os.name != "nt" or not Path(path).is_file():
        return (0, 0, 0, 0)
    try:
        ver = ctypes.WinDLL("version")
        ver.GetFileVersionInfoSizeW.argtypes = [w.LPCWSTR, ctypes.POINTER(w.DWORD)]
        ver.GetFileVersionInfoSizeW.restype = w.DWORD
        ver.GetFileVersionInfoW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p]
        ver.GetFileVersionInfoW.restype = w.BOOL
        ver.VerQueryValueW.argtypes = [ctypes.c_void_p, w.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(w.UINT)]
        ver.VerQueryValueW.restype = w.BOOL

        dummy = w.DWORD()
        size = ver.GetFileVersionInfoSizeW(str(path), ctypes.byref(dummy))
        if not size:
            return (0, 0, 0, 0)
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(str(path), 0, size, buf):
            return (0, 0, 0, 0)
        ptr = ctypes.c_void_p()
        plen = w.UINT()
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(plen)) or not ptr.value:
            return (0, 0, 0, 0)
        info = VS_FIXEDFILEINFO.from_address(ptr.value)
        ms, ls = info.dwFileVersionMS, info.dwFileVersionLS
        return (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)
    except (OSError, AttributeError):
        return (0, 0, 0, 0)


def ollama_lib_dir():
    if os.environ.get("CINEFR_OLLAMA_DIR"):
        p = Path(os.environ["CINEFR_OLLAMA_DIR"])
        return p / "lib" / "ollama" if (p / "lib" / "ollama").is_dir() else p
    exe = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Ollama/ollama.exe"
    if exe.is_file():
        cand = exe.parent / "lib" / "ollama"
        return cand if cand.is_dir() else None
    found = shutil.which("ollama")
    if found:
        cand = Path(found).resolve().parent / "lib" / "ollama"
        return cand if cand.is_dir() else None
    return None


def _copy_atomic(src, dst):
    tmp = dst.with_name(dst.name + ".cinefr_tmp")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
        return True
    except OSError:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        return False


def _repair_dir(target_dir, sys32, patched, locked):
    for name in DLL_NAMES:
        src = sys32 / name
        sys_ver = file_version(src)
        if sys_ver < (14, 20, 0, 0):
            continue
        dst = target_dir / name
        dst_ver = file_version(dst)
        if dst.is_file() and dst_ver >= sys_ver:
            continue
        if _copy_atomic(src, dst):
            patched.append(str(dst))
        else:
            locked.append(str(dst))


def ensure_ollama_runtime():
    patched, locked = [], []
    if os.name != "nt":
        return {"patched": patched, "locked": locked}
    sys32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    lib = ollama_lib_dir()
    if lib and lib.is_dir():
        _repair_dir(lib, sys32, patched, locked)
        for sub in lib.iterdir():
            if not sub.is_dir():
                continue
            has_old = any((sub / n).is_file() and file_version(sub / n) < file_version(sys32 / n)
                          for n in DLL_NAMES)
            if has_old:
                _repair_dir(sub, sys32, patched, locked)
    proj_rt = BASE / "runtime"
    if proj_rt.is_dir() and (proj_rt / "llama-server.exe").is_file():
        for name in DLL_NAMES:
            if (proj_rt / name).is_file() and file_version(proj_rt / name) >= file_version(sys32 / name):
                continue
            dst = proj_rt / name
            if _copy_atomic(sys32 / name, dst):
                patched.append(str(dst))
            else:
                locked.append(str(dst))
    return {"patched": patched, "locked": locked}


if __name__ == "__main__":
    import json
    res = ensure_ollama_runtime()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if res["patched"]:
        print(f"已修复/补齐 {len(res['patched'])} 个 MSVC 运行库 DLL")
    if res["locked"]:
        print(f"有 {len(res['locked'])} 个 DLL 正被运行中的进程占用，关闭 Ollama 后重跑本脚本即可替换")
