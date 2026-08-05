import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import requests

FUTURES_BASE_URL = "https://fapi.binance.com"
SPOT_BASE_URL = "https://api.binance.com"

MIN_QUOTE_VOLUME_24H = 10_000_000
MIN_PRICE_CHANGE_1H_PCT = 1.0
MAX_PRICE_CHANGE_1H_PCT = 10.0
MIN_RELATIVE_VOLUME_15M = 1.5
MIN_NORMALIZED_MOVE_ATR = 1.0

CONFIRMED_MIN_PRICE_CHANGE_1H_PCT = 1.5
CONFIRMED_MIN_RELATIVE_VOLUME_15M = 2.5
CONFIRMED_MIN_NORMALIZED_MOVE_ATR = 1.5

NEW_POSITION_OI_THRESHOLD_PCT = 5.0
SHORT_COVERING_OI_THRESHOLD_PCT = -3.0

NEGATIVE_FUNDING_THRESHOLD_PCT = -0.01
MILD_POSITIVE_FUNDING_THRESHOLD_PCT = 0.02
EXTREME_POSITIVE_FUNDING_THRESHOLD_PCT = 0.05

REQUEST_TIMEOUT_SECONDS = 12
MAX_RETRIES = 3
CONCURRENT_WORKERS = 6

THREAD_LOCAL = threading.local()


def get_session():
    if not hasattr(THREAD_LOCAL, "session"):
        THREAD_LOCAL.session = requests.Session()
    return THREAD_LOCAL.session


def get_json(base_url, path, params=None):
    last_error = None
    for attempt in range(MAX_RETRIES):
        try:
            response = get_session().get(
                f"{base_url}{path}", params=params, timeout=REQUEST_TIMEOUT_SECONDS
            )
            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After")
                wait_seconds = float(retry_after) if retry_after else 1 + attempt
                last_error = "HTTP 429 (tekrar denenecek)"
            elif 500 <= response.status_code < 600:
                wait_seconds = 1 + attempt
                last_error = f"HTTP {response.status_code} (sunucu hatası)"
            else:
                response.raise_for_status()
                return response.json()
            if attempt < MAX_RETRIES - 1:
                time.sleep(wait_seconds)
        except (requests.RequestException, ValueError) as error:
            last_error = str(error)
            if attempt < MAX_RETRIES - 1:
                time.sleep(1 + attempt)
    raise RuntimeError(f"{path} isteği {MAX_RETRIES} denemede başarısız oldu: {last_error}")


def get_server_time():
    return int(get_json(FUTURES_BASE_URL, "/fapi/v1/time")["serverTime"])


def get_active_symbols():
    data = get_json(FUTURES_BASE_URL, "/fapi/v1/exchangeInfo")
    return {
        item["symbol"] for item in data["symbols"]
        if item.get("status") == "TRADING"
        and item.get("contractType") == "PERPETUAL"
        and item.get("quoteAsset") == "USDT"
        and item.get("marginAsset") == "USDT"
    }


def get_spot_symbols():
    data = get_json(SPOT_BASE_URL, "/api/v3/exchangeInfo")
    return {
        item["symbol"] for item in data["symbols"]
        if item.get("status") == "TRADING" and item.get("quoteAsset") == "USDT"
    }


def get_all_tickers():
    return get_json(FUTURES_BASE_URL, "/fapi/v1/ticker/24hr")


def get_all_funding_rates():
    data = get_json(FUTURES_BASE_URL, "/fapi/v1/premiumIndex")
    return {item["symbol"]: item for item in data}


def get_futures_klines(symbol, interval, limit, server_time):
    data = get_json(FUTURES_BASE_URL, "/fapi/v1/klines", {
        "symbol": symbol, "interval": interval, "limit": limit,
    })
    return [candle for candle in data if int(candle[6]) < server_time]


def get_spot_klines(symbol, server_time):
    data = get_json(SPOT_BASE_URL, "/api/v3/klines", {
        "symbol": symbol, "interval": "15m", "limit": 30,
    })
    return [candle for candle in data if int(candle[6]) < server_time]


def get_open_interest_history(symbol):
    return get_json(FUTURES_BASE_URL, "/futures/data/openInterestHist", {
        "symbol": symbol, "period": "15m", "limit": 5,
    })


