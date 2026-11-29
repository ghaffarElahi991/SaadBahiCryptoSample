# Multi-Exchange Post-Only Order Scripts

Python command-line tools for placing Spot orders on Binance, OKX, and Crypto.com, plus Binance Cross Margin orders. Orders can use a fixed price, fetch the latest bid/ask over REST, or read continuously updated WebSocket prices from Redis.

> **Warning:** Commands without `--test-order` or `--demo` can place real orders and use real funds. Margin trading can create debt, accrue interest, and cause liquidation. Confirm the account type, symbol, side, quantity, price source, borrowing behavior, and balance before running an order.

## Features

- Binance, OKX, and Crypto.com authenticated order submission
- Binance Spot and Cross Margin account selection
- Post-only/maker-only orders on all three exchanges
- Fixed, REST, and Redis-backed WebSocket pricing
- Selectable ask or bid reference with a signed price offset
- Automatic spread calculation with a configurable spread multiplier
- Order request latency printed in milliseconds
- Automatic rejection of stale WebSocket prices
- Binance order status, open-order, history, and balance queries
- Credentials loaded from `.env`

## Project files

| File | Purpose |
| --- | --- |
| `binance.py` | Place Binance Spot orders |
| `okx.py` | Place OKX orders |
| `crypto_com.py` | Place Crypto.com Exchange orders |
| `websocket_cache.py` | Stream best bid/ask prices into Redis |
| `order_stream.py` | Stream private order/fill updates and measure fill time |
| `market_data.py` | Shared REST, Redis, and price-calculation logic |
| `binance_orders.py` | Read Binance orders and balances |
| `binance_fill_time.py` | Measure time to full fill for one Binance order |
| `binance_route.py` | Run a configurable Binance Cross Margin route with manual order confirmation |
| `.env` | API credentials and Redis URL |
| `requirment.txt` | Python dependencies |

## Setup

Create and activate the project virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

Install the dependencies:

```bash
python -m pip install -r requirment.txt
```

The IDE interpreter is:

```text
<project-directory>/.venv/bin/python
```

## Credentials

Put the API credentials in `.env`:

```dotenv
# Binance
BINANCE_API_KEY=
BINANCE_API_SECRET=

# OKX
OKX_API_KEY=
OKX_API_SECRET=
OKX_API_PASSPHRASE=

# Crypto.com Exchange
CRYPTO_COM_API_KEY=
CRYPTO_COM_API_SECRET=

# WebSocket quote cache
REDIS_URL=redis://localhost:6379/0
```

Keep `.env` private. It is excluded by `.gitignore` and should have restricted permissions:

```bash
chmod 600 .env
```

API keys need trading permission to place orders. Withdrawal permission is not required and should remain disabled.

## Price modes

### Fixed price

Provide the exact limit price with `--price`:

```bash
python binance.py BTCUSDT BUY 0.0002 \
  --post-only \
  --price 60000
```

### REST price

`--price-mode rest` fetches the latest best bid and ask immediately before sending the order:

```bash
python binance.py BTCUSDT BUY 0.0002 \
  --post-only \
  --price-mode rest \
  --book-side bid \
  --price-offset 0 \
  --test-order
```

### WebSocket price

`--price-mode websocket` reads a fresh quote saved in Redis by `websocket_cache.py`. The collector must already be running.

```bash
python binance.py BTCUSDT BUY 0.0002 \
  --post-only \
  --price-mode websocket \
  --book-side bid \
  --price-offset 0 \
  --test-order
```

The default maximum cached-price age is two seconds. Change it when needed:

```bash
--max-price-age 5
```

## Ask, bid, price offsets, and spread multipliers

The spread distance, called `epsilon`, is:

```text
spread = ask - bid
epsilon = spread multiplier × spread

BUY  = reference price - epsilon
SELL = reference price + epsilon
```

