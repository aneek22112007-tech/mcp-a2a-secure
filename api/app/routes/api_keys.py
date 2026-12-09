from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import IntegrityError

from app.audit.events import (
    ACTION_KEY_CREATE,
    ACTION_KEY_REVOKE,
    STATUS_DENIED,
    STATUS_OK,
    AuditRecord,
)
from app.audit.redaction import current_client_ip, current_request_id
from app.audit.sink import record_event
from app.auth.dependencies import authorize_route, get_principal
from app.auth.principal import Principal
from app.database import async_session_maker
from app.models.audit_events import AUDIT_DECISION_ALLOWED, AUDIT_DECISION_DENIED
from app.repos.api_keys import (
    count_active_admin_keys,
    get_by_id,
    is_active_admin,
    list_for_client,
    revoke,
)
from app.repos.errors import ApiKeyNotFoundError
from app.services.api_keys import generate_api_key

router = APIRouter(
    prefix="/api/keys",
    tags=["api_keys"],
    dependencies=[Depends(authorize_route)],
)


def _format_key_target(
    *,
    key_id: str,
    name: str,
    client_id: str,
    scopes: list[str],
) -> str:
    scopes_text = ",".join(scopes) if scopes else "none"
    return f"key_id={key_id} client_id={client_id} scopes={scopes_text} name={name}"


async def _record_key_event(
    *,
    action: str,
    decision: str,
    status: str,
    reason: str | None,
    status_code: int | None,
    error_code: str | None,
    principal: Principal | None,
) -> None:
    await record_event(
        AuditRecord(
            action=action,
            decision=decision,
            status=status,
            reason=reason,
            status_code=status_code,
            error_code=error_code,
            request_id=current_request_id(),
            client_ip=current_client_ip(),
            **AuditRecord.actor_fields(principal),
        ),
        required=False,
    )


class ApiKeyCreateRequest(BaseModel):
    client_id: str
    name: str
    scopes: list[str] = []
    expires_at: datetime | None = None


class ApiKeyCreateResponse(BaseModel):
    id: str
    client_id: str
    name: str
    key_prefix: str
    raw_key: str  # Only returned once
    scopes: list[str]
    expires_at: datetime | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ApiKeyResponse(BaseModel):
    id: str
    client_id: str
    name: str
    key_prefix: str
    scopes: list[str]
    expires_at: datetime | None
    created_at: datetime
    revoked_at: datetime | None
    last_used_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class ApiKeyListResponse(BaseModel):
    keys: list[ApiKeyResponse]


class ApiKeySelfResponse(BaseModel):
    """The caller's own key. Never includes the raw key, its hash, or its prefix."""

    id: str
    name: str
    client_id: str
    scopes: list[str]


@router.get("/me", response_model=ApiKeySelfResponse)
async def read_own_api_key(
    principal: Annotated[Principal, Depends(get_principal)],
) -> ApiKeySelfResponse:
    async with async_session_maker() as session:
        api_key = await get_by_id(session, principal.api_key_id)
    if api_key is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return ApiKeySelfResponse(
        id=principal.api_key_id,
        name=api_key.name,
        client_id=principal.client_id,
        scopes=sorted(principal.scopes),
    )