def calculate_ema(closes, period):
    if len(closes) < period:
        return []
    ema_values = [sum(closes[:period]) / period]
    multiplier = 2 / (period + 1)
    for close in closes[period:]:
        ema_values.append(close * multiplier + ema_values[-1] * (1 - multiplier))
    return ema_values


def calculate_hourly_metrics(closed_1h):
    if len(closed_1h) < 51:
        return None
    highs = [float(candle[2]) for candle in closed_1h]
    lows = [float(candle[3]) for candle in closed_1h]
    closes = [float(candle[4]) for candle in closed_1h]
    true_ranges = [max(highs[index] - lows[index], abs(highs[index] - closes[index - 1]),
                       abs(lows[index] - closes[index - 1])) for index in range(1, len(closes))]
    atr_14 = sum(true_ranges[-14:]) / 14
    latest_close = closes[-1]
    ema20_values = calculate_ema(closes, 20)
    ema50_values = calculate_ema(closes, 50)
    if latest_close <= 0 or atr_14 <= 0 or len(ema20_values) < 2 or not ema50_values:
        return None
    ema20 = ema20_values[-1]
    previous_ema20 = ema20_values[-2]
    ema50 = ema50_values[-1]
    atr_pct = atr_14 / latest_close * 100
    return {
        "atrPct1h": atr_pct,
        "ema20_1h": ema20,
        "ema50_1h": ema50,
        "emaDistanceAtr": (latest_close - ema20) / atr_14,
        "trend1h": "BULLISH" if latest_close > ema20 and ema20 > previous_ema20 and ema20 > ema50
        else "IMPROVING" if latest_close > ema20 and ema20 > previous_ema20 else "NEUTRAL_OR_BEARISH",
        "trendScore": (3 if latest_close > ema20 and ema20 > previous_ema20 else 0)
        + (2 if ema20 > ema50 else 0),
    }


def calculate_breakout(closed_15m):
    baseline_20 = closed_15m[-28:-8]
    recent_8 = closed_15m[-8:]
    level = max(float(candle[2]) for candle in baseline_20)
    first_index = next((index for index, candle in enumerate(recent_8) if float(candle[4]) > level), None)
    if first_index is None:
        return level, False, None, "NO_BREAKOUT", 0
    bars_since = len(recent_8) - 1 - first_index
    holding = float(recent_8[-1][4]) > level
    if not holding:
        return level, False, bars_since, "FAILED_BREAKOUT", 0
    if bars_since == 0:
        return level, True, bars_since, "FRESH_BREAKOUT", 15
    if bars_since == 1:
        return level, True, bars_since, "RECENT_BREAKOUT", 12
    if bars_since == 2:
        return level, True, bars_since, "LATE_BREAKOUT", 8
    if bars_since == 3:
        return level, True, bars_since, "LATE_BREAKOUT", 4
    return level, True, bars_since, "STALE_BREAKOUT", 0


def spot_confirmation(symbol, spot_symbols, server_time):
    if symbol not in spot_symbols:
        return None, "NO_SPOT_PAIR", 0
    try:
        candles = get_spot_klines(symbol, server_time)
        if len(candles) < 21:
            return None, "UNAVAILABLE", 0
        average_volume = sum(float(candle[7]) for candle in candles[-21:-1]) / 20
        if average_volume <= 0:
            return None, "UNAVAILABLE", 0
        rvol = float(candles[-1][7]) / average_volume
        if rvol >= 2.5:
            return rvol, "STRONG", 10
        if rvol >= 1.5:
            return rvol, "MODERATE", 6
        if rvol >= 1.0:
            return rvol, "WEAK", 2
        return rvol, "ABSENT", 0
    except (KeyError, TypeError, ValueError, RuntimeError):
        return None, "UNAVAILABLE", 0


def funding_details(funding_rate):
    if funding_rate is None:
        return 0, "FUNDING_UNAVAILABLE", None
    if funding_rate > EXTREME_POSITIVE_FUNDING_THRESHOLD_PCT:
        return -10, "LONG_CROWDING", "Funding aşırı pozitif; long tarafı kalabalık olabilir"
    if funding_rate > MILD_POSITIVE_FUNDING_THRESHOLD_PCT:
        return -3, "MILD_LONG_CROWDING", "Funding pozitif ve yükselmiş"
    if funding_rate < NEGATIVE_FUNDING_THRESHOLD_PCT:
        return 0, "SHORT_CROWDING", None
    return 0, "FUNDING_NEUTRAL", None