`--price-offset` is an optional final signed adjustment. Its default is zero, so the formulas above are used exactly unless a non-zero offset is supplied.

- Buys default to the bid.
- Sells default to the ask.
- `--book-side bid` or `--book-side ask` overrides the default.
- A positive offset increases the price.
- A negative offset decreases the price.
- `--spread-multiplier 2` moves the order two spreads away from the market.
- Buys move downward by the multiplied spread.
- Sells move upward by the multiplied spread.

Examples:

```bash
# Add 0.10 to the bid
--book-side bid --price-offset 0.10

# Subtract 0.10 from the ask
--book-side ask --price-offset=-0.10

# Buy at bid minus two spreads
--book-side bid --spread-multiplier 2

# Sell at ask plus three spreads
--book-side ask --spread-multiplier 3
```

A post-only order that would immediately trade as a taker can be rejected or canceled by the exchange.

## Running the WebSocket price cache

Redis must be running first:

```bash
redis-cli ping
```

A working server returns:

```text
PONG
```

Run the collector in terminal 1 and leave it open. Use `--print-updates` to print every updated price while also saving it to Redis.

### Binance

```bash
python websocket_cache.py binance BTCUSDT --print-updates
```

### OKX

```bash
python websocket_cache.py okx BTC-USDT --print-updates
```

### Crypto.com

```bash
python websocket_cache.py crypto_com BTC_USDT --print-updates
```

Stop a collector with `Ctrl+C`. It automatically reconnects after a connection failure.

To run all three collectors in one terminal:

```bash
python websocket_cache.py binance BTCUSDT --print-updates &
python websocket_cache.py okx BTC-USDT --print-updates &
python websocket_cache.py crypto_com BTC_USDT --print-updates &
wait
```

Inspect cached Binance data from another terminal:

```bash
redis-cli HGETALL market:quote:binance:BTCUSDT
```

Watch the value change:

```bash
watch -n 0.5 'redis-cli HGETALL market:quote:binance:BTCUSDT'
```

Redis keys use this format:

```text
market:quote:<exchange>:<instrument>
```

The collector expires its key after 30 seconds without an update. The order scripts reject data older than two seconds by default.

## Live order and fill stream

Start the private order stream **before** placing an order. It prints order updates as normalized JSON by default. Add `--pretty` for readable terminal summaries.

### Binance order stream

```bash
python order_stream.py binance SOLUSDT
```

Monitor Binance Cross Margin orders:

```bash
python order_stream.py binance SOLUSDT \
  --account-type cross-margin \
  --log-file order_events_binance_margin.jsonl
```

The Cross Margin monitor uses Binance's [V2 margin user data stream](https://developers.binance.com/en/docs/products/margin-trading/change-log#2026-09-25), which resolves the `-3086` migration error. It refreshes the listen key in the background and requests a key again on reconnect.

Add `--account-updates` to see live free and locked balances, balance deltas, liability changes, and margin-level events alongside orders.

```bash
python order_stream.py binance --account-type cross-margin --account-updates --pretty \
  --log-file order_events_binance_margin.jsonl
```

In pretty mode, match `ORDER RECEIVED`, `PARTIALLY FILLED`, and `FILLED` lines by symbol and order ID. The `FILLED` line shows the time from order creation to full fill in seconds when those timestamps are available. The log file still records each event as JSON Lines.

The symbol filters order events. Account updates cover all assets and arrive as Binance pushes changes. Binance V2 can also send isolated margin balance events, so balance events are labeled `margin`. Liability and margin-level events are specific to Cross Margin. For a full Cross Margin snapshot, run `python binance_orders.py --account-type cross-margin account`.

Monitor all Binance symbols:

```bash
python order_stream.py binance
```

### OKX order stream

```bash
python order_stream.py okx SOL-USDT
```

For OKX Demo Trading:

```bash
python order_stream.py okx SOL-USDT --demo
```

### Crypto.com order stream

