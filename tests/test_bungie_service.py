"""Transient-retry behaviour of the Bungie service HTTP layer.

Reads retry a few times on transport errors (timeouts, dropped connections) and
then surface a clean BungieAPIError; writes never auto-retry (a transfer that timed
out may have executed server-side).
"""

import json

import httpx
import pytest

import ghostgpt.bungie_service as bs
from ghostgpt.bungie_service import BungieAPIError, BungieService


def _ok_response() -> httpx.Response:
    return httpx.Response(
        200,
        content=json.dumps({"ErrorCode": 1, "Response": {"ok": True}}).encode(),
        headers={"content-type": "application/json"},
        request=httpx.Request("GET", "https://www.bungie.net/"),  # raise_for_status needs it
    )


class FakeClient:
    """Stand-in httpx.AsyncClient: `request` raises the queued transport errors first,
    then returns a success response. Records how many times it was called."""

    def __init__(self, fail_times: int) -> None:
        self._fail_times = fail_times
        self.calls = 0

    async def request(self, method: str, path: str, **kwargs: object) -> httpx.Response:
        self.calls += 1
        if self.calls <= self._fail_times:
            raise httpx.ReadTimeout("timed out")
        return _ok_response()


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bs, "_RETRY_BACKOFF_SECONDS", 0.0)


def _service(client: FakeClient) -> BungieService:
    return BungieService("token", "key", client=client)  # type: ignore[arg-type]


async def test_get_retries_transient_then_succeeds() -> None:
    client = FakeClient(fail_times=2)  # fails twice, succeeds on the 3rd attempt
    result = await _service(client)._get("/whatever/")
    assert result == {"ok": True}
    assert client.calls == 3


async def test_get_raises_clean_error_after_exhausting_retries() -> None:
    client = FakeClient(fail_times=99)  # always times out
    with pytest.raises(BungieAPIError) as exc:
        await _service(client)._get("/whatever/")
    assert client.calls == bs._TRANSIENT_RETRIES + 1
    assert "Network error" in str(exc.value)  # never a blank message
    assert "ReadTimeout" in str(exc.value)


async def test_write_post_does_not_retry() -> None:
    client = FakeClient(fail_times=99)
    with pytest.raises(BungieAPIError):
        await _service(client)._post("/transfer/", {"x": 1})  # default retry=False
    assert client.calls == 1  # one attempt, no retry on writes


async def test_search_post_retries() -> None:
    client = FakeClient(fail_times=1)
    result = await _service(client)._post("/search/", {"x": 1}, retry=True)
    assert result == {"ok": True}
    assert client.calls == 2


class CaptureClient:
    """Records the last request and returns a canned response."""

    def __init__(self, payload: dict) -> None:
        self._payload = payload
        self.last: tuple[str, str, dict] | None = None

    async def request(self, method: str, path: str, **kwargs: object) -> httpx.Response:
        self.last = (method, path, kwargs)
        return httpx.Response(
            200,
            content=json.dumps({"ErrorCode": 1, "Response": self._payload}).encode(),
            headers={"content-type": "application/json"},
            request=httpx.Request(method, "https://www.bungie.net/"),
        )


async def test_equip_items_posts_the_set_to_equipitems() -> None:
    client = CaptureClient({"equipResults": [{"itemInstanceId": 123, "equipStatus": 1}]})
    service = BungieService("token", "key", client=client)  # type: ignore[arg-type]
    result = await service.equip_items(["123", "456"], "char1", 3)

    assert client.last is not None
    method, path, kwargs = client.last
    assert method == "POST"
    assert path.endswith("/Destiny2/Actions/Items/EquipItems/")
    # instance ids coerced to int64; the whole set goes in one call.
    assert kwargs["json"] == {
        "itemIds": [123, 456],
        "characterId": "char1",
        "membershipType": 3,
    }
    assert result == {"equipResults": [{"itemInstanceId": 123, "equipStatus": 1}]}


async def test_insert_socket_plug_free_posts_the_plug() -> None:
    client = CaptureClient({"item": {"itemHash": 42}})
    service = BungieService("token", "key", client=client)  # type: ignore[arg-type]
    await service.insert_socket_plug_free("999", 555, 3, "char1", 3)

    assert client.last is not None
    _, path, kwargs = client.last
    assert path.endswith("/Destiny2/Actions/Items/InsertSocketPlugFree/")
    assert kwargs["json"] == {
        "plug": {"socketIndex": 3, "socketArrayType": 0, "plugItemHash": 555},
        "itemId": "999",
        "characterId": "char1",
        "membershipType": 3,
    }
