"""Install a pinned BGE encoder without loading model code or replacing verified files."""

from __future__ import annotations

import argparse
import hashlib
import os
import ssl
import tempfile
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
REVISION = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
FILES = {
    "tokenizer.json": "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
    "onnx/model.onnx": "828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35",
}


def verified(path, digest):
    if not path.is_file():
        return False
    checksum = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest() == digest


def install(folder, host):
    folder.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        for remote, digest in FILES.items():
            target = folder / Path(remote).name
            if verified(target, digest):
                print("Verified", target.name)
                continue
            path = Path(tmp) / target.name
            url = f"https://{host}/BAAI/bge-small-en-v1.5/resolve/{REVISION}/{remote}"
            with (
                httpx.stream(
                    "GET", url, timeout=60, verify=ssl.create_default_context(), follow_redirects=True
                ) as response,
                path.open("wb") as output,
            ):
                response.raise_for_status()
                for chunk in response.iter_bytes(1024 * 1024):
                    output.write(chunk)
                    if output.tell() > 160 * 1024 * 1024:
                        raise ValueError("Encoder download exceeds size limit")
            if not verified(path, digest):
                raise ValueError(f"SHA-256 mismatch for {remote}")
        # Only publish after both checksums pass.
        for path in Path(tmp).iterdir():
            os.replace(path, folder / path.name)
            print("Installed", path.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mirror", choices=["huggingface.co", "hf-mirror.com"], default="huggingface.co")
    parser.add_argument(
        "--dir", type=Path, default=Path(os.getenv("ST_EMBED_DIR") or ROOT / "data/models/bge-small-en")
    )
    args = parser.parse_args()
    install(args.dir, args.mirror)