```bash
python order_stream.py crypto_com SOL_USDT
```

### Save order events

Add `--log-file` to save normalized events as JSON Lines while still printing them:

```bash
python order_stream.py binance SOLUSDT \
  --log-file order_events_binance.jsonl
```

Use `--raw` to also print the original recognized exchange event to standard error:

```bash
python order_stream.py binance SOLUSDT --raw
```

Important timing fields in each normalized `order_update` event:

| Field | Meaning |
| --- | --- |
| `created_at_ms` | Exchange order creation timestamp |
| `filled_at_ms` | Exchange fill timestamp when provided |
| `updated_at_ms` | Exchange order update timestamp |
| `exchange_elapsed_ms` | Exchange update/fill time minus creation time |
| `fill_elapsed_ms` | Creation-to-fill time; set on the final `FILLED` event |
| `stream_observed_elapsed_ms` | Local time between the first and current stream events |

Fill details include order ID, client order ID, symbol, side, order type, status, requested quantity, cumulative filled quantity, last and average fill price, fees, fee asset, trade ID, and maker/taker role when supplied by the exchange. Crypto.com `ACTIVE` updates with a positive cumulative quantity are normalized to `PARTIALLY_FILLED`; the original value remains in `exchange_status`.

Example workflow using three terminals:

```bash
# Terminal 1: public prices into Redis
python websocket_cache.py binance SOLUSDT --print-updates

# Terminal 2: private order/fill events
python order_stream.py binance SOLUSDT \
  --log-file order_events_binance.jsonl

# Terminal 3: submit the order
python binance.py SOLUSDT SELL 0.1 \
  --post-only \
  --price-mode websocket \
  --book-side ask \
  --spread-multiplier 2 \
  --price-offset 0
```

The private stream does not place, cancel, or modify orders. Start it before order submission because Binance and OKX private order channels do not send a historical snapshot.

## Binance commands

### Binance Cross Margin

Cross Margin is opt-in. Add `--account-type cross-margin` to use `/sapi/v1/margin/order`; without it, `binance.py` continues to use the Spot account.

The API key must have **Enable Spot & Margin Trading** permission, and the Binance Cross Margin account must already be activated. Withdrawal permission is not needed.

Check the complete account, including margin level and total liabilities:

```bash
python binance_orders.py --account-type cross-margin account
```

Check one Cross Margin asset:

```bash
python binance_orders.py --account-type cross-margin balance SOL
```

Start the private Cross Margin order stream in another terminal:

```bash
python order_stream.py binance SOLUSDT \
  --account-type cross-margin \
  --log-file order_events_binance_margin.jsonl
```

Submit a post-only Cross Margin sell without automatic borrowing:

```bash
python binance.py SOLUSDT SELL 0.1 \
  --account-type cross-margin \
  --side-effect-type NO_SIDE_EFFECT \
  --post-only \
  --price-mode websocket \
  --book-side ask \
  --spread-multiplier 2 \
  --price-offset 0
```

`NO_SIDE_EFFECT` is the safe default: the order only uses funds already available in the Cross Margin account. To explicitly allow Binance to borrow and repay automatically, use:

```bash
--side-effect-type AUTO_BORROW_REPAY --auto-repay-at-cancel true
```

This can create debt and interest exposure. Binance does not provide a Cross Margin equivalent of `/api/v3/order/test`, so `--test-order` is intentionally rejected with `--account-type cross-margin`.

Read Cross Margin orders:

```bash
python binance_orders.py --account-type cross-margin open SOLUSDT
python binance_orders.py --account-type cross-margin status SOLUSDT ORDER_ID
python binance_orders.py --account-type cross-margin history SOLUSDT --limit 20
```

### Test a post-only buy using REST

Binance `/order/test` validates the order without placing it. A successful response is `{}`.

