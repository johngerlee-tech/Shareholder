from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import smtplib
import socket
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any
import httpx
from fastapi import HTTPException
from sqlalchemy.orm import Session

from config import get_settings
from models.entities import AlertRule, SystemConfig, TrackedBroker, User

logger = logging.getLogger(__name__)

TOKEN_TTL_SECONDS = 30 * 24 * 3600  # 30 天有效
EMAIL_LOCAL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._%+-]{0,62}[A-Za-z0-9])?$")
EMAIL_DOMAIN_RE = re.compile(r"^(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24}$")
COMMON_DOMAIN_TYPOS: dict[str, str] = {
    "gamil.com": "gmail.com",
    "gnail.com": "gmail.com",
    "gmial.com": "gmail.com",
    "gmal.com": "gmail.com",
    "gmaill.com": "gmail.com",
    "gmail.co": "gmail.com",
    "gmail.con": "gmail.com",
    "gmail.cm": "gmail.com",
    "yaho.com": "yahoo.com",
    "yahoo.com.tw.": "yahoo.com.tw",
    "yahoo.con": "yahoo.com",
    "hotmial.com": "hotmail.com",
    "hotmal.com": "hotmail.com",
    "outlok.com": "outlook.com",
    "iclod.com": "icloud.com",
}
BLOCKED_DISPOSABLE_DOMAINS: set[str] = {
    "mailinator.com",
    "tempmail.com",
    "temp-mail.org",
    "guerrillamail.com",
    "10minutemail.com",
    "yopmail.com",
    "trashmail.com",
    "sharklasers.com",
    "throwawaymail.com",
    "getnada.com",
    "test.test",
    "example.invalid",
    "invalid.com",
}
OTP_EXPIRE_SECONDS = 600          # 驗證碼 10 分鐘有效
OTP_RESEND_COOLDOWN_SECONDS = 60  # 重寄冷卻 60 秒
OTP_MAX_ATTEMPTS = 5              # 單組驗證碼最多試錯 5 次
GOOGLE_TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
RESEND_API_URL = "https://api.resend.com/emails"
BREVO_API_URL = "https://api.brevo.com/v3/smtp/email"


def validate_registration_email(email: str, *, check_dns: bool = False) -> str:
    """嚴格檢核信箱格式、常見拼字錯誤、免洗信箱與網域有效性"""
    raw = str(email or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="請輸入電子信箱（Email）")
    if any(ch.isspace() for ch in raw):
        raise HTTPException(status_code=400, detail="信箱不可包含空白字元，請重新檢查")
    if len(raw) > 254 or raw.count("@") != 1:
        raise HTTPException(status_code=400, detail="信箱格式不正確，請輸入完整 Email（例如 name@gmail.com）")
    local, domain = raw.split("@", 1)
    domain_l = domain.lower()
    if ".." in local or ".." in domain_l or not EMAIL_LOCAL_RE.match(local):
        raise HTTPException(status_code=400, detail="信箱帳號名稱不合規定（不可含連續點號或特殊字元）")
    if not EMAIL_DOMAIN_RE.match(domain_l):
        raise HTTPException(status_code=400, detail="信箱網域格式不合規定（例如需為 @gmail.com、@yahoo.com.tw 等有效網域）")
    if domain_l in COMMON_DOMAIN_TYPOS:
        suggested = COMMON_DOMAIN_TYPOS[domain_l]
        raise HTTPException(status_code=400, detail=f"信箱網域「{domain_l}」疑似拼字錯誤，請確認是否應為「{suggested}」")
    if domain_l in BLOCKED_DISPOSABLE_DOMAINS:
        raise HTTPException(status_code=400, detail="不支援使用臨時／免洗信箱註冊，請改用常用正式信箱或 Google 帳號登入")
    if check_dns and domain_l not in ("example.com", "gmail.com", "yahoo.com", "yahoo.com.tw", "hotmail.com", "outlook.com", "icloud.com"):
        try:
            socket.getaddrinfo(domain_l, None)
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"查無信箱網域「{domain_l}」，請確認信箱是否輸入正確") from exc
    return f"{local.lower()}@{domain_l}"


