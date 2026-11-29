#!/usr/bin/env python3
"""Run a configured Binance Cross Margin route one confirmed order at a time."""

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR
import json
import os
import re
import time
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

import requests

from binance import DEFAULT_BASE_URL, required_env, sign
from market_data import DEFAULT_REDIS_URL, MarketDataError, resolve_dynamic_price


class RouteError(RuntimeError):
    """The route cannot proceed safely."""


@dataclass(frozen=True)
class Leg:
    symbol: str
    side: str
    multiplier: Decimal
    reference: str


def decimal_value(value: Any, label: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise RouteError(f"Invalid {label}: {value!r}") from exc
    if not result.is_finite():
        raise RouteError(f"{label} must be finite")
    return result


def read_route(config: str) -> list[Leg]:
    legs = []
    for entry in config.split(","):
        parts = [part.strip().upper() for part in entry.split(":")]
        if len(parts) != 4:
            raise RouteError("Use SYMBOL:SIDE:MULTIPLIER:bid or SYMBOL:SIDE:MULTIPLIER:ask in BINANCE_ROUTE")
        symbol, side, multiplier_text, reference = parts
        if not re.fullmatch(r"[A-Z0-9]+", symbol) or side not in {"BUY", "SELL"}:
            raise RouteError(f"Invalid symbol or side in route leg {entry!r}")
        if reference not in {"BID", "ASK"}:
            raise RouteError(f"Reference must be bid or ask in route leg {entry!r}")
        multiplier = decimal_value(multiplier_text, f"{symbol} multiplier")
        if multiplier < 0:
            raise RouteError(f"{symbol} multiplier must be non-negative")
        legs.append(Leg(symbol, side, multiplier, reference.lower()))
    return legs


def exchange_request(
    base_url: str,
    path: str,
    params: dict[str, Any] | None = None,
    *,
    api_key: str | None = None,
    secret: str | None = None,
    method: str = "GET",
) -> Any:
    query = dict(params or {})
    headers = {"X-MBX-APIKEY": api_key} if api_key else {}
    if secret is not None:
        query.update(timestamp=int(time.time() * 1000), recvWindow=5000)
    encoded = urlencode(query)
    if secret is not None:
        encoded += f"&signature={sign(encoded, secret)}"
    try:
        if method == "POST":
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            response = requests.post(
                base_url + path, data=encoded, headers=headers, timeout=10,
                allow_redirects=False,
            )
        else:
            response = requests.get(
                base_url + path, params=encoded, headers=headers, timeout=10,
                allow_redirects=False,
            )
    except requests.RequestException as exc:
        raise RouteError(f"{method} {path} failed ({type(exc).__name__})") from None

    try:
        result = response.json()
    except ValueError:
        raise RouteError(f"{method} {path} returned HTTP {response.status_code} without JSON") from None
    code = result.get("code") if isinstance(result, dict) else None
    if not 200 <= response.status_code < 300 or isinstance(code, int) and code < 0:
        message = result.get("msg", "") if isinstance(result, dict) else ""
        raise RouteError(f"{method} {path} failed (HTTP {response.status_code}, code={code}) {message}")
    return result


def assets_for(leg: Leg, market: dict[str, Any]) -> tuple[str, str]:
    base, quote = market["baseAsset"], market["quoteAsset"]
    if leg.side == "BUY":
        return quote, base
    return base, quote


def validate_route(
    legs: list[Leg], start_asset: str, markets: dict[str, dict[str, Any]]
) -> list[tuple[str, str]]:
    conversions = []
    for leg in legs:
        market = markets.get(leg.symbol)
        if market is None or market.get("status") != "TRADING":
            raise RouteError(f"{leg.symbol} is unavailable for trading")
        if "LIMIT_MAKER" not in market.get("orderTypes", []):
            raise RouteError(f"{leg.symbol} does not list LIMIT_MAKER support")
        spend, receive = assets_for(leg, market)
        if not conversions and spend != start_asset:
            raise RouteError(
                f"First leg {leg.side} {leg.symbol} spends {spend}. "
                f"Use --start-asset {spend} and enter the starting amount in {spend}"
            )
        conversions.append((spend, receive))
    return conversions


def within_filter(
    value: Decimal, rule: dict[str, Any], low_key: str, high_key: str, label: str
) -> None:
    if low_key in rule and value < decimal_value(rule[low_key], low_key):
        raise RouteError(f"{label} {value:f} is below {low_key} {rule[low_key]}")
    if high_key in rule:
        maximum = decimal_value(rule[high_key], high_key)
        if maximum > 0 and value > maximum:
            raise RouteError(f"{label} {value:f} exceeds {high_key} {maximum:f}")


def size_order(
    leg: Leg, market: dict[str, Any], amount: Decimal, price: Decimal
) -> tuple[Decimal, Decimal, Decimal]:
    rules = {rule["filterType"]: rule for rule in market["filters"]}
    price_rule = rules["PRICE_FILTER"]
    lot_rule = rules["LOT_SIZE"]
    tick = decimal_value(price_rule["tickSize"], "price tick")
    step = decimal_value(lot_rule["stepSize"], "quantity step")
    buying = leg.side == "BUY"
    if tick > 0:
        direction = ROUND_FLOOR if buying else ROUND_CEILING
        price = (price / tick).to_integral_value(rounding=direction) * tick
    if price <= 0 or step <= 0:
        raise RouteError(f"{leg.symbol} has an unusable price or quantity step")
    raw_quantity = amount / price if buying else amount
    quantity = (raw_quantity / step).to_integral_value(rounding=ROUND_FLOOR) * step
    if quantity <= 0:
        raise RouteError(f"{leg.symbol} amount is too small after quantity rounding")
    within_filter(price, price_rule, "minPrice", "maxPrice", "Price")
    within_filter(quantity, lot_rule, "minQty", "maxQty", "Quantity")
    notional = quantity * price
    for name in ("MIN_NOTIONAL", "NOTIONAL"):
        within_filter(notional, rules.get(name, {}), "minNotional", "maxNotional", "Order value")
    spend = notional if buying else quantity
    if spend > amount:
        raise RouteError(f"{leg.symbol} order exceeds the route amount")
    return price, quantity, spend


def wait_for_proceeds(
    read: Callable[[str, dict[str, Any]], Any],
    leg: Leg,
    order_id: int,
    receive_asset: str,
) -> Decimal:
    params = {"symbol": leg.symbol, "orderId": order_id, "isIsolated": "FALSE"}
    last_status = None
    executed = Decimal(0)
    while True:
        order = read("/sapi/v1/margin/order", params)
        status = order["status"]
        executed = decimal_value(order["executedQty"], "executed quantity")
        if (status, executed) != last_status:
            print(f"{leg.symbol} order_id={order_id} status={status} executed_qty={executed:f}", flush=True)
            last_status = status, executed
        if status == "FILLED":
            break
        if status not in {"NEW", "PARTIALLY_FILLED", "PENDING_NEW", "PENDING_CANCEL"}:
            raise RouteError(f"Order ended with status {status} after filling {executed:f}")
        time.sleep(2)

    # The trade history can lag the order status. Confirm every fill before using proceeds.
    waiting_for_trades = False
    while True:
        trades = read("/sapi/v1/margin/myTrades", {**params, "limit": 1000})
        if not isinstance(trades, list):
            raise RouteError("Binance returned unexpected trade history")
        fills = {trade["id"]: trade for trade in trades if str(trade["orderId"]) == str(order_id)}
        accounted = sum((decimal_value(trade["qty"], "fill quantity") for trade in fills.values()), Decimal(0))
        if fills and accounted == executed:
            break
        if not waiting_for_trades:
            print(f"{leg.symbol} order_id={order_id} waiting for trade details", flush=True)
            waiting_for_trades = True
        time.sleep(2)

    fill_elapsed_ms = None
    try:
        created_ms = int(order["time"])
        trade_times = [int(trade["time"]) for trade in fills.values()]
        if 0 < created_ms <= min(trade_times):
            fill_elapsed_ms = max(trade_times) - created_ms
    except (KeyError, TypeError, ValueError):
        pass

    if fill_elapsed_ms is None:
        print(f"{leg.symbol} order_id={order_id} fill_elapsed_seconds=unavailable", flush=True)
    else:
        seconds = Decimal(fill_elapsed_ms) / 1000
        print(
            f"{leg.symbol} order_id={order_id} fill_elapsed_seconds={seconds:.3f} "
            f"fill_elapsed_ms={fill_elapsed_ms}",
            flush=True,
        )

    fees: dict[str, Decimal] = {}
    for trade in fills.values():
        commission = decimal_value(trade["commission"], "fill commission")
        asset = trade["commissionAsset"]
        if commission and not asset:
            raise RouteError("Missing commission asset on trade history")
        if commission:
            fees[asset] = fees.get(asset, Decimal(0)) + commission
    gross = executed if leg.side == "BUY" else decimal_value(order["cummulativeQuoteQty"], "quote proceeds")
    net = gross - fees.get(receive_asset, Decimal(0))
    if net <= 0:
        raise RouteError("The order has no usable proceeds")
    if fees:
        print("Fees: " + ", ".join(f"{value:f} {asset}" for asset, value in fees.items()))
    return net


def run_route(args: argparse.Namespace) -> None:
    amount = decimal_value(args.amount, "starting amount")
    if amount <= 0:
        raise RouteError("Starting amount must be positive")
    if not re.fullmatch(r"[A-Z0-9]+", args.start_asset):
        raise RouteError("Invalid starting asset")
    route = read_route(required_env("BINANCE_ROUTE"))
    base_url = os.getenv("BINANCE_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    symbols = list(dict.fromkeys(leg.symbol for leg in route))
    # Binance validates the decoded symbols parameter and rejects whitespace.
    symbols_json = json.dumps(symbols, separators=(",", ":"))
    info = exchange_request(base_url, "/api/v3/exchangeInfo", {"symbols": symbols_json})
    markets = {market["symbol"]: market for market in info["symbols"]}
    conversions = validate_route(route, args.start_asset, markets)
    api_key = required_env("BINANCE_API_KEY")
    margin_pairs = exchange_request(base_url, "/sapi/v1/margin/allPairs", api_key=api_key)
    allowed = {pair["symbol"]: pair for pair in margin_pairs if pair.get("isMarginTrade")}

    for leg in route:
        allowed_side = "isBuyAllowed" if leg.side == "BUY" else "isSellAllowed"
        if not allowed.get(leg.symbol, {}).get(allowed_side):
            raise RouteError(f"{leg.side} {leg.symbol} is unavailable on Cross Margin")

    print(f"Starting with {amount:f} {args.start_asset} on Binance Cross Margin")
    previous_asset = args.start_asset
    for leg, (spend_asset, receive_asset) in zip(route, conversions):
        funding = " | enter amount from existing balance" if spend_asset != previous_asset else ""
        print(
            f"  {spend_asset} -> {receive_asset} | {leg.side} {leg.symbol} | "
            f"reference={leg.reference} multiplier={leg.multiplier:f}{funding}"
        )
        previous_asset = receive_asset
    if args.check:
        return

    secret = required_env("BINANCE_API_SECRET")

    def read(path: str, params: dict[str, Any] | None = None) -> Any:
        return exchange_request(base_url, path, params, api_key=api_key, secret=secret)

    def free_balance(asset: str) -> Decimal:
        account = read("/sapi/v1/margin/account")
        free = next(
            (entry["free"] for entry in account["userAssets"] if entry["asset"] == asset),
            "0",
        )
        return decimal_value(free, f"free {asset} balance")

    def require_free_balance(asset: str, spend: Decimal, free: Decimal) -> None:
        if free < spend:
            raise RouteError(f"Cross Margin has {free:f} free {asset} but the order needs {spend:f}")

    previous_asset = args.start_asset
    for index, (leg, (spend_asset, receive_asset)) in enumerate(zip(route, conversions), 1):
        free = free_balance(spend_asset)
        if spend_asset != previous_asset:
            if free <= 0:
                raise RouteError(f"Leg {index} needs {spend_asset}. No free {spend_asset} in Cross Margin")
            entered_amount = input(
                f"\nLeg {index}/{len(route)} {leg.side} {leg.symbol} needs existing {spend_asset}. "
                f"Enter how much to spend (free {free:f} {spend_asset}, blank to stop): "
            ).strip()
            if not entered_amount:
                print("Route stopped before submitting this leg")
                return
            amount = decimal_value(entered_amount, f"{spend_asset} spend amount")
            if amount <= 0:
                raise RouteError(f"{spend_asset} spend amount must be positive")
            require_free_balance(spend_asset, amount, free)

        decision = resolve_dynamic_price(
            exchange="binance", instrument=leg.symbol, order_side=leg.side,
            price_mode=args.price_mode, book_side=leg.reference, price_offset="0",
            spread_multiplier=format(leg.multiplier, "f"), base_url=base_url,
            redis_url=os.getenv("REDIS_URL", DEFAULT_REDIS_URL), max_price_age=2,
            timeout=10,
        )
        price, quantity, spend = size_order(leg, markets[leg.symbol], amount, Decimal(decision.price))
        require_free_balance(spend_asset, spend, free)
        print(
            f"\nLeg {index}/{len(route)} | {leg.side} {leg.symbol} | quantity={quantity:f} "
            f"price={price:f} | spend up to {spend:f} {spend_asset} | "
            f"reference={decision.reference_price} spread={decision.spread} epsilon={decision.epsilon}"
        )
        if input("Type SEND to place this post-only order, or anything else to stop: ").strip().upper() != "SEND":
            print("Route stopped before submitting this leg")
            return

        require_free_balance(spend_asset, spend, free_balance(spend_asset))
        client_id = "route-" + uuid4().hex[:28]
        params = {
            "symbol": leg.symbol, "side": leg.side, "type": "LIMIT_MAKER",
            "price": format(price, "f"), "quantity": format(quantity, "f"),
            "isIsolated": "FALSE", "sideEffectType": "NO_SIDE_EFFECT",
            "newClientOrderId": client_id, "newOrderRespType": "ACK",
        }
        print(f"Submitting {leg.symbol} client_order_id={client_id}", flush=True)
        started = time.perf_counter()
        try:
            order = exchange_request(base_url, "/sapi/v1/margin/order", params, api_key=api_key, secret=secret, method="POST")
            print(f"order_latency_ms={(time.perf_counter() - started) * 1000:.3f} order_id={order['orderId']}", flush=True)
            amount = wait_for_proceeds(read, leg, order["orderId"], receive_asset)
        except (RouteError, KeyError, TypeError, KeyboardInterrupt) as exc:
            reason = str(exc) or "Interrupted"
            raise RouteError(f"{reason}. Check {leg.symbol} client_order_id={client_id} before restarting") from None
        print(f"Net proceeds: {amount:f} {receive_asset}", flush=True)
        previous_asset = receive_asset

    print(f"Route complete. Final leg returned {amount:f} {conversions[-1][1]}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("amount", help="Starting quantity to use for this run")
    parser.add_argument("--start-asset", type=str.upper, default="USDT", help="Starting asset (default: USDT)")
    parser.add_argument("--price-mode", choices=("rest", "websocket"), default="rest", help="Quote source (default: rest)")
    parser.add_argument("--check", action="store_true", help="Validate and print the route without submitting orders")
    args = parser.parse_args()
    try:
        run_route(args)
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("Route stopped") from None
    except (RouteError, MarketDataError, KeyError, TypeError, InvalidOperation) as exc:
        raise SystemExit(f"Route stopped: {exc}") from None


if __name__ == "__main__":
    main()
