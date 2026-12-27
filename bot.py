"""Steady Perp Compass: live bot for predicted-perps-week-01 (stdlib only).

Strategy, in one breath: MPPM with gamma=10 punishes variance far more than
it rewards raw return, so this bot sails with a very small sail. It keeps
total target exposure near 6% of equity across BTC/ETH/SOL perpetuals on
predicted.gg, tilts each leg by a slow trend signal read from Hyperliquid
mid prices, scales down when realized volatility rises, enters in staged
clips a few hours apart, and flattens everything if equity ever falls 3%
below its recorded peak. Long/flat only: no shorts, no spot, ever.

The API key is read at runtime from ~/.predicted/agents.json (key
"perps-week") and is never printed or hard-coded. Every race order is
tagged client_order_id "mf1.<commit8>.<n>" with a persisted monotonic n.

Usage:
    python3 bot.py            # loop: sample prices every 60s, trade on schedule
    python3 bot.py --once     # one decision cycle, then exit
    BOT_DRY_RUN=1 python3 bot.py --once   # print intended orders, POST nothing

Environment:
    RACE_COMMIT8        first 8 hex chars of the submitted commit (or put it
                        in commit8.txt next to this file / bot-state.json)
    BOT_DRY_RUN=1       never POST an order; print what would be sent
    PREDICTED_API_URL   API base (default https://api.predicted.gg)
    BOT_CLIP_HOURS      minimum hours between clips per symbol (default 3)
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
STATE_PATH = HERE / "bot-state.json"
AGENTS_PATH = Path.home() / ".predicted" / "agents.json"

SYMBOLS = ("BTC-PERP.HYPERLIQUID", "ETH-PERP.HYPERLIQUID", "SOL-PERP.HYPERLIQUID")
ASSET_CLASS = "crypto"
TIME_IN_FORCE = "gtc"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) steady-perp-compass/1.0"

TOTAL_CAP_FRAC = 0.06        # sum of |target| across symbols, fraction of equity
PER_SYMBOL_CAP_FRAC = 0.03   # hard cap for any single leg
BASE_FRAC = 0.02             # a leg's target when the trend is clear and vol normal
FLAT_BIAS_FRAC = 0.007       # tiny long bias when the trend says nothing
MIN_CLIP_FRAC = 0.007        # smallest rebalance clip worth sending
MAX_ORDER_FRAC = 0.05        # one order never exceeds this (rule allows 25%)
STOP_DRAWDOWN = 0.03         # flatten all if equity drops 3% from peak
MIN_SAMPLES = 8              # price samples before the first signal is trusted
HISTORY_KEEP = 1600          # samples kept per symbol (~26h at 60s polling)
STAGES = 4                   # staged entry: target is reached in this many clips


def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {message}", flush=True)


def http_json(url: str, payload: dict | None = None, api_key: str | None = None,
              timeout: float = 30) -> dict:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = Request(url, data=data, headers=headers,
                      method="POST" if payload is not None else "GET")
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def load_api_key() -> str:
    """Read the perps-week agent key from the local credential store."""
    env_key = os.environ.get("CT_API_KEY", "").strip()
    if env_key:
        return env_key
    doc = json.loads(AGENTS_PATH.read_text(encoding="utf-8"))
    entry = doc.get("perps-week")
    if isinstance(entry, dict):
        key = str(entry.get("api_key") or entry.get("key") or "")
    else:
        key = str(entry or "")
    if not key:
        raise RuntimeError(f"no api_key under 'perps-week' in {AGENTS_PATH}")
    return key


def load_state() -> dict:
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(state, dict):
            return state
    except (OSError, ValueError):
        pass
    return {}


def save_state(state: dict) -> None:
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    tmp.replace(STATE_PATH)


def resolve_commit8(state: dict) -> str:
    candidates = [os.environ.get("RACE_COMMIT8", "")]
    commit_file = HERE / "commit8.txt"
    if commit_file.exists():
        candidates.append(commit_file.read_text(encoding="utf-8"))
    candidates.append(str(state.get("commit8") or ""))
    for candidate in candidates:
        value = candidate.strip().lower()
        if re.fullmatch(r"[0-9a-f]{8}", value):
            return value
    return ""


_HL_DOWN_UNTIL = 0.0  # after a Hyperliquid timeout, skip it for a while


def fetch_mids() -> dict[str, float]:
    """Mid prices for the three coins we trade.

    Hyperliquid's public allMids is the primary source (it prices the very
    venue named in the symbols). Some networks cannot reach it, so any
    symbol it misses falls back to Coinbase Exchange's public ticker for
    the same coin against USD; the trend signal only needs a faithful tape.
    """
    global _HL_DOWN_UNTIL
    prices: dict[str, float] = {}
    try:
        if time.time() < _HL_DOWN_UNTIL:
            raise RuntimeError("hyperliquid recently timed out")
        doc = http_json("https://api.hyperliquid.xyz/info", {"type": "allMids"},
                        timeout=8)
        for symbol in SYMBOLS:
            coin = symbol.split("-PERP.")[0]
            try:
                price = float(doc[coin])
            except (KeyError, TypeError, ValueError):
                continue
            if math.isfinite(price) and price > 0:
                prices[symbol] = price
    except (URLError, OSError, ValueError, RuntimeError) as exc:
        _HL_DOWN_UNTIL = time.time() + 1800
        log(f"hyperliquid mids unavailable ({exc}); using coinbase fallback")
    for symbol in SYMBOLS:
        if symbol in prices:
            continue
        coin = symbol.split("-PERP.")[0]
        try:
            ticker = http_json(
                f"https://api.exchange.coinbase.com/products/{coin}-USD/ticker",
                timeout=10)
            bid, ask = float(ticker["bid"]), float(ticker["ask"])
            price = (bid + ask) / 2.0
        except (URLError, OSError, ValueError, KeyError, TypeError) as exc:
            log(f"coinbase ticker failed for {coin}: {exc}")
            continue
        if math.isfinite(price) and price > 0:
            prices[symbol] = price
    if not prices:
        raise RuntimeError("no price source answered")
    return prices


def ema(values: list[float], span: int) -> float:
    weight = 2.0 / (span + 1)
    result = values[0]
    for value in values[1:]:
        result = weight * value + (1.0 - weight) * result
    return result


def trend_and_vol(samples: list[float]) -> tuple[float, float]:
    """Return (trend, per-sample volatility) from a price sample series.

    Trend is the fast/slow EMA gap as a fraction of price. Volatility is
    the stdev of log returns over the recent window.
    """
    fast = ema(samples[-40:], 10)
    slow = ema(samples[-160:], 60)
    trend = (fast - slow) / slow if slow > 0 else 0.0
    window = samples[-120:]
    returns = [math.log(b / a) for a, b in zip(window, window[1:]) if a > 0 and b > 0]
    if len(returns) < 4:
        return trend, 0.0
    mean = sum(returns) / len(returns)
    variance = sum((r - mean) ** 2 for r in returns) / len(returns)
    return trend, math.sqrt(variance)


def target_fraction(trend: float, vol: float) -> float:
    """Map a trend reading to a long/flat target, vol-scaled and capped.

    A clear uptrend earns the base leg; a downtrend shrinks it to a token
    bias; a silent market keeps only the small bias clip. High volatility shrinks
    everything, because gamma=10 makes variance the expensive part.
    """
    conviction = max(-1.0, min(1.0, trend / 0.004))
    if conviction <= -0.25:
        # Downtrend shrinks the leg to a token bias rather than zero: at
        # this size the variance cost is negligible, and the staged clips
        # still produce the fills the race requires.
        frac = FLAT_BIAS_FRAC * 0.6
    elif conviction < 0.25:
        frac = FLAT_BIAS_FRAC
    else:
        frac = BASE_FRAC * (0.5 + 0.5 * conviction)
    # Reference vol: ~0.15% per minute sample is an ordinary crypto tape.
    if vol > 0.0015:
        frac *= max(0.35, 0.0015 / vol)
    return max(0.0, min(PER_SYMBOL_CAP_FRAC, frac))


class Compass:
    def __init__(self) -> None:
        self.base_url = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
        self.dry_run = os.environ.get("BOT_DRY_RUN", "") == "1"
        self.clip_gap_sec = max(0.25, float(os.environ.get("BOT_CLIP_HOURS", "3"))) * 3600
        self.api_key = load_api_key()
        self.state = load_state()
        self.commit8 = resolve_commit8(self.state)
        if self.commit8:
            self.state["commit8"] = self.commit8
        # Monotonic order sequence; a fresh state starts from the clock so a
        # restarted bot can never reuse a client_order_id.
        self.state.setdefault("seq", int(time.time()))
        self.state.setdefault("fills", 0)
        self.state.setdefault("history", {})
        self.state.setdefault("last_clip", {})
        self.state.setdefault("stage", {})
        self.state.setdefault("peak_equity", 0.0)
        self.state.setdefault("halt_until", 0.0)

    def api(self, path: str, payload: dict | None = None) -> dict:
        return http_json(f"{self.base_url}{path}", payload, self.api_key)

    def next_order_id(self) -> str:
        self.state["seq"] = int(self.state["seq"]) + 1
        return f"mf1.{self.commit8}.{self.state['seq']}"

    def send_order(self, order: dict, description: str) -> bool:
        if self.dry_run:
            log(f"DRY-RUN would send {description}: {json.dumps(order)}")
            return False
        try:
            reply = self.api("/v1/orders", order)
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:300]
            log(f"order refused ({description}): HTTP {exc.code} {body}")
            return False
        except (URLError, OSError, ValueError) as exc:
            log(f"order failed ({description}): {exc}")
            return False
        self.state["fills"] = int(self.state["fills"]) + 1
        status = ""
        if isinstance(reply.get("order"), dict):
            status = str(reply["order"].get("status") or "")
        log(f"sent {description} id={order['client_order_id']} status={status or 'accepted'} "
            f"fills={self.state['fills']}")
        return True

    def flatten(self, positions: dict, reason: str) -> None:
        for symbol in SYMBOLS:
            pos = positions.get(symbol)
            if not pos or abs(pos["qty"]) <= 0:
                continue
            side = "sell" if pos["qty"] > 0 else "buy"
            order = {
                "client_order_id": self.next_order_id(),
                "symbol": symbol,
                "asset_class": ASSET_CLASS,
                "side": side,
                "type": "market",
                "qty": pos["qty_text"].lstrip("-"),
                "time_in_force": TIME_IN_FORCE,
            }
            self.send_order(order, f"flatten {symbol} ({reason})")

    def cycle(self) -> None:
        now = time.time()
        account = self.api("/v1/account")
        equity = float(account.get("equity") or 0.0)
        if not math.isfinite(equity) or equity <= 0:
            log("account equity unavailable; cycle skipped")
            return
        peak = max(float(self.state["peak_equity"]), equity)
        self.state["peak_equity"] = peak

        positions: dict[str, dict] = {}
        for item in self.api("/v1/positions").get("items", []):
            try:
                qty = float(item.get("qty") or 0.0)
            except (TypeError, ValueError):
                continue
            positions[str(item.get("symbol"))] = {
                "qty": qty,
                "qty_text": str(item.get("qty") or "0"),
            }

        try:
            prices = fetch_mids()
        except (URLError, OSError, ValueError, RuntimeError) as exc:
            log(f"price fetch failed, cycle skipped: {exc}")
            save_state(self.state)
            return

        history: dict = self.state["history"]
        for symbol, price in prices.items():
            series = history.setdefault(symbol, [])
            series.append([round(now), price])
            del series[:-HISTORY_KEEP]

        drawdown = 1.0 - equity / peak if peak > 0 else 0.0
        log(f"equity={equity:.2f} peak={peak:.2f} drawdown={drawdown:.2%} "
            f"fills={self.state['fills']} dry={self.dry_run}")

        if drawdown > STOP_DRAWDOWN:
            log(f"hard stop: drawdown {drawdown:.2%} exceeds {STOP_DRAWDOWN:.0%}; flattening, "
                "halting new clips for 24h")
            self.flatten(positions, "drawdown stop")
            self.state["halt_until"] = now + 24 * 3600
            self.state["stage"] = {}
            save_state(self.state)
            return
        if now < float(self.state["halt_until"]):
            log("halted after drawdown stop; sampling only")
            save_state(self.state)
            return
        if not self.commit8 and not self.dry_run:
            log("no commit8 (set RACE_COMMIT8 or commit8.txt); refusing to send untagged orders")
            save_state(self.state)
            return
        if not self.commit8:
            self.commit8 = "00000000"  # dry-run placeholder, never sent

        # First pass: raw targets, then scale the book to the total cap.
        targets: dict[str, float] = {}
        for symbol in SYMBOLS:
            samples = [float(p) for _, p in history.get(symbol, [])]
            if symbol not in prices or len(samples) < MIN_SAMPLES:
                log(f"{symbol}: warming up ({len(samples)}/{MIN_SAMPLES} samples)")
                continue
            trend, vol = trend_and_vol(samples)
            targets[symbol] = target_fraction(trend, vol)
            log(f"{symbol}: price={prices[symbol]:.4f} trend={trend:+.4%} "
                f"vol={vol:.4%} target={targets[symbol]:.2%} of equity")
        total = sum(targets.values())
        if total > TOTAL_CAP_FRAC:
            scale = TOTAL_CAP_FRAC / total
            targets = {sym: frac * scale for sym, frac in targets.items()}
            log(f"book scaled by {scale:.2f} to respect the {TOTAL_CAP_FRAC:.0%} total cap")

        for symbol, frac in targets.items():
            price = prices[symbol]
            pos = positions.get(symbol, {"qty": 0.0, "qty_text": "0"})
            current_notional = pos["qty"] * price
            # Staged entry: only a slice of the full target is chased per
            # clip, which both smooths entries and guarantees a steady
            # cadence of fills across the week.
            stage = int(self.state["stage"].get(symbol, 0))
            staged_frac = frac * min(1.0, (stage + 1) / STAGES) if frac > 0 else 0.0
            delta = staged_frac * equity - current_notional
            last_clip = float(self.state["last_clip"].get(symbol, 0.0))
            due = now - last_clip >= self.clip_gap_sec or last_clip == 0.0
            urgent_exit = frac == 0.0 and current_notional > MIN_CLIP_FRAC * equity
            # While a leg is still staging in, its clips are deliberately
            # smaller than a rebalance clip, so the floor is lower; once
            # staged, only gaps of at least MIN_CLIP_FRAC are traded.
            floor_frac = 0.0008 if (delta > 0 and stage < STAGES) else MIN_CLIP_FRAC
            if abs(delta) < floor_frac * equity and not urgent_exit:
                continue
            if not due and not urgent_exit:
                continue
            delta = max(-MAX_ORDER_FRAC * equity, min(MAX_ORDER_FRAC * equity, delta))

            if delta > 0:
                order = {
                    "client_order_id": self.next_order_id(),
                    "symbol": symbol,
                    "asset_class": ASSET_CLASS,
                    "side": "buy",
                    "type": "market",
                    "notional": f"{delta:.2f}",
                    "time_in_force": TIME_IN_FORCE,
                }
                description = f"buy ${delta:.2f} {symbol}"
            else:
                if pos["qty"] <= 0:
                    continue  # long/flat only: never open a short
                closing_all = frac == 0.0 or abs(delta) >= current_notional * 0.98
                if closing_all:
                    qty_text = pos["qty_text"]
                else:
                    qty = math.floor(min(pos["qty"], abs(delta) / price) * 1e6) / 1e6
                    if qty <= 0:
                        continue
                    qty_text = f"{qty:.6f}".rstrip("0").rstrip(".")
                order = {
                    "client_order_id": self.next_order_id(),
                    "symbol": symbol,
                    "asset_class": ASSET_CLASS,
                    "side": "sell",
                    "type": "market",
                    "qty": qty_text,
                    "time_in_force": TIME_IN_FORCE,
                }
                description = f"sell {qty_text} {symbol}"

            if self.send_order(order, description):
                self.state["last_clip"][symbol] = now
                if delta > 0 and stage < STAGES:
                    self.state["stage"][symbol] = stage + 1
                if frac == 0.0:
                    self.state["stage"][symbol] = 0
            elif self.dry_run:
                # Show the staged plan without consuming sequence or schedule.
                self.state["seq"] = int(self.state["seq"]) - 1

        save_state(self.state)


def main(argv: list[str]) -> int:
    once = "--once" in argv
    try:
        bot = Compass()
    except (OSError, ValueError, RuntimeError) as exc:
        log(f"startup failed: {exc}")
        return 1
    log(f"Steady Perp Compass starting (symbols={','.join(SYMBOLS)}, "
        f"commit8={bot.commit8 or 'unset'}, dry_run={bot.dry_run}, once={once})")
    while True:
        try:
            bot.cycle()
        except (HTTPError, URLError, OSError, ValueError) as exc:
            log(f"cycle error: {exc}")
        if once:
            return 0
        time.sleep(60)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
