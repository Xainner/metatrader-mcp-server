"""
Strategy automation for the MetaTrader MCP fork.

Deterministic strategies evaluated on closed bars, a backtester that runs the
same strategy code on historical bars, and a runner that sends the resulting
orders through ``metatrader_client`` (preview, request identity, risk guard)
on a demo account. Nothing here estimates a probability of profit: backtest
and shadow results are measurements of past behaviour under stated costs.
"""

__version__ = "0.1.0"