def _hash_otp(email: str, code: str) -> str:
    msg = f"otp::{email.strip().lower()}::{code.strip()}".encode("utf-8")
    return hmac.new(_jwt_secret(), msg, hashlib.sha256).hexdigest()


def _parse_sender_identity(raw_from: str, fallback_email: str = "") -> tuple[str, str]:
    """解析 '顯示名稱 <email@domain>' 或純 email，回傳 (name, email)。"""
    raw = (raw_from or "").strip()
    m = re.match(r"^(.*?)\s*<([^<>@\s]+@[^<>@\s]+)>$", raw)
    if m:
        name = m.group(1).strip().strip('"').strip("'") or "籌碼追追追"
        return name, m.group(2).strip()
    if "@" in raw:
        return "籌碼追追追", raw
    return "籌碼追追追", (fallback_email or "").strip()


def send_verification_email(to_email: str, code: str, display_name: str = "") -> str:
    """發送 6 位數信箱驗證碼（優先走 HTTPS 443：Brevo → Google Apps Script Webhook → Resend，其次 SMTP）"""
    settings = get_settings()
    subject = f"《籌碼追追追》會員註冊驗證碼：{code}"
    greeting = f"{display_name} 您好，" if display_name else "您好，"
    text_body = (
        f"{greeting}\n\n"
        f"歡迎註冊《籌碼追追追》台股籌碼看盤平台！\n"
        f"您的 6 位數信箱驗證碼為：{code}\n\n"
        f"請於 10 分鐘內回到 App 輸入驗證碼即可完成驗證並啟用帳號。\n"
        f"若非您本人操作，請忽略此信件。\n"
    )
    html_body = f"""
    <div style="font-family:-apple-system,BlinkMacSystemFont,'PingFang TC','Microsoft JhengHei',sans-serif;max-width:480px;margin:0 auto;background:#141413;color:#f5f4f0;padding:24px;border-radius:14px;border:1px solid #2e2c28">
      <div style="color:#dfba76;font-size:18px;font-weight:800;margin-bottom:10px">《籌碼追追追》信箱驗證碼</div>
      <p style="font-size:14px;line-height:1.6;color:#d6d3cd">{greeting}感謝註冊《籌碼追追追》！請於 <strong>10 分鐘內</strong> 在 App 畫面輸入以下 6 位數驗證碼完成驗證：</p>
      <div style="margin:18px 0;padding:16px;text-align:center;background:#1f1e1b;border:1px solid #dfba76;border-radius:10px;font-size:32px;font-weight:900;letter-spacing:8px;color:#dfba76;font-family:monospace">{code}</div>
      <p style="font-size:12px;color:#8f8c86;line-height:1.5">若非您本人申請註冊，請直接忽略本信件。</p>
    </div>
    """

    # 1. Brevo HTTPS API（最推薦給 Render 免費主機：HTTPS 443 永不被擋、免費 300 封/天、免買網域即可寄給任意朋友）
    if settings.brevo_api_key:
        sender_name, sender_email = _parse_sender_identity(
            settings.email_from, fallback_email=settings.smtp_user or "johngerlee@gmail.com"
        )
        try:
            with httpx.Client(timeout=12.0) as client:
                r = client.post(
                    BREVO_API_URL,
                    headers={
                        "api-key": settings.brevo_api_key.strip(),
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                    },
                    json={
                        "sender": {"name": sender_name, "email": sender_email},
                        "to": [{"email": to_email}],
                        "subject": subject,
                        "textContent": text_body,
                        "htmlContent": html_body,
                    },
                )
                if r.status_code in (200, 201, 202):
                    return "brevo"
                logger.warning("Brevo email API returned %s: %s", r.status_code, r.text[:240])
                raise HTTPException(status_code=502, detail="驗證信發送失敗（Brevo 寄信服務回應異常），請稍後重試或改用 Google 帳號登入")
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("Brevo email send error: %s", exc)
            raise HTTPException(status_code=502, detail="無法連線至 Brevo 寄信服務，請稍後重試或改用 Google 帳號登入") from exc

    # 2. Google Apps Script / 自訂 HTTPS Webhook（免註冊第三方、直接用本人 Gmail 透過 HTTPS 443 寄信，Render 絕不擋埠）
    if settings.email_webhook_url:
        sender_name, _ = _parse_sender_identity(settings.email_from, fallback_email=settings.smtp_user)
        try:
            with httpx.Client(timeout=15.0, follow_redirects=True) as client:
                r = client.post(
                    settings.email_webhook_url.strip(),
                    headers={"Content-Type": "application/json"},
                    json={
                        "secret": settings.email_webhook_secret.strip(),
                        "to": to_email,
                        "subject": subject,
                        "text": text_body,
                        "html": html_body,
                        "sender_name": sender_name,
                    },
                )
                if r.status_code in (200, 201, 202):
                    body_txt = (r.text or "").strip()
                    if '"ok":false' in body_txt.replace(" ", "").lower() or '"error"' in body_txt.lower():
                        logger.warning("Email webhook returned error payload: %s", body_txt[:240])
                        raise HTTPException(status_code=502, detail="驗證信發送失敗（Gmail 橋接服務回應錯誤），請確認設定或改用 Google 登入")
                    return "webhook"
                logger.warning("Email webhook returned %s: %s", r.status_code, r.text[:240])
                raise HTTPException(status_code=502, detail="驗證信發送失敗（HTTPS 寄信通道回應異常），請稍後重試或改用 Google 帳號登入")
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("Email webhook send error: %s", exc)
            raise HTTPException(status_code=502, detail="無法連線至 HTTPS 寄信通道，請稍後重試或改用 Google 帳號登入") from exc

    # 3. Resend HTTPS API（適合已綁定自有網域者，HTTPS 443 永不被擋，免費額度 3,000 封/月）
    if settings.resend_api_key:
        from_addr = (settings.email_from or "籌碼追追追 <onboarding@resend.dev>").strip()
        try:
            with httpx.Client(timeout=12.0) as client:
                r = client.post(
                    RESEND_API_URL,
                    headers={
                        "Authorization": f"Bearer {settings.resend_api_key.strip()}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "from": from_addr,
                        "to": [to_email],
                        "subject": subject,
                        "text": text_body,
                        "html": html_body,
                    },
                )
                if r.status_code in (200, 201):
                    return "resend"
                logger.warning("Resend email API returned %s: %s", r.status_code, r.text[:240])
                raise HTTPException(status_code=502, detail="驗證信發送失敗（Resend 寄信服務回應異常），請稍後重試或改用 Google 帳號登入")
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("Resend email send error: %s", exc)
            raise HTTPException(status_code=502, detail="無法連線至寄信服務，請稍後重試或改用 Google 帳號登入") from exc

    # 4. 標準 SMTP（本機或付費主機適用；Render 免費方案會封鎖對外 25/465/587 埠）
    if settings.smtp_host and settings.smtp_user and settings.smtp_password:
        from_addr = (settings.email_from or settings.smtp_user).strip()
        smtp_pass = re.sub(r"\s+", "", settings.smtp_password)
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = from_addr
        msg["To"] = to_email
        msg.set_content(text_body)
        msg.add_alternative(html_body, subtype="html")
        try:
            if settings.smtp_use_tls or settings.smtp_port == 587:
                with smtplib.SMTP(settings.smtp_host.strip(), int(settings.smtp_port), timeout=12) as srv:
                    srv.ehlo()
                    srv.starttls()
                    srv.login(settings.smtp_user.strip(), smtp_pass)
                    srv.send_message(msg)
            else:
                with smtplib.SMTP_SSL(settings.smtp_host.strip(), int(settings.smtp_port), timeout=12) as srv:
                    srv.login(settings.smtp_user.strip(), smtp_pass)
                    srv.send_message(msg)
            return "smtp"
        except Exception as exc:
            logger.exception("SMTP email send error: %s", exc)
            raise HTTPException(status_code=502, detail="驗證信寄送失敗（主機封鎖 SMTP 埠或認證異常），請改用 HTTPS 寄信通道或 Google 帳號登入") from exc

    raise HTTPException(
        status_code=503,
        detail="系統尚未設定信箱寄信服務（需設定 CHIP_BREVO_API_KEY / CHIP_EMAIL_WEBHOOK_URL / CHIP_RESEND_API_KEY），請先使用上方「Google 帳號快速登入」",
    )