def positioning_details(oi_change, funding_rate, taker_buy_share, breakout_holding, close_location):
    if (oi_change >= NEW_POSITION_OI_THRESHOLD_PCT and funding_rate is not None
            and funding_rate < NEGATIVE_FUNDING_THRESHOLD_PCT and taker_buy_share >= 52):
        return "SHORT_SQUEEZE_SETUP", 20, 0, "Negatif funding, artan OI ve güçlü taker alımı", None
    if (oi_change >= NEW_POSITION_OI_THRESHOLD_PCT and funding_rate is not None
            and funding_rate < NEGATIVE_FUNDING_THRESHOLD_PCT and taker_buy_share < 52
            and breakout_holding and close_location is not None and close_location >= 0.70):
        return "SHORT_PRESSURE_ABSORBED", 17, 0, "Negatif funding ve artan OI'ye rağmen fiyat kırılım üzerinde tutuluyor", None
    if (oi_change >= NEW_POSITION_OI_THRESHOLD_PCT and taker_buy_share >= 52
            and (funding_rate is None or funding_rate <= MILD_POSITIVE_FUNDING_THRESHOLD_PCT)):
        return "FRESH_LONG_MOMENTUM", 18, 0, "Artan OI ve güçlü taker alımı; funding aşırı değil", None
    if (oi_change <= SHORT_COVERING_OI_THRESHOLD_PCT and funding_rate is not None
            and funding_rate < NEGATIVE_FUNDING_THRESHOLD_PCT):
        return "SHORT_COVERING_IN_PROGRESS", 6, 0, None, "Short kapanışları hareketi ilerletiyor olabilir; yeni pozisyon girişi zayıf"
    if oi_change <= 0 and taker_buy_share <= 48:
        return "WEAK_PARTICIPATION", 0, -5, None, "Fiyat yükselirken OI ve agresif alım desteği zayıf"
    return "MIXED_POSITIONING", 8, 0, None, None


def score_parts(volume, normalized_move, futures_rvol):
    liquidity = 10 if volume >= 100_000_000 else 7 if volume >= 25_000_000 else 4
    normalized = 20 if normalized_move < 2.5 else 12 if normalized_move < 3.5 else 5
    if normalized_move < 1.5:
        normalized = 10
    futures = 8 if futures_rvol < 2.5 else 12 if futures_rvol < 3 else 16 if futures_rvol < 5 else 20
    return liquidity, normalized, futures


