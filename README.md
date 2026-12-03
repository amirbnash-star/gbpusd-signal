# GBPUSD signal
    ./gbpusd --balance 1000 --risk 0.5 [--price <MT5 price>] [--ccy USD] [--lot 0.02]
    ./gbpusd backtest     # re-measure the edge (monthly is enough)
    ./gbpusd review       # outcome of every logged setup
    .venv/bin/python test_tool.py
Verdicts: TRADE needs a setup, no blockers AND a backtest whose 95% range is above zero overall and in
the last 40%, beating 95% of coin-flip runs. Otherwise DEMO ONLY / NO TRADE.
Not in the backtest: news blackout, low-volume block (no free history for calendar). Not scored: headlines.

## Telegram
    ./gbpusd bot-setup    # once: pairs your chat, starts the background service
    systemctl --user status|restart|stop gbpusd-bot
    ./gbpusd --balance 1000 --telegram    # push a signal from the command line

## Install
Linux, Python 3.11+, curl, [uv](https://docs.astral.sh/uv/):

    uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt
    git config core.hooksPath .githooks    # commit guard, see SECURITY.md

## Risk
Not financial advice. In its first backtest (Feb 2024 - Dec 2026) the strategy averaged -0.052R per trade,
so it is not proven profitable. Use a demo account.