@router.post("", response_model=ApiKeyCreateResponse, status_code=201)
async def create_api_key(
    request: ApiKeyCreateRequest,
    principal: Annotated[Principal, Depends(get_principal)],
):
    async with async_session_maker() as session:
        try:
            api_key, raw_key = await generate_api_key(
                session=session,
                client_id=request.client_id,
                name=request.name,
                scopes=request.scopes,
                expires_at=request.expires_at,
            )
            await session.commit()
            await _record_key_event(
                action=ACTION_KEY_CREATE,
                decision=AUDIT_DECISION_ALLOWED,
                status=STATUS_OK,
                reason=_format_key_target(
                    key_id=api_key.id,
                    name=api_key.name,
                    client_id=api_key.client_id,
                    scopes=api_key.scopes,
                ),
                status_code=201,
                error_code=None,
                principal=principal,
            )

            return ApiKeyCreateResponse(
                id=api_key.id,
                client_id=api_key.client_id,
                name=api_key.name,
                key_prefix=api_key.key_prefix,
                raw_key=raw_key,
                scopes=api_key.scopes,
                expires_at=api_key.expires_at,
                created_at=api_key.created_at,
            )
        except ValueError as exc:
            await _record_key_event(
                action=ACTION_KEY_CREATE,
                decision=AUDIT_DECISION_DENIED,
                status=STATUS_DENIED,
                reason="bad_request",
                status_code=400,
                error_code="BAD_REQUEST",
                principal=principal,
            )
            raise HTTPException(status_code=400, detail=str(exc))
        except IntegrityError:
            await session.rollback()
            await _record_key_event(
                action=ACTION_KEY_CREATE,
                decision=AUDIT_DECISION_DENIED,
                status=STATUS_DENIED,
                reason="bad_request",
                status_code=400,
                error_code="BAD_REQUEST",
                principal=principal,
            )
            raise HTTPException(
                status_code=400,
                detail="Failed to create API key. Check if client exists.",
            )


@router.get("", response_model=ApiKeyListResponse)
async def list_api_keys(
    client_id: str = Query(..., description="The client ID to list keys for"),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    principal: Annotated[Principal, Depends(get_principal)] = None,
):
    async with async_session_maker() as session:
        try:
            keys = await list_for_client(
                session=session,
                client_id=client_id,
                limit=limit,
                offset=offset,
            )
            return ApiKeyListResponse(
                keys=[ApiKeyResponse.model_validate(k) for k in keys]
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/{key_id}", response_model=ApiKeyResponse)
async def revoke_api_key(
    key_id: str,
    principal: Annotated[Principal, Depends(get_principal)] = None,
):
    if principal is not None and key_id == principal.api_key_id:
        await _record_key_event(
            action=ACTION_KEY_REVOKE,
            decision=AUDIT_DECISION_DENIED,
            status=STATUS_DENIED,
            reason="self_revoke",
            status_code=409,
            error_code="CONFLICT",
            principal=principal,
        )
        raise HTTPException(
            status_code=409,
            detail="You cannot revoke the key you are signed in with.",
        )

    async with async_session_maker() as session:
        target = await get_by_id(session, key_id)
        if target is None:
            await _record_key_event(
                action=ACTION_KEY_REVOKE,
                decision=AUDIT_DECISION_DENIED,
                status=STATUS_DENIED,
                reason="not_found",
                status_code=404,
                error_code="NOT_FOUND",
                principal=principal,
            )
            raise HTTPException(status_code=404, detail="API key not found")

        if is_active_admin(target):
            remaining_admins = await count_active_admin_keys(
                session, exclude_key_id=target.id
            )
            if remaining_admins == 0:
                await _record_key_event(
                    action=ACTION_KEY_REVOKE,
                    decision=AUDIT_DECISION_DENIED,
                    status=STATUS_DENIED,
                    reason="last_admin_key",
                    status_code=409,
                    error_code="CONFLICT",
                    principal=principal,
                )
                raise HTTPException(
                    status_code=409,
                    detail="Cannot revoke the last active admin key.",
                )

        try:
            api_key = await revoke(session, key_id)
            await session.commit()
            await _record_key_event(
                action=ACTION_KEY_REVOKE,
                decision=AUDIT_DECISION_ALLOWED,
                status=STATUS_OK,
                reason=_format_key_target(
                    key_id=api_key.id,
                    name=api_key.name,
                    client_id=api_key.client_id,
                    scopes=api_key.scopes,
                ),
                status_code=200,
                error_code=None,
                principal=principal,
            )
            return ApiKeyResponse.model_validate(api_key)
        except ApiKeyNotFoundError:
            await _record_key_event(
                action=ACTION_KEY_REVOKE,
                decision=AUDIT_DECISION_DENIED,
                status=STATUS_DENIED,
                reason="not_found",
                status_code=404,
                error_code="NOT_FOUND",
                principal=principal,
            )
            raise HTTPException(status_code=404, detail="API key not found")
