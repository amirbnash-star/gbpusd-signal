"""Reads MT5 screenshots and statements with Claude. Returns only what is visible; the user confirms it."""
import base64, html, re
from typing import Literal, Optional
import anthropic
from pydantic import BaseModel, Field

MODEL = "claude-opus-5-5"
MAX_TEXT = 150_000          # characters of statement text; longer files are refused, not cut


class Position(BaseModel):
    symbol: Optional[str]
    direction: Optional[Literal["buy", "sell"]]
    lots: Optional[float]
    entry: Optional[float] = Field(description="open price of the position")
    stop_loss: Optional[float] = Field(description="null if no SL line or value is shown")
    take_profit: Optional[float] = Field(description="null if no TP line or value is shown")
    current_price: Optional[float]
    open_time: Optional[str] = Field(description="exactly as displayed, e.g. 2026.12.04 13:05:22; null if not shown")
    profit: Optional[float] = Field(description="floating profit shown for this position, in account currency")


class ClosedTrade(BaseModel):
    ticket: Optional[str]
    symbol: Optional[str]
    direction: Optional[Literal["buy", "sell"]]
    lots: Optional[float]
    open_time: Optional[str] = Field(description="exactly as displayed")
    open_price: Optional[float]
    close_time: Optional[str] = Field(description="exactly as displayed")
    close_price: Optional[float]
    stop_loss: Optional[float]
    take_profit: Optional[float]
    profit: Optional[float] = Field(description="profit or loss, negative for a loss, excluding swap and commission")
    swap: Optional[float]
    commission: Optional[float]


class Reading(BaseModel):
    kind: Literal["open_position", "trade_history", "other"]
    timeframe: Optional[str] = Field(description="chart timeframe such as M15, H1, H4; null if not visible")
    phone_clock: Optional[str] = Field(description="time in the phone status bar, HH:MM; null if not visible")
    bid: Optional[float] = Field(description="price on the SELL button/panel at the top of a chart, null if not shown")
    ask: Optional[float] = Field(description="price on the BUY button/panel at the top of a chart, null if not shown")
    account_currency: Optional[str]
    positions: list[Position]
    trades: list[ClosedTrade] = Field(description="closed trades only; for history screens")
    problem: Optional[str] = Field(description="short reason if the image is unclear, cut off or not MT5")


SYSTEM = """You read MetaTrader 5 screenshots and broker statements for a trader, so a program can check their trades.
Copy values exactly as they are displayed. Never estimate a price from a chart's position or axis: if a number is not
printed, use null. On an MT5 chart an open position is a line labelled like "buy 0.03" or "sell 0.03" at the entry
price; its label also shows the floating profit, e.g. "SELL 0.01, -0.28 GBP" means sell, 0.01 lots, profit -0.28. The
entry price itself is usually NOT printed on a chart: then leave entry null rather than reading it off the axis. SL and
TP are lines labelled "SL" and "TP" with their prices in boxes on the right axis. The SELL and BUY panels at the top show
the bid and ask (large digits are part of the price: "1.29" "89" "8" is 1.29898). A box with a price and a countdown such
as "20:08" on the axis is the current price and time left in the candle, not a clock. On the Trade tab each position
row shows symbol, direction, lots, open price, current price and profit; tapping it shows SL, TP, open time and ticket.
On the History tab, report each closed position (not deposits, withdrawals or balance lines). Times are broker server
time: copy them as shown. Do not include account numbers, names, broker server names or balances anywhere."""


def _content(raw: bytes, mime: str, name: str):
    if mime in ("image/jpeg", "image/png", "image/webp", "image/gif"):
        return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": base64.standard_b64encode(raw).decode()}}
    if mime == "application/pdf" or name.lower().endswith(".pdf"):
        return {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": base64.standard_b64encode(raw).decode()}}
    if mime.startswith("text/") or name.lower().endswith((".htm", ".html", ".csv", ".txt")):
        for enc in ("utf-8", "utf-16", "cp1252"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
        text = html.unescape(re.sub(r"<[^>]+>", " | ", text))
        text = re.sub(r"[ \t|]*\n[ \t|\n]*", "\n", re.sub(r"(\s*\|\s*)+", " | ", text))
        if len(text) > MAX_TEXT:
            raise ValueError("that statement is too long; send a shorter date range or screenshots")
        return {"type": "text", "text": "Statement:\n" + text}
    raise ValueError("send a screenshot, a PDF, or an HTML statement (Excel files can't be read)")


def read(raw: bytes, mime: str, name: str = "", caption: str = "") -> Reading:
    """Raises ValueError with a message for the user."""
    ask = "Extract the open positions or the closed trades shown."
    if caption:
        ask += f" The trader added this note (context only): {caption[:300]}"
    try:
        r = anthropic.Anthropic().beta.messages.parse(
            model=MODEL,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "medium"},
            system=SYSTEM,
            messages=[{"role": "user", "content": [_content(raw, mime, name), {"type": "text", "text": ask}]}],
            output_format=Reading,
        )
    except anthropic.AuthenticationError:
        raise ValueError("chart reading isn't signed in. On the computer run: ant auth login")
    except anthropic.PermissionDeniedError:
        raise ValueError("the Claude API refused access for this account")
    except anthropic.RateLimitError:
        raise ValueError("the Claude API is busy; try again in a minute")
    except anthropic.BadRequestError as e:
        msg = str(e.message)
        if "credit balance" in msg:
            raise ValueError("the Claude Console account has no credit; add some under Billing")
        raise ValueError(f"the picture couldn't be sent ({msg[:120]})")
    except anthropic.APIStatusError as e:
        raise ValueError(f"the Claude API had an error ({e.status_code}); try again")
    except anthropic.APIConnectionError:
        raise ValueError("couldn't reach the Claude API; check the internet connection")
    except TypeError as e:          # no credentials configured at all
        if "authentication" in str(e).lower():
            raise ValueError("chart reading isn't set up. On the computer run: ant auth login")
        raise
    if r.stop_reason == "refusal":
        raise ValueError("the picture couldn't be read (declined)")
    if r.stop_reason == "max_tokens" or r.parsed_output is None:
        raise ValueError("the reply was incomplete; try a clearer or smaller screenshot")
    return r.parsed_output
