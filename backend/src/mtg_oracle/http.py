import gzip
import logging
import time
from collections.abc import Callable
from pathlib import Path

import httpx

log = logging.getLogger(__name__)

RETRY_STATUSES = {429, 500, 502, 503, 504}
ATTEMPTS = 4
BASE_DELAY = 2.0  # seconds; doubles after each failed attempt
MAX_DELAY = 60.0
sleep = time.sleep  # replaced in tests


class RetryableStatus(Exception):
    def __init__(self, response: httpx.Response):
        super().__init__(f"HTTP {response.status_code} from {response.url}")
        self.response = response


def make_client(user_agent: str, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": user_agent, "Accept": "application/json;q=0.9,*/*;q=0.8"},
        timeout=httpx.Timeout(30.0, read=300.0),
        follow_redirects=True,
        transport=transport,
    )


def _retry_delay(error: Exception, attempt: int) -> float:
    if isinstance(error, RetryableStatus):
        retry_after = error.response.headers.get("Retry-After", "")
        if retry_after.isdigit():
            return min(float(retry_after), MAX_DELAY)
    return min(BASE_DELAY * 2 ** (attempt - 1), MAX_DELAY)


def with_retries[T](action: Callable[[], T], what: str) -> T:
    """Run action, retrying network errors and 429/5xx responses with exponential backoff."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return action()
        except (httpx.TransportError, RetryableStatus) as error:
            if attempt == ATTEMPTS:
                raise
            delay = _retry_delay(error, attempt)
            log.warning("%s failed (%s), retry %d/%d in %.0fs", what, error, attempt, ATTEMPTS - 1, delay)
            sleep(delay)
    raise AssertionError("unreachable")


def _check(response: httpx.Response) -> httpx.Response:
    if response.status_code in RETRY_STATUSES:
        raise RetryableStatus(response)
    response.raise_for_status()
    return response


def fetch(client: httpx.Client, url: str) -> httpx.Response:
    """GET url with retries. Raises for any non-2xx response after retries."""
    return with_retries(lambda: _check(client.get(url)), f"GET {url}")


def download(client: httpx.Client, url: str, dest: Path, *, gzip_output: bool = False) -> Path:
    """Stream url to dest, with retries. Skips the download if dest already exists (same-day rerun)."""
    if dest.exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")

    def attempt() -> None:
        with client.stream("GET", url) as response:
            _check(response)
            opener = gzip.open if gzip_output else open
            with opener(tmp, "wb") as f:
                for chunk in response.iter_bytes(1 << 20):
                    f.write(chunk)

    with_retries(attempt, f"download {url}")
    tmp.replace(dest)
    return dest


def save_json_bytes(content: bytes, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(dest, "wb") as f:
        f.write(content)