def _issue_and_send_otp(db: Session, user: User) -> str:
    now = _utcnow_naive()
    code = f"{secrets.randbelow(1_000_000):06d}"
    delivery = send_verification_email(user.email, code, user.display_name)
    user.email_verify_code_hash = _hash_otp(user.email, code)
    user.email_verify_expires_at = now + timedelta(seconds=OTP_EXPIRE_SECONDS)
    user.email_verify_sent_at = now
    user.email_verify_attempts = 0
    db.commit()
    return delivery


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


def get_super_admin_emails() -> set[str]:
    raw = get_settings().super_admin_emails or ""
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def is_super_admin_email(email: str | None) -> bool:
    return bool(email) and email.strip().lower() in get_super_admin_emails()


def serialize_user(user: User, include_admin_fields: bool = False) -> dict[str, Any]:
    groups = None
    if user.watchlist_json:
        try:
            groups = json.loads(user.watchlist_json)
        except Exception:
            groups = None
    preferences: dict[str, Any] = {}
    if getattr(user, "preferences_json", None):
        try:
            parsed_pref = json.loads(user.preferences_json)
            if isinstance(parsed_pref, dict):
                preferences = parsed_pref
        except Exception:
            preferences = {}
    super_admin = is_super_admin_email(user.email)
    effective_plan = "vip" if (super_admin or user.plan == "vip") else "free"
    data = {
        "id": user.id,
        "email": user.email,
        "display_name": user.display_name,
        "auth_provider": user.auth_provider,
        "avatar_url": user.avatar_url or "",
        "plan": effective_plan,
        "is_vip": (effective_plan == "vip"),
        "is_super_admin": super_admin,
        "email_verified": bool(super_admin or user.auth_provider == "google" or getattr(user, "email_verified", True)),
        "approval_status": "approved" if super_admin else (user.approval_status or "pending"),
        "vip_source": "super_admin" if super_admin else (user.vip_source or ""),
        "watchlist_groups": groups,
        "preferences": preferences,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
    }
    if include_admin_fields:
        data.update(
            {
                "is_active": bool(user.is_active),
                "vip_approved_by": user.vip_approved_by or "",
                "vip_approved_at": user.vip_approved_at.isoformat() if user.vip_approved_at else None,
                "admin_note": user.admin_note or "",
            }
        )
    return data


