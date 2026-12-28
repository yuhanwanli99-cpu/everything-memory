"""Fetch Qwen's Apache-2.0 Qwen3-1.7B GGUF. Uses only the Python standard library."""

import argparse
import hashlib
import sys
from http.client import HTTPException
from pathlib import Path
from urllib.request import Request, urlopen

DEST = Path(__file__).resolve().parents[1] / "models"
BASES = {
    "modelscope": "https://modelscope.cn/models/Qwen/Qwen3-1.7B-GGUF/resolve/"
    "dc80e1956e7551cd4aa5309c914e767b69188639",
    "huggingface": "https://huggingface.co/Qwen/Qwen3-1.7B-GGUF/resolve/"
    "90862c4b9d2787eaed51d12237eafdfe7c5f6077",
}
# Both official repositories publish the same weight digest.
FILES = {
    "LICENSE": (
        "Qwen3-1.7B-LICENSE.txt",
        11544,
        "5de36594c10839788a8c589443a8ef9d8b8d17c65a1b5807206ae037fc36c6bd",
    ),
    "Qwen3-1.7B-Q8_0.gguf": (
        "Qwen3-1.7B-Q8_0.gguf",
        1834426016,
        "061b54daade076b5d3362dac252678d17da8c68f07560be70818cace6590cb1a",
    ),
}


def verify(path: Path, size: int, expected: str) -> None:
    if path.stat().st_size != size:
        raise ValueError(f"Size mismatch for {path}. Expected {size} bytes.")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(f"SHA-256 mismatch for {path}. Check the file before retrying.")


def download(url: str, partial: Path, size: int) -> None:
    offset = partial.stat().st_size if partial.exists() else 0
    if offset >= size:
        return  # Verify a previously completed transfer before renaming.
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    with urlopen(Request(url, headers=headers), timeout=60) as response:
        if response.status == 200:
            offset = 0  # Server ignored Range. Restart without appending duplicate bytes.
        elif response.status != 206 or response.headers.get("Content-Range") != (
            f"bytes {offset}-{size - 1}/{size}"
        ):
            raise OSError("Unexpected byte range")
        with partial.open("ab" if offset else "wb") as stream:
            next_progress = offset + 128 * 1024 * 1024
            while block := response.read(1024 * 1024):
                if stream.tell() + len(block) > size:
                    raise OSError("Unexpected download size")
                stream.write(block)
                if stream.tell() >= next_progress:
                    print(f"  {stream.tell() / size:.0%}", flush=True)
                    next_progress = stream.tell() + 128 * 1024 * 1024
            if stream.tell() != size:
                raise OSError("Incomplete download")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-only", action="store_true", help="Check existing files offline.")
    parser.add_argument("--source", choices=["auto", *BASES], default="auto")
    args = parser.parse_args()
    if not args.verify_only:
        DEST.mkdir(exist_ok=True)
    sources = BASES if args.source == "auto" else [args.source]
    for remote, (local, size, expected) in FILES.items():
        target = DEST / local
        if args.verify_only or target.exists():
            verify(target, size, expected)
        else:
            partial = target.with_name(local + ".part")
            for source in sources:
                print(f"Fetching {remote} from {source}", flush=True)
                try:
                    download(f"{BASES[source]}/{remote}", partial, size)
                    break
                except (OSError, HTTPException) as exc:
                    print(f"{source} failed ({type(exc).__name__})", file=sys.stderr)
            else:
                raise OSError(f"Download failed for {remote}. Run again to resume.")
            verify(partial, size, expected)
            partial.rename(target)
        print(f"Verified {target} (SHA-256 {expected})")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
