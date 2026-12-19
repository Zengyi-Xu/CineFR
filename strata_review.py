"""Local Qwen4 review through the Strata (rustingstrata) runtime.

Strata supports the Qwen4 architecture; the llama.cpp build bundled for Hy-MT3
does not. One private, loopback-only server is started for the review model.
"""
import atexit
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
from time import monotonic, sleep

BASE = Path(__file__).resolve().parent
DEFAULT_EXE = BASE / "runtime" / "strata" / "rustingstrata.exe"
DEFAULT_MODEL = DEFAULT_EXE.parent / "iq3xxs" / "Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf"
# After warm-up, shrink Strata's expert cache via /v1/vram for Whisper. Strata
# measures free VRAM before Whisper's first real decode grows its workspaces by
# ~3.7 GB here: 2560 MiB reserve left only 82 MiB and ASR took 9 s. 6000 MiB
# leaves ~2 GB for Whisper in practice. Do not pass --vram-margin to Strata
# 1.8.2: it becomes a hard floor and a later 2 MiB request can fail.
DEFAULT_VRAM_RESERVE = int(os.environ.get("CINEFR_REVIEW_VRAM_RESERVE") or 6000)
DEFAULT_CONTEXT = int(os.environ.get("CINEFR_REVIEW_CTX") or 8192)


class StrataReview:
    """A single local Strata server for Qwen4-35B-A3B UD-IQ3_XXS."""

    def __init__(self, exe=None, model=None, log=None):
        exe = Path(exe) if exe else Path(os.environ.get("CINEFR_STRATA_EXE") or DEFAULT_EXE)
        model = Path(model) if model else Path(os.environ.get("CINEFR_REVIEW_GGUF") or DEFAULT_MODEL)
        if not exe.is_file():
            raise RuntimeError("未找到本机 Strata 运行时（可设置 CINEFR_STRATA_EXE）")
        if not model.is_file():
            raise RuntimeError("未找到本机 Qwen4-35B IQ3_XXS 模型（可设置 CINEFR_REVIEW_GGUF）")
        self.token = secrets.token_urlsafe(32)
        self.timeout = 120
        self.model_id = ""
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.log = Path(log) if log else BASE / "cache" / "qwen4-review.log"
        self.log.parent.mkdir(parents=True, exist_ok=True)

        env = os.environ.copy()
        env["STRATA_API_KEY"] = self.token
        cuda = exe.parent / "cuda"
        nvrtc = cuda / "nvrtc64_130_0.dll"
        if nvrtc.is_file():
            env["STRATA_NVRTC"] = str(nvrtc)
            env["PATH"] = str(cuda) + os.pathsep + env.get("PATH", "")
        args = [
            str(exe), "serve", "--model", str(model), "--alias", "qwen4-review",
            "--addr", f"127.0.0.1:{self.port}", "--no-webui",
            "--gpu", "--backend", "cuda", "--ctx", str(DEFAULT_CONTEXT), "--chunk", "4096", "--kv", "q8",
            "--threads", str(os.cpu_count() or 12), "--fast-cpu",
            "--cache-ram", "512", "--mtp", "2",
            "--think", "false", "--reasoning-effort", "off",
        ]
        self.proc = None
        with self.log.open("ab") as output:
            self.proc = subprocess.Popen(
                args, cwd=str(exe.parent), env=env, stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        atexit.register(self.close)
        try:
            until = monotonic() + 30
            while monotonic() < until:
                if self.proc.poll() is not None:
                    raise RuntimeError(
                        f"本机 Strata 启动失败（退出码 {self.proc.returncode}，见 cache/qwen4-review.log）")
                try:
                    data = self._request("GET", "/v1/models", timeout=2.0)
                    if data.get("data"):
                        self.model_id = data["data"][0]["id"]
                        return
                except (OSError, http.client.HTTPException, ValueError, RuntimeError):
                    pass
                sleep(.15)
            raise RuntimeError("本机 Strata 启动超时（见 cache/qwen4-review.log）")
        except BaseException:
            self.close()
            raise

    def _request(self, method, path, payload=None, timeout=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout or self.timeout)
        try:
            headers = {"Authorization": "Bearer " + self.token}
            body = None
            if payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            raw = response.read()
            if response.status != 200:
                detail = raw[:240].decode("utf-8", "replace")
                raise RuntimeError(f"Strata HTTP {response.status}: {detail}")
            return json.loads(raw)
        finally:
            conn.close()

    def complete(self, messages, max_tokens):
        data = self._request("POST", "/v1/chat/completions", {
            "model": self.model_id,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": 0,
            "reasoning_effort": "off",
            "stream": False,
        })
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("Strata 返回了无法解析的复核结果") from exc
        if not isinstance(content, str):
            raise RuntimeError("Strata 没有返回 Qwen4 复核文本")
        return content.strip()

    def reserve_vram(self, reserve_mib=None):
        reserve = DEFAULT_VRAM_RESERVE if reserve_mib is None else int(reserve_mib)
        data = self._request("POST", "/v1/vram", {"reserve_mib": reserve}, timeout=30)
        if data.get("status") != "ok":
            raise RuntimeError("Strata 未能释放显存: " + str(data.get("error") or data)[:160])
        return data

    def close(self):
        proc, self.proc = self.proc, None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        atexit.unregister(self.close)