def analyze_symbol(ticker, funding, server_time, scanned_at, spot_symbols):
    symbol = ticker["symbol"]
    try:
        closed_15m = get_futures_klines(symbol, "15m", 30, server_time)
        oi_history = get_open_interest_history(symbol)
        if len(closed_15m) < 28 or len(oi_history) < 2:
            return None
        latest = closed_15m[-1]
        latest_close = float(latest[4])
        close_4_candles_ago = float(closed_15m[-5][4])
        previous_average_volume = sum(float(candle[7]) for candle in closed_15m[-21:-1]) / 20
        total_volume_1h = sum(float(candle[7]) for candle in closed_15m[-4:])
        taker_buy_volume_1h = sum(float(candle[10]) for candle in closed_15m[-4:])
        latest_volume = float(latest[7])
        if close_4_candles_ago == 0 or previous_average_volume == 0 or latest_volume == 0 or total_volume_1h == 0:
            return None
        price_change = (latest_close - close_4_candles_ago) / close_4_candles_ago * 100
        futures_rvol = latest_volume / previous_average_volume
        if not (MIN_PRICE_CHANGE_1H_PCT <= price_change <= MAX_PRICE_CHANGE_1H_PCT
                and futures_rvol >= MIN_RELATIVE_VOLUME_15M):
            return None

        oi_history.sort(key=lambda item: int(item["timestamp"]))
        oldest_oi = float(oi_history[0]["sumOpenInterestValue"])
        if oldest_oi == 0:
            return None
        oi_change = (float(oi_history[-1]["sumOpenInterestValue"]) - oldest_oi) / oldest_oi * 100
        taker_share_15m = float(latest[10]) / latest_volume * 100
        taker_share_1h = taker_buy_volume_1h / total_volume_1h * 100
        cvd_proxy = 2 * taker_buy_volume_1h - total_volume_1h
        cvd_direction = "POSITIVE" if taker_share_1h >= 52 else "NEGATIVE" if taker_share_1h <= 48 else "NEUTRAL"
        breakout_level, breakout_holding, bars_since, freshness, breakout_score = calculate_breakout(closed_15m)

        closed_1h = get_futures_klines(symbol, "1h", 70, server_time)
        hourly = calculate_hourly_metrics(closed_1h)
        if hourly is None:
            return None
        normalized_move = price_change / hourly["atrPct1h"] if hourly["atrPct1h"] > 0 else 0
        if normalized_move < MIN_NORMALIZED_MOVE_ATR:
            return None

        funding_rate = float(funding["lastFundingRate"]) * 100 if funding is not None else None
        spot_rvol, spot_status, spot_score = spot_confirmation(symbol, spot_symbols, server_time)
        open_price, high, low = float(latest[1]), float(latest[2]), float(latest[3])
        candle_range = high - low
        upper_wick_ratio = lower_wick_ratio = close_location = None
        if candle_range > 0:
            upper_wick_ratio = (high - max(open_price, latest_close)) / candle_range
            lower_wick_ratio = (min(open_price, latest_close) - low) / candle_range
            close_location = (latest_close - low) / candle_range
        positioning, positioning_score, risk_modifier, positioning_reason, positioning_warning = positioning_details(
            oi_change, funding_rate, taker_share_1h, breakout_holding, close_location
        )
        funding_modifier, funding_label, funding_warning = funding_details(funding_rate)
        liquidity, normalized_score, futures_score = score_parts(float(ticker["quoteVolume"]), normalized_move, futures_rvol)
        raw_score = (liquidity + normalized_score + futures_score + breakout_score + hourly["trendScore"]
                     + spot_score + positioning_score + funding_modifier + risk_modifier)
        score = max(0, min(100, raw_score))

        labels = [freshness, funding_label, positioning]
        reasons = [
            f"1 saatlik hareket normal volatilitenin {normalized_move:.2f} katı",
            f"Futures 15 dakikalık hacmi ortalamanın {futures_rvol:.2f} katı",
        ]
        warnings = []
        if breakout_holding:
            reasons.append("Son mumda direnç üzerinde kırılım")
        if hourly["trend1h"] == "BULLISH":
            labels.append("BULLISH_1H_TREND")
            reasons.append("1 saatlik trend EMA20 ve EMA50 ile uyumlu")
        elif hourly["trend1h"] == "IMPROVING":
            labels.append("IMPROVING_1H_TREND")
        if spot_status in ("STRONG", "MODERATE"):
            labels.append("SPOT_CONFIRMED")
            reasons.append("Spot hacmi hareketi doğruluyor")
        if positioning_reason:
            reasons.append(positioning_reason)
        if funding_warning:
            warnings.append(funding_warning)
        if positioning_warning:
            warnings.append(positioning_warning)
        if freshness == "FAILED_BREAKOUT":
            warnings.append("Kırılım korunamadı")
        if freshness == "STALE_BREAKOUT":
            warnings.append("Kırılım eski; giriş geç kalmış olabilir")
        if normalized_move >= 3.5:
            labels.append("OVEREXTENDED_MOVE")
            warnings.append("ATR'ye göre hareket aşırı uzamış olabilir")
        if hourly["emaDistanceAtr"] > 2:
            labels.append("OVEREXTENDED_FROM_MEAN")
            warnings.append("1 saatlik EMA20'den 2 ATR'den fazla uzak")
        if futures_rvol >= 3 and spot_rvol is not None and spot_rvol < 1:
            labels.append("LEVERAGE_ONLY_MOVE")
            warnings.append("Futures hacmi güçlü fakat spot hacim doğrulaması zayıf")
        if (upper_wick_ratio is not None and taker_share_15m >= 60 and upper_wick_ratio >= .35
                and close_location < .65 and not breakout_holding):
            labels.append("BUYER_ABSORPTION_RISK")
            warnings.append("Agresif alımlar fiyatı yukarı taşıyamıyor olabilir")
        if (lower_wick_ratio is not None and taker_share_15m <= 45 and close_location >= .70
                and lower_wick_ratio >= .20 and oi_change >= 5):
            labels.append("SELLER_ABSORPTION_POSSIBLE")
            warnings.append("Agresif satışlar fiyat tarafından emiliyor olabilir")
        confirmed = (price_change >= CONFIRMED_MIN_PRICE_CHANGE_1H_PCT
                     and normalized_move >= CONFIRMED_MIN_NORMALIZED_MOVE_ATR
                     and futures_rvol >= CONFIRMED_MIN_RELATIVE_VOLUME_15M
                     and positioning in {"FRESH_LONG_MOMENTUM", "SHORT_SQUEEZE_SETUP", "SHORT_PRESSURE_ABSORBED"}
                     and (breakout_holding or (spot_rvol is not None and spot_rvol >= 1.5)))
        signal_status = "CONFIRMED" if confirmed else "WATCH"
        labels.insert(0, signal_status)
        return {
            "symbol": symbol, "signalStatus": signal_status, "score": score,
            "lastPrice": float(ticker["lastPrice"]), "quoteVolume24h": float(ticker["quoteVolume"]),
            "priceChange24hPct": float(ticker["priceChangePercent"]), "priceChange1hPct": price_change,
            "atrPct1h": hourly["atrPct1h"], "normalizedMove1h": normalized_move,
            "ema20_1h": hourly["ema20_1h"], "ema50_1h": hourly["ema50_1h"],
            "emaDistanceAtr": hourly["emaDistanceAtr"], "trend1h": hourly["trend1h"],
            "relativeVolume15m": futures_rvol, "takerBuyShare15mPct": taker_share_15m,
            "takerBuyShare1hPct": taker_share_1h, "cvdProxy1hQuote": cvd_proxy,
            "cvdDirection": cvd_direction, "openInterestChange1hPct": oi_change,
            "fundingRatePct": funding_rate, "breakout": breakout_holding,
            "breakoutLevel": breakout_level, "breakoutHolding": breakout_holding,
            "barsSinceBreakout": bars_since, "breakoutFreshness": freshness,
            "spotRvol15m": spot_rvol, "spotConfirmation": spot_status,
            "positioningScenario": positioning, "positioningScore": positioning_score,
            "scoreBreakdown": {
                "liquidity": liquidity, "normalizedMomentum": normalized_score, "futuresRvol": futures_score,
                "breakoutFreshness": breakout_score, "trend1h": hourly["trendScore"],
                "spotConfirmation": spot_score, "positioning": positioning_score,
                "fundingModifier": funding_modifier, "riskModifier": risk_modifier, "rawScore": raw_score,
            },
            "labels": list(dict.fromkeys(labels)), "reasons": reasons, "warnings": warnings,
            "scannedAt": scanned_at,
        }
    except (KeyError, TypeError, ValueError, RuntimeError) as error:
        return {"error": f"{symbol}: {error}"}


