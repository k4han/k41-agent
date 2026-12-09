from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import secrets
import time
from urllib.parse import urlencode

import jwt
from fastapi import HTTPException, Request, status

from agent.modules.admin_auth.service import get_admin_auth_service
from agent.shared.config import get_config_service
from agent.shared.infrastructure.http_routing import is_api_path

logger = logging.getLogger(__name__)

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24


@dataclass(frozen=True)
class AdminSession:
    admin_id: int
    version: int
    expires_at: float

    async def is_valid(self) -> bool:
        if time.time() >= self.expires_at:
            return False
        admin = await get_admin_auth_service().get_admin_by_id(self.admin_id)
        return admin is not None and admin.session_version == self.version


def get_secret_key() -> str:
    config = get_config_service()
    secret = config.get_str("security.jwt_secret")

    if not secret or secret == "dummy_secret_key":
        secret = secrets.token_hex(32)
        config.update_setting("security.jwt_secret", secret)
        logger.info("Generated new secure JWT secret and saved to config.")
    return secret


def create_access_token(data: dict) -> str:
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, get_secret_key(), algorithm=ALGORITHM)


async def get_current_admin(request: Request) -> str:
    return str((await get_current_admin_session(request)).admin_id)


async def get_current_admin_session(request: Request) -> AdminSession:
    token = request.cookies.get("admin_token")
    if "Authorization" in request.headers:
        auth_header = request.headers["Authorization"]
        if auth_header.startswith("Bearer "):
            token = auth_header.split(" ", 1)[1]

    if not token:
        if is_api_path(request.url.path):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Not authenticated",
            )
        raise HTTPException(
            status_code=status.HTTP_302_FOUND, headers={"Location": _auth_location(request, "/login")}
        )

    try:
        payload = jwt.decode(
            token,
            get_secret_key(),
            algorithms=[ALGORITHM],
            options={"require": ["exp", "sub", "ver"]},
        )
        admin_id_str = str(payload.get("sub", "")).strip()
        if not admin_id_str:
            raise ValueError("Missing admin subject")

        session = AdminSession(int(admin_id_str), payload["ver"], float(payload["exp"]))
        if not await session.is_valid():
            raise ValueError("Admin not found")

    except Exception:
        if is_api_path(request.url.path):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Could not validate credentials",
            )
        raise HTTPException(
            status_code=status.HTTP_302_FOUND, headers={"Location": _auth_location(request, "/login")}
        )

    if payload.get("password_change_required") and request.url.path not in {
        "/change-password", "/logout",
    }:
        if is_api_path(request.url.path):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "error": "password_change_required",
                    "message": "Change the default admin password before continuing.",
                },
            )
        raise HTTPException(
            status_code=status.HTTP_302_FOUND,
            headers={"Location": _auth_location(request, "/change-password")},
        )
    return session


def _auth_location(request: Request, destination: str) -> str:
    if request.url.path == "/chat" and request.query_params.get("thread_id"):
        return destination + "?" + urlencode({"next": f"/chat?{request.url.query}"})
    return destination
