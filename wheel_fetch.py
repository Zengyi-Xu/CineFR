from download import fetch, piece, STEP
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from hashlib import sha256
import json
import sys

folder = Path(".wheels")
folder.mkdir(exist_ok=True)
def metadata(pair):
    name, ver = pair.split("==")
    files = json.loads(fetch(f"https://pypi.org/pypi/{name}/{ver}/json"))["urls"]
    for f in files:
        n = f["filename"]
        if n.endswith("none-any.whl") or (n.endswith("win_amd64.whl") and
                ("-cp313-cp313-" in n or "-cp310-abi3-" in n or "-py3-" in n)):
            return f
    raise RuntimeError(name)
with ThreadPoolExecutor(10) as pool:
    jobs = []
    for meta in pool.map(metadata, Path(sys.argv[1] if len(sys.argv)>1 else "requirements.txt").read_text().splitlines()):
        file = folder / meta["filename"]
        if file.exists():
            continue
        size = meta["size"]
        jobs.append((meta,file,[pool.submit(piece,meta["url"],file,i,min(STEP,size-i),size)
                                for i in range(0,size,STEP)]))
    for meta, file, parts in jobs:
        data = b"".join(p.result().read_bytes() for p in parts)
        assert sha256(data).hexdigest() == meta["digests"]["sha256"]
        file.write_bytes(data)
        print(file,flush=True)
        for p in parts:
            p.result().unlink()
