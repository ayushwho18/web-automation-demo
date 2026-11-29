"""Backtest of the Tradetron "ADX-DMI NF Scalping ST exit 2min" strategy.

Usage:
    python backtest_adx_dmi.py nifty_spot_2m.csv [nifty_fut_2m.csv]

CSV columns: date, open, high, low, close[, volume]   (Kite historical_data format)

IMPORTANT MODELLING CHOICES (read before trusting any number):
  * Signals/exits run on NIFTY SPOT 2-min candles, exactly as the strategy defines them.
  * Option P&L is NOT real. It is ESTIMATED as DELTA * underlying move (no theta/gamma/IV).
  * The strategy's 1-minute stop-loss check is approximated with the previous 2-minute close.
  * The VWAP filter uses the futures file if given; otherwise an equal-weighted spot VWAP
    (a weak substitute, and the script says so).
  * No brokerage, STT or slippage unless COST_PTS is set.
"""
import sys

import numpy as np
import pandas as pd

LOT = 65            # qty per lot -> strategy trades 2 lots = 130 qty
LOTS = 2
DELTA = 0.6         # assumed delta of the ATM-2 (ITM) option
TARGET_PTS = 25.0   # first target in underlying points
COST_PTS = 0.0      # per-leg cost in option points (set e.g. 1.5 to model costs)
ENTRY_AFTER, ENTRY_UNTIL, SQUARE_OFF = "09:31", "15:00", "15:15"


def wilder(s, n):
    return s.ewm(alpha=1 / n, adjust=False).mean()


def indicators(df, fut=None):
    h, l, c = df.high, df.low, df.close
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    df["atr14"] = wilder(tr, 14)
    # Supertrend(10, 2)
    atr10, hl2 = wilder(tr, 10), (h + l) / 2
    ub, lb = (hl2 + 2 * atr10).values.copy(), (hl2 - 2 * atr10).values.copy()
    st = np.full(len(df), np.nan)
    trend_up = True
    cv = c.values
    for i in range(1, len(df)):
        if np.isnan(ub[i - 1]) or np.isnan(ub[i]):
            continue
        if cv[i - 1] <= ub[i - 1]:
            ub[i] = min(ub[i], ub[i - 1])
        if cv[i - 1] >= lb[i - 1]:
            lb[i] = max(lb[i], lb[i - 1])
        if trend_up and cv[i] < lb[i]:
            trend_up = False
        elif not trend_up and cv[i] > ub[i]:
            trend_up = True
        st[i] = lb[i] if trend_up else ub[i]
    df["st"] = st
    # ADX(8), DI+/DI-
    up, dn = h.diff(), -l.diff()
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    ndm = np.where((dn > up) & (dn > 0), dn, 0.0)
    trs = wilder(tr, 8)
    df["dip"] = 100 * wilder(pd.Series(pdm, index=df.index), 8) / trs
    df["din"] = 100 * wilder(pd.Series(ndm, index=df.index), 8) / trs
    dx = 100 * (df.dip - df.din).abs() / (df.dip + df.din)
    df["adx"] = wilder(dx, 8)
    # VWAP (daily reset)
    src = fut if fut is not None else df.assign(volume=1.0)
    tp = (src.high + src.low + src.close) / 3
    vol = src.get("volume", pd.Series(1.0, index=src.index)).replace(0, 1.0)
    day = src.index.date
    vw = (tp * vol).groupby(day).cumsum() / vol.groupby(day).cumsum()
    df["vwap"] = vw.reindex(df.index)
    df["fclose"] = src.close.reindex(df.index)
    return df


