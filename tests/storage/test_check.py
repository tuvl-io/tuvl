from __future__ import annotations

from xml.sax.saxutils import escape

import httpx
import pytest

from tuvl.storage import Store
from tuvl.storage.check import check_store

from .fakes import FakeGoogleXml, FakeS3
from .test_s3 import make


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    async def instant(_: float) -> None:
        return None

    monkeypatch.setattr("tuvl.storage.store.asyncio.sleep", instant)


class IgnoresIfNoneMatch(FakeS3):
    def _create_only(self, request: httpx.Request) -> bool:
        return False


class RejectsAnOverwrite(FakeS3):
    def _refuse(self, request: httpx.Request) -> httpx.Response | None:
        if request.method == "PUT" and self._key(request) in self.objects:
            return httpx.Response(501, text="<Error><Code>NotImplemented</Code></Error>")
        return None


class ListsInV1Form(FakeS3):
    """Honours max-keys but has no continuation token: the page is cut short with IsTruncated alone."""

    def _list(self, query: dict[str, list[str]]) -> httpx.Response:
        prefix = query.get("prefix", [""])[0]
        limit = int(query.get("max-keys", ["1000"])[0])
        keys = sorted(k for k in self.objects if k.startswith(prefix))
        items = "".join(
            f"<Contents><Key>{escape(k)}</Key><Size>1</Size></Contents>" for k in keys[:limit]
        )
        xml = (
            f"<ListBucketResult><IsTruncated>{str(len(keys) > limit).lower()}</IsTruncated>"
            f"{items}</ListBucketResult>"
        )
        return httpx.Response(200, text=xml)


class IgnoresMaxKeys(FakeS3):
    def _list(self, query: dict[str, list[str]]) -> httpx.Response:
        return super()._list({k: v for k, v in query.items() if k != "max-keys"})


class RepeatsThePage(FakeS3):
    """A cursor that starts the listing over."""

    def _list(self, query: dict[str, list[str]]) -> httpx.Response:
        return super()._list({k: v for k, v in query.items() if k != "continuation-token"})


def verdict(steps: list[tuple[str, str | None]]) -> dict[str, str | None]:
    return dict(steps)


async def run(store: Store) -> dict[str, str | None]:
    try:
        return verdict(await check_store(store))
    finally:
        await store.aclose()


async def test_a_conforming_service_passes_every_step_and_leaves_nothing() -> None:
    fake = FakeS3()
    got = await run(make(fake))
    assert got == dict.fromkeys(("list", "put", "head", "get", "create-only", "delete", "paging"))
    assert fake.objects == {}


async def test_the_probes_honour_a_store_prefix() -> None:
    fake = FakeS3()
    got = await run(make(fake, prefix="inv/"))
    assert all(err is None for err in got.values())
    assert fake.objects == {}


async def test_a_service_that_ignores_if_none_match_fails_create_only_and_names_the_risk() -> None:
    fake = IgnoresIfNoneMatch()
    got = await run(make(fake))
    assert "overwrote the object" in (got["create-only"] or "")
    assert "if_exists: fail" in (got["create-only"] or "")
    assert got["delete"] is None and got["paging"] is None
    assert fake.objects == {}


async def test_a_service_that_errors_on_the_second_write_fails_create_only() -> None:
    got = await run(make(RejectsAnOverwrite()))
    assert "rejected the second write" in (got["create-only"] or "")


async def test_a_google_service_is_judged_by_its_own_create_only_header() -> None:
    from .test_google_hmac import make as make_google

    fake = FakeGoogleXml()
    got = await run(make_google(fake))
    assert all(err is None for err in got.values())
    assert fake.objects == {}


async def test_v1_lists_fail_paging_and_say_lists_are_cut_short() -> None:
    fake = ListsInV1Form()
    got = await run(make(fake))
    message = got["paging"] or ""
    assert "no continuation token" in message and "cut short" in message
    assert got["create-only"] is None
    assert fake.objects == {}


async def test_a_service_that_ignores_max_keys_fails_paging() -> None:
    fake = IgnoresMaxKeys()
    got = await run(make(fake))
    assert "ignores max-keys" in (got["paging"] or "")
    assert fake.objects == {}


async def test_a_cursor_that_restarts_the_listing_fails_paging() -> None:
    fake = RepeatsThePage()
    got = await run(make(fake))
    assert "cursor paging is unsafe" in (got["paging"] or "")
    assert fake.objects == {}


async def test_a_readonly_store_is_only_listed() -> None:
    fake = FakeS3()
    store = make(fake)
    store.spec = store.spec.model_copy(update={"readonly": True})
    assert await run(store) == {"list": None}
    assert not [r for r in fake.requests if r.method != "GET"]


async def test_a_local_store_passes(local_store: Store) -> None:
    steps = await check_store(local_store)
    assert [name for name, _ in steps][-2:] == ["delete", "paging"]
    assert all(err is None for _, err in steps)