```bash
python binance.py BTCUSDT BUY 0.0002 \
  --post-only \
  --price-mode rest \
  --book-side bid \
  --price-offset 0 \
  --test-order
```

### Live post-only buy using WebSocket pricing

```bash
python binance.py BTCUSDT BUY 0.0002 \
  --post-only \
  --price-mode websocket \
  --book-side bid \
  --price-offset 0
```

### Test a post-only sell

Use an amount no larger than the free BTC balance:

```bash
python binance.py BTCUSDT SELL 0.00019 \
  --post-only \
  --price-mode websocket \
  --book-side ask \
  --spread-multiplier 2 \
  --price-offset 0 \
  --test-order
```

Remove `--test-order` to submit that sell as a live order.

### Market order

Market orders cannot be post-only and do not accept a price mode:

```bash
python binance.py BTCUSDT BUY 0.0002 --type MARKET
```

### Binance order and balance queries

Check one order:

```bash
python binance_orders.py status BTCUSDT ORDER_ID
```

Example:

```bash
python binance_orders.py status BTCUSDT 68637324532
```

Show current open orders:

```bash
python binance_orders.py open BTCUSDT
```

Show recent order history:

```bash
python binance_orders.py history BTCUSDT --limit 20
```

Show the free and locked BTC balance:

```bash
python binance_orders.py balance BTC
```

Trading fees can make the free balance smaller than the original purchased quantity. Always use the `free` balance and an exchange-valid quantity step when selling.

## Binance Cross Margin route runner

Set `BINANCE_ROUTE` in your local `.env`. Each comma-separated leg uses `SYMBOL:SIDE:MULTIPLIER:REFERENCE`, with `bid` or `ask` for the reference.

Buying `ETHBTC` spends BTC. This example gets BTC from a `BTCUSDT` buy at the best bid before spending it on `ETHBTC`.

```dotenv
BINANCE_ROUTE=BTCUSDT:BUY:0:bid,ETHBTC:BUY:2:bid,SOLETH:BUY:1:bid,SOLUSDT:SELL:3:ask
```

Validate the route, then launch it with a starting amount such as `100` USDT.

```bash
python binance_route.py 100 --check
python binance_route.py 100
```

If you already hold BTC and want the three-leg route, remove `BTCUSDT:BUY:0:bid,` from the config and run `python binance_route.py 0.001 --start-asset BTC` with your chosen BTC amount.

The runner keeps the amount in memory for the current session. Review the displayed quantity and price and type `SEND` for each live, post-only order. The runner checks the free Cross Margin balance before the prompt and again before submission. The next leg uses the net proceeds only after the previous order reports `FILLED` and its trade fees are available. Quantity rounding can leave residual balances in the account. Orders use Cross Margin funds with automatic borrowing disabled.

When a leg spends a different asset from the previous leg’s proceeds, the runner asks how much of the available Cross Margin balance to spend. For example, `SOLUSDT:BUY:3:bid,SOLETH:BUY:1:bid,SOLUSDT:SELL:3:ask` prompts for an ETH amount before sizing `BUY SOLETH`. The final sell uses the net SOL from that `SOLETH` buy. SOL from the first leg stays in the account.

After each full fill, the runner prints `fill_elapsed_seconds` and `fill_elapsed_ms` using Binance’s order creation and final trade timestamps.

The default quote source is REST. Use `--price-mode websocket` with a running `websocket_cache.py` collector for every symbol in the route to use Redis quotes. The runner waits for each order to fill without a fill deadline. A canceled, expired, or rejected order stops the route. Press `Ctrl+C` to stop waiting. An already submitted order may remain open.

## OKX commands

OKX symbols use hyphens, such as `BTC-USDT`, and sides are lowercase.

### Post-only buy using REST pricing

```bash
python okx.py BTC-USDT buy 0.0002 \
  --post-only \
  --price-mode rest \
  --book-side bid \
  --price-offset 0
```

### Post-only sell using WebSocket pricing

