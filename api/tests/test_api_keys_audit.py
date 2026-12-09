"""Tests for API key lifecycle audit events and safe-revocation 409 guards."""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.audit.events import ACTION_KEY_CREATE, ACTION_KEY_REVOKE
from app.auth import ApiKeyVerifier, Principal, set_api_key_verifier
from app.main import app
from app.models import Base
from app.repos.clients import create as create_client
from app.services.api_keys import HmacApiKeyVerifier, generate_api_key

pytestmark = pytest.mark.anyio


@pytest.fixture
async def session(tmp_path, monkeypatch):
    import app.database

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/keys_audit.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    monkeypatch.setattr(app.database, "async_session_maker", maker)
    monkeypatch.setattr("app.services.api_keys.async_session_maker", maker)
    monkeypatch.setattr("app.routes.api_keys.async_session_maker", maker)

    async with maker() as db:
        yield db
        await db.rollback()
    await engine.dispose()


@pytest.fixture
def client_app():
    from tests.conftest import DummyVerifier

    set_api_key_verifier(HmacApiKeyVerifier())
    client = TestClient(app, base_url="http://localhost:8000")
    yield client
    set_api_key_verifier(DummyVerifier())


def _assert_no_key_secret_or_target_prefix(
    records,
    *,
    raw_keys: tuple[str, ...],
    target_prefixes: tuple[str, ...] = (),
) -> None:
    for record in records:
        fields = asdict(record)
        for field_name, value in fields.items():
            if not isinstance(value, str):
                continue
            for raw_key in raw_keys:
                assert raw_key not in value, (
                    f"Raw key leaked in {field_name}: {value!r}"
                )
            for target_prefix in target_prefixes:
                assert target_prefix not in value, (
                    f"Target key prefix leaked in {field_name}: {value!r}"
                )
        for text_field in ("reason", "tool_name", "args_hash", "error_code"):
            text = fields.get(text_field)
            if isinstance(text, str):
                assert "mcpg_" not in text


async def test_create_key_writes_key_create_allowed_row(
    client_app: TestClient, session: AsyncSession, memory_audit_sink
):
    client = await create_client(session, name="Key Audit Client")
    admin_key, raw_admin = await generate_api_key(
        session=session,
        client_id=client.id,
        name="Primary Admin",
        scopes=["admin"],
    )
    await session.commit()

    res = client_app.post(
        "/api/keys",
        headers={"Authorization": f"Bearer {raw_admin}"},
        json={
            "client_id": client.id,
            "name": "Worker Key",
            "scopes": ["notes:read", "notes:write"],
        },
    )
    assert res.status_code == 201
    created = res.json()

    key_events = [r for r in memory_audit_sink.records if r.action == ACTION_KEY_CREATE]
    assert len(key_events) == 1
    evt = key_events[0]
    assert evt.decision == "allowed"
    assert evt.status_code == 201
    assert evt.api_key_id == admin_key.id
    assert evt.client_id == client.id
    assert evt.reason is not None
    assert f"key_id={created['id']}" in evt.reason
    assert f"client_id={client.id}" in evt.reason
    assert "scopes=notes:read,notes:write" in evt.reason
    assert "name=Worker Key" in evt.reason

    _assert_no_key_secret_or_target_prefix(
        memory_audit_sink.records,
        raw_keys=(raw_admin, created["raw_key"]),
        target_prefixes=(created["key_prefix"],),
    )


async def test_create_key_invalid_scope_writes_denied_row(
    client_app: TestClient, session: AsyncSession, memory_audit_sink
):
    client = await create_client(session, name="Key Audit Client")
    _admin_key, raw_admin = await generate_api_key(
        session=session,
        client_id=client.id,
        name="Primary Admin",
        scopes=["admin"],
    )
    await session.commit()

    res = client_app.post(
        "/api/keys",
        headers={"Authorization": f"Bearer {raw_admin}"},
        json={
            "client_id": client.id,
            "name": "Bad Key",
            "scopes": ["not:a:real:scope"],
        },
    )
    assert res.status_code == 400

    key_events = [r for r in memory_audit_sink.records if r.action == ACTION_KEY_CREATE]
    assert len(key_events) == 1
    assert key_events[0].decision == "denied"
    assert key_events[0].status_code == 400
    assert key_events[0].reason == "bad_request"


async def test_revoke_key_writes_key_revoke_allowed_row(
    client_app: TestClient, session: AsyncSession, memory_audit_sink
):
    client = await create_client(session, name="Key Audit Client")
    admin_key, raw_admin = await generate_api_key(
        session=session,
        client_id=client.id,
        name="Primary Admin",
        scopes=["admin"],
    )
    target_key, raw_target = await generate_api_key(
        session=session,
        client_id=client.id,
        name="Disposable Key",
        scopes=["notes:read"],
    )
    await session.commit()

    res = client_app.delete(
        f"/api/keys/{target_key.id}",
        headers={"Authorization": f"Bearer {raw_admin}"},
    )
    assert res.status_code == 200
    assert res.json()["revoked_at"] is not None

    revoke_events = [
        r for r in memory_audit_sink.records if r.action == ACTION_KEY_REVOKE
    ]
    assert len(revoke_events) == 1
    evt = revoke_events[0]
    assert evt.decision == "allowed"
    assert evt.status_code == 200
    assert evt.api_key_id == admin_key.id
    assert evt.reason is not None
    assert f"key_id={target_key.id}" in evt.reason
    assert f"client_id={client.id}" in evt.reason
    assert "scopes=notes:read" in evt.reason
    assert "name=Disposable Key" in evt.reason

    _assert_no_key_secret_or_target_prefix(
        memory_audit_sink.records,
        raw_keys=(raw_admin, raw_target),
        target_prefixes=(target_key.key_prefix,),
    )