def print_results(summary, results):
    print(f"Aktif USDT perpetual: {summary['activeSymbols']}")
    print(f"Hacim filtresini geçen: {summary['volumeFilteredSymbols']}")
    print(f"Detaylı incelenen: {summary['analyzedSymbols']}")
    print(f"Başarısız sembol isteği: {summary['failedSymbols']}")
    print(f"Filtreleri geçen aday: {summary['matchedSymbols']}")
    print(f"WATCH aday: {summary['watchSymbols']}")
    print(f"CONFIRMED aday: {summary['confirmedSymbols']}")
    print(f"Spot verisi alınabilen aday: {summary['spotValidatedSymbols']}")
    if not results:
        print("Bu taramada filtreleri geçen aday bulunamadı.")
        return
    print()
    print(f"{'#':<3}{'STATUS':<11}{'SYMBOL':<14}{'SCORE':<7}{'1H%':<7}{'ATRx':<7}{'F-RVOL':<8}{'OI%':<8}{'TAKER%':<8}{'FUND%':<10}{'BREAKOUT':<11}POSITIONING")
    for index, item in enumerate(results, 1):
        funding = "N/A" if item["fundingRatePct"] is None else f"{item['fundingRatePct']:.4f}"
        breakout = item["breakoutFreshness"].replace("_BREAKOUT", "").replace("NO", "NONE")
        print(f"{index:<3}{item['signalStatus']:<11}{item['symbol']:<14}{item['score']:<7}{item['priceChange1hPct']:<7.2f}{item['normalizedMove1h']:<7.2f}{item['relativeVolume15m']:<8.2f}{item['openInterestChange1hPct']:<8.2f}{item['takerBuyShare1hPct']:<8.2f}{funding:<10}{breakout:<11}{item['positioningScenario']}")
        print(f"   Spot: {item['spotConfirmation']} | Trend: {item['trend1h']}" + (f" | Warnings: {', '.join(item['warnings'])}" if item["warnings"] else ""))