def run(df):
    t = df.index.strftime("%H:%M")
    trades, pos = [], None
    for i in range(30, len(df)):
        bar, p = df.iloc[i], df.iloc[i - 1]
        hhmm = t[i]
        if pos is not None:
            side = pos["side"]  # +1 CE, -1 PE
            exit_px = None
            # exits decided at bar open from previous completed bar
            flip = p.st > p.close if side == 1 else p.st < p.close
            sl_hit = (p.close < pos["low"] - pos["atr"] / 2) if side == 1 else (p.close > pos["high"] + pos["atr"] / 2)
            if flip or sl_hit or hhmm >= SQUARE_OFF:
                exit_px = bar.open
            elif pos["half"]:
                lvl = pos["entry"] - side * 2 / DELTA  # SL shifted to cost (option -2 pts)
                hit = bar.low <= lvl if side == 1 else bar.high >= lvl
                if hit:
                    exit_px = lvl
            if exit_px is not None:
                _close(trades, pos, exit_px, df.index[i], pos["qty_left"])
                pos = None
                continue
            if not pos["half"]:
                tgt = pos["entry"] + side * TARGET_PTS
                if (bar.high >= tgt) if side == 1 else (bar.low <= tgt):
                    q = LOT * (LOTS - 1)
                    _close(trades, pos, tgt, df.index[i], q, partial=True)
                    pos["qty_left"] -= q
                    pos["half"] = True
            continue
        if not ("09:31" < hhmm <= ENTRY_UNTIL):
            continue
        if np.isnan(p.st) or np.isnan(p.adx):
            continue
        long_ok = (p.close > p.open and p.close > p.st and p.fclose > p.vwap and p.adx > 20
                   and p.dip > 25 and p.din < 20 and bar.high > p.high + 2)
        short_ok = (p.close < p.open and p.close < p.st and p.fclose < p.vwap and p.adx > 20
                    and p.dip < 20 and p.din > 25 and bar.low < p.low - 2)
        if long_ok or short_ok:
            side = 1 if long_ok else -1
            trig = p.high + 2 if side == 1 else p.low - 2
            entry = max(bar.open, trig) if side == 1 else min(bar.open, trig)
            pos = dict(side=side, entry=entry, t_in=df.index[i], low=p.low, high=p.high,
                       atr=p.atr14, half=False, qty_left=LOT * LOTS)
    return pd.DataFrame(trades)


def _close(trades, pos, exit_px, ts, qty, partial=False):
    pts = DELTA * pos["side"] * (exit_px - pos["entry"]) - 2 * COST_PTS
    trades.append(dict(t_in=pos["t_in"], t_out=ts, side="CE" if pos["side"] == 1 else "PE",
                       entry_u=pos["entry"], exit_u=exit_px, qty=qty,
                       opt_pts=pts, pnl_rs=pts * qty, partial=partial))


def report(tr):
    if tr.empty:
        print("No trades generated.")
        return
    tr = tr.copy()
    tr["day"] = pd.to_datetime(tr.t_in).dt.date
    daily = tr.groupby("day").pnl_rs.sum()
    cum = tr.pnl_rs.cumsum()
    print(f"legs: {len(tr)}  days traded: {daily.size}")
    print(f"ESTIMATED net P&L (Rs): {tr.pnl_rs.sum():,.0f}   (delta-model, no real option prices)")
    print(f"win rate by day: {(daily > 0).mean():.0%}   best/worst day: {daily.max():,.0f} / {daily.min():,.0f}")
    print(f"max drawdown (Rs): {(cum - cum.cummax()).min():,.0f}")


if __name__ == "__main__":
    spot = pd.read_csv(sys.argv[1], parse_dates=["date"]).set_index("date").sort_index()
    spot.index = spot.index.tz_localize(None) if spot.index.tz is not None else spot.index
    fut = None
    if len(sys.argv) > 2:
        fut = pd.read_csv(sys.argv[2], parse_dates=["date"]).set_index("date").sort_index()
        fut.index = fut.index.tz_localize(None) if fut.index.tz is not None else fut.index
    else:
        print("WARNING: no futures file; using equal-weighted spot VWAP (weak substitute).")
    out = run(indicators(spot, fut))
    report(out)
    out.to_csv("backtest_trades.csv", index=False)
