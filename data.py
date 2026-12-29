"""
data.py — free daily price history from Yahoo. No account or key needed.

Yahoo leaves the day that just ended blank for a while after a new crypto day starts (midnight UTC), which left
B's daily strategies with nothing to work with. That one day is filled from Alpaca until Yahoo has it.
Alpaca is NOT used for the rest: its daily highs and lows contain false spikes (PAXG "reached" $4,641 on
2026-11-21 when it traded near $3,560), enough to change the chosen strategy on 1 coin day in 10.
"""
from __future__ import annotations
import datetime as dt
import time

import requests
import pandas as pd


def fetch_bars(symbol: str, asset_class: str = 'stock', rng: str = '1y') -> pd.DataFrame:
    """Daily OHLC for any asset. Crypto pairs ('BTC/USD') map to Yahoo's 'BTC-USD'.
    Signals are computed the same way for every asset class."""
    if asset_class != 'crypto':
        return fetch_daily(symbol, rng)
    return _fill_yesterday(symbol, fetch_daily(symbol.replace('/', '-'), rng))


def _fill_yesterday(pair: str, df: pd.DataFrame) -> pd.DataFrame:
    """Add yesterday (UTC) from Alpaca if it's the only recent day missing. Otherwise return df as it is, and
    the strategies that need it wait."""
    yesterday = pd.Timestamp(dt.datetime.now(dt.timezone.utc).date()) - pd.Timedelta(days=1)
    have = set(df.index.normalize()) if len(df) else set()
    if yesterday in have or yesterday - pd.Timedelta(days=1) not in have:
        return df
    why = ''
    for attempt in range(2):
        if attempt:
            time.sleep(2)
        try:
            r = requests.get('https://data.alpaca.markets/v1beta3/crypto/us/bars', timeout=15, params={
                'symbols': pair, 'timeframe': '1Day', 'start': f'{yesterday:%Y-%m-%d}', 'end': f'{yesterday:%Y-%m-%d}'})
            if r.status_code != 200:
                why = f'HTTP {r.status_code}'
                continue
            bar = next(b for b in r.json()['bars'][pair] if b['t'][:10] == f'{yesterday:%Y-%m-%d}')
            row = {name: float(bar[k]) for name, k in (('open', 'o'), ('high', 'h'), ('low', 'l'), ('close', 'c'), ('volume', 'v'))}
            print(f'  {pair}: Yahoo has no prices yet for {yesterday:%b %d}, using Alpaca for that day')
            return pd.concat([df, pd.DataFrame([row], index=pd.DatetimeIndex([yesterday], name=df.index.name).as_unit(df.index.unit))]).sort_index()
        except Exception as e:
            why = type(e).__name__
    print(f'  {pair}: {yesterday:%b %d} is missing at Yahoo and could not be filled from Alpaca ({why})')
    return df


def fetch_daily(symbol: str, rng: str = '1y') -> pd.DataFrame:
    """Daily OHLC for a stock/ETF from Yahoo. Returns an empty DataFrame on failure
    and prints why, so a broken price feed can't pass for a quiet market."""
    try:
        r = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
            params={'interval': '1d', 'range': rng},
            headers={'User-Agent': 'Mozilla/5.0'}, timeout=15)
        if r.status_code != 200:
            print(f'  {symbol}: price download failed (HTTP {r.status_code})')
            return pd.DataFrame()
        res = r.json()['chart']['result'][0]
        ts = res['timestamp']
        q = res['indicators']['quote'][0]
        df = pd.DataFrame({
            'time': pd.to_datetime(ts, unit='s'),
            'open': q['open'], 'high': q['high'], 'low': q['low'],
            'close': q['close'], 'volume': q['volume'],
        }).dropna(subset=['close']).set_index('time').sort_index()
        return df
    except Exception as e:
        print(f'  {symbol}: price download failed ({type(e).__name__})')
        return pd.DataFrame()
