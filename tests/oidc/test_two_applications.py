"""One provider, two applications: one creates a person, the provider delivers the invitation, the person
signs in to that application and is turned away by the other."""

from __future__ import annotations

import jwt

from tuvl.core.auth import iam_service
from tuvl.core.auth.federation_loader import FEDERATION_REGISTRY
from tuvl.core.oidc import connector, directory, service
from tuvl.core.oidc.clients import CLIENT_REGISTRY, register_client_from_dict

from .conftest import (
    CALLBACK,
    ISSUER,
    SECRET,
    Delivery,
    World,
    client_doc,
    form_fields,
    pkce,
    query,
)

HR = ("hr", SECRET)


async def test_a_person_one_application_made_signs_in_there_and_nowhere_else(
    world: World, delivery: Delivery
) -> None:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(
        client_doc(require_role=True, directory={"create_users": True, "roles": ["employee"]})
    )
    payroll = client_doc("pay", client_secret="pay-secret-0123456789abcdef", require_role=True)
    payroll["metadata"]["description"] = "Payroll"
    register_client_from_dict(payroll)
    FEDERATION_REGISTRY["central"] = {
        "kind": "FederationProvider",
        "version": "v1",
        "metadata": {"name": "central"},
        "spec": {
            "provider": "tuvl",
            "issuer": ISSUER,
            "client_id": "hr",
            "client_secret": SECRET,
            "publish_roles": True,
        },
    }
    async with await world.module_session() as db:
        await iam_service.create_role(db, name="employee", scopes=["leave:request"])
        await connector.publish_roles(db, "central")
    async with await world.hub_session() as db:
        await service.publish_catalogue(db, "pay", [{"name": "clerk"}])

    # the application's server asks the provider for the person
    made = await world.hub.post(
        "/oidc/users",
        json={"email": "mira@customer.test", "first_name": "Mira", "roles": ["employee"]},
        auth=HR,
    )
    assert made.status_code == 201, made.text

    # the provider's delivery workflow takes the link; the person opens it and chooses a password
    async with await world.hub_session() as db:
        link = await directory.take_link(db, delivery.invitations[0])
    assert link is not None and link.email == "mira@customer.test"
    chosen = await world.hub.post(
        "/auth/password/set", json={"token": link.token, "password": "a-new-password-1"}
    )
    assert chosen.status_code == 204

    # the browser's trip: application, provider, application
    start = await world.module.get("/auth/oauth/central/start")
    page = await world.hub.get("/oidc/authorize", params=query(start.headers["location"]))
    assert page.status_code == 200
    signed_in = await world.hub.post(
        "/oidc/login",
        data={
            **form_fields(page.text),
            "email": "mira@customer.test",
            "password": "a-new-password-1",
        },
    )
    assert signed_in.status_code == 303, signed_in.text
    back = query(signed_in.headers["location"])
    callback = await world.module.get(
        "/auth/oauth/central/callback", params={"code": back["code"], "state": back["state"]}
    )
    assert callback.status_code == 200, callback.text
    claims = jwt.decode(callback.json()["access_token"], options={"verify_signature": False})
    assert claims["groups"] == ["employee"]

    # the same browser, signed in at the provider, opens the other application
    _, challenge = pkce()
    other = await world.hub.get(
        "/oidc/authorize",
        params={
            "client_id": "pay",
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "scope": "openid",
            "state": "s-2",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
    )
    assert other.status_code == 403 and "location" not in other.headers
    assert "This account has no access to Payroll" in other.text
    assert "mira@customer.test" in other.text

    # and the other application cannot reach the person either
    pay = ("pay", "pay-secret-0123456789abcdef")
    assert (await world.hub.get(f"/oidc/users/{made.json()['id']}", auth=pay)).status_code == 404
