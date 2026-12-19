"""Ollama MiLMMT translation (raw prompt) and Gemma 4 subtitle polishing on local GPUs."""
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import time

MODEL = os.environ.get("CINEFR_OLLAMA_MODEL", "hf.co/mradermacher/MiLMMT-46-12B-v1.0-GGUF:Q4_K_M")
POLISH_MODEL = os.environ.get("CINEFR_OLLAMA_POLISH_MODEL", "gemma4:e4b")
POLISH_CTX = int(os.environ.get("CINEFR_POLISH_CTX", "32768"))
HISTORY_PAIRS = 8
MAIN_PORT = 11434
POLISH_PORT = 11435

SRC_NAMES = {
    "fr": "French",
    "en": "English",
    "es": "Spanish",
    "pt": "Portuguese",
    "it": "Italian",
    "ru": "Russian",
    "ja": "Japanese",
    "ko": "Korean",
    "zh": "Chinese (Simplified)",
}
TARGET_NAME = SRC_NAMES["zh"]
OLLAMA_EXE = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Ollama/ollama.exe"


def _models_dir():
    if os.environ.get("OLLAMA_MODELS"):
        return os.environ["OLLAMA_MODELS"]
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _ = winreg.QueryValueEx(key, "OLLAMA_MODELS")
            if value:
                return os.path.expandvars(value)
    except OSError:
        pass
    return str(Path.home() / ".ollama" / "models")


def _ollama_exe():
    if OLLAMA_EXE.is_file():
        return str(OLLAMA_EXE)
    import shutil
    found = shutil.which("ollama")
    if not found:
        raise RuntimeError("未找到 ollama.exe")
    return found


