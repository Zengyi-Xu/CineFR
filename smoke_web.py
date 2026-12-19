"""CineFR 网页字幕环境自检与修复工具。

用法（在项目目录运行）：
  .venv\\Scripts\\python.exe smoke_web.py            # 完整自检（含真实模型加载与试跑）
  .venv\\Scripts\\python.exe smoke_web.py --quick    # 快速检查依赖、DLL 和模型文件是否齐全
  .venv\\Scripts\\python.exe smoke_web.py --fix      # 自动修复 DLL、补拉缺失的 Ollama 模型后再自检
"""
import argparse
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import wave

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

if os.name == "nt":
    try:
        _s32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
        for _dll in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
            ctypes.WinDLL(str(_s32 / _dll))
    except OSError:
        pass

import hw_profile
import runtime_fix

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def read_test_wav():
    import numpy as np
    with wave.open(str(BASE / "test_fr.wav")) as f:
        return np.frombuffer(f.readframes(f.getnframes()), dtype="<i2").astype("f") / 32768


def ollama_exe():
    p = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Ollama/ollama.exe"
    if p.is_file():
        return str(p)
    import shutil
    return shutil.which("ollama") or "ollama"


def has_model(tags_data, model_name):
    want = model_name if ":" in model_name else model_name + ":latest"
    for m in tags_data.get("models", []):
        for key in ("name", "model"):
            got = str(m.get(key) or "")
            if got == model_name or got == want:
                return True
    return False


def pull_model(model_name):
    print(f"正在拉取 Ollama 模型 {model_name}（下载较大时请耐心等待）...", flush=True)
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    subprocess.run([ollama_exe(), "pull", model_name], timeout=3600, creationflags=flags)


def run_probe(name, timeout=240):
    """Run a heavy native-model check in a child process so crashes never kill the harness."""
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), "--probe", name],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            cwd=str(BASE), creationflags=flags, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        out_lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("PROBE_RESULT:")]
        detail = out_lines[-1][len("PROBE_RESULT:"):] if out_lines else ""
        err_tail = (proc.stderr or "").strip().splitlines()[-2:] if proc.stderr else []
        err_txt = " | ".join(err_tail)[:220]
        if proc.returncode == 0:
            return True, f"{detail}（耗时 {time.monotonic() - t0:.1f}s）"
        reason = f"子进程退出码 {proc.returncode}" + (f"（原生库崩溃/异常）：{err_txt}" if err_txt else "")
        return False, reason
    except subprocess.TimeoutExpired:
        return False, f"超过 {timeout} 秒未完成，请检查显存/内存是否足够"


def probe_main(kind):
    prof = hw_profile.get_profile(refresh=True)
    if kind == "imports-cuda":
        import faster_whisper
        import ctranslate2
        return "faster-whisper / ctranslate2 导入成功"
    if kind == "imports-core":
        import av
        import numpy
        import openvino
        return "av / numpy / openvino 导入成功"
    if kind == "imports-ovgen":
        import openvino_genai
        return "openvino_genai 导入成功"
    if kind == "asr-cuda":
        from cuda_asr import CudaSpeech
        variant = prof.asr_variant if (BASE / "models" / f"cuda_{prof.asr_variant}" / "model.bin").is_file() else "turbo"
        sp = CudaSpeech(variant, compute_type=prof.asr_compute_type)
        text = sp.decode(read_test_wav(), beams=1, lang="fr")
        del sp
        return f"CUDA ASR {variant}/{prof.asr_compute_type}：{text[:60] or '(未识别出文本，需检查音频模型)'}"
    if kind == "asr-ov":
        import openvino_genai as genai
        import engine
        has_turbo = (BASE / "models" / "turbo" / "openvino_config.json").is_file()
        folder = "turbo" if has_turbo else "speech"
        target = "GPU" if engine.has_ov_gpu() else "CPU"
        pipe = genai.WhisperPipeline(str(BASE / "models" / folder), target)
        r = pipe.generate(read_test_wav().tolist(), language="<|fr|>", task="transcribe", max_new_tokens=80)
        return f"OpenVINO ASR {target}/{folder}：{(r.texts[0] if r.texts else '')[:60]}"
    if kind == "mt":
        import ollama_mt
        tr = ollama_mt.MiLMMTranslator()
        draft = tr.translate("Il voulait un mouton pour manger les pousses de Baobab.", lang="fr")
        tr.close()
        return f"初译（{tr.model}）：{draft}"
    if kind == "polish":
        import ollama_mt
        pol = ollama_mt.QwenPolisher()
        out = pol.polish("De Baobab ?", "来自巴博布？", lang="fr",
                         history_pairs=[("Il veut manger les pousses de Baobab.", "他想吃猴面包树的嫩芽。")])
        model = pol.model
        pol.close()
        return f"润色（{model}）：{out}"
    raise ValueError(kind)