async def test_revoke_own_key_returns_409_with_self_revoke_denied_row(
    client_app: TestClient, session: AsyncSession, memory_audit_sink
):
    client = await create_client(session, name="Key Audit Client")
    admin_key, raw_admin = await generate_api_key(
        session=session,
        client_id=client.id,
        name="Primary Admin",
        scopes=["admin"],
    )
    # Seed a second active admin key so the sole differentiator is self-revoke.
    _other_admin, _raw_other = await generate_api_key(
        session=session,
        client_id=client.id,
        name="Backup Admin",
        scopes=["admin"],
    )
    await session.commit()

    res = client_app.delete(
        f"/api/keys/{admin_key.id}",
        headers={"Authorization": f"Bearer {raw_admin}"},
    )
    assert res.status_code == 409
    assert (
        res.json()["error"]["message"]
        == "You cannot revoke the key you are signed in with."
    )

    revoke_events = [
        r for r in memory_audit_sink.records if r.action == ACTION_KEY_REVOKE
    ]
    assert len(revoke_events) == 1
    assert revoke_events[0].decision == "denied"
    assert revoke_events[0].status_code == 409
    assert revoke_events[0].reason == "self_revoke"

    # Key remains active.
    assert await HmacApiKeyVerifier().verify(raw_admin) is not None


async def test_revoke_last_active_admin_key_returns_409_with_last_admin_key(
    client_app: TestClient, session: AsyncSession, memory_audit_sink
):
    from tests.conftest import DummyVerifier

    client = await create_client(session, name="Key Audit Client")
    sole_admin, raw_sole_admin = await generate_api_key(
        session=session,
        client_id=client.id,
        name="Sole Active Admin",
        scopes=["admin"],
    )
    # Revoked or expired admin keys must not satisfy the active-admin count.
    revoked_admin, _ = await generate_api_key(
        session=session,
        client_id=client.id,
        name="Revoked Admin",
        scopes=["admin"],
    )
    revoked_admin.revoked_at = datetime.now(UTC)
    _expired_admin, _ = await generate_api_key(
        session=session,
        client_id=client.id,
        name="Expired Admin",
        scopes=["admin"],
        expires_at=datetime.now(UTC) - timedelta(days=1),
    )
    await session.commit()

    class _ExternalAdminVerifier(ApiKeyVerifier):
        async def verify(self, raw_key: str) -> Principal | None:
            if raw_key == "mcpg_ext00001_external_admin":
                return Principal(
                    api_key_id="external-admin-id",
                    client_id=client.id,
                    key_prefix="ext00001",
                    scopes=frozenset({"admin"}),
                )
            return None

    set_api_key_verifier(_ExternalAdminVerifier())
    try:
        res = client_app.delete(
            f"/api/keys/{sole_admin.id}",
            headers={"Authorization": "Bearer mcpg_ext00001_external_admin"},
        )
    finally:
        set_api_key_verifier(DummyVerifier())

    assert res.status_code == 409
    assert res.json()["error"]["message"] == "Cannot revoke the last active admin key."

    revoke_events = [
        r for r in memory_audit_sink.records if r.action == ACTION_KEY_REVOKE
    ]
    assert len(revoke_events) == 1
    assert revoke_events[0].decision == "denied"
    assert revoke_events[0].status_code == 409
    assert revoke_events[0].reason == "last_admin_key"

    set_api_key_verifier(HmacApiKeyVerifier())
    assert await HmacApiKeyVerifier().verify(raw_sole_admin) is not None


async def test_revoke_unknown_key_returns_404_with_not_found_denied_row(
    client_app: TestClient, session: AsyncSession, memory_audit_sink
):
    client = await create_client(session, name="Key Audit Client")
    _admin_key, raw_admin = await generate_api_key(
        session=session,
        client_id=client.id,
        name="Primary Admin",
        scopes=["admin"],
    )
    await session.commit()

    res = client_app.delete(
        "/api/keys/00000000-0000-0000-0000-000000000000",
        headers={"Authorization": f"Bearer {raw_admin}"},
    )
    assert res.status_code == 404

    revoke_events = [
        r for r in memory_audit_sink.records if r.action == ACTION_KEY_REVOKE
    ]
    assert len(revoke_events) == 1
    assert revoke_events[0].decision == "denied"
    assert revoke_events[0].status_code == 404
    assert revoke_events[0].reason == "not_found"
