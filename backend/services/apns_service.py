from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any
import httpx
from sqlalchemy.orm import Session

from config import get_settings
from models.entities import AlertRule, DailyPrice, DeviceToken
from services.chip_engine import compute_chip_detail

logger = logging.getLogger(__name__)


class APNsNotificationService:
    """跨平台通知服務：支援 APNs 封包、Telegram Bot、LINE Messaging API、Webhook 與盤中即時觸發評估"""

    @staticmethod
    def build_apns_payload(title: str, body: str, stock_id: str | None = None, target_tab: str = "chips") -> dict[str, Any]:
        payload: dict[str, Any] = {
            "aps": {
                "alert": {"title": title, "body": body},
                "sound": "default",
                "badge": 1,
            },
            "sent_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "target_tab": target_tab,
        }
        if stock_id:
            payload["stock_id"] = stock_id
        return payload

    @staticmethod
    def dispatch_external_push(
        title: str,
        body: str,
        *,
        telegram_bot_token: str = "",
        telegram_chat_id: str = "",
        line_channel_access_token: str = "",
        line_user_id: str = "",
        webhook_url: str = "",
    ) -> dict[str, Any]:
        """發送即時手機通知至 Telegram Bot / LINE Messaging API / 自訂 Webhook"""
        settings = get_settings()
        tg_token = (telegram_bot_token or settings.telegram_bot_token).strip()
        tg_chat = (telegram_chat_id or settings.telegram_chat_id).strip()
        line_token = (line_channel_access_token or settings.line_channel_access_token).strip()
        line_uid = (line_user_id or settings.line_user_id).strip()
        wh_url = (webhook_url or settings.push_webhook_url).strip()

        results: dict[str, Any] = {}
        full_text = f"【籌碼追追追】{title}\n{body}"

        with httpx.Client(timeout=10.0) as client:
            if tg_token and tg_chat:
                try:
                    r = client.post(
                        f"https://api.telegram.org/bot{tg_token}/sendMessage",
                        json={"chat_id": tg_chat, "text": full_text},
                    )
                    results["telegram"] = {"ok": r.status_code == 200, "status": r.status_code}
                except Exception as exc:
                    results["telegram"] = {"ok": False, "error": str(exc)}

            if line_token and line_uid:
                try:
                    r = client.post(
                        "https://api.line.me/v2/bot/message/push",
                        headers={"Authorization": f"Bearer {line_token}"},
                        json={"to": line_uid, "messages": [{"type": "text", "text": full_text}]},
                    )
                    results["line"] = {"ok": r.status_code == 200, "status": r.status_code}
                except Exception as exc:
                    results["line"] = {"ok": False, "error": str(exc)}

            if wh_url:
                try:
                    r = client.post(
                        wh_url,
                        json={
                            "title": title,
                            "body": body,
                            "text": full_text,
                            "content": full_text,
                            "sent_at": datetime.now(timezone.utc).isoformat(),
                        },
                    )
                    results["webhook"] = {"ok": 200 <= r.status_code < 300, "status": r.status_code}
                except Exception as exc:
                    results["webhook"] = {"ok": False, "error": str(exc)}

        return results

    def evaluate_price_alerts(
        self,
        db: Session,
        *,
        user_id: int | None = None,
        live_quotes: dict[str, dict] | None = None,
        telegram_bot_token: str = "",
        telegram_chat_id: str = "",
        line_channel_access_token: str = "",
        line_user_id: str = "",
        webhook_url: str = "",
        dispatch: bool = False,
    ) -> list[dict[str, Any]]:
        """比對最新即時價（或收盤價）與集保週變動，評估指定會員的警示規則並可選推送至 Telegram / LINE / Webhook"""
        q = db.query(AlertRule).filter_by(is_enabled=True)
        if user_id is not None:
            q = q.filter(AlertRule.user_id == user_id)
        rules = q.all()
        devices = db.query(DeviceToken).filter_by(price_alert_push=True).all()
        triggered: list[dict[str, Any]] = []
        qmap = live_quotes or {}

        for rule in rules:
            hit = False
            reason = ""
            target_tab = "technical"

            if rule.alert_type in ("price_above", "price_below"):
                live_q = qmap.get(rule.stock_id)
                cur_price = float(live_q["price"]) if (live_q and float(live_q.get("price") or 0) > 0) else 0.0
                if cur_price <= 0:
                    latest_price = (
                        db.query(DailyPrice)
                        .filter_by(stock_id=rule.stock_id)
                        .order_by(DailyPrice.trade_date.desc())
                        .first()
                    )
                    cur_price = float(latest_price.close) if latest_price else 0.0
                if cur_price <= 0:
                    continue

                if rule.alert_type == "price_above" and cur_price >= rule.threshold_value:
                    hit = True
                    reason = f"股價突破設定門檻 {rule.threshold_value:.2f}（最新 {cur_price:.2f}）"
                elif rule.alert_type == "price_below" and cur_price <= rule.threshold_value:
                    hit = True
                    reason = f"股價跌破設定門檻 {rule.threshold_value:.2f}（最新 {cur_price:.2f}）"
            elif rule.alert_type == "major_chip_jump":
                target_tab = "chips"
                chip = compute_chip_detail(db, rule.stock_id)
                if chip.summary and chip.summary.major_ratio_wow >= rule.threshold_value:
                    hit = True
                    reason = f"千張大戶單週增持 {chip.summary.major_ratio_wow:+.2f}%（達門檻 {rule.threshold_value:.2f}%）"

            if hit:
                title = f"警示觸發：{rule.stock_name or rule.stock_id} ({rule.stock_id})"
                payload = self.build_apns_payload(
                    title=title,
                    body=reason,
                    stock_id=rule.stock_id,
                    target_tab=target_tab,
                )
                delivery = (
                    self.dispatch_external_push(
                        title,
                        reason,
                        telegram_bot_token=telegram_bot_token,
                        telegram_chat_id=telegram_chat_id,
                        line_channel_access_token=line_channel_access_token,
                        line_user_id=line_user_id,
                        webhook_url=webhook_url,
                    )
                    if dispatch
                    else {}
                )
                triggered.append(
                    {
                        "rule_id": rule.id,
                        "stock_id": rule.stock_id,
                        "title": title,
                        "body": reason,
                        "device_count": len(devices),
                        "delivery": delivery,
                        "payload": payload,
                    }
                )
        logger.info("Evaluated %d alert rules, triggered %d notifications", len(rules), len(triggered))
        return triggered


apns_service = APNsNotificationService()
