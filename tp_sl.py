"""Pure candle-by-candle TP/SL simulation primitives for ParmTrade."""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Iterable

LONG = "LONG"
SHORT = "SHORT"

ENTRY_SIGNAL_CLOSE = "SIGNAL_CLOSE"
ENTRY_NEXT_CANDLE_OPEN = "NEXT_CANDLE_OPEN"
ENTRY_MODELS = (ENTRY_SIGNAL_CLOSE, ENTRY_NEXT_CANDLE_OPEN)

AMBIGUOUS_CONSERVATIVE = "CONSERVATIVE"
AMBIGUOUS_OPTIMISTIC = "OPTIMISTIC"
AMBIGUOUS_EXCLUDE = "EXCLUDE"
AMBIGUOUS_POLICIES = (
    AMBIGUOUS_CONSERVATIVE,
    AMBIGUOUS_OPTIMISTIC,
    AMBIGUOUS_EXCLUDE,
)
DEFAULT_AMBIGUOUS_POLICY = AMBIGUOUS_CONSERVATIVE

EXIT_TAKE_PROFIT = "TAKE_PROFIT"
EXIT_STOP_LOSS = "STOP_LOSS"
EXIT_TIME_STOP = "TIME_STOP"
EXIT_MAX_HOLD_REACHED = "MAX_HOLD_REACHED"
EXIT_AMBIGUOUS_BOTH_HIT = "AMBIGUOUS_BOTH_HIT"
EXIT_DATA_UNAVAILABLE = "DATA_UNAVAILABLE"

SIMULATION_PENDING = "PENDING"
SIMULATION_EVALUATED = "EVALUATED"
SIMULATION_DATA_UNAVAILABLE = "DATA_UNAVAILABLE"

RESULT_BASIS_GROSS = "GROSS_PRICE_MOVEMENT"
TP_SL_SIMULATION_VERSION = "1.0"
SCENARIO_BASIS_PERCENT = "PERCENT"
SCENARIO_BASIS_ATR = "ATR"
DEFAULT_TIME_STOP_MINUTES = 240
DEFAULT_MAX_HOLDING_MINUTES = 240
CANDLE_INTERVAL_MS = 15 * 60_000

TP_SL_SCENARIOS: tuple[dict[str, Any], ...] = (
    {"scenarioId": "PCT_TP1_SL0_5", "basis": SCENARIO_BASIS_PERCENT,
     "takeProfitValue": 1.0, "stopLossValue": 0.5,
     "timeStopMinutes": DEFAULT_TIME_STOP_MINUTES,
     "maxHoldingMinutes": DEFAULT_MAX_HOLDING_MINUTES},
    {"scenarioId": "PCT_TP2_SL1", "basis": SCENARIO_BASIS_PERCENT,
     "takeProfitValue": 2.0, "stopLossValue": 1.0,
     "timeStopMinutes": DEFAULT_TIME_STOP_MINUTES,
     "maxHoldingMinutes": DEFAULT_MAX_HOLDING_MINUTES},
    {"scenarioId": "PCT_TP3_SL1", "basis": SCENARIO_BASIS_PERCENT,
     "takeProfitValue": 3.0, "stopLossValue": 1.0,
     "timeStopMinutes": DEFAULT_TIME_STOP_MINUTES,
     "maxHoldingMinutes": DEFAULT_MAX_HOLDING_MINUTES},
    {"scenarioId": "PCT_TP3_SL1_5", "basis": SCENARIO_BASIS_PERCENT,
     "takeProfitValue": 3.0, "stopLossValue": 1.5,
     "timeStopMinutes": DEFAULT_TIME_STOP_MINUTES,
     "maxHoldingMinutes": DEFAULT_MAX_HOLDING_MINUTES},
    {"scenarioId": "ATR_TP1_SL0_5", "basis": SCENARIO_BASIS_ATR,
     "takeProfitValue": 1.0, "stopLossValue": 0.5,
     "timeStopMinutes": DEFAULT_TIME_STOP_MINUTES,
     "maxHoldingMinutes": DEFAULT_MAX_HOLDING_MINUTES},
    {"scenarioId": "ATR_TP1_5_SL1", "basis": SCENARIO_BASIS_ATR,
     "takeProfitValue": 1.5, "stopLossValue": 1.0,
     "timeStopMinutes": DEFAULT_TIME_STOP_MINUTES,
     "maxHoldingMinutes": DEFAULT_MAX_HOLDING_MINUTES},
)


