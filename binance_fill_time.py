#!/usr/bin/env python3
"""Report how long a Binance Spot or Cross Margin order took to fill."""

import argparse
from decimal import Decimal, InvalidOperation
from functools import partial
import math
import os
import time
from typing import Any

from binance_orders import DEFAULT_BASE_URL, required_env, signed_get


OPEN_STATUSES = {"NEW", "PARTIALLY_FILLED", "PENDING_NEW", "PENDING_CANCEL"}
POLL_SECONDS = 2


def find_final_fill(
    trades: list[dict[str, Any]], order_id: int, executed_qty: Decimal, created_ms: int
) -> int | None:
    fills = {trade["id"]: trade for trade in trades if int(trade["orderId"]) == order_id}
    if not fills:
        return None
    quantity = sum((Decimal(trade["qty"]) for trade in fills.values()), Decimal(0))
    if quantity != executed_qty:
        return None
    trade_times = [int(trade["time"]) for trade in fills.values()]
    if min(trade_times) < created_ms:
        raise ValueError("Binance returned a trade timestamp before order creation")
    return max(trade_times)


def watch_order(args: argparse.Namespace) -> None:
    read = partial(
        signed_get,
        base_url=os.getenv("BINANCE_BASE_URL", DEFAULT_BASE_URL),
        api_key=required_env("BINANCE_API_KEY"),
        secret_key=required_env("BINANCE_API_SECRET"),
        recv_window=5000,
        timeout=10,
    )
    cross_margin = args.account_type == "cross-margin"
    prefix = "/sapi/v1/margin" if cross_margin else "/api/v3"
    params = {"symbol": args.symbol, "orderId": args.order_id}
    if cross_margin:
        params["isIsolated"] = "FALSE"

    deadline = time.monotonic() + args.wait_timeout
    last_state = None
    while True:
        order = read(path=f"{prefix}/order", params=params)
        status = order["status"]
        executed_qty = Decimal(order["executedQty"])
        state = status, executed_qty
        if state != last_state:
            print(
                f"{args.symbol} order_id={args.order_id} status={status} "
                f"filled_qty={executed_qty:f}/{order['origQty']}",
                flush=True,
            )
            last_state = state
        if status == "FILLED":
            break
        if status not in OPEN_STATUSES:
            raise SystemExit(f"Order ended with status {status} before a full fill")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SystemExit(f"Order is {status}. Full fill time is unavailable")
        time.sleep(min(POLL_SECONDS, remaining))

    created_ms = int(order["time"])
    if created_ms <= 0 or not executed_qty.is_finite() or executed_qty <= 0:
        raise ValueError("Binance returned an invalid order creation time or filled quantity")

    # Trades can appear shortly after the order's status changes to FILLED.
    for attempt in range(3):
        trades = read(path=f"{prefix}/myTrades", params={**params, "limit": 1000})
        if not isinstance(trades, list):
            raise ValueError("Binance returned an unexpected trade history response")
        final_ms = find_final_fill(trades, args.order_id, executed_qty, created_ms)
        if final_ms is not None:
            elapsed_ms = final_ms - created_ms
            seconds = Decimal(elapsed_ms) / 1000
            print(f"fill_elapsed_seconds={seconds:.3f} fill_elapsed_ms={elapsed_ms}")
            return
        if attempt == 2 or time.monotonic() + POLL_SECONDS > deadline:
            break
        time.sleep(POLL_SECONDS)

    updated_ms = order.get("updateTime")
    if updated_ms is not None and int(updated_ms) >= created_ms:
        seconds = Decimal(int(updated_ms) - created_ms) / 1000
        print(f"order_update_elapsed_seconds={seconds:.3f}")
    raise SystemExit("Order is FILLED. Trade history did not confirm the exact final fill time")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol", type=str.upper, help="Trading symbol, such as SOLUSDT")
    parser.add_argument("order_id", type=int, help="Binance orderId printed when the order was submitted")
    parser.add_argument(
        "--account-type", choices=("spot", "cross-margin"), default="spot",
        help="Account used to place the order (default: spot)",
    )
    parser.add_argument(
        "--wait-timeout", type=float, default=300,
        help="Maximum polling time in seconds (default: 300). Use 0 for a one-time check",
    )
    args = parser.parse_args()
    if args.order_id <= 0:
        parser.error("order_id must be positive")
    if not math.isfinite(args.wait_timeout) or args.wait_timeout < 0:
        parser.error("--wait-timeout must be finite and non-negative")
    try:
        watch_order(args)
    except KeyboardInterrupt:
        raise SystemExit("Stopped watching the order") from None
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise SystemExit(f"Could not read Binance fill timing: {exc}") from None


if __name__ == "__main__":
    main()
