"""Per-user API tokens for the optional MCP job client.

The raw token is returned once when it is created.  Only its SHA-256 hash is
stored, and every lookup is restricted to an active, non-disabled account.
"""
import hashlib
import secrets
import time

import sqlalchemy as sa

from . import db


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_token(uid: str, name: str = "") -> dict:
    """Create a token for one account and return the raw token exactly once."""
    from . import auth

    user = auth.get_user(uid)
    if not user or user.disabled:
        raise ValueError("This account is not available.")
    if not auth.is_verified(uid):
        raise ValueError("Confirm your email before creating an MCP token.")
    raw = "uc_mcp_" + secrets.token_urlsafe(32)
    token_id = "mcp_" + secrets.token_hex(8)
    clean_name = str(name or "").strip()[:80] or "MCP client"
    now = time.time()
    with db.engine.begin() as c:
        c.execute(db.mcp_tokens.insert().values(
            id=token_id, token_hash=_hash(raw), user_id=uid, name=clean_name, created_at=now))
    return {"id": token_id, "name": clean_name, "created_at": now, "token": raw}


def user_for_token(token: str):
    """Return the active owner of a raw token, or None without revealing why it failed."""
    if not isinstance(token, str) or not token or len(token) > 200:
        return None
    h = _hash(token)
    now = time.time()
    with db.engine.begin() as c:
        row = c.execute(sa.select(db.mcp_tokens).where(
            db.mcp_tokens.c.token_hash == h,
            db.mcp_tokens.c.revoked_at.is_(None),
        )).first()
        if not row:
            return None
        user = c.execute(sa.select(db.users).where(
            db.users.c.id == row.user_id,
            db.users.c.disabled == sa.false(),
        )).first()
        if not user:
            return None
        # Avoid a database write on every request while still making the
        # metadata useful in the account's Settings page.
        if not row.last_used_at or now - row.last_used_at >= 60:
            c.execute(db.mcp_tokens.update().where(db.mcp_tokens.c.id == row.id).values(last_used_at=now))
        return user


def list_tokens(uid: str) -> list:
    """Public metadata only: never return a raw token or its hash."""
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.mcp_tokens).where(
            db.mcp_tokens.c.user_id == uid,
            db.mcp_tokens.c.revoked_at.is_(None),
        ).order_by(db.mcp_tokens.c.created_at.desc())).all()
    return [{"id": r.id, "name": r.name, "created_at": r.created_at, "last_used_at": r.last_used_at}
            for r in rows]


def revoke_token(uid: str, token_id: str) -> bool:
    """Revoke one of the caller's own tokens; other users' ids are indistinguishable."""
    if not token_id or len(token_id) > 40:
        return False
    with db.engine.begin() as c:
        result = c.execute(db.mcp_tokens.update().where(
            db.mcp_tokens.c.id == token_id,
            db.mcp_tokens.c.user_id == uid,
            db.mcp_tokens.c.revoked_at.is_(None),
        ).values(revoked_at=time.time()))
        return bool(result.rowcount)


def revoke_all(uid: str) -> None:
    """Revoke every active token after a password change or account disable."""
    with db.engine.begin() as c:
        c.execute(db.mcp_tokens.update().where(
            db.mcp_tokens.c.user_id == uid,
            db.mcp_tokens.c.revoked_at.is_(None),
        ).values(revoked_at=time.time()))
