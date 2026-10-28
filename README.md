<div align="center">
  <h1>MetaTrader MCP Server</h1>
</div>

<br />

<div align="center">

[![PyPI version](https://img.shields.io/pypi/v/metatrader-mcp-server.svg?style=flat&color=blue)](https://pypi.org/project/metatrader-mcp-server/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

**Let AI assistants trade for you using natural language**

![MetaTrader MCP Server](docs/media/hero.webp)

</div>

<br />

---

Windows/Rinari XAUUSDm deployment: [demo and real profiles](services/mt5-demo/README.md), including [MT5Real11 connection](services/mt5-demo/REAL_ACCOUNT.md). Real mode requires an explicit server profile; the default stays demo.

## 📑 Table of Contents

- [What is This?](#-what-is-this)
- [Features](#-features)
- [Who Is This For?](#-who-is-this-for)
- [Important Disclaimer](#%EF%B8%8F-important-disclaimer)
- [Prerequisites](#-prerequisites)
- [Quick Start](#-quick-start)
- [Trading Assistant Skill](#-trading-assistant-skill-claude-code--claude-desktop)
- [Usage Examples](#-usage-examples)
- [Available Operations](#-available-operations)
- [WebSocket Quote Server](#-websocket-quote-server)
- [Advanced Configuration](#-advanced-configuration)
- [Roadmap](#%EF%B8%8F-roadmap)
- [Development](#%EF%B8%8F-development)
- [Contributing](#-contributing)
- [Documentation](#-documentation)
- [Getting Help](#-getting-help)
- [License](#-license)

---

## 🌟 What is This?

**MetaTrader MCP Server** is a bridge that connects AI assistants (like Claude, ChatGPT) to the MetaTrader 5 trading platform. Instead of clicking buttons, you can simply tell your AI assistant what to do:

> "Show me my account balance"
> "Buy 0.01 lots of EUR/USD"
> "Close all profitable positions"

The AI understands your request and executes it on MetaTrader 5 automatically.

### How It Works

```
You → AI Assistant → MCP Server → MetaTrader 5 → Your Trades
```

## ✨ Features

- **🗣️ Natural Language Trading** - Talk to AI in plain English to execute trades
- **🤖 Multi-AI Support** - Works with Claude Desktop, ChatGPT (via Open WebUI), and more
- **📊 Full Market Access** - Get real-time prices, historical data, and symbol information
- **💼 Complete Account Control** - Check balance, equity, margin, and trading statistics
- **⚡ Order Management** - Place, modify, and close orders with simple commands
- **🔒 Secure** - All credentials stay on your machine
- **🌐 Flexible Interfaces** - Use as MCP server, REST API, or WebSocket stream
- **📖 Well Documented** - Comprehensive guides and examples

## 🎯 Who Is This For?

- **Traders** who want to automate their trading using AI
- **Developers** building trading bots or analysis tools
- **Analysts** who need quick access to market data
- **Anyone** interested in combining AI with financial markets

## ⚠️ Important Disclaimer

**Please read this carefully:**

Trading financial instruments involves significant risk of loss. This software is provided as-is, and the developers accept **no liability** for any trading losses, gains, or consequences of using this software.

By using this software, you acknowledge that:
- You understand the risks of financial trading
- You are responsible for all trades executed through this system
- You will not hold the developers liable for any outcomes
- You are using this software at your own risk

**This is not financial advice. Always trade responsibly.**

---

## 📋 Prerequisites

Before you begin, make sure you have:

1. **Python 3.10 or higher** - [Download here](https://www.python.org/downloads/)
2. **MetaTrader 5 terminal** - [Download here](https://www.metatrader5.com/en/download)
3. **MT5 Trading Account** - Demo or live account credentials
   - Login number
   - Password
   - Server name (e.g., "MetaQuotes-Demo")

## 🚀 Quick Start

### Step 1: Install the Package

Open your terminal or command prompt and run:

```bash
pip install metatrader-mcp-server
```

### Step 2: Enable Algorithmic Trading

1. Open MetaTrader 5
2. Go to `Tools` → `Options`
3. Click the `Expert Advisors` tab
4. Check the box for `Allow algorithmic trading`
5. Click `OK`

### Step 3: Choose Your Interface

Pick one based on how you want to use it:

#### Option A: Use with Claude Desktop (Local STDIO)

1. Find your Claude Desktop config file:
   - **Windows**: `%APPDATA%\Claude\claude_desktop_config.json`
   - **Mac**: `~/Library/Application Support/Claude/claude_desktop_config.json`

2. Open the file and add this configuration:

```json
{
  "mcpServers": {
    "metatrader": {
      "command": "metatrader-mcp-server",
      "env": {
        "LOGIN":    "YOUR_MT5_LOGIN",
        "PASSWORD": "YOUR_MT5_PASSWORD",
        "SERVER":   "YOUR_MT5_SERVER"
      }
    }
  }
}
```

STDIO is the default transport: the server is only reachable by the application that launches it. Credentials can also be passed with `--login`, `--password` and `--server`, but command-line arguments are visible to other processes, so environment variables are preferred.

**Optional: Specify Custom MT5 Terminal Path**

If your MT5 terminal is installed in a non-standard location, add the `--path` argument:

```json
{
  "mcpServers": {
    "metatrader": {
      "command": "metatrader-mcp-server",
      "args": [
        "--login",     "YOUR_MT5_LOGIN",
        "--password",  "YOUR_MT5_PASSWORD",
        "--server",    "YOUR_MT5_SERVER",
        "--transport", "stdio",
        "--path",      "C:\\Program Files\\MetaTrader 5\\terminal64.exe"
      ]
    }
  }
}
```

3. Replace `YOUR_MT5_LOGIN`, `YOUR_MT5_PASSWORD`, and `YOUR_MT5_SERVER` with your actual credentials

4. Restart Claude Desktop

5. Start chatting! Try: *"What's my account balance?"*

#### Option B: Use with Open WebUI (For ChatGPT and other LLMs)

1. Start the HTTP server:

```bash
metatrader-http-server --login YOUR_LOGIN --password YOUR_PASSWORD --server YOUR_SERVER --port 8000
```

The API listens on `127.0.0.1` and rejects cross-origin requests unless their origins are listed in `OPENAPI_CORS_ORIGINS`. To listen on another address, set `OPENAPI_AUTH_TOKEN` (32+ characters, sent as `Authorization: Bearer <token>`) and provide TLS with `--ssl-certfile`/`--ssl-keyfile`, or set `OPENAPI_ALLOW_INSECURE_REMOTE=true` if a reverse proxy terminates TLS.

**Optional: Specify Custom MT5 Terminal Path**

If your MT5 terminal is installed in a non-standard location, add the `--path` argument:

```bash
metatrader-http-server --login YOUR_LOGIN --password YOUR_PASSWORD --server YOUR_SERVER --path "C:\Program Files\MetaTrader 5\terminal64.exe" --port 8000
```

2. Open your browser to `http://localhost:8000/docs` to see the API documentation

3. In Open WebUI:
   - Go to **Settings** → **Tools**
   - Click **Add Tool Server**
   - Enter `http://localhost:8000`
   - Save

4. Now you can use trading tools in your Open WebUI chats!

#### Option C: Real-Time Quotes via WebSocket

Stream live tick data (bid, ask, spread, volume) over WebSocket for dashboards, bots, or monitoring:

```bash
metatrader-quote-server --login YOUR_LOGIN --password YOUR_PASSWORD --server YOUR_SERVER
```

Connect with any WebSocket client:

```bash
websocat ws://localhost:8765
```

You'll receive a `connected` message followed by continuous tick updates as JSON. See [WebSocket Quote Server](#-websocket-quote-server) for full details.

#### Option D: Remote MCP Server (SSE or streamable HTTP)

Run the MCP server on a Windows VPS (where MT5 is installed) and connect to it remotely from Claude Desktop or Claude Code.

Network transports are opt-in and protected:

- On `127.0.0.1` (default host) no extra configuration is needed.
- On any other address the server refuses to start unless `MCP_AUTH_TOKEN` is set (at least 32 random characters). Every request must send `Authorization: Bearer <token>`.
- It also requires TLS (`--ssl-certfile` and `--ssl-keyfile`), unless `MCP_ALLOW_INSECURE_REMOTE=true` declares that a reverse proxy terminates TLS.

**Server-side** (on the Windows VPS, PowerShell):

```powershell
$env:MCP_AUTH_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
metatrader-mcp-server --transport sse --host 0.0.0.0 --port 8080 --ssl-certfile cert.pem --ssl-keyfile key.pem
```

Optionally restrict the accepted `Host` headers with `MCP_ALLOWED_HOSTS` (comma separated, e.g. `mt5.example.com:8080`).

**Client-side** (configuration on your local machine):

```json
{
  "mcpServers": {
    "metatrader": {
      "url": "https://VPS_HOST:8080/sse",
      "headers": { "Authorization": "Bearer YOUR_TOKEN" }
    }
  }
}
```

An SSH tunnel to a server bound to `127.0.0.1` is a simpler alternative that needs no token or certificate.

---

## 🤖 Trading Assistant Skill (Claude Code / Claude Desktop)

A pre-built **Trading Terminal Assistant** skill is included in the `claude-skill/` directory. It provides Claude with structured knowledge about all 32 trading tools, output formatting, and MetaTrader 5 domain expertise.

### Installing for Claude Code

**Option 1: Symlink (recommended)**

Create a symlink from the standard Claude Code skills directory to `claude-skill/`:

```bash
cd metatrader-mcp-server
mkdir -p .claude
ln -s ../claude-skill .claude/skills
```

The skill will be auto-discovered and available as `/trading`.

**Option 2: Copy**

Copy the skill files into the Claude Code skills directory:

```bash
cd metatrader-mcp-server
mkdir -p .claude/skills
cp -r claude-skill/trading .claude/skills/trading
```

### Installing for Claude Desktop

For Claude Desktop, copy the skill to the global Claude skills directory:

```bash
# macOS
mkdir -p ~/Library/Application\ Support/Claude/skills
cp -r claude-skill/trading ~/Library/Application\ Support/Claude/skills/trading

# Windows
mkdir "%APPDATA%\Claude\skills"
xcopy /E claude-skill\trading "%APPDATA%\Claude\skills\trading\"
```

### What the Skill Does

- **Direct Execution**: Executes trades immediately when requested, no extra confirmation needed
- **Workflows**: Knows how to chain tools for complex operations (e.g., place market order then set SL/TP)
- **Formatting**: Presents account data, positions, orders, and prices in clean terminal-style tables
- **Domain Knowledge**: Understands MT5 order types, timeframes, symbol formats, and filling modes

### Usage

Once installed, invoke with `/trading` or just ask trading-related questions naturally:

```
/trading
> Show me my account dashboard
> Buy 0.1 lots of EURUSD with SL at 1.0800
> Close all profitable positions
> Show me GBPUSD H4 candles
```

---

## 📡 WebSocket Quote Server

The WebSocket Quote Server streams real-time tick data from MetaTrader 5 to any WebSocket client. It's ideal for live dashboards, algorithmic trading frontends, and real-time monitoring.

### Starting the Server

```bash
metatrader-quote-server --login YOUR_LOGIN --password YOUR_PASSWORD --server YOUR_SERVER
```

The server starts on `ws://127.0.0.1:8765` by default. Use `--host 0.0.0.0` only on a trusted network: the quote stream has no authentication.

### Customization

```bash
metatrader-quote-server \
  --login YOUR_LOGIN \
  --password YOUR_PASSWORD \
  --server YOUR_SERVER \
  --host 127.0.0.1 \
  --port 9000 \
  --symbols "EURUSD,GBPUSD,XAUUSD" \
  --poll-interval 200
```

### Configuration

| Flag | Env Var | Default | Description |
|------|---------|---------|-------------|
| `--host` | `QUOTE_HOST` | `127.0.0.1` | Host to bind |
| `--port` | `QUOTE_PORT` | `8765` | Port to bind |
| `--symbols` | `QUOTE_SYMBOLS` | `XAUUSD,USOIL,GBPUSD,USDJPY,EURUSD,BTCUSD` | Comma-separated symbols to stream |
| `--poll-interval` | `QUOTE_POLL_INTERVAL_MS` | `100` | Tick polling interval in milliseconds |

CLI flags take precedence over environment variables, which take precedence over defaults.

### Message Format

**On connect** — server sends a `connected` message with the symbol list, followed by any cached ticks:
```json
{"type": "connected", "symbols": ["XAUUSD", "EURUSD", "GBPUSD"], "poll_interval_ms": 100}
```

**Tick updates** — sent whenever bid, ask, or volume changes:
```json
{"type": "tick", "symbol": "XAUUSD", "bid": 2345.67, "ask": 2345.89, "spread": 0.22, "volume": 1234, "time": "2026-03-14T10:30:45+00:00"}
```

**Errors** — sent if a symbol cannot be fetched:
```json
{"type": "error", "symbol": "INVALID", "message": "Symbol not found or data unavailable"}
```

### Example: Connecting with Python

```python
import asyncio
import json
from websockets.asyncio.client import connect

async def main():
    async with connect("ws://localhost:8765") as ws:
        async for message in ws:
            tick = json.loads(message)
            if tick["type"] == "tick":
                print(f"{tick['symbol']}: {tick['bid']}/{tick['ask']} (spread: {tick['spread']})")

asyncio.run(main())
```

### Design Notes

- **Change detection**: Only broadcasts when bid, ask, or volume actually changes, reducing unnecessary traffic.
- **Late joiners**: New clients receive cached ticks immediately on connect, so they don't have to wait for the next change.
- **MT5 thread safety**: All MT5 SDK calls are serialized through a single-thread executor to prevent concurrent access issues.
- **Multiple clients**: Any number of WebSocket clients can connect simultaneously.

---

## 💡 Usage Examples

### With Claude Desktop

Once configured, you can chat naturally:

**Check Your Account:**
> You: "Show me my account information"
>
> Claude: *Returns balance, equity, margin, leverage, etc.*

**Get Market Data:**
> You: "What's the current price of EUR/USD?"
>
> Claude: *Shows bid, ask, and spread*

**Place a Trade:**
> You: "Buy 0.01 lots of GBP/USD with stop loss at 1.2500 and take profit at 1.2700"
>
> Claude: *Executes the trade and confirms*

**Manage Positions:**
> You: "Close all my losing positions"
>
> Claude: *Closes positions and reports results*

**Analyze History:**
> You: "Show me all my trades from last week for EUR/USD"
>
> Claude: *Returns trade history as a table*

### With HTTP API

```bash
# Get account info
curl http://localhost:8000/api/v1/account/info

# Get current price
curl "http://localhost:8000/api/v1/market/price?symbol_name=EURUSD"

# Place a market order
curl -X POST http://localhost:8000/api/v1/order/market \
  -H "Content-Type: application/json" \
  -d '{
    "symbol": "EURUSD",
    "volume": 0.01,
    "type": "BUY",
    "stop_loss": 1.0990,
    "take_profit": 1.1010
  }'

# Get all open positions
curl http://localhost:8000/api/v1/positions

# Close a specific position
curl -X DELETE http://localhost:8000/api/v1/positions/12345
```

### As a Python Library

```python
from metatrader_client import MT5Client

# Connect to MT5
config = {
    "login": 12345678,
    "password": "your_password",
    "server": "MetaQuotes-Demo"
}
client = MT5Client(config)
client.connect()

# Get account statistics
stats = client.account.get_trade_statistics()
print(f"Balance: ${stats['balance']}")
print(f"Equity: ${stats['equity']}")

# Get current price
price = client.market.get_symbol_price("EURUSD")
print(f"EUR/USD Bid: {price['bid']}, Ask: {price['ask']}")

# Place a market order
result = client.order.place_market_order(
    type="BUY",
    symbol="EURUSD",
    volume=0.01,
    stop_loss=1.0990,
    take_profit=1.1010
)
print(result['message'])

# Close all positions
client.order.close_all_positions()

# Disconnect
client.disconnect()
```

---

## 📚 Available Operations

### Account Management
- `get_account_info` - Get balance, equity, profit, margin level, leverage, currency
- `get_trading_snapshot` - Quote, account, positions, pending orders and risk limits of a symbol in one call
- `get_bridge_health` - Server version, connectivity, blocked calls, latency percentiles, errors and log state

### Market Data
- `get_symbols` - List all available trading symbols
- `get_symbol_price` - Get current bid/ask price for a symbol
- `get_candles` - Structured candles (JSON schema `candles/v1`): ascending, closed/forming flag, gaps, incremental `since`
- `get_candles_multi` - Several timeframes in one call, with errors per timeframe
- `get_candles_latest` - Get recent price candles (OHLCV data, CSV)
- `get_candles_by_date` - Get historical candles for a date range
- `get_symbol_specifications` - Broker contract, volume, stop and execution specification of a symbol

### Pre-trade Checks
- `preview_order` - Normalized order, loss at SL, profit at TP, margin, limits and `order_check`; returns a `preview_id`
- `calculate_trade_outcome` - Estimated profit/loss in the account currency
- `calculate_required_margin` - Estimated margin in the account currency

### Request Identity and Limits
- `get_request_status` / `list_requests` - Recorded state of each `request_id`
- `reconcile_request` - Find the effects of an uncertain request in the terminal (never sends)
- `resolve_request` - Explicit, audited decision for a request whose outcome stays unknown
- `get_risk_limits` - Effective limits and their change history
- `disable_new_entries` - Block new openings; closing and reducing exposure stay available

### Position Supervisor
- `create_position_rule` - Close a position (or a strategy's positions) when its floating P&L crosses a threshold
- `list_position_rules`, `pause_position_rule`, `resume_position_rule`, `remove_position_rule`

### Order Execution
- `place_market_order` - Execute instant BUY/SELL orders
- `place_pending_order` - Place limit/stop orders for future execution
- `modify_position` - Update stop loss or take profit
- `modify_pending_order` - Modify pending order parameters

### Position Management
- `get_all_positions` - View all open positions
- `get_positions_by_symbol` - Filter positions by trading pair
- `get_positions_by_id` - Get specific position details
- `close_position` - Close a specific position
- `close_all_positions` - Close all open positions in a scope
- `close_all_positions_by_symbol` - Close all positions for a symbol in a scope
- `close_all_profitable_positions` - Close only winning trades in a scope
- `close_all_losing_positions` - Close only losing trades in a scope

Bulk MCP tools require `scope`: `strategy` (with `strategy_id`), `manual` (magic 0) or `all`; `dry_run: true` lists the affected tickets without sending anything.

### Pending Orders
- `get_all_pending_orders` - List all pending orders
- `get_pending_orders_by_symbol` - Filter pending orders by symbol
- `cancel_pending_order` - Cancel a specific pending order
- `cancel_all_pending_orders` - Cancel all pending orders
- `cancel_pending_orders_by_symbol` - Cancel pending orders for a symbol

### Trading History
- `get_deals` - Get historical completed trades
- `get_orders` - Get historical order records

---

## 🔧 Advanced Configuration

### Using Environment Variables

Instead of putting credentials in the command line, create a `.env` file:

```env
LOGIN=12345678
PASSWORD=your_password
SERVER=MetaQuotes-Demo

# Optional: Specify custom MT5 terminal path (auto-detected if not provided)
# MT5_PATH=C:\Program Files\MetaTrader 5\terminal64.exe
```

Then start the server without arguments:

```bash
metatrader-http-server
```

The server will automatically load credentials from the `.env` file.

### MCP Transport Configuration

The MCP server supports multiple transport modes:

| Flag | Env Var | Default | Description |
|------|---------|---------|-------------|
| `--transport` | `MCP_TRANSPORT` | `stdio` | Transport type: `stdio`, `sse`, `streamable-http` |
| `--host` | `MCP_HOST` | `127.0.0.1` | Host to bind (SSE/HTTP only) |
| `--port` | `MCP_PORT` | `8080` | Port to bind (SSE/HTTP only) |
| | `MCP_AUTH_TOKEN` | | Bearer token, required for non-loopback hosts |
| `--ssl-certfile` / `--ssl-keyfile` | `MCP_SSL_CERTFILE` / `MCP_SSL_KEYFILE` | | TLS, required for non-loopback hosts |
| | `MCP_ALLOW_INSECURE_REMOTE` | `false` | Accept a non-loopback host without TLS (TLS terminated by a proxy) |
| | `MCP_ALLOWED_HOSTS` | | Accepted `Host` headers for DNS rebinding protection |

CLI flags take precedence over environment variables, which take precedence over defaults.

### Trading Safety Controls

Risk limits are enforced in code on every request that opens exposure, independently of the AI agent. Closing positions and cancelling orders are never blocked by exposure limits.

| Env Var | Default | Description |
|---------|---------|-------------|
| `MT5_ALLOW_LIVE_TRADING` | `false` | Trading is only allowed on **demo** accounts unless this is `true` |
| `MT5_MAX_VOLUME_PER_ORDER` | | Maximum lots per order |
| `MT5_MAX_TOTAL_VOLUME` | | Maximum lots across open positions and pending orders |
| `MT5_MAX_OPEN_POSITIONS` | | Maximum number of open positions plus pending orders |
| `MT5_MAX_RISK_PER_TRADE_PCT` | | Maximum loss at the stop loss, in % of equity (requires a stop loss) |
| `MT5_REQUIRE_STOP_LOSS` | `false` | Reject orders without stop loss and the removal of a stop loss |
| `MT5_MAX_DAILY_LOSS` | | Block new exposure once today's realized + floating loss reaches this amount (account currency, day of the trade server) |
| `MT5_DUPLICATE_WINDOW_SECONDS` | `10` | Reject a request identical to one sent within this window (`0` disables) |
| `MT5_ALLOW_NEW_ENTRIES` | `true` | `false` blocks every new opening; closing and reducing exposure stay available |
| `MT5_BLOCK_ON_UNRESOLVED` | `true` | Block new openings on a symbol while a request on it has an unknown outcome |
| `MT5_MAX_ENTRIES_PER_DAY` | | Maximum entries per server day (entry deals + pending orders + unlisted orders) |
| `MT5_MAX_AGGREGATE_RISK_PCT` | | Maximum sum of the losses at the stop losses of positions, pending orders and the new order, in % of equity; any item without SL blocks |
| `MT5_STRATEGY_LIMITS` | | JSON per `strategy_id` with the limits above applied to the strategy's own items |
| `MT5_STRATEGY_MAGICS` | | JSON mapping `strategy_id` to magic number (otherwise a stable hash of the ID) |
| `MT5_MISSING_PROTECTION_POLICY` | `report` | What to do when a requested SL/TP is missing on the new position: `report`, `retry_sltp` or `close` |
| `MT5_REQUIRE_PREVIEW` | `false` | Require a valid `preview_id` for every opening |
| `MT5_STATE_DB` | `~/.metatrader_mcp/state.sqlite3` | Request registry, limits log and supervisor rules (no credentials) |
| `MT5_SERVER_UTC_OFFSET_SECONDS` | | Trade server clock minus UTC; enables UTC candle times and quote ages |

The same settings can be passed to `MT5Client` as `config["risk"] = {"max_daily_loss": 200, ...}`.

Every request is also validated against the symbol specification (minimum, maximum and step of volume, price digits and tick size, minimum stop distance), and the filling mode is chosen from the symbol execution mode.

Trading results include `status` and `retcode`. Only `error: false` means the request was executed:

| `status` | Meaning |
|----------|---------|
| `done` | Completed (filled, modified, canceled) |
| `partial` | Filled for part of the volume |
| `placed` | Order accepted and waiting (pending orders) |
| `no_changes` | The request matched the current state |
| `rejected` | Rejected locally or by the trade server; see `retcode` and `message` |
| `no_response` | The terminal did not answer: check positions and orders before retrying |

Closing a position also returns `verification`: `confirmed` only when a valid query no longer lists the position, `remaining` (with `remaining_volume`), `unknown` (the final state could not be read: check positions before retrying) or `not_closed`.

Openings return `request_id` and `request_state`, plus `verification` (`confirmed`, `partial`, `pending`, `protection_missing`, `mismatch`, `unknown`), `checks` (what was verified, when, and what is unknown), `execution` (filled volume, executed price, slippage in points, known and unknown costs, timings) and `protection` (requested vs effective SL/TP). Repeating a `request_id` returns the recorded result and never sends again. Modifications and cancellations return `error: false` only when the terminal shows the change (`verification: "confirmed"`). See [docs/IMPROVEMENT_PLAN.md](docs/IMPROVEMENT_PLAN.md) for the full contract and its migration notes.

The MCP server runs every MetaTrader 5 call on one worker thread with deadlines (`MCP_READ_TIMEOUT_SECONDS`, `MCP_SEND_TIMEOUT_SECONDS`), reconnects within a bounded policy, and writes logs to a rotating file (`MCP_LOG_FILE`) instead of stdout/stderr.

Bulk operations (`close_all_*`, `cancel_all_*`) return the result of every item, the tickets whose final state is unknown (`unverified`) and the tickets still present afterwards.

If a configured limit needs terminal data that cannot be read, new orders are blocked. Risk checks and the order request run atomically per connection, and sent orders stay reserved (including the working remainder of a RETURN partial fill) until the listings show their full volume; this does not coordinate several processes or connections on the same account.

### Custom Port and Host (HTTP API)

```bash
metatrader-http-server --host 127.0.0.1 --port 9000
```

### Connection Parameters

The MT5 client supports additional configuration:

```python
config = {
    "login": 12345678,
    "password": "your_password",
    "server": "MetaQuotes-Demo",
    "path": None,               # Path to MT5 terminal executable (default: auto-detect)
    "timeout": 60000,           # Connection timeout in milliseconds (default: 60000)
    "portable": False,          # Use portable mode (default: False)
    "max_retries": 3,           # Maximum connection retry attempts (default: 3)
    "backoff_factor": 1.5,      # Delay multiplier between retries (default: 1.5)
    "cooldown_time": 2.0,       # Seconds to wait between connections (default: 2.0)
    "debug": True               # Enable debug logging (default: False)
}
```

**Configuration Options:**

- **login** (int, required): Your MT5 account login number
- **password** (str, required): Your MT5 account password
- **server** (str, required): MT5 server name (e.g., "MetaQuotes-Demo")
- **path** (str, optional): Full path to the MT5 terminal executable. If not specified, the client will automatically search standard installation directories
- **timeout** (int, optional): Connection timeout in milliseconds. Default: 60000 (60 seconds)
- **portable** (bool, optional): Enable portable mode for the MT5 terminal. Default: False
- **max_retries** (int, optional): Maximum number of connection retry attempts. Default: 3
- **backoff_factor** (float, optional): Exponential backoff factor for retry delays. Default: 1.5
- **cooldown_time** (float, optional): Minimum time in seconds between connection attempts. Default: 2.0
- **debug** (bool, optional): Enable detailed debug logging for troubleshooting. Default: False

---

## 🗺️ Roadmap

| Feature | Status |
|---------|--------|
| MetaTrader 5 Connection | ✅ Complete |
| Python Client Library | ✅ Complete |
| MCP Server | ✅ Complete |
| Claude Desktop Integration | ✅ Complete |
| HTTP/REST API Server | ✅ Complete |
| Open WebUI Integration | ✅ Complete |
| OpenAPI Documentation | ✅ Complete |
| PyPI Package | ✅ Published |
| SSE Transport Support | ✅ Complete |
| Google ADK Integration | 🚧 In Progress |
| WebSocket Quote Server | ✅ Complete |
| Docker Container | 📋 Planned |

---

## 🛠️ Development

### Setting Up Development Environment

```bash
# Clone the repository
git clone https://github.com/ariadng/metatrader-mcp-server.git
cd metatrader-mcp-server

# Install in development mode
pip install -e .

# Install development dependencies
pip install pytest python-dotenv

# Run tests
pytest tests/
```

### Project Structure

```
metatrader-mcp-server/
├── src/
│   ├── metatrader_client/      # Core MT5 client library
│   │   ├── account/            # Account operations
│   │   ├── connection/         # Connection management
│   │   ├── history/            # Historical data
│   │   ├── market/             # Market data
│   │   ├── order/              # Order execution
│   │   └── types/              # Type definitions
│   ├── metatrader_mcp/         # MCP server implementation
│   ├── metatrader_openapi/     # HTTP/REST API server
│   └── metatrader_quote/       # WebSocket quote streamer
├── tests/                      # Test suite
├── docs/                       # Documentation
└── pyproject.toml             # Project configuration
```

---

## 🤝 Contributing

Contributions are welcome! Here's how you can help:

1. **Report Bugs** - [Open an issue](https://github.com/ariadng/metatrader-mcp-server/issues)
2. **Suggest Features** - Share your ideas in issues
3. **Submit Pull Requests** - Fix bugs or add features
4. **Improve Documentation** - Help make docs clearer
5. **Share Examples** - Show how you're using it

### Contribution Guidelines

- Fork the repository
- Create a feature branch (`git checkout -b feature/amazing-feature`)
- Make your changes
- Write or update tests
- Ensure tests pass (`pytest`)
- Commit your changes (`git commit -m 'Add amazing feature'`)
- Push to the branch (`git push origin feature/amazing-feature`)
- Open a Pull Request

---

## 📖 Documentation

- **[Developer Documentation](docs/README.md)** - Detailed technical docs
- **[API Reference](docs/api-reference.md)** - Complete API documentation
- **[Examples](docs/examples/)** - Code examples and tutorials
- **[Roadmap](docs/roadmap/version-checklist.md)** - Feature development timeline

---

## 🆘 Getting Help

- **Issues**: [GitHub Issues](https://github.com/ariadng/metatrader-mcp-server/issues)
- **Discussions**: [GitHub Discussions](https://github.com/ariadng/metatrader-mcp-server/discussions)
- **LinkedIn**: [Connect with me](https://linkedin.com/in/ariadhanang)

### Common Issues

**"Connection failed"**
- Ensure MT5 terminal is running
- Check that algorithmic trading is enabled
- Verify your login credentials are correct

**"Module not found"**
- Make sure you've installed the package: `pip install metatrader-mcp-server`
- Check your Python version is 3.10 or higher

**"Order execution failed"**
- Verify the symbol exists on your broker
- Check that the market is open
- Ensure you have sufficient margin

---

## 📝 License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

---

## 🙏 Acknowledgments

- Built with [FastMCP](https://github.com/jlowin/fastmcp) for MCP protocol support
- Uses [MetaTrader5](https://pypi.org/project/MetaTrader5/) Python package
- Powered by [FastAPI](https://fastapi.tiangolo.com/) for the REST API

---

## 📊 Project Stats

- **Version**: 0.6.0
- **Python**: 3.10+
- **License**: MIT
- **Status**: Active Development

---

<div align="center">

**Made with ❤️ by [Aria Dhanang](https://github.com/ariadng)**

⭐ Star this repo if you find it useful!

[PyPI](https://pypi.org/project/metatrader-mcp-server/) • [GitHub](https://github.com/ariadng/metatrader-mcp-server) • [Issues](https://github.com/ariadng/metatrader-mcp-server/issues)

</div>