def _request(port, path, payload=None, timeout=60):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("POST" if body is not None else "GET", path, body=body,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status != 200:
            raise RuntimeError(f"Ollama({port}) HTTP {resp.status}: {raw.decode('utf-8', errors='replace')[:200]}")
        return json.loads(raw)
    finally:
        conn.close()


def _is_up(port):
    try:
        data = _request(port, "/api/version", timeout=2)
        return isinstance(data, dict) and "version" in data
    except (OSError, RuntimeError, ValueError, http.client.HTTPException):
        return False


def _spawn_serve(port, extra_env, log_name, timeout=45):
    env = dict(os.environ)
    env.update(extra_env)
    env["OLLAMA_HOST"] = f"http://127.0.0.1:{port}"
    env["OLLAMA_MODELS"] = _models_dir()
    log_path = Path(__file__).resolve().parent / "cache" / log_name
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = open(log_path, "ab", buffering=0)
    creationflags = subprocess.CREATE_NO_WINDOW
    if hasattr(subprocess, "DETACHED_PROCESS"):
        creationflags |= subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen([_ollama_exe(), "serve"], env=env, stdout=log_file, stderr=subprocess.STDOUT,
                         cwd=str(Path(_ollama_exe()).parent), creationflags=creationflags,
                         stdin=subprocess.DEVNULL)
    finally:
        log_file.close()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _is_up(port):
            return
        time.sleep(0.5)
    raise RuntimeError(f"Ollama({port}) 启动超时，详见 cache/{log_name}")


def ensure_main_server(port=MAIN_PORT):
    if not _is_up(port):
        _spawn_serve(port, {"OLLAMA_KV_CACHE_TYPE": "q4_0", "OLLAMA_FLASH_ATTENTION": "true"}, "ollama-main.log")


def ensure_polish_server(port=POLISH_PORT):
    if not _is_up(port):
        _spawn_serve(port, {
            "CUDA_VISIBLE_DEVICES": "-1",
            "OLLAMA_LLM_LIBRARY": "vulkan",
            "OLLAMA_VULKAN": "1",
            "OLLAMA_IGPU_ENABLE": "1",
            "GGML_VK_VISIBLE_DEVICES": "0",
            "OLLAMA_KV_CACHE_TYPE": "q4_0",
            "OLLAMA_FLASH_ATTENTION": "true",
            "OLLAMA_NUM_PARALLEL": "1",
            "OLLAMA_CONTEXT_LENGTH": str(POLISH_CTX),
            "OLLAMA_KEEP_ALIVE": "5m",
            "OLLAMA_MAX_LOADED_MODELS": "1",
        }, "ollama-polish.log")


class MiLMMTranslator:
    """Pure per-line translation using MiLMMT's exact official raw completion prompt."""

    def __init__(self, port=MAIN_PORT, model=MODEL):
        self.port, self.model = port, model
        ensure_main_server(port)
        _request(port, "/api/generate", {
            "model": model, "prompt": "Translate this from French to Chinese (Simplified):\nFrench: Bonjour\nChinese (Simplified):",
            "raw": True, "stream": False, "keep_alive": "5m",
            "options": {"temperature": 0, "top_k": 1, "num_predict": 16, "num_ctx": 2048},
        }, timeout=90)

    def translate(self, text, previous="", story="", lang="fr"):
        src = SRC_NAMES.get(lang, SRC_NAMES["fr"])
        text = str(text or "").strip()
        if not text:
            return ""
        prompt = f"Translate this from {src} to {TARGET_NAME}:\n{src}: {text}\n{TARGET_NAME}:"
        data = _request(self.port, "/api/generate", {
            "model": self.model, "prompt": prompt, "raw": True, "stream": False, "keep_alive": "5m",
            "options": {
                "temperature": 0, "top_k": 1, "num_predict": 128, "num_ctx": 2048,
                "stop": ["\nTranslate this from", f"\n{src}:"],
            },
        }, timeout=60)
        out = str(data.get("response") or "").strip()
        out = re.sub(rf"^(?:{re.escape(TARGET_NAME)}|Chinese|中文(?:简体)?)\s*[：:]\s*", "", out).strip()
        lines = [line.strip() for line in out.splitlines()
                 if line.strip() and not line.startswith("Translate this from") and not line.strip().startswith(src + ":")]
        out = re.sub(r"\s+", " ", " ".join(lines)).strip()
        if not out or len(out) > max(60, len(text) * 3) or "<|" in out or "Translate this from" in out:
            raise RuntimeError(f"MiLMMT 返回异常译文: {out[:80]!r}")
        return out

    def close(self):
        try:
            _request(self.port, "/api/generate", {"model": self.model, "prompt": "", "keep_alive": 0}, timeout=10)
        except Exception:
            pass


def relevant_story(story, text, brief_limit=180, max_terms=8, lang=None):
    """Keep only the glossary entries whose source form appears in this line."""
    story = str(story or "").strip()
    if not story:
        return ""
    text = str(text or "")
    word_bounded = lang in ("fr", "en", "es", "pt", "it", "ru")

    def hit(src):
        if word_bounded:
            return bool(re.search(r"(?<!\w)" + re.escape(src) + r"(?!\w)", text, re.I))
        return src.casefold() in text.casefold()

    pairs, briefs = [], []
    for line in story.splitlines():
        s = line.strip()
        if not s:
            continue
        if "→" in s and not s.startswith("固定译名"):
            for item in s.split("；"):
                if "→" in item:
                    src, _, dst = item.partition("→")
                    src, dst = src.strip(), dst.strip()
                    if src and dst and hit(src):
                        pairs.append(f"{src} → {dst}")
        elif not s.startswith("固定译名"):
            briefs.append(s)
    picked, seen = [], set()
    for item in pairs:
        if item not in seen:
            seen.add(item)
            picked.append(item)
        if len(picked) >= max_terms:
            break
    out = []
    if briefs:
        out.append("背景：" + " ".join(briefs)[:brief_limit])
    if picked:
        out.append("本句固定译名（源文已出现，必须采用右侧译名）：" + "；".join(picked))
    return "\n".join(out)


class QwenPolisher:
    """Instruction-following subtitle polish (default Gemma 4 E4B) on the Intel Vulkan Ollama instance."""

    def __init__(self, port=POLISH_PORT, model=POLISH_MODEL):
        self.port, self.model = port, model
        ensure_polish_server(port)
        self.polish("Bonjour.", "你好。", "", "", "fr", warm=True)

    def polish(self, text, draft, previous="", story="", lang="fr", warm=False, history_pairs=None):
        draft = str(draft or "").strip()
        if not draft:
            return draft
        story = relevant_story(story, text, lang=lang)
        lang_rule = (
            "法语口语中句首或独立的 ben、bah、bon、eh bien、bof 常是语气词（嗯/那个/好吧），不是人名 Ben。"
            "两个具体改法示范：① 上一句对照是“Il voulait manger les pousses de Baobab. / 他想要吃猴面包树的嫩芽”，"
            "下一句“De Baobab ? Oui !”初译“来自巴奥巴布？是的！”→ 应改为“猴面包树嫩芽吗？是的！”，顺承上文所指，不要译成“来自……”。"
            "② 源文“Ben, sa planète, elle...”初译“本，他的星球，它……”→ 应改为“嗯，他的那颗星球……”，把主语重复融合掉，去掉生硬句尾“它……”。"
            "示范只学改法与语气，用词必须严格贴合当前源句内容。"
            if lang == "fr" else
            "口语中的语气填充词按语气处理，不要音译成人名；避免生硬的代词重复，用自然语序融合主语。"
        )
        system = ("你是专业的多语种影视字幕润色校对。根据用户给出的源文、初译、前几句源文与译文对照和参考资料，修正中文译文中的错译、漏译、"
                  "生硬表达和专名误译，保持原意、语气、人称和时态。短句或省略句要结合前几句判断指代：上一句提到的植物、物品或概念在下一句追问同一对象时，"
                  "沿用前句已确认的中文说法，不能当成地名或人名音译。" + lang_rule +
                  "参考资料只供理解背景与核对其中出现的固定译名，不要把参考资料里的话补进译文。"
                  "只输出润色后的一句中文译文，不要解释、不要编号、不要加引号、不要分成多句。")
        parts = [f"源文：{text}", f"初译：{draft}"]
        pairs = [(str(f).strip(), str(z).strip()) for f, z in (history_pairs or ()) if str(f or "").strip() and str(z or "").strip()][-HISTORY_PAIRS:]
        if pairs:
            hist = "\n".join(f"源：{f}\n译：{z}" for f, z in pairs)
            parts.append(f"前几句源文与译文对照（仅供判断指代与词义，不要照抄或合并进当前句）：\n{hist}")
        else:
            if isinstance(previous, (list, tuple)):
                previous = "\n".join(str(x) for x in previous[-4:])
            previous = str(previous or "").strip()[-200:]
            if previous:
                parts.append(f"前文参考（仅供理解指代，不要翻译）：\n{previous}")
        if story:
            parts.append(f"参考资料：\n{story}")
        parts.append("润色后：")
        try:
            data = _request(self.port, "/api/chat", {
                "model": self.model,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": "\n".join(parts)}],
                "think": False, "stream": False, "keep_alive": "5m",
                "options": {"temperature": 0.1, "num_predict": 128, "num_ctx": POLISH_CTX, "presence_penalty": 0},
            }, timeout=120 if warm else 30)
            out = str((data.get("message") or {}).get("content") or "").strip()
            out = out.replace("```", "").strip()
            if out.startswith("“") and out.endswith("”") and out.count("“") == 1 and out.count("”") == 1:
                out = out[1:-1].strip()
            elif out.startswith('"') and out.endswith('"') and out.count('"') == 2:
                out = out[1:-1].strip()
            out = re.sub(r"^(?:润色后|润色结果|中文译文|译文|中文)\s*[：:]\s*", "", out).strip()
            if out.count("“") > out.count("”"):
                out += "”" * (out.count("“") - out.count("”"))
            ratio = len(out) / max(1, len(draft))
            if (not out or "\n" in out or ratio < 0.4 or ratio > 2.4 or len(out) > max(60, len(draft) * 2.2)
                    or re.search(r"源文|初译|参考资料|润色后|【|】|<\||\|>", out)):
                return draft
            return out
        except Exception as exc:
            if not warm:
                print(f"Polish failed, keeping draft: {str(exc)[:140]}", flush=True)
            if warm:
                raise
            return draft

    def close(self):
        try:
            _request(self.port, "/api/generate", {"model": self.model, "prompt": "", "keep_alive": 0}, timeout=10)
        except Exception:
            pass
