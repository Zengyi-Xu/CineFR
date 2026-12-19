"""Manage a private local Hy-MT3 worker. Never route requests through HTTP proxies."""
import atexit
import http.client
import json
import os
import re
from pathlib import Path
import secrets
import socket
import subprocess
from time import monotonic, sleep
from french import glossary
from languages import lang_name

BASE = Path(__file__).resolve().parent
EXE = BASE / "runtime/llama-server.exe"
MODEL = BASE / "models/hymt/Hy-MT3-1.8B-Q4_K_M.gguf"
HOST = "127.0.0.1"

def vulkan_device(device):
    if device=="CPU":
        return "none"
    listing = subprocess.check_output([str(EXE),"--list-devices"],cwd=EXE.parent,
                                      creationflags=subprocess.CREATE_NO_WINDOW,
                                      stderr=subprocess.STDOUT,timeout=10).decode(errors="replace")
    brand = "NVIDIA" if device=="CUDA" else "Intel"
    for line in listing.splitlines():
        match = re.search(r"(Vulkan\d+):\s+(.+)",line)
        if match and brand.lower() in match[2].lower():
            return match[1]
    raise RuntimeError(f"未找到 {brand} Vulkan 设备")


class HyMT:
    def __init__(self, device):
        with socket.socket() as sock:
            sock.bind((HOST,0))
            self.port = sock.getsockname()[1]
        self.token = secrets.token_urlsafe(32)
        gpu = device in ("GPU","CUDA")
        self.backend = vulkan_device(device)
        args = [str(EXE), "-m", str(MODEL), "--host", HOST, "--port", str(self.port),
                "--offline", "--no-webui", "--no-slots", "--no-mmproj", "-np", "1",
                "-c", "4096", "-t", "4", "--device", self.backend,
                "-ngl", "99" if gpu else "0"]
        env = {k:v for k,v in os.environ.items() if not k.startswith(("LLAMA_", "GGML_"))}
        env["LLAMA_API_KEY"] = self.token
        self.proc = subprocess.Popen(args, env=env, cwd=EXE.parent,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        atexit.register(self.close)
        try:
            until = monotonic()+50
            while monotonic() < until:
                if self.proc.poll() is not None:
                    raise RuntimeError(f"Hy-MT3 启动失败 ({self.proc.returncode})")
                try:
                    if self.request("/health", timeout=.6).get("status") == "ok":
                        return
                except (OSError, http.client.HTTPException, RuntimeError):
                    pass
                sleep(.12)
            raise RuntimeError("Hy-MT3 启动超时")
        except BaseException:
            self.close()
            raise

    def request(self, path, payload=None, timeout=10):
        conn = http.client.HTTPConnection(HOST,self.port,timeout=timeout)
        try:
            body = json.dumps(payload, ensure_ascii=False).encode() if payload else None
            conn.request("POST" if body else "GET",path,body,
                         {"Content-Type":"application/json","Authorization":"Bearer "+self.token})
            response = conn.getresponse()
            raw = response.read()
            if response.status != 200:
                detail = raw.decode("utf-8", errors="replace")[:200]
                raise RuntimeError(f"Hy-MT3 请求失败 ({response.status}): {detail}")
            return json.loads(raw)
        finally:
            conn.close()

    def complete(self, prompt):
        data = self.request("/v1/chat/completions", {
            "messages":[{"role":"user","content":prompt}],
            "max_tokens":128, "temperature":0, "cache_prompt":True,
            "repeat_penalty":1.05, "stream":False
        })
        return data["choices"][0]["message"]["content"].strip()

    def translate(self, text, previous="", story="", lang="fr"):
        ln = lang_name(lang)
        base = f"将以下{ln}文本翻译为中文，注意只需要输出翻译后的结果，不要额外解释：\n\n{text}"
        terms = glossary(text) if lang == "fr" else []
        hints = ""
        if terms:
            hints = "参考下面的翻译：\n" + "\n".join(f"{src} 翻译成 {zh}" for src, zh in terms) + "\n"
            base = hints + base
        story = str(story or "").strip()
        if (story or previous) and len(text)>3:
            parts = []
            if story:
                parts.append("【作品背景（只供理解与术语参考）】\n" + story.replace("<|","").replace("|>",""))
            if previous:
                previous = previous.replace("<|","").replace("|>","")[-480:]
                parts.append(f"【最近的{ln}前文】\n" + previous)
            try:
                result = self.complete(hints + "\n\n".join(parts) +
                                       f"\n\n请结合背景信息将以下{ln}文本翻译为中文。"
                                       f"\n\n【待翻译文本】\n{text}")
            except RuntimeError as exc:
                print(f"Hy-MT3 context prompt failed, retrying without context: {str(exc)[:160]}", flush=True)
                result = ""
            if (result and len(result) < max(12,len(text)*.83) and "\n" not in result
                    and not re.search(r"背景信息|待翻译|翻译为|【|】",result)):
                return result
        return re.sub(r"^(?:译文|中文)[：:]\s*", "", self.complete(base))

    def close(self):
        atexit.unregister(self.close)
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=5)


if __name__ == "__main__":
    mt = HyMT("GPU")
    before = ""
    for line in ["La nuit, il va faire peur au fermier du coin. Pour ça, il a fait un trou dans le mur.",
                 "La nuit, il va faire peur au fermier du coin.", "Pour ça, il a fait un trou dans le mur.",
                 "Bonjour, je voudrais deux billets pour Paris, s'il vous plaît.",
                 "Ne t'inquiète pas, je m'en occupe.", "On n'a plus le temps, il faut partir tout de suite."]:
        print(line)
        for ctx in ["",before] if before else [""]:
            t = monotonic()
            print(mt.translate(line, ctx), round(monotonic()-t,3))
        before=line
    mt.close()
