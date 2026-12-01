import gzip
from pathlib import Path

import httpx


def make_client(user_agent: str) -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": user_agent, "Accept": "application/json;q=0.9,*/*;q=0.8"},
        timeout=httpx.Timeout(30.0, read=300.0),
        follow_redirects=True,
    )


def download(client: httpx.Client, url: str, dest: Path, *, gzip_output: bool = False) -> Path:
    """Stream url to dest. Skips the download if dest already exists (same-day rerun)."""
    if dest.exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    with client.stream("GET", url) as response:
        response.raise_for_status()
        opener = gzip.open if gzip_output else open
        with opener(tmp, "wb") as f:
            for chunk in response.iter_bytes(1 << 20):
                f.write(chunk)
    tmp.replace(dest)
    return dest


def save_json_bytes(content: bytes, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(dest, "wb") as f:
        f.write(content)
