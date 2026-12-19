"""Download pinned OpenVINO IR files. Resume verified-length pieces on restart."""
import hashlib
import json
import subprocess
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "models"
REPOS = {
    "turbo": ("OpenVINO/whisper-large-v3-turbo-int8-ov", "b568445dd5dc8c695bde596f8acbb4694fd6ba64"),
    # Qwen3-4B is the fallback reviewer; the default Qwen4 IQ3 model lives in local Strata.
    "review": ("OpenVINO/Qwen3-4B-int4-ov", "b467368d16b75df14055562fe927ae8e1f15f7ef"),
    "speech": ("OpenVINO/whisper-small-int8-ov", "5b831719e093f86e1970be663e524fe001489f9b"),
    "translate": ("OpenVINO/Qwen2.5-1.5B-Instruct-int4-ov", "4d14c299e35d8b74e3471f9e92bd1377fae50736"),
    "hymt": ("tencent/Hy-MT3-1.8B-GGUF", "02969629feae5b30a9c084179517a5de188f8862"),
}
STEP = 8 * 1024 * 1024
CUDA_REPOS = {
    "cuda_turbo": ("dropbox-dash/faster-whisper-large-v3-turbo", "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"),
    "cuda_large": ("Systran/faster-whisper-large-v3", "edaa852ec7e145841d8ffdb056a99866b5f0a478"),
}


def fetch(url, *args):
    return subprocess.check_output(["curl.exe", "-fsSL", "--retry", "3",
                                    "--connect-timeout", "12", "--max-time", "150",
                                    *args, url])


def piece(url, file, offset, count, size):
    tmp = file.with_suffix(file.suffix + f".{offset}.part")
    if tmp.exists() and tmp.stat().st_size == count:
        return tmp
    for attempt in range(3):
        try:
            args = [] if count == size else ["--range", f"{offset}-{offset+count-1}"]
            fetch(url, *args, "-o", str(tmp))
            if tmp.stat().st_size == count:
                return tmp
        except subprocess.CalledProcessError:
            pass
        time.sleep(1 + attempt)
    raise RuntimeError(f"Download failed: {file.name} at {offset}")


def install(folder, repo, revision):
    root = ROOT / folder
    root.mkdir(exist_ok=True, parents=True)
    files = json.loads(fetch(f"https://huggingface.co/api/models/{repo}/tree/{revision}"))
    jobs = {}
    groups = {}
    with ThreadPoolExecutor(14) as pool:
        for item in files:
            name = item["path"]
            if Path(name).name != name:
                continue
            if folder in CUDA_REPOS:
                if name not in {"config.json","tokenizer.json","model.bin","preprocessor_config.json","vocabulary.json"}:
                    continue
            elif not (name.startswith("openvino_") or name in
                    {"Hy-MT3-1.8B-Q4_K_M.gguf", "LICENSE.txt", "config.json", "generation_config.json", "preprocessor_config.json",
                     "tokenizer_config.json", "special_tokens_map.json"}):
                continue
            file = root / name
            size = item["size"]
            if file.exists() and file.stat().st_size == size:
                continue
            url = f"https://huggingface.co/{repo}/resolve/{revision}/{name}"
            groups[file] = (item, [])
            for start in range(0, size, STEP):
                job = pool.submit(piece, url, file, start, min(STEP, size-start), size)
                jobs[job] = file
                groups[file][1].append(job)
        for index, job in enumerate(as_completed(jobs), 1):
            job.result()
            print(folder, index, "/", len(jobs), jobs[job].name, flush=True)
        for file, (item, pieces) in groups.items():
            tmp = file.with_suffix(file.suffix + ".tmp")
            h = hashlib.sha256() if "lfs" in item else hashlib.sha1(f"blob {item['size']}\0".encode())
            with tmp.open("wb") as target:
                for job in pieces:
                    data = job.result().read_bytes()
                    h.update(data)
                    target.write(data)
            if h.hexdigest() != item.get("lfs", item)["oid"]:
                for job in pieces:
                    job.result().unlink()
                raise ValueError(f"Checksum mismatch: {file}")
            tmp.replace(file)
            for job in pieces:
                job.result().unlink()
    print("Ready:", repo, flush=True)


def install_runtime():
    target = ROOT.parent / "runtime"
    name = "llama-b13435-bin-win-vulkan-x64.zip"
    archive = ROOT.parent / ".wheels" / ("verified-" + name)
    archive.parent.mkdir(exist_ok=True)
    sha = "3944d9c22ea564b768eff65086dd701686912b9d4c4f88306dff6fe9c35fffc4"
    if not archive.exists() or hashlib.sha256(archive.read_bytes()).hexdigest() != sha:
        url = "https://github.com/ggml-org/llama.cpp/releases/download/b13435/" + name
        size, chunk = 30929806, 2 * 1024 * 1024
        with ThreadPoolExecutor(8) as pool:
            parts = [pool.submit(piece,url,archive,start,min(chunk,size-start),size)
                     for start in range(0,size,chunk)]
            archive.write_bytes(b"".join(f.result().read_bytes() for f in parts))
            for f in parts:
                f.result().unlink()
    if hashlib.sha256(archive.read_bytes()).hexdigest() != sha:
        raise ValueError("Invalid llama.cpp archive")
    target.mkdir(exist_ok=True)
    with zipfile.ZipFile(archive) as z:
        for item in z.namelist():
            name = Path(item).name
            if name.endswith(".dll") or name == "llama-server.exe" or name.startswith("LICENSE"):
                (target / name).write_bytes(z.read(item))
    print("Ready: llama.cpp b13435")


def install_vad():
    version = "446da2ad95fc90d67a3b12e12ea3f5410b9b3ec4"
    url = f"https://raw.githubusercontent.com/snakers4/silero-vad/{version}/"
    folder = ROOT / "vad"
    folder.mkdir(exist_ok=True, parents=True)
    model = folder / "silero_vad_16k_sequence.onnx"
    blob = fetch(url + "src/silero_vad/data/" + model.name)
    digest = hashlib.sha1(f"blob {len(blob)}\0".encode() + blob).hexdigest()
    if digest != "b6a228b278b83a6cb72a27ff7ce9c3e82b3ecc43":
        raise ValueError("Silero model checksum mismatch")
    (folder / "LICENSE").write_bytes(fetch(url + "LICENSE"))
    model.write_bytes(blob)


if __name__ == "__main__":
    install_vad()
    install_runtime()
    for folder, pair in REPOS.items():
        install(folder, *pair)
