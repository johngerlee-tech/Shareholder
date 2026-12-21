from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any
from sqlalchemy.orm import Session

from models.entities import AlertRule, DailyPrice, DeviceToken

logger = logging.getLogger(__name__)


class APNsNotificationService:
    """APNs 推播封包建構與到價／週更觸發評估服務"""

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

    def evaluate_price_alerts(self, db: Session) -> list[dict[str, Any]]:
        """比對最新收盤價與使用者設定的到價規則，回傳待發送 APNs 推播事件"""
        rules = db.query(AlertRule).filter_by(is_enabled=True).all()
        devices = db.query(DeviceToken).filter_by(price_alert_push=True).all()
        triggered: list[dict[str, Any]] = []

        for rule in rules:
            latest_price = (
                db.query(DailyPrice)
                .filter_by(stock_id=rule.stock_id)
                .order_by(DailyPrice.trade_date.desc())
                .first()
            )
            if not latest_price:
                continue

            hit = False
            reason = ""
            if rule.alert_type == "price_above" and latest_price.close >= rule.threshold_value:
                hit = True
                reason = f"股價突破設定門檻 {rule.threshold_value:.2f}（最新 {latest_price.close:.2f}）"
            elif rule.alert_type == "price_below" and latest_price.close <= rule.threshold_value:
                hit = True
                reason = f"股價跌破設定門檻 {rule.threshold_value:.2f}（最新 {latest_price.close:.2f}）"

            if hit:
                payload = self.build_apns_payload(
                    title=f"到價通知：{rule.stock_name or rule.stock_id} ({rule.stock_id})",
                    body=reason,
                    stock_id=rule.stock_id,
                    target_tab="technical",
                )
                triggered.append(
                    {
                        "rule_id": rule.id,
                        "device_count": len(devices),
                        "payload": payload,
                    }
                )
        logger.info("Evaluated %d alert rules, triggered %d notifications", len(rules), len(triggered))
        return triggered


apns_service = APNsNotificationService()
