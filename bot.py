"""Liquidity Sweep + EMA Pullback: posts entry signals to Discord. Standard library only."""
import json, os, time, urllib.request
from datetime import datetime, timedelta, timezone

SYMBOL, INTERVAL = "BTCUSDT", "15m"
FAST, SLOW, RSI_LEN, SWING, RR = 20, 50, 14, 10, 2.0
SL_BUFFER = 0.02            # price units beyond the sweep candle
USE_PULLBACK = True         # sweep candle must touch the fast EMA
USE_VWAP = False
USE_DISPLACEMENT = False
DISP_BARS, DISP_ATR = 3, 1.5
USE_PREMIUM_DISCOUNT = False
PD_LEN = 50
STATE_FILE = "state.txt"    # open time of the last candle already checked
MAX_CATCH_UP = 8            # candles to re-check after a delayed run


def fetch():
    url = f"https://data-api.binance.vision/api/v3/klines?symbol={SYMBOL}&interval={INTERVAL}&limit=1000"
    with urllib.request.urlopen(url, timeout=30) as r:
        rows = json.load(r)
    now = time.time() * 1000
    return [dict(t=k[0], o=float(k[1]), h=float(k[2]), l=float(k[3]), c=float(k[4]), v=float(k[5]))
            for k in rows if k[6] < now]   # closed candles only


def smooth(values, alpha):
    out = [values[0]]
    for x in values[1:]:
        out.append(out[-1] + alpha * (x - out[-1]))
    return out


def signals(bars):
    c = [b["c"] for b in bars]
    h = [b["h"] for b in bars]
    l = [b["l"] for b in bars]
    fast = smooth(c, 2 / (FAST + 1))
    slow = smooth(c, 2 / (SLOW + 1))
    diff = [0.0] + [c[i] - c[i - 1] for i in range(1, len(c))]
    up = smooth([max(d, 0) for d in diff], 1 / RSI_LEN)
    dn = smooth([max(-d, 0) for d in diff], 1 / RSI_LEN)
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    atr = smooth(tr, 1 / 14)

    out, long_sweep, short_sweep = [], None, None   # sweep = (index, extreme)
    day = pv = vol = None
    for i, b in enumerate(bars):
        d = b["t"] // 86_400_000                    # VWAP resets daily (UTC)
        if d != day:
            day, pv, vol = d, 0.0, 0.0
        pv += (b["h"] + b["l"] + b["c"]) / 3 * b["v"]
        vol += b["v"]
        vwap = pv / vol if vol else b["c"]
        if i < max(SLOW, PD_LEN, SWING):
            continue

        rsi = 100 * up[i] / (up[i] + dn[i]) if up[i] + dn[i] else 50
        mid = (max(h[i - PD_LEN + 1:i + 1]) + min(l[i - PD_LEN + 1:i + 1])) / 2
        swing_lo, swing_hi = min(l[i - SWING:i]), max(h[i - SWING:i])

        sweep_l = (l[i] < swing_lo and c[i] > swing_lo
                   and (not USE_PULLBACK or l[i] <= fast[i])
                   and (not USE_PREMIUM_DISCOUNT or l[i] < mid))
        sweep_s = (h[i] > swing_hi and c[i] < swing_hi
                   and (not USE_PULLBACK or h[i] >= fast[i])
                   and (not USE_PREMIUM_DISCOUNT or h[i] > mid))
        if sweep_l:
            long_sweep = (i, l[i])
        if sweep_s:
            short_sweep = (i, h[i])

        if USE_DISPLACEMENT:
            big = h[i] - l[i] > atr[i] * DISP_ATR
            trig_l = bool(long_sweep and big and c[i] > b["o"] and c[i] > max(h[i - 3:i])
                          and 0 < i - long_sweep[0] <= DISP_BARS and l[i] > long_sweep[1])
            trig_s = bool(short_sweep and big and c[i] < b["o"] and c[i] < min(l[i - 3:i])
                          and 0 < i - short_sweep[0] <= DISP_BARS and h[i] < short_sweep[1])
        else:
            trig_l, trig_s = sweep_l, sweep_s

        if trig_l and fast[i] > slow[i] and rsi > 50 and (not USE_VWAP or c[i] > vwap):
            stop = long_sweep[1] - SL_BUFFER
            out.append((b["t"], "LONG", c[i], stop, c[i] + (c[i] - stop) * RR))
            long_sweep = None
        elif trig_s and fast[i] < slow[i] and rsi < 50 and (not USE_VWAP or c[i] < vwap):
            stop = short_sweep[1] + SL_BUFFER
            out.append((b["t"], "SHORT", c[i], stop, c[i] - (stop - c[i]) * RR))
            short_sweep = None
    return out


def send(text):
    req = urllib.request.Request(
        os.environ["DISCORD_WEBHOOK_URL"],
        data=json.dumps({"content": text}).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "signal-bot/1.0"})
    urllib.request.urlopen(req, timeout=30).close()


def main():
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        send(f"Test: bot is connected ({SYMBOL} {INTERVAL}).")
    bars = fetch()
    try:
        with open(STATE_FILE) as f:
            last = int(f.read())
    except (OSError, ValueError):
        last = bars[-2]["t"]
    new = {b["t"] for b in bars[-MAX_CATCH_UP:] if b["t"] > last}
    for t, side, entry, stop, target in signals(bars):
        if t in new:
            when = datetime.fromtimestamp(t / 1000, timezone(timedelta(hours=5, minutes=30))) + timedelta(minutes=15)
            send(f"**{side}** {SYMBOL} {INTERVAL} | candle closed {when:%d %b %H:%M} IST\n"
                 f"Entry {entry:.2f} | Stop {stop:.2f} | TP1 {target:.2f}")
    with open(STATE_FILE, "w") as f:
        f.write(str(bars[-1]["t"]))
    print(f"Checked {len(new)} new candle(s).")


if __name__ == "__main__":
    main()
