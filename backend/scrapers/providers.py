from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime


@dataclass
class IntradayQuote:
    stock_id: str
    price: float
    change: float
    change_pct: float
    volume: int
    inner_volume: int
    outer_volume: int
    bid_price: float
    ask_price: float
    timestamp: datetime


class RealtimeQuoteProvider(ABC):
    """盤中即時報價分流介面，可對接 TWSE MIS / 永豐 Shioaji / 富果 Fugle"""

    @abstractmethod
    async def fetch_quote(self, stock_id: str) -> IntradayQuote | None:
        raise NotImplementedError


class ShioajiQuoteProvider(RealtimeQuoteProvider):
    """永豐金 Shioaji 報價轉接器骨架（正式環境注入 API Key 啟用）"""

    def __init__(self, api_key: str = "", secret_key: str = ""):
        self.api_key = api_key
        self.secret_key = secret_key

    async def fetch_quote(self, stock_id: str) -> IntradayQuote | None:
        # 實際上線時以 shioaji.Shioaji().snapshots([contract]) 取得盤中即時報價並寫入 Redis 分流
        return None


class FugleQuoteProvider(RealtimeQuoteProvider):
    """富果 Fugle MarketData 報價轉接器骨架"""

    def __init__(self, api_key: str = ""):
        self.api_key = api_key

    async def fetch_quote(self, stock_id: str) -> IntradayQuote | None:
        # 實際上線時呼叫 https://api.fugle.tw/marketdata/v1.0/stock/intraday/quote/{stock_id}
        return None