def scenario_matrix() -> list[dict[str, Any]]:
    return deepcopy(list(TP_SL_SCENARIOS))


def _positive(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"{name} pozitif sayısal değer olmalıdır.")
    return float(value)


def _direction(direction: str) -> str:
    if direction not in {LONG, SHORT}:
        raise ValueError(f"Geçersiz sinyal yönü: {direction}")
    return direction


def _policy(policy: str) -> str:
    if policy not in AMBIGUOUS_POLICIES:
        raise ValueError(f"Geçersiz ambiguous policy: {policy}")
    return policy


def normalize_candles(candles: Iterable[list[Any]]) -> list[list[Any]]:
    result = [list(candle) for candle in candles]
    previous_open = None
    for candle in result:
        if len(candle) < 7:
            raise ValueError("TP/SL candle en az yedi alan içermelidir.")
        try:
            open_time = int(candle[0])
            float(candle[1]); float(candle[2]); float(candle[3]); float(candle[4])
            close_time = int(candle[6])
        except (TypeError, ValueError) as error:
            raise ValueError("TP/SL candle sayısal alanları geçersiz.") from error
        if close_time < open_time:
            raise ValueError("Candle closeTime openTime değerinden önce olamaz.")
        if previous_open is not None and open_time <= previous_open:
            raise ValueError("TP/SL candle girdisi kronolojik ve benzersiz olmalıdır.")
        previous_open = open_time
    return result


def directional_return_pct(entry_price: float, exit_price: float, direction: str) -> float:
    entry = _positive(entry_price, "entry_price")
    exit_value = _positive(exit_price, "exit_price")
    _direction(direction)
    change = (exit_value - entry) / entry * 100
    return change if direction == LONG else -change


def price_levels_for_scenario(entry_price: float, direction: str,
                              scenario: dict[str, Any], *,
                              atr_value: float | None = None) -> tuple[float, float]:
    entry = _positive(entry_price, "entry_price")
    _direction(direction)
    tp_value = _positive(scenario.get("takeProfitValue"), "takeProfitValue")
    sl_value = _positive(scenario.get("stopLossValue"), "stopLossValue")
    basis = scenario.get("basis")
    if basis == SCENARIO_BASIS_PERCENT:
        tp_distance = entry * tp_value / 100
        sl_distance = entry * sl_value / 100
    elif basis == SCENARIO_BASIS_ATR:
        atr = _positive(atr_value, "atr_value")
        tp_distance = atr * tp_value
        sl_distance = atr * sl_value
    else:
        raise ValueError(f"Desteklenmeyen TP/SL scenario basis: {basis}")
    return ((entry + tp_distance, entry - sl_distance) if direction == LONG
            else (entry - tp_distance, entry + sl_distance))


