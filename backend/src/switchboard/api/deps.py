import hashlib
import hmac
from typing import Annotated

from fastapi import Depends, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.config import get_settings
from switchboard.db import get_session

Session = Annotated[AsyncSession, Depends(get_session)]

_bearer = HTTPBearer(auto_error=False)


def key_label(key: str) -> str:
    """Short, stable name for an API key, recorded as `decided_by` without storing the key."""
    return "key-" + hashlib.sha256(key.encode()).hexdigest()[:8]


def _check(key: str | None) -> str:
    """Label of the operator for a valid key. With no keys configured (only possible when
    ALLOW_NO_AUTH is set, see the app's startup check) every request is the anonymous operator."""
    keys = get_settings().api_key_list
    if not keys:
        return "operator"
    matched: str | None = None
    for candidate in keys:  # no early exit: timing does not reveal which key matched
        if key is not None and hmac.compare_digest(key.encode(), candidate.encode()):
            matched = candidate
    if matched is None:
        raise HTTPException(
            401, "invalid or missing API key", headers={"WWW-Authenticate": "Bearer"}
        )
    return key_label(matched)


def authenticate(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> str:
    return _check(credentials.credentials if credentials else None)


def authenticate_stream(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    token: Annotated[str | None, Query()] = None,
) -> str:
    """Like `authenticate`, but also accepts `?token=` because EventSource cannot set headers."""
    return _check(credentials.credentials if credentials else token)


Operator = Annotated[str, Depends(authenticate)]