```bash
python okx.py BTC-USDT sell 0.0002 \
  --post-only \
  --price-mode websocket \
  --book-side ask \
  --spread-multiplier 2 \
  --price-offset 0
```

### Demo Trading

Use API credentials created inside OKX Demo Trading:

```bash
python okx.py BTC-USDT buy 0.0002 \
  --post-only \
  --price-mode rest \
  --demo
```

### OKX market buy using quote currency

This example uses `10` units of the quote currency:

```bash
python okx.py BTC-USDT buy 10 \
  --type market \
  --target-currency quote_ccy
```

Additional OKX options include:

```text
--trade-mode cash|cross|isolated|spot_isolated
--position-side long|short|net
--reduce-only
--client-order-id ID
```

## Crypto.com commands

Crypto.com symbols use underscores, such as `BTC_USDT`, and sides are uppercase.

### Post-only buy using REST pricing

```bash
python crypto_com.py BTC_USDT BUY 0.0002 \
  --post-only \
  --price-mode rest \
  --book-side bid \
  --price-offset 0
```

### Post-only sell using WebSocket pricing

```bash
python crypto_com.py BTC_USDT SELL 0.0002 \
  --post-only \
  --price-mode websocket \
  --book-side ask \
  --spread-multiplier 2 \
  --price-offset 0
```

### Fixed-price post-only order

```bash
python crypto_com.py BTC_USDT BUY 0.0002 \
  --post-only \
  --price 60000
```

Additional Crypto.com options include:

```text
--time-in-force GOOD_TILL_CANCEL|IMMEDIATE_OR_CANCEL|FILL_OR_KILL
--spot-margin SPOT|MARGIN
--client-order-id ID
```

## Latency output

Every order script prints client-side request latency:

```text
price source=websocket bid=64699.10 ask=64699.11 spread=0.01 reference=ask:64699.11 spread_multiplier=2 epsilon=0.02 side_adjustment=0.02 offset=0 order_price=64699.13
order_latency_ms=362.307
{}
```

`order_latency_ms` measures the authenticated HTTP order request from immediately before sending until the response arrives. It does not measure time until the order fills.

### Measure the time to full fill for one Binance order

Use the `orderId` from `binance.py` or `order_id` from `binance_route.py`. Replace `123456789` with your order ID.

```bash
python binance_fill_time.py SOLUSDT 123456789 --account-type cross-margin
```

The watcher polls for up to 300 seconds and reports `fill_elapsed_seconds` from Binance’s order creation and final trade timestamps. It also works on already-filled orders when their trade records are available. Use `--wait-timeout 0` for a one-time check. Omit `--account-type cross-margin` for Spot orders.

## Useful help commands

```bash
python binance.py --help
python okx.py --help
python crypto_com.py --help
python websocket_cache.py --help
python order_stream.py --help
python binance_orders.py --help
python binance_fill_time.py --help
```

## Common errors

### `Account has insufficient balance for requested action`

Check the free asset balance. Fees may have been charged in the purchased asset:

```bash
python binance_orders.py balance BTC
```

### `no WebSocket quote found`

Start the matching collector and wait until it prints its first cached bid and ask.

### `WebSocket quote is stale`

Confirm the collector is still connected and Redis timestamps are changing. The default maximum age is two seconds.

### Redis connection failure

Confirm that `REDIS_URL` in `.env` is correct and that this returns `PONG`:

```bash
redis-cli -u redis://localhost:6379/0 ping
```

### Post-only order does not fill immediately

This is expected. A post-only order must rest on the order book as a maker. It can remain open until another participant trades against it.

### Check an order before selling

An order-creation acknowledgment does not prove that the buy filled. Confirm that its status is `FILLED`, then check the free balance before selling:

```bash
python binance_orders.py status BTCUSDT ORDER_ID
python binance_orders.py balance BTC
```
# SaadBahiCryptoSample