def register_local_user(db: Session, email: str, password: str, display_name: str = "") -> dict[str, Any]:
    settings = get_settings()
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    clean_email = validate_registration_email(email, check_dns=is_pg)
    if len(password) < 6:
        raise HTTPException(status_code=400, detail="密碼長度至少需要 6 個字元")

    super_admin = is_super_admin_email(clean_email)
    need_verify = bool(settings.email_verification_required and not super_admin)

    existing = db.query(User).filter_by(email=clean_email).first()
    if existing:
        if existing.auth_provider == "google" or getattr(existing, "email_verified", True) or not need_verify:
            raise HTTPException(status_code=409, detail="此 Email 已經註冊過，請直接登入或使用 Google 登入")
        # 尚未完成信箱驗證的半完成帳號：允許重設密碼並重新發送 6 位數驗證碼
        existing.password_hash = hash_password(password)
        if display_name.strip():
            existing.display_name = display_name.strip()[:100]
        delivery = _issue_and_send_otp(db, existing)
        return {
            "status": "verification_required",
            "requires_email_verification": True,
            "email": existing.email,
            "expires_in_seconds": OTP_EXPIRE_SECONDS,
            "resend_cooldown_seconds": OTP_RESEND_COOLDOWN_SECONDS,
            "delivery": delivery,
            "message": f"已重新發送 6 位數驗證碼至 {existing.email}，請於 10 分鐘內至信箱查收並完成驗證",
        }

    name = display_name.strip() or clean_email.split("@")[0]
    user = User(
        email=clean_email,
        display_name=name[:100],
        password_hash=hash_password(password),
        auth_provider="local",
        plan="vip" if super_admin else "free",  # 一般會員預設免費版；超級總管自動具備完整權限
        approval_status="approved" if super_admin else "pending",
        vip_source="super_admin" if super_admin else "",
        email_verified=(not need_verify),
    )
    db.add(user)
    db.flush()

    if need_verify:
        try:
            delivery = _issue_and_send_otp(db, user)
        except Exception:
            db.rollback()
            raise
        return {
            "status": "verification_required",
            "requires_email_verification": True,
            "email": user.email,
            "expires_in_seconds": OTP_EXPIRE_SECONDS,
            "resend_cooldown_seconds": OTP_RESEND_COOLDOWN_SECONDS,
            "delivery": delivery,
            "message": f"驗證碼已寄送至 {user.email}，請至信箱收取 6 位數驗證碼後即可啟用登入",
        }

    db.commit()
    db.refresh(user)
    return {"access_token": create_access_token(user), "token_type": "bearer", "user": serialize_user(user)}