def resolve_entry(candles: Iterable[list[Any]], *, signal_time_ms: int,
                  signal_close_price: float, entry_model: str) -> dict[str, Any]:
    normalized = normalize_candles(candles)
    if entry_model not in ENTRY_MODELS:
        raise ValueError(f"Geçersiz entry model: {entry_model}")
    if not isinstance(signal_time_ms, int):
        raise ValueError("signal_time_ms integer olmalıdır.")
    signal_close = _positive(signal_close_price, "signal_close_price")
    eligible = [candle for candle in normalized if int(candle[0]) >= signal_time_ms]
    if entry_model == ENTRY_SIGNAL_CLOSE:
        return {"available": True, "entryModel": entry_model,
                "entryPrice": signal_close, "entryTimeMs": signal_time_ms,
                "entryModelIdealized": True, "candles": eligible}
    if not eligible or int(eligible[0][0]) != signal_time_ms:
        return {"available": False, "entryModel": entry_model,
                "entryPrice": None, "entryTimeMs": None,
                "entryModelIdealized": False, "candles": [],
                "dataUnavailableReason": "NEXT_CANDLE_OPEN_MISSING"}
    first = eligible[0]
    return {"available": True, "entryModel": entry_model,
            "entryPrice": float(first[1]), "entryTimeMs": int(first[0]),
            "entryModelIdealized": False, "candles": eligible,
            "entrySourceCandleOpenTime": int(first[0]),
            "entrySourceCandleCloseTime": int(first[6])}


def _base(direction: str, entry_price: float, entry_time_ms: int,
          take_profit: float, stop_loss: float, max_holding_minutes: int,
          ambiguous_policy: str, time_stop_minutes: int | None) -> dict[str, Any]:
    return {"direction": direction, "entryPrice": float(entry_price),
            "entryTimeMs": int(entry_time_ms),
            "takeProfitPrice": float(take_profit),
            "stopLossPrice": float(stop_loss),
            "maxHoldingMinutes": int(max_holding_minutes),
            "timeStopMinutes": (int(time_stop_minutes)
                                if time_stop_minutes is not None else None),
            "ambiguousPolicy": ambiguous_policy, "rawExitType": None,
            "resolvedExitType": None, "exitType": None, "exitPrice": None,
            "exitTimeMs": None, "holdingMinutes": None, "returnPct": None,
            "isPositive": None, "ambiguousBothHit": False,
            "excludedFromStatistics": False,
            "sourceCandleOpenTime": None, "sourceCandleCloseTime": None,
            "dataUnavailableReason": None,
            "resultBasis": RESULT_BASIS_GROSS, "feesIncluded": False,
            "slippageIncluded": False, "fundingCostIncluded": False}


def _finish(result: dict[str, Any], raw: str, resolved: str | None,
            price: float | None, candle: list[Any] | None,
            holding: float | None, direction: str) -> dict[str, Any]:
    result.update({"rawExitType": raw, "resolvedExitType": resolved,
                   "exitType": resolved or raw,
                   "exitPrice": float(price) if price is not None else None,
                   "exitTimeMs": int(candle[6]) + 1 if candle is not None else None,
                   "holdingMinutes": holding,
                   "sourceCandleOpenTime": int(candle[0]) if candle is not None else None,
                   "sourceCandleCloseTime": int(candle[6]) if candle is not None else None})
    if price is not None and resolved is not None:
        ret = directional_return_pct(result["entryPrice"], price, direction)
        result["returnPct"] = ret
        result["isPositive"] = ret > 0
    return result


