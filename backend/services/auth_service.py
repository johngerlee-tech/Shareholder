from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Any
import httpx
from fastapi import HTTPException
from sqlalchemy.orm import Session

from config import get_settings
from models.entities import User

logger = logging.getLogger(__name__)

TOKEN_TTL_SECONDS = 30 * 24 * 3600  # 30 天有效
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
GOOGLE_TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(raw: str) -> bytes:
    pad = "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode(raw + pad)


def _jwt_secret() -> bytes:
    settings = get_settings()
    if settings.auth_jwt_secret:
        return settings.auth_jwt_secret.encode("utf-8")
    # 未手動設 CHIP_AUTH_JWT_SECRET 時，由資料庫連線字串衍生穩定簽章金鑰（避免每次重啟登出）
    seed = f"chip-chaser-jwt::{settings.resolved_database_url}"
    return hashlib.sha256(seed.encode("utf-8")).digest()


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return f"pbkdf2_sha256$200000${_b64url_encode(salt)}${_b64url_encode(dk)}"


def verify_password(password: str, stored_hash: str | None) -> bool:
    if not stored_hash or "$" not in stored_hash:
        return False
    try:
        alg, iters_s, salt_b64, dk_b64 = stored_hash.split("$", 3)
        if alg != "pbkdf2_sha256":
            return False
        iters = int(iters_s)
        salt = _b64url_decode(salt_b64)
        expected = _b64url_decode(dk_b64)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iters)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def create_access_token(user: User) -> str:
    now = int(time.time())
    header = _b64url_encode(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    payload_dict = {
        "sub": str(user.id),
        "email": user.email,
        "plan": user.plan,
        "iat": now,
        "exp": now + TOKEN_TTL_SECONDS,
    }
    payload = _b64url_encode(json.dumps(payload_dict, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header}.{payload}".encode("ascii")
    sig = hmac.new(_jwt_secret(), signing_input, hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64url_encode(sig)}"


def decode_access_token(token: str) -> dict[str, Any]:
    try:
        parts = token.strip().split(".")
        if len(parts) != 3:
            raise ValueError("Invalid token structure")
        header_b64, payload_b64, sig_b64 = parts
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        expected_sig = hmac.new(_jwt_secret(), signing_input, hashlib.sha256).digest()
        actual_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, actual_sig):
            raise ValueError("Invalid signature")
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        if int(payload.get("exp") or 0) < int(time.time()):
            raise ValueError("Token expired")
        return payload
    except Exception as exc:
        raise HTTPException(status_code=401, detail="登入憑證無效或已過期，請重新登入") from exc


def serialize_user(user: User) -> dict[str, Any]:
    groups = None
    if user.watchlist_json:
        try:
            groups = json.loads(user.watchlist_json)
        except Exception:
            groups = None
    return {
        "id": user.id,
        "email": user.email,
        "display_name": user.display_name,
        "auth_provider": user.auth_provider,
        "avatar_url": user.avatar_url or "",
        "plan": user.plan or "free",
        "is_vip": (user.plan == "vip"),
        "watchlist_groups": groups,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


def register_local_user(db: Session, email: str, password: str, display_name: str = "") -> dict[str, Any]:
    clean_email = email.strip().lower()
    if not EMAIL_RE.match(clean_email):
        raise HTTPException(status_code=400, detail="請輸入有效的 Email 格式")
    if len(password) < 6:
        raise HTTPException(status_code=400, detail="密碼長度至少需要 6 個字元")

    if db.query(User).filter_by(email=clean_email).first():
        raise HTTPException(status_code=409, detail="此 Email 已經註冊過，請直接登入或使用 Google 登入")

    name = display_name.strip() or clean_email.split("@")[0]
    user = User(
        email=clean_email,
        display_name=name[:100],
        password_hash=hash_password(password),
        auth_provider="local",
        plan="free",  # 預設一律為免費版；VIP 留待商用上架時補齊付費驗證
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return {"access_token": create_access_token(user), "token_type": "bearer", "user": serialize_user(user)}


def login_local_user(db: Session, email: str, password: str) -> dict[str, Any]:
    clean_email = email.strip().lower()
    user = db.query(User).filter_by(email=clean_email).first()
    if not user:
        raise HTTPException(status_code=401, detail="帳號或密碼錯誤")
    if not user.password_hash:
        raise HTTPException(status_code=400, detail="此帳號為 Google 註冊，請使用「Google 帳號登入」")
    if not verify_password(password, user.password_hash):
        raise HTTPException(status_code=401, detail="帳號或密碼錯誤")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="此帳號已停用")

    user.last_login_at = _utcnow_naive()
    db.commit()
    return {"access_token": create_access_token(user), "token_type": "bearer", "user": serialize_user(user)}


def login_with_google_id_token(
    db: Session,
    id_token: str,
    tokeninfo_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """驗證 Google Identity Services 回傳的 ID Token，首次登入自動建立免費版帳號"""
    settings = get_settings()
    if tokeninfo_override is not None:
        info = tokeninfo_override
    else:
        if not settings.google_client_id:
            raise HTTPException(
                status_code=503,
                detail="伺服器尚未設定 CHIP_GOOGLE_CLIENT_ID，請先使用 Email 註冊／登入或於 Render 填入 Google OAuth Client ID",
            )
        if not id_token or len(id_token) < 20:
            raise HTTPException(status_code=400, detail="無效的 Google 認證憑證")
        try:
            with httpx.Client(timeout=10.0) as client:
                r = client.get(GOOGLE_TOKENINFO_URL, params={"id_token": id_token})
                if r.status_code != 200:
                    raise HTTPException(status_code=401, detail="Google 憑證驗證失敗")
                info = r.json()
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"無法連線至 Google 驗證服務：{exc}") from exc

        if info.get("aud") != settings.google_client_id:
            raise HTTPException(status_code=401, detail="Google Client ID 不相符")

    email = str(info.get("email") or "").strip().lower()
    sub = str(info.get("sub") or "").strip()
    verified = str(info.get("email_verified") or "").lower() in ("true", "1")
    if not email or not sub or not verified:
        raise HTTPException(status_code=401, detail="Google 帳號尚未完成 Email 驗證")

    name = str(info.get("name") or email.split("@")[0]).strip()[:100]
    avatar = str(info.get("picture") or "").strip()[:512]

    user = db.query(User).filter((User.google_sub == sub) | (User.email == email)).first()
    if user:
        if not user.google_sub:
            user.google_sub = sub
        if avatar:
            user.avatar_url = avatar
        user.last_login_at = _utcnow_naive()
    else:
        user = User(
            email=email,
            display_name=name,
            password_hash=None,
            auth_provider="google",
            google_sub=sub,
            avatar_url=avatar,
            plan="free",  # 首次 Google 登入一律預設免費版
        )
        db.add(user)

    db.commit()
    db.refresh(user)
    return {"access_token": create_access_token(user), "token_type": "bearer", "user": serialize_user(user)}


def get_user_from_bearer(db: Session, authorization: str | None) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="請先登入帳號")
    token = authorization.split(" ", 1)[1].strip()
    payload = decode_access_token(token)
    uid = int(payload.get("sub") or 0)
    user = db.query(User).filter_by(id=uid, is_active=True).first()
    if not user:
        raise HTTPException(status_code=401, detail="找不到對應會員帳號，請重新登入")
    return user
