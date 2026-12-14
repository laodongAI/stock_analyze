import pandas as pd


def macd(
    close: pd.Series,
    fast=12,
    slow=26,
    signal=9,
    *,
    fast_min_periods=0,
    slow_min_periods=0,
    signal_min_periods=0,
):
    """Canonical MACD formula with explicit EMA warm-up policy.

    Zero warm-up thresholds preserve the legacy vectorized indicator behavior.
    Callers that require the historical V1 staged-exit warm-up can pass
    fast/slow/signal as the respective min_periods values.
    """
    fast_line = close.ewm(
        span=fast, adjust=False, min_periods=fast_min_periods
    ).mean()
    slow_line = close.ewm(
        span=slow, adjust=False, min_periods=slow_min_periods
    ).mean()
    dif = fast_line - slow_line
    dea = dif.ewm(
        span=signal, adjust=False, min_periods=signal_min_periods
    ).mean()
    hist = 2 * (dif - dea)  # 国内惯例 MACD 柱 = 2*(DIF-DEA)
    return pd.DataFrame({"dif": dif, "dea": dea, "hist": hist})


def rsi(close: pd.Series, n: int = 14):
    """Wilder RSI（拐点操作的强弱确认：<45 弱势回升、>65 强势回落）。
    连续单边时 down=0 -> RSI=100/0 -> 用 50 起步填充，避免 NAType 传播。"""
    diff = close.diff()
    up = diff.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-diff.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / dn.replace(0, float("nan"))
    return (100 - 100 / (1 + rs)).astype(float).fillna(50).rename("rsi")


def kdj(df: pd.DataFrame, n=9):
    low_n = df["low"].rolling(n, min_periods=1).min()
    high_n = df["high"].rolling(n, min_periods=1).max()
    rsv = (df["close"] - low_n) / (high_n - low_n).replace(0, float("nan")) * 100
    rsv = rsv.fillna(50)
    k = rsv.ewm(alpha=1 / 3, adjust=False).mean()
    d = k.ewm(alpha=1 / 3, adjust=False).mean()
    j = 3 * k - 2 * d
    return pd.DataFrame({"k": k, "d": d, "j": j})


def atr(df: pd.DataFrame, n=14):
    prev_close = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"],
                    (df["high"] - prev_close).abs(),
                    (df["low"] - prev_close).abs()], axis=1).max(axis=1)
    return tr.rolling(n, min_periods=1).mean()