def write_results_json(scanned_at, summary, results):
    output = {
        "scannedAt": scanned_at,
        "filters": {
            "minQuoteVolume24h": MIN_QUOTE_VOLUME_24H,
            "minPriceChange1hPct": MIN_PRICE_CHANGE_1H_PCT,
            "maxPriceChange1hPct": MAX_PRICE_CHANGE_1H_PCT,
            "minRelativeVolume15m": MIN_RELATIVE_VOLUME_15M,
            "minNormalizedMoveAtr": MIN_NORMALIZED_MOVE_ATR,
            "confirmedMinPriceChange1hPct": CONFIRMED_MIN_PRICE_CHANGE_1H_PCT,
            "confirmedMinRelativeVolume15m": CONFIRMED_MIN_RELATIVE_VOLUME_15M,
            "confirmedMinNormalizedMoveAtr": CONFIRMED_MIN_NORMALIZED_MOVE_ATR,
        },
        "summary": summary, "results": results,
    }
    Path("scan_results.json").write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    print("Binance Futures momentum taraması başlatıldı...")
    try:
        server_time = get_server_time()
        active_symbols = get_active_symbols()
        all_tickers = get_all_tickers()
    except (KeyError, TypeError, ValueError, RuntimeError) as error:
        print(f"Kritik başlangıç hatası: {error}", file=sys.stderr)
        return 1
    try:
        funding_rates = get_all_funding_rates()
    except RuntimeError as error:
        print(f"Funding verisi alınamadı, funding olmadan devam ediliyor: {error}", file=sys.stderr)
        funding_rates = {}
    try:
        spot_symbols = get_spot_symbols()
    except RuntimeError as error:
        print(f"Spot sembol verisi alınamadı, spot doğrulaması olmadan devam ediliyor: {error}", file=sys.stderr)
        spot_symbols = set()
    candidates = [ticker for ticker in all_tickers if ticker.get("symbol") in active_symbols
                  and float(ticker.get("quoteVolume", 0)) >= MIN_QUOTE_VOLUME_24H]
    candidates.sort(key=lambda item: float(item["quoteVolume"]), reverse=True)
    scanned_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    results, failed_symbols = [], 0
    with ThreadPoolExecutor(max_workers=CONCURRENT_WORKERS) as executor:
        futures = [executor.submit(analyze_symbol, ticker, funding_rates.get(ticker["symbol"]),
                                   server_time, scanned_at, spot_symbols) for ticker in candidates]
        for future in as_completed(futures):
            item = future.result()
            if item and "error" in item:
                failed_symbols += 1
                print(item["error"], file=sys.stderr)
            elif item:
                results.append(item)
    results.sort(key=lambda item: (item["signalStatus"] != "CONFIRMED", -item["score"],
                                   -item["normalizedMove1h"], -item["relativeVolume15m"]))
    summary = {
        "activeSymbols": len(active_symbols), "volumeFilteredSymbols": len(candidates),
        "analyzedSymbols": len(candidates), "failedSymbols": failed_symbols,
        "matchedSymbols": len(results), "watchSymbols": sum(item["signalStatus"] == "WATCH" for item in results),
        "confirmedSymbols": sum(item["signalStatus"] == "CONFIRMED" for item in results),
        "spotValidatedSymbols": sum(item["spotRvol15m"] is not None for item in results),
    }
    print_results(summary, results)
    write_results_json(scanned_at, summary, results)
    return 0


if __name__ == "__main__":
    sys.exit(main())