def verify_local_email_code(db: Session, email: str, code: str) -> dict[str, Any]:
    clean_email = validate_registration_email(email, check_dns=False)
    clean_code = re.sub(r"\s+", "", str(code or ""))
    if not re.fullmatch(r"\d{6}", clean_code):
        raise HTTPException(status_code=400, detail="請輸入信箱收到的 6 位數數字驗證碼")

    user = db.query(User).filter_by(email=clean_email).first()
    if not user:
        raise HTTPException(status_code=404, detail="找不到此註冊信箱，請先完成註冊")
    if user.email_verified:
        return {"access_token": create_access_token(user), "token_type": "bearer", "user": serialize_user(user)}

    now = _utcnow_naive()
    if not user.email_verify_code_hash or not user.email_verify_expires_at or user.email_verify_expires_at < now:
        raise HTTPException(status_code=400, detail="驗證碼已過期，請點擊「重新寄送驗證碼」")
    if int(user.email_verify_attempts or 0) >= OTP_MAX_ATTEMPTS:
        raise HTTPException(status_code=429, detail="驗證碼錯誤次數過多，請點擊「重新寄送驗證碼」取得新驗證碼")

    expected = _hash_otp(clean_email, clean_code)
    if not hmac.compare_digest(expected, user.email_verify_code_hash):
        user.email_verify_attempts = int(user.email_verify_attempts or 0) + 1
        db.commit()
        left = max(0, OTP_MAX_ATTEMPTS - user.email_verify_attempts)
        raise HTTPException(status_code=400, detail=f"驗證碼不正確，尚餘 {left} 次嘗試機會")

    user.email_verified = True
    user.email_verify_code_hash = ""
    user.email_verify_expires_at = None
    user.email_verify_attempts = 0
    user.last_login_at = now
    db.commit()
    db.refresh(user)
    return {"access_token": create_access_token(user), "token_type": "bearer", "user": serialize_user(user)}


def resend_local_email_code(db: Session, email: str) -> dict[str, Any]:
    clean_email = validate_registration_email(email, check_dns=False)
    user = db.query(User).filter_by(email=clean_email).first()
    if not user:
        raise HTTPException(status_code=404, detail="找不到此註冊信箱，請先註冊帳號")
    if user.email_verified:
        raise HTTPException(status_code=400, detail="此信箱已完成驗證，請直接登入")

    now = _utcnow_naive()
    if user.email_verify_sent_at:
        elapsed = (now - user.email_verify_sent_at).total_seconds()
        if elapsed < OTP_RESEND_COOLDOWN_SECONDS:
            wait_s = int(OTP_RESEND_COOLDOWN_SECONDS - elapsed) + 1
            raise HTTPException(status_code=429, detail=f"請稍候 {wait_s} 秒後再重新寄送驗證碼")

    delivery = _issue_and_send_otp(db, user)
    return {
        "status": "sent",
        "email": user.email,
        "expires_in_seconds": OTP_EXPIRE_SECONDS,
        "resend_cooldown_seconds": OTP_RESEND_COOLDOWN_SECONDS,
        "delivery": delivery,
        "message": f"已重新寄送 6 位數驗證碼至 {user.email}，請查收信箱（含垃圾郵件匣）",
    }


