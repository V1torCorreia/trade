"""Acesso à Alpaca. Fixo em PAPER: este código não tem modo live."""

from __future__ import annotations

import math
import os

from alpaca.common.exceptions import APIError
from alpaca.data.enums import DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockLatestTradeRequest
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import AssetClass, OrderSide, QueryOrderStatus, TimeInForce
from alpaca.trading.requests import GetCalendarRequest, GetOrdersRequest, MarketOrderRequest

from bridge.sizing import Holding, Order


class PaperBroker:
    def __init__(self) -> None:
        key = os.environ.get("ALPACA_API_KEY")
        secret = os.environ.get("ALPACA_SECRET_KEY")
        if not key or not secret:
            raise SystemExit("Faltam ALPACA_API_KEY / ALPACA_SECRET_KEY no .env (chaves da conta PAPER).")
        self.trading = TradingClient(key, secret, paper=True)
        self.data = StockHistoricalDataClient(key, secret)

    def snapshot(self):
        """(equity, cash, holdings de ações US, posições todas para o contexto dos agentes)."""
        account = self.trading.get_account()
        positions = self.trading.get_all_positions()
        holdings = {
            p.symbol: Holding(float(p.qty), float(p.current_price))
            for p in positions
            if p.asset_class == AssetClass.US_EQUITY and p.current_price is not None
        }
        context = {
            "cash": float(account.cash),
            "currency": account.currency or "USD",
            "positions": [
                {"ticker": p.symbol, "quantity": float(p.qty),
                 "average_price": float(p.avg_entry_price) if p.avg_entry_price else None}
                for p in positions
            ],
        }
        return float(account.equity), float(account.cash), holdings, context

    def market_open(self) -> bool:
        return bool(self.trading.get_clock().is_open)

    def is_trading_day(self, day) -> bool:
        """True se a bolsa US abre nesse dia (fins de semana e feriados vêm vazios do calendário)."""
        return bool(self.trading.get_calendar(GetCalendarRequest(start=day, end=day)))

    def has_open_order(self, symbol: str) -> bool:
        req = GetOrdersRequest(status=QueryOrderStatus.OPEN, symbols=[symbol])
        return bool(self.trading.get_orders(filter=req))

    def _latest_price(self, symbol: str) -> float:
        # IEX: o feed incluído no plano grátis (SIP recente exige subscrição).
        trade = self.data.get_stock_latest_trade(
            StockLatestTradeRequest(symbol_or_symbols=symbol, feed=DataFeed.IEX))
        return float(trade[symbol].price)

    def submit(self, order: Order):
        """Envia uma ordem a mercado, válida só para o dia (fica em fila se o mercado estiver fechado)."""
        if order.close_all:
            return self.trading.close_position(order.symbol)

        asset = self.trading.get_asset(order.symbol)
        if not asset.tradable:
            raise ValueError(f"{order.symbol} não é negociável na Alpaca")

        side = OrderSide.BUY if order.side == "buy" else OrderSide.SELL
        if order.side == "buy" and asset.fractionable:
            req = MarketOrderRequest(symbol=order.symbol, notional=order.notional,
                                     side=side, time_in_force=TimeInForce.DAY)
        else:
            qty = order.qty if order.qty is not None else order.notional / self._latest_price(order.symbol)
            if not asset.fractionable:
                qty = math.floor(qty)
            if qty <= 0:
                raise ValueError(f"{order.symbol}: quantidade abaixo de uma ação (não fracionável)")
            req = MarketOrderRequest(symbol=order.symbol, qty=qty,
                                     side=side, time_in_force=TimeInForce.DAY)
        return self.trading.submit_order(req)


__all__ = ["APIError", "PaperBroker"]
