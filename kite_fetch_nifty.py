"""Fetch last ~2 months of Nifty data from Kite for the ADX-DMI backtest.

Run in Colab or locally:
    pip install kiteconnect pandas
    export KITE_API_KEY=...  KITE_ACCESS_TOKEN=...   (or edit the two lines below)
    python kite_fetch_nifty.py [output_dir]

Writes three CSVs (each well under 10 MB):
    nifty_spot_2m.csv, nifty_spot_1m.csv, nifty_fut_2m.csv
Never paste your access token into chat.
"""
import os
import sys
from datetime import datetime, timedelta

import pandas as pd
from kiteconnect import KiteConnect

API_KEY = os.environ.get("KITE_API_KEY", "")
ACCESS_TOKEN = os.environ.get("KITE_ACCESS_TOKEN", "")
OUT = sys.argv[1] if len(sys.argv) > 1 else "."
DAYS = 65  # a little over 2 months
NIFTY_SPOT_TOKEN = 256265  # NSE: NIFTY 50

kite = KiteConnect(api_key=API_KEY)
kite.set_access_token(ACCESS_TOKEN)

end = datetime.now()
start = end - timedelta(days=DAYS)


def pull(token, interval, continuous=False, chunk_days=28):
    """Kite caps the range per request, so fetch in chunks."""
    frames, a = [], start
    while a < end:
        b = min(a + timedelta(days=chunk_days), end)
        rows = kite.historical_data(token, a, b, interval, continuous=continuous)
        frames.append(pd.DataFrame(rows))
        a = b
    df = pd.concat(frames, ignore_index=True).drop_duplicates("date").sort_values("date")
    return df


# Nearest active NIFTY future; continuous=True stitches in expired contracts.
inst = pd.DataFrame(kite.instruments("NFO"))
fut = inst[(inst.name == "NIFTY") & (inst.instrument_type == "FUT")].sort_values("expiry")
fut_token = int(fut.iloc[0].instrument_token)

pull(NIFTY_SPOT_TOKEN, "2minute").to_csv(f"{OUT}/nifty_spot_2m.csv", index=False)
pull(NIFTY_SPOT_TOKEN, "minute").to_csv(f"{OUT}/nifty_spot_1m.csv", index=False)
pull(fut_token, "2minute", continuous=True).to_csv(f"{OUT}/nifty_fut_2m.csv", index=False)
print("done:", os.listdir(OUT))
