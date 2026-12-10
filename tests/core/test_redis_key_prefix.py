"""``TUVL_REDIS_KEY_PREFIX``: every key tuvl writes to Redis starts with it; the default keeps today's keys."""

from __future__ import annotations

import hashlib
import time
import uuid
from typing import Any

import pytest

from tuvl.core.auth.blacklist import token_blacklist
from tuvl.core.auth.state_store import oauth_state_store
from tuvl.core.config import Settings, settings, settings_from
from tuvl.core.infra import redis as redis_infra


class RecordingRedis:
    """Holds what is written and records every key any call names."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.touched: list[str] = []

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.touched.append(key)
        self.data[key] = value

    async def get(self, key: str) -> str | None:
        self.touched.append(key)
        return self.data.get(key)

    async def mget(self, keys: list[str]) -> list[str | None]:
        self.touched.extend(keys)
        return [self.data.get(k) for k in keys]

    async def delete(self, key: str) -> None:
        self.touched.append(key)
        self.data.pop(key, None)

    def pipeline(self, transaction: bool = True) -> RecordingRedis._Pipe:
        return RecordingRedis._Pipe(self)

    class _Pipe:
        def __init__(self, redis: RecordingRedis) -> None:
            self.redis, self.ops = redis, []

        async def __aenter__(self) -> RecordingRedis._Pipe:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        def get(self, key: str) -> None:
            self.ops.append(("get", key))

        def delete(self, key: str) -> None:
            self.ops.append(("delete", key))

        async def execute(self) -> list[Any]:
            return [
                await (self.redis.get(key) if op == "get" else self.redis.delete(key))
                for op, key in self.ops
            ]


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> RecordingRedis:
    fake = RecordingRedis()
    monkeypatch.setattr(redis_infra, "_redis_client", fake)
    monkeypatch.setattr(redis_infra, "_redis_available", True)
    monkeypatch.setattr(settings, "tuvl_session_cache_seconds", 0.0)
    token_blacklist.reset_cache()
    return fake


def legacy_hash() -> str:
    """The key an older release kept a revocation under, read for as long as such revocations live."""
    return hashlib.sha256(b"raw").hexdigest()


async def use_every_key(jti: str, sub: str) -> tuple[str, str]:
    """Run the four code paths that write or read Redis; returns the state and device handle used."""
    claims = {
        "iss": "tuvl",
        "sub": sub,
        "iat": time.time() - 5,
        "jti": jti,
        "exp": time.time() + 600,
    }
    await token_blacklist.revoke("raw", claims=claims)
    assert await token_blacklist.is_revoked("raw", claims)
    await token_blacklist.end_sessions(sub, 300)
    assert await token_blacklist.sessions_ended_at(sub)
    assert await token_blacklist.refusal("raw", claims)

    state = await oauth_state_store.new_state("google", {"verifier": "v"})
    assert await oauth_state_store.consume_state(state, "google")
    handle = await oauth_state_store.new_device("github", {"device_code": "d"}, ttl=900)
    assert await oauth_state_store.get_device(handle, "github")
    await oauth_state_store.drop_device(handle)
    return state, handle


@pytest.mark.parametrize("prefix", ["tuvl:", "acme:tuvl:", "a_b-c.d:"])
async def test_every_key_starts_with_the_prefix(
    redis: RecordingRedis, monkeypatch: pytest.MonkeyPatch, prefix: str
) -> None:
    monkeypatch.setattr(settings, "tuvl_redis_key_prefix", prefix)
    jti, sub = uuid.uuid4().hex, str(uuid.uuid4())
    state, handle = await use_every_key(jti, sub)

    assert redis.touched and all(k.startswith(prefix) for k in redis.touched)
    assert set(redis.touched) == {
        f"{prefix}blacklist:{jti}",
        f"{prefix}blacklist:{legacy_hash()}",
        f"{prefix}sessions-ended:{sub}",
        f"{prefix}oauth_state:{state}",
        f"{prefix}oauth_device:{handle}",
    }


async def test_the_default_keeps_the_keys_a_running_deployment_holds(
    redis: RecordingRedis,
) -> None:
    assert Settings().tuvl_redis_key_prefix == "tuvl:"
    jti, sub = uuid.uuid4().hex, str(uuid.uuid4())
    state, handle = await use_every_key(jti, sub)
    assert set(redis.touched) == {
        f"tuvl:blacklist:{jti}",
        f"tuvl:blacklist:{legacy_hash()}",
        f"tuvl:sessions-ended:{sub}",
        f"tuvl:oauth_state:{state}",
        f"tuvl:oauth_device:{handle}",
    }


async def test_the_prefix_is_read_when_the_key_is_built(
    redis: RecordingRedis, monkeypatch: pytest.MonkeyPatch
) -> None:
    claims = {"iss": "tuvl", "sub": "u", "iat": time.time(), "jti": "j1"}
    await token_blacklist.revoke("raw", claims=claims)
    monkeypatch.setattr(settings, "tuvl_redis_key_prefix", "later:")
    await token_blacklist.revoke("raw", claims={**claims, "jti": "j2"})
    assert redis.touched == ["tuvl:blacklist:j1", "later:blacklist:j2"]


@pytest.mark.parametrize(
    "bad",
    ["", "acme", "acme:tuvl", "ac me:", "acme/:", "é:", "x" * 64 + ":", "acme:\n"],
)
def test_a_bad_prefix_is_refused_naming_the_setting(bad: str) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError) as caught:
        settings_from({"TUVL_REDIS_KEY_PREFIX": bad})
    assert "TUVL_REDIS_KEY_PREFIX" in str(caught.value)


@pytest.mark.parametrize("good", ["a:", "tuvl:", "acme:tuvl:", "x" * 63 + ":", "A_b-c.9:"])
def test_a_good_prefix_is_accepted(good: str) -> None:
    assert settings_from({"TUVL_REDIS_KEY_PREFIX": good}).tuvl_redis_key_prefix == good