def main():
    parser = argparse.ArgumentParser(description="CineFR 网页字幕自检")
    parser.add_argument("--quick", action="store_true", help="跳过模型加载试跑")
    parser.add_argument("--fix", action="store_true", help="自动修复 DLL 并补拉缺失模型")
    parser.add_argument("--probe", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.probe:
        try:
            res = probe_main(args.probe)
            print("PROBE_RESULT:" + res, flush=True)
            return 0
        except Exception as exc:
            print(f"PROBE_ERROR: {type(exc).__name__}: {str(exc)[:300]}", flush=True)
            return 2

    fails, warns = [], []

    def ok(msg):
        print(f"[OK] {msg}", flush=True)

    def warn(msg):
        warns.append(msg)
        print(f"[警告] {msg}", flush=True)

    def fail(msg):
        fails.append(msg)
        print(f"[失败] {msg}", flush=True)

    print("=== 1/6 档位与运行配置 ===", flush=True)
    prof = hw_profile.get_profile(refresh=True)
    cfg_exists = hw_profile.CONFIG_PATH.is_file()
    print(f"档位: {prof.tier}（检测到 N 卡显存 {prof.vram_gb:.2f} GiB，配置文件存在: {cfg_exists}）")
    print(f"ASR: {prof.asr_variant} / {prof.asr_compute_type}；初译: {prof.mt_model} "
          f"(num_ctx={prof.mt_num_ctx}, num_gpu={prof.mt_num_gpu})；润色: {hw_profile.polish_model()}")

    print("=== 2/6 MSVC 运行库 DLL 自检 ===", flush=True)
    res = runtime_fix.ensure_ollama_runtime()
    if res["patched"]:
        ok(f"已补齐/替换 {len(res['patched'])} 个新版 MSVC DLL（防 OEM 电脑管家旧 DLL 注入导致崩溃）")
    if res["locked"]:
        warn(f"{len(res['locked'])} 个 DLL 正被进程占用无法替换；请退出托盘 Ollama 后重跑 smoke_web.py --fix")
    if not res["patched"] and not res["locked"]:
        ok("Ollama / 项目运行库 MSVC DLL 版本正常")

    print("=== 3/6 Python 依赖导入检查（子进程隔离） ===", flush=True)
    for label, probe_name, hint in (
        ("核心依赖", "imports-core", "pip install -r requirements-web.txt"),
        ("OpenVINO 生成库", "imports-ovgen", "pip install -r requirements-web.txt"),
    ):
        good, info = run_probe(probe_name, timeout=60)
        if good:
            ok(info)
        else:
            fail(f"{label}导入失败：{info}。请运行 .venv\\Scripts\\python.exe -m {hint}")
    if prof.tier != "cpu":
        good, info = run_probe("imports-cuda", timeout=60)
        if good:
            ok(info)
        else:
            fail(f"CUDA ASR 依赖导入失败：{info}。请运行 .venv\\Scripts\\python.exe -m pip install --only-binary=:all: -r requirements-cuda.txt")

    print("=== 4/6 语音识别（ASR）检查 ===", flush=True)
    use_cuda_asr = prof.tier != "cpu"
    if use_cuda_asr:
        model_file = BASE / "models" / f"cuda_{prof.asr_variant}" / "model.bin"
        if not model_file.is_file():
            model_file = BASE / "models" / "cuda_turbo" / "model.bin"
        if not model_file.is_file():
            fail(f"缺少 CUDA ASR 模型文件 {model_file}，请重跑 setup_web.ps1 下载")
        elif not args.quick:
            good, info = run_probe("asr-cuda", timeout=240)
            (ok if good else fail)(info if good else f"CUDA ASR 试跑失败：{info}。可尝试重跑 setup_web.ps1，或检查 NVIDIA 驱动/CUDA 依赖")
    else:
        has_turbo = (BASE / "models" / "turbo" / "openvino_config.json").is_file()
        has_small = (BASE / "models" / "speech" / "openvino_config.json").is_file()
        if not (has_turbo or has_small):
            fail("缺少 OpenVINO Whisper 模型，请重跑 setup_web.ps1 下载 models/turbo")
        elif not args.quick:
            good, info = run_probe("asr-ov", timeout=240)
            (ok if good else fail)(info if good else f"OpenVINO ASR 试跑失败：{info}")

    print("=== 5/6 Ollama 服务与模型文件 ===", flush=True)
    import ollama_mt
    try:
        ollama_mt.ensure_main_server()
        tags = ollama_mt._request(ollama_mt.MAIN_PORT, "/api/tags", timeout=10)
        ver = ollama_mt._request(ollama_mt.MAIN_PORT, "/api/version", timeout=5).get("version")
        ok(f"主 Ollama ({ollama_mt.MAIN_PORT}) 在线，版本 {ver}")
    except Exception as exc:
        fail(f"Ollama 主服务不可用：{str(exc)[:200]}。请先启动 Ollama（运行 ollama app.exe 或托盘图标）")
        print(f"\n汇总：失败 {len(fails)} 项，警告 {len(warns)} 项", flush=True)
        return 1

    pm = hw_profile.polish_model()
    for label, model_name in (("初译", prof.mt_model), ("润色", pm)):
        if not has_model(tags, model_name) and args.fix:
            try:
                pull_model(model_name)
                tags = ollama_mt._request(ollama_mt.MAIN_PORT, "/api/tags", timeout=10)
            except Exception as exc:
                warn(f"自动拉取 {model_name} 失败：{str(exc)[:120]}")
        if has_model(tags, model_name):
            ok(f"{label}模型 {model_name} 已拉取")
        else:
            fail(f"{label}模型 {model_name} 未拉取。请在 PowerShell 执行：ollama pull {model_name}（或重跑 smoke_web.py --fix）")

    print("=== 6/6 翻译与润色实测 ===", flush=True)
    if args.quick:
        print("（--quick 模式，跳过模型加载试跑）")
    else:
        good, info = run_probe("mt", timeout=240)
        (ok if good else fail)(info if good else f"初译试跑失败：{info}。请检查显存/内存，或执行 ollama pull {prof.mt_model}")
        good, info = run_probe("polish", timeout=240)
        if good:
            ok(info)
        else:
            warn(f"润色试跑未通过（会退回显示初译，字幕仍可用）：{info}。详见 cache/ollama-polish.log")

    print(f"\n=== 汇总：失败 {len(fails)} 项，警告 {len(warns)} 项 ===", flush=True)
    if fails:
        print("存在失败项，请按上面提示修复后重跑本脚本（可先用 --fix 自动修复 DLL 和缺失模型）。", flush=True)
        return 1
    print("核心链路自检通过！启动方法：双击 CineFR-Web.cmd，然后在 Edge 加载扩展并刷新 B 站视频页。", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
