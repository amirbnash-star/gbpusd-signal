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
    ./gbpusd start    # start the bot, send and print a report
    ./gbpusd stop
    systemctl --user status|restart|stop gbpusd-bot
    ./gbpusd --balance 1000 --telegram    # push a signal from the command line

## Install
Linux, Python 3.11+, curl, [uv](https://docs.astral.sh/uv/):

    uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt
    git config core.hooksPath .githooks    # commit guard, see SECURITY.md

## Risk
Not financial advice. In its first backtest (Feb 2024 - Dec 2026) the strategy averaged -0.052R per trade,
so it is not proven profitable. Use a demo account.

## Positions, history and strategy changes (Telegram)
- Send a screenshot of an open GBPUSD position: the bot shows what it read, you confirm, then it answers KEEP,
  CLOSE (past the time limit), SET A STOP, or CHECK MT5 (price already reached stop/target).
- Send screenshots of MT5 History (or an HTML/PDF statement): trades are saved to data/trades.csv after you confirm.
- /stats: your real results by side, session, holding time, bot signals vs your own, with plain observations.
- /adjust: tests a fixed menu of setting changes on 2+ years of prices; one is offered only if it beat the current
  settings in both the older 60% and newer 40%. You approve; /undo reverts; /strategy shows the history.
- Reading pictures uses the Claude API (claude-opus-5-5), billed to your Claude Console account. Sign in once:
  `ant auth login` (or set ANTHROPIC_API_KEY for the service).
