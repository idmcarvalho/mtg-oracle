import httpx
import pytest

from mtg_oracle import http


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    delays = []
    monkeypatch.setattr(http, "sleep", delays.append)
    return delays


def client_returning(*responses):
    """A client whose transport answers with the given responses (or raises given exceptions) in order."""
    queue = list(responses)

    def handler(request):
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return http.make_client("test", transport=httpx.MockTransport(handler))


def test_fetch_retries_server_errors_then_succeeds(no_sleep):
    client = client_returning(httpx.Response(503), httpx.Response(502), httpx.Response(200, json={"ok": 1}))
    assert http.fetch(client, "https://example.test/").json() == {"ok": 1}
    assert no_sleep == [2.0, 4.0]


def test_fetch_honours_retry_after(no_sleep):
    client = client_returning(httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200))
    http.fetch(client, "https://example.test/")
    assert no_sleep == [7.0]


def test_fetch_retries_network_errors(no_sleep):
    client = client_returning(httpx.ConnectError("down"), httpx.Response(200))
    assert http.fetch(client, "https://example.test/").status_code == 200


def test_fetch_gives_up_after_all_attempts():
    client = client_returning(*[httpx.Response(500)] * http.ATTEMPTS)
    with pytest.raises(http.RetryableStatus):
        http.fetch(client, "https://example.test/")


def test_fetch_does_not_retry_client_errors(no_sleep):
    client = client_returning(httpx.Response(404))
    with pytest.raises(httpx.HTTPStatusError):
        http.fetch(client, "https://example.test/")
    assert no_sleep == []


def test_download_retries_and_writes_file(tmp_path):
    client = client_returning(httpx.Response(500), httpx.Response(200, content=b"data"))
    dest = http.download(client, "https://example.test/f", tmp_path / "f.bin")
    assert dest.read_bytes() == b"data"
    assert not (tmp_path / "f.bin.part").exists()