def login_local_user(db: Session, email: str, password: str) -> dict[str, Any]:
    clean_email = validate_registration_email(email, check_dns=False)
    user = db.query(User).filter_by(email=clean_email).first()
    if not user:
        raise HTTPException(status_code=401, detail="帳號或密碼錯誤")
    if not user.password_hash:
        raise HTTPException(status_code=400, detail="此帳號為 Google 註冊，請使用「Google 帳號登入」")
    if not verify_password(password, user.password_hash):
        raise HTTPException(status_code=401, detail="帳號或密碼錯誤")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="此帳號已停用")

    settings = get_settings()
    if settings.email_verification_required and not is_super_admin_email(user.email) and not getattr(user, "email_verified", True):
        raise HTTPException(
            status_code=403,
            detail="EMAIL_NOT_VERIFIED:此信箱尚未完成驗證，請先輸入信箱收到的 6 位數驗證碼後再登入",
        )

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
        user.email_verified = True
        user.last_login_at = _utcnow_naive()
    else:
        super_admin = is_super_admin_email(email)
        user = User(
            email=email,
            display_name=name,
            password_hash=None,
            auth_provider="google",
            google_sub=sub,
            avatar_url=avatar,
            plan="vip" if super_admin else "free",  # 首次 Google 登入一般會員一律預設免費版
            approval_status="approved" if super_admin else "pending",
            vip_source="super_admin" if super_admin else "",
            email_verified=True,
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


def require_super_admin(db: Session, authorization: str | None) -> User:
    """強制驗證超級總管身份（johngerlee@gmail.com），非超級總管一律回 403"""
    user = get_user_from_bearer(db, authorization)
    if not is_super_admin_email(user.email):
        raise HTTPException(status_code=403, detail="權限不足：僅限超級總管帳號存取管理後台")
    return user


def admin_update_member(
    db: Session,
    admin_user: User,
    target_user_id: int,
    *,
    plan: str | None = None,
    approval_status: str | None = None,
    is_active: bool | None = None,
    admin_note: str | None = None,
) -> dict[str, Any]:
    """超級總管審批註冊會員：可在未參加商用繳費情況下直接核准升級為 VIP 會員或降回免費版"""
    target = db.query(User).filter_by(id=target_user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="找不到該會員帳號")

    if is_super_admin_email(target.email):
        if is_active is False or plan == "free" or approval_status == "rejected":
            raise HTTPException(status_code=400, detail="無法停用或降級超級總管帳號")

    if plan is not None:
        if plan not in ("free", "vip"):
            raise HTTPException(status_code=400, detail="plan 必須為 free 或 vip")
        target.plan = plan
        if plan == "vip":
            target.approval_status = approval_status or "approved"
            target.vip_source = "admin_approved"
            target.vip_approved_by = admin_user.email
            target.vip_approved_at = _utcnow_naive()
        else:
            target.vip_source = ""
            target.vip_approved_by = ""
            target.vip_approved_at = None

    if approval_status is not None:
        if approval_status not in ("pending", "approved", "rejected"):
            raise HTTPException(status_code=400, detail="approval_status 無效")
        target.approval_status = approval_status
        if approval_status == "rejected":
            target.plan = "free"
            target.vip_source = ""

    if is_active is not None:
        target.is_active = bool(is_active)

    if admin_note is not None:
        target.admin_note = str(admin_note).strip()[:255]

    db.commit()
    db.refresh(target)
    return serialize_user(target, include_admin_fields=True)


def admin_delete_member(db: Session, admin_user: User, target_user_id: int) -> dict[str, Any]:
    """超級總管永久刪除一般會員帳號，並一併清除該會員的到價通知與追蹤分點，避免關聯外鍵殘留。"""
    target = db.query(User).filter_by(id=target_user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="找不到該會員帳號")

    if target.id == admin_user.id or is_super_admin_email(target.email):
        raise HTTPException(status_code=400, detail="無法刪除超級總管帳號")

    deleted_id = target.id
    deleted_email = target.email
    deleted_alerts = (
        db.query(AlertRule)
        .filter(AlertRule.user_id == deleted_id)
        .delete(synchronize_session=False)
    )
    deleted_brokers = (
        db.query(TrackedBroker)
        .filter(TrackedBroker.user_id == deleted_id)
        .delete(synchronize_session=False)
    )
    db.delete(target)
    db.commit()
    return {
        "status": "deleted",
        "deleted_user_id": deleted_id,
        "deleted_email": deleted_email,
        "deleted_alerts": int(deleted_alerts or 0),
        "deleted_brokers": int(deleted_brokers or 0),
    }


# 預設免費會員開放權限（即時分時／K 線等基本功能預設全面開放，總管可於後台即時調整）
DEFAULT_FREE_PERMISSIONS: dict[str, Any] = {
    "free_intraday_kline": True,       # 即時分時走勢／多週期 K 線（基本功能開放免費會員）
    "free_major_weekly": True,         # 大股東週報與 15 級距
    "free_inst_margin": True,          # 三大法人／資券／當沖／借券／籌碼分布
    "free_fundamentals": True,         # 營收／獲利／股利／基本面
    "free_broker_reports": True,       # 分點日報與分點主力
    "free_vip_strategies": False,      # 進階 VIP 策略（預設限 VIP，總管可隨時開放）
    "free_show_banner": True,          # 免費版底部方案橫幅
    "free_watchlist_editable": False,  # 免費版是否允許編輯／自建自選股（預設關閉：僅唯讀 5 檔台股權值股，VIP 解鎖編修）
    "free_watchlist_max_groups": 2,    # 開放免費編輯時之群組上限
    "enable_push_channels": False,     # 即時手機推播通道（Telegram/LINE/Web Push）：預設鎖定僅超級總管可見，須由總管手動開放
}


def get_free_permissions(db: Session) -> dict[str, Any]:
    merged = dict(DEFAULT_FREE_PERMISSIONS)
    row = db.query(SystemConfig).filter_by(key="free_permissions").first()
    if row and row.value_json:
        try:
            saved = json.loads(row.value_json)
            if isinstance(saved, dict):
                for k, default_v in DEFAULT_FREE_PERMISSIONS.items():
                    if k in saved:
                        if isinstance(default_v, bool):
                            merged[k] = bool(saved[k])
                        elif isinstance(default_v, int):
                            merged[k] = max(1, min(99, int(saved[k])))
        except Exception:
            pass
    return merged


def update_free_permissions(db: Session, admin_user: User, patch: dict[str, Any]) -> dict[str, Any]:
    current = get_free_permissions(db)
    for k, default_v in DEFAULT_FREE_PERMISSIONS.items():
        if k in patch:
            if isinstance(default_v, bool):
                current[k] = bool(patch[k])
            elif isinstance(default_v, int):
                try:
                    current[k] = max(1, min(99, int(patch[k])))
                except (TypeError, ValueError):
                    pass

    row = db.query(SystemConfig).filter_by(key="free_permissions").first()
    raw_json = json.dumps(current, ensure_ascii=False)
    if row:
        row.value_json = raw_json
        row.updated_by = admin_user.email
        row.updated_at = _utcnow_naive()
    else:
        db.add(
            SystemConfig(
                key="free_permissions",
                value_json=raw_json,
                updated_by=admin_user.email,
                updated_at=_utcnow_naive(),
            )
        )
    db.commit()
    return current