def simulate_tp_sl(candles: Iterable[list[Any]], direction: str,
                   entry_price: float, take_profit: float, stop_loss: float,
                   max_holding_minutes: int, ambiguous_policy: str, *,
                   entry_time_ms: int | None = None,
                   time_stop_minutes: int | None = None) -> dict[str, Any]:
    """Process candles chronologically; TP/SL arguments are absolute levels."""
    normalized = normalize_candles(candles)
    direction = _direction(direction)
    ambiguous_policy = _policy(ambiguous_policy)
    entry = _positive(entry_price, "entry_price")
    tp = _positive(take_profit, "take_profit")
    sl = _positive(stop_loss, "stop_loss")
    if isinstance(max_holding_minutes, bool) or not isinstance(max_holding_minutes, int) or max_holding_minutes <= 0:
        raise ValueError("max_holding_minutes pozitif integer olmalıdır.")
    if time_stop_minutes is not None:
        if isinstance(time_stop_minutes, bool) or not isinstance(time_stop_minutes, int) or time_stop_minutes <= 0:
            raise ValueError("time_stop_minutes pozitif integer olmalıdır.")
        if time_stop_minutes > max_holding_minutes:
            raise ValueError("time_stop_minutes max_holding_minutes değerini aşamaz.")
    entry_time_ms = (int(normalized[0][0]) if entry_time_ms is None and normalized
                     else 0 if entry_time_ms is None else entry_time_ms)
    if not isinstance(entry_time_ms, int):
        raise ValueError("entry_time_ms integer olmalıdır.")
    if direction == LONG and not (tp > entry > sl):
        raise ValueError("LONG için take_profit > entry_price > stop_loss olmalıdır.")
    if direction == SHORT and not (tp < entry < sl):
        raise ValueError("SHORT için take_profit < entry_price < stop_loss olmalıdır.")
    result = _base(direction, entry, entry_time_ms, tp, sl,
                   max_holding_minutes, ambiguous_policy, time_stop_minutes)
    eligible = [candle for candle in normalized if int(candle[0]) >= entry_time_ms]
    if not eligible or int(eligible[0][0]) != entry_time_ms:
        result["dataUnavailableReason"] = "ENTRY_CANDLE_MISSING"
        return _finish(result, EXIT_DATA_UNAVAILABLE, EXIT_DATA_UNAVAILABLE,
                       None, None, None, direction)
    for index, candle in enumerate(eligible):
        expected_open_time = entry_time_ms + index * CANDLE_INTERVAL_MS
        if int(candle[0]) != expected_open_time:
            result["dataUnavailableReason"] = "CANDLE_GAP"
            return _finish(result, EXIT_DATA_UNAVAILABLE, EXIT_DATA_UNAVAILABLE,
                           None, candle, None, direction)
        high, low, close = float(candle[2]), float(candle[3]), float(candle[4])
        holding = max(0.0, (int(candle[6]) + 1 - entry_time_ms) / 60_000)
        tp_hit = high >= tp if direction == LONG else low <= tp
        sl_hit = low <= sl if direction == LONG else high >= sl
        if tp_hit and sl_hit:
            result["ambiguousBothHit"] = True
            if ambiguous_policy == AMBIGUOUS_CONSERVATIVE:
                return _finish(result, EXIT_AMBIGUOUS_BOTH_HIT,
                               EXIT_STOP_LOSS, sl, candle, holding, direction)
            if ambiguous_policy == AMBIGUOUS_OPTIMISTIC:
                return _finish(result, EXIT_AMBIGUOUS_BOTH_HIT,
                               EXIT_TAKE_PROFIT, tp, candle, holding, direction)
            result["excludedFromStatistics"] = True
            return _finish(result, EXIT_AMBIGUOUS_BOTH_HIT, None,
                           None, candle, holding, direction)
        if tp_hit:
            return _finish(result, EXIT_TAKE_PROFIT, EXIT_TAKE_PROFIT,
                           tp, candle, holding, direction)
        if sl_hit:
            return _finish(result, EXIT_STOP_LOSS, EXIT_STOP_LOSS,
                           sl, candle, holding, direction)
        if time_stop_minutes is not None and holding >= time_stop_minutes:
            return _finish(result, EXIT_TIME_STOP, EXIT_TIME_STOP,
                           close, candle, holding, direction)
        if holding >= max_holding_minutes:
            return _finish(result, EXIT_MAX_HOLD_REACHED,
                           EXIT_MAX_HOLD_REACHED, close, candle, holding, direction)
    result["dataUnavailableReason"] = "INCOMPLETE_CANDLE_WINDOW"
    return _finish(result, EXIT_DATA_UNAVAILABLE, EXIT_DATA_UNAVAILABLE,
                   None, None, None, direction)
