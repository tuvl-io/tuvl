"""What a storage request says when it fails, and what its client trusts."""

from __future__ import annotations

import httpx
import pytest

from tuvl.storage import StorageError, StoreSpec, build_backend
from tuvl.storage.azure import AzureBackend
from tuvl.storage.http import Http

pytestmark = pytest.mark.asyncio

SAS = "sv=2021-08-06&sp=rw&sig=SECRETSIGNATURE%3D"


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout, httpx.ProtocolError])
async def test_a_failed_request_does_not_name_the_sas_token(failure: type[Exception]) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise failure(f"cannot reach {request.url}", request=request)  # type: ignore[call-arg]

    store = AzureBackend(
        account="acct",
        container="c",
        endpoint="",
        account_key="",
        sas_token=SAS,
        token=None,
        http=Http(5.0, httpx.MockTransport(boom)),
    )
    with pytest.raises(StorageError) as raised:
        await store.get("invoices/1.pdf", 100)
    message = str(raised.value)
    assert "SECRETSIGNATURE" not in message and "sig=" not in message
    assert "GET https://acct.blob.core.windows.net/c/invoices/1.pdf" in message


async def test_metadata_that_is_not_ascii_is_a_storage_error() -> None:
    http = Http(5.0, httpx.MockTransport(lambda request: httpx.Response(200)))
    with pytest.raises(StorageError, match="must be ASCII"):
        await http.send("PUT", "https://s3.example.com/b/k", headers={"x-amz-meta-name": "Müller"})


async def test_an_identity_service_is_not_asked_through_a_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example.com:3128")
    assert Http(2.0, trust_env=False).client().trust_env is False
    assert Http(30.0).client().trust_env is True  # the store itself may sit behind the proxy
    backend = build_backend("s", StoreSpec(provider="s3", bucket="b", region="eu-west-1"))
    assert backend._creds._meta.client().trust_env is False  # type: ignore[attr-defined]
