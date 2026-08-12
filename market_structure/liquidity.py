from __future__ import annotations

from collections.abc import Sequence
from statistics import median

from .config import TimeframeConfig
from .indicators import atr_at_index
from .models import (
    Candle,
    LiquidityEvent,
    LiquidityEventType,
    LiquidityPool,
    LiquidityPoolStatus,
    LiquiditySide,
    Pivot,
    PivotKind,
)


_EVENT_ORDER = {
    LiquidityEventType.TOUCH: 0,
    LiquidityEventType.SWEEP: 1,
    LiquidityEventType.RECLAIM: 2,
    LiquidityEventType.TAKEN: 2,
}


def liquidity_event_sort_key(event: LiquidityEvent) -> tuple[int, int, int, str]:
    return (
        event.available_at_ms,
        event.source_bar_open_time_ms,
        _EVENT_ORDER[event.event_type],
        event.event_id,
    )


def _side_for_pivot(pivot: Pivot) -> LiquiditySide:
    return (
        LiquiditySide.BUY_SIDE
        if pivot.kind is PivotKind.HIGH
        else LiquiditySide.SELL_SIDE
    )


def _pool_id(pivot: Pivot) -> str:
    short = "BSL" if pivot.kind is PivotKind.HIGH else "SSL"
    return f"{pivot.timeframe}:LP:{short}:{pivot.pivot_time_ms}"


def _reference_atr(pool: LiquidityPool, pivot_by_id: dict[str, Pivot]) -> float:
    return float(
        median(
            [pivot_by_id[pivot_id].atr_at_confirmation for pivot_id in pool.source_pivot_ids]
        )
    )


def _mergeable(
    pool: LiquidityPool,
    pivot: Pivot,
    *,
    config: TimeframeConfig,
    pivot_by_id: dict[str, Pivot],
) -> bool:
    if pool.side is not _side_for_pivot(pivot):
        return False
    scale = max(_reference_atr(pool, pivot_by_id), pivot.atr_at_confirmation)
    return abs(pivot.price - pool.center) <= config.merge_distance_atr * scale


def _recompute_geometry(pool: LiquidityPool, *, config: TimeframeConfig, pivot_by_id: dict[str, Pivot]) -> None:
    """Represent the dense source-price cluster without S/R padding.

    S/R zones add an ATR-sized interaction band around their center. Liquidity
    pools instead describe the topology of confirmed swing prices themselves:
    median center plus median absolute deviation. The existing, non-outcome-
    tuned merge radius caps the range, preventing chained pivots from widening
    the entity without bound.
    """

    center = float(median(pool.source_prices))
    deviations = [abs(price - center) for price in pool.source_prices]
    robust_half_width = float(median(deviations)) if deviations else 0.0
    geometry_cap = config.merge_distance_atr * _reference_atr(pool, pivot_by_id)
    half_width = min(robust_half_width, geometry_cap)
    pool.center = center
    pool.low = center - half_width
    pool.high = center + half_width


def _new_pool(pivot: Pivot) -> LiquidityPool:
    return LiquidityPool(
        liquidity_pool_id=_pool_id(pivot),
        timeframe=pivot.timeframe,
        side=_side_for_pivot(pivot),
        low=pivot.price,
        high=pivot.price,
        center=pivot.price,
        source_pivot_ids=[pivot.pivot_id],
        source_prices=[pivot.price],
        first_available_at_ms=pivot.confirmed_at_ms,
        last_updated_at_ms=pivot.confirmed_at_ms,
        status=LiquidityPoolStatus.ACTIVE,
    )


def _add_pivot(
    pools: list[LiquidityPool],
    pivot: Pivot,
    *,
    config: TimeframeConfig,
    pivot_by_id: dict[str, Pivot],
    exclude_taken: bool,
) -> None:
    candidates = [
        pool
        for pool in pools
        if (not exclude_taken or pool.status is not LiquidityPoolStatus.TAKEN)
        and _mergeable(
            pool,
            pivot,
            config=config,
            pivot_by_id=pivot_by_id,
        )
    ]
    if not candidates:
        pools.append(_new_pool(pivot))
        return

    # A later bridge pivot cannot coalesce two historical liquidity regions.
    pool = min(
        candidates,
        key=lambda item: (abs(pivot.price - item.center), item.liquidity_pool_id),
    )
    pool.source_pivot_ids.append(pivot.pivot_id)
    pool.source_prices.append(pivot.price)
    pool.last_updated_at_ms = pivot.confirmed_at_ms
    _recompute_geometry(pool, config=config, pivot_by_id=pivot_by_id)


def _close_relation(candle: Candle, pool: LiquidityPool) -> str:
    if candle.close < pool.low:
        return "BELOW_POOL"
    if candle.close > pool.high:
        return "ABOVE_POOL"
    return "INSIDE_POOL"


def _event(
    pool: LiquidityPool,
    candle: Candle,
    *,
    event_type: LiquidityEventType,
    semantic_type: str,
    price: float,
    atr: float | None,
    wick_extension: float | None,
) -> LiquidityEvent:
    boundary = pool.high if pool.side is LiquiditySide.BUY_SIDE else pool.low
    normalized_atr = atr if atr is not None and atr > 0 else None
    candle_range = candle.high - candle.low
    body = abs(candle.close - candle.open)
    return LiquidityEvent(
        event_id=(
            f"{pool.liquidity_pool_id}:{event_type.value}:"
            f"{candle.open_time_ms}:{candle.close_boundary_ms}"
        ),
        pool_id=pool.liquidity_pool_id,
        event_type=event_type,
        semantic_type=semantic_type,
        available_at_ms=candle.close_boundary_ms,
        source_bar_open_time_ms=candle.open_time_ms,
        source_bar_close_time_ms=candle.close_boundary_ms,
        price=price,
        pool_low=pool.low,
        pool_high=pool.high,
        wick_extension=wick_extension,
        wick_extension_atr=(
            None
            if wick_extension is None or normalized_atr is None
            else wick_extension / normalized_atr
        ),
        wick_extension_pct=(
            None
            if wick_extension is None or boundary <= 0
            else wick_extension / boundary * 100.0
        ),
        close_relation=_close_relation(candle, pool),
        close_distance_from_pool_atr=(
            None
            if normalized_atr is None
            else abs(candle.close - boundary) / normalized_atr
        ),
        candle_range_atr=(
            None if normalized_atr is None else candle_range / normalized_atr
        ),
        body_atr=None if normalized_atr is None else body / normalized_atr,
        body_fraction=0.0 if candle_range <= 0 else body / candle_range,
        direction=pool.side.value,
    )


def _append_touch(pool: LiquidityPool, candle: Candle, atr: float | None) -> None:
    if candle.high < pool.low or candle.low > pool.high:
        return
    pool.touch_count += 1
    pool.last_touch_at_ms = candle.close_boundary_ms
    price = candle.high if pool.side is LiquiditySide.BUY_SIDE else candle.low
    pool.events.append(
        _event(
            pool,
            candle,
            event_type=LiquidityEventType.TOUCH,
            semantic_type=f"{pool.side.value}_TOUCH",
            price=price,
            atr=atr,
            wick_extension=None,
        )
    )


def _process_pool_candle(
    pool: LiquidityPool,
    candle: Candle,
    *,
    atr: float | None,
) -> None:
    if pool.status is LiquidityPoolStatus.TAKEN:
        return

    _append_touch(pool, candle, atr)
    buy_side = pool.side is LiquiditySide.BUY_SIDE
    crossed = candle.high > pool.high if buy_side else candle.low < pool.low
    if not crossed:
        return

    wick_extension = (
        candle.high - pool.high if buy_side else pool.low - candle.low
    )
    accepted = candle.close > pool.high if buy_side else candle.close < pool.low
    if accepted:
        pool.status = LiquidityPoolStatus.TAKEN
        pool.taken_count += 1
        pool.taken_at_ms = candle.close_boundary_ms
        pool.events.append(
            _event(
                pool,
                candle,
                event_type=LiquidityEventType.TAKEN,
                semantic_type=f"{pool.side.value}_LIQUIDITY_TAKEN",
                price=candle.close,
                atr=atr,
                wick_extension=wick_extension,
            )
        )
        return

    pool.status = LiquidityPoolStatus.SWEPT
    pool.sweep_count += 1
    pool.last_sweep_at_ms = candle.close_boundary_ms
    pool.events.append(
        _event(
            pool,
            candle,
            event_type=LiquidityEventType.SWEEP,
            semantic_type=f"{pool.side.value}_SWEEP",
            price=candle.high if buy_side else candle.low,
            atr=atr,
            wick_extension=wick_extension,
        )
    )

    # With closed OHLC bars, a non-accepted boundary excursion has already
    # re-entered the correct side by this close. Keep SWEEP as immutable raw
    # evidence, then append the separate semantic RECLAIM transition.
    pool.status = LiquidityPoolStatus.RECLAIMED
    pool.reclaim_count += 1
    pool.last_reclaim_at_ms = candle.close_boundary_ms
    pool.events.append(
        _event(
            pool,
            candle,
            event_type=LiquidityEventType.RECLAIM,
            semantic_type=f"{pool.side.value}_SWEEP_RECLAIM",
            price=candle.close,
            atr=atr,
            wick_extension=wick_extension,
        )
    )


def detect_liquidity_pools(
    pivots: Sequence[Pivot],
    *,
    timeframe: str,
    config: TimeframeConfig,
) -> list[LiquidityPool]:
    """Build deterministic liquidity pools from already-confirmed pivots.

    This function neither detects swings nor consumes candles. Causality is
    inherited explicitly from ``Pivot.confirmed_at_ms`` and no pool can become
    available before its first source pivot is confirmed.
    """

    eligible = sorted(
        (pivot for pivot in pivots if pivot.timeframe == timeframe),
        key=lambda pivot: (
            pivot.confirmed_at_ms,
            pivot.pivot_time_ms,
            pivot.kind.value,
            pivot.pivot_id,
        ),
    )
    pivot_by_id = {pivot.pivot_id: pivot for pivot in eligible}
    pools: list[LiquidityPool] = []

    for pivot in eligible:
        _add_pivot(
            pools,
            pivot,
            config=config,
            pivot_by_id=pivot_by_id,
            exclude_taken=False,
        )

    return sorted(
        pools,
        key=lambda pool: (
            pool.first_available_at_ms,
            pool.side.value,
            pool.center,
            pool.liquidity_pool_id,
        ),
    )


def replay_liquidity_pools(
    candles: Sequence[Candle],
    pivots: Sequence[Pivot],
    *,
    timeframe: str,
    config: TimeframeConfig,
) -> list[LiquidityPool]:
    """Replay pool discovery and candle interactions in causal close order."""

    eligible = sorted(
        (pivot for pivot in pivots if pivot.timeframe == timeframe),
        key=lambda pivot: (
            pivot.confirmation_index,
            pivot.confirmed_at_ms,
            pivot.pivot_time_ms,
            pivot.kind.value,
            pivot.pivot_id,
        ),
    )
    pivot_by_id = {pivot.pivot_id: pivot for pivot in eligible}
    pivots_by_confirmation: dict[int, list[Pivot]] = {}
    for pivot in eligible:
        pivots_by_confirmation.setdefault(pivot.confirmation_index, []).append(pivot)

    pools: list[LiquidityPool] = []
    for index, current in enumerate(candles):
        atr = atr_at_index(candles, index, config.atr_period)

        # Existing pools were available before this candle opened and therefore
        # observe it with geometry knowable at that time.
        for pool in pools:
            _process_pool_candle(pool, current, atr=atr)

        # Pivots confirmed by this close become available only after all candle
        # interactions above. They cannot be touched/swept by their own
        # confirmation candle.
        for source in pivots_by_confirmation.get(index, []):
            _add_pivot(
                pools,
                source,
                config=config,
                pivot_by_id=pivot_by_id,
                exclude_taken=True,
            )

    return sorted(
        pools,
        key=lambda pool: (
            pool.first_available_at_ms,
            pool.side.value,
            pool.center,
            pool.liquidity_pool_id,
        ),
    )


def active_pools(pools: Sequence[LiquidityPool]) -> list[LiquidityPool]:
    return [pool for pool in pools if pool.status is not LiquidityPoolStatus.TAKEN]


def nearest_pool(
    pools: Sequence[LiquidityPool],
    *,
    side: LiquiditySide,
    reference_price: float | None,
) -> LiquidityPool | None:
    if reference_price is None or reference_price <= 0:
        return None
    eligible = [
        pool
        for pool in pools
        if pool.side is side and pool.status is not LiquidityPoolStatus.TAKEN
    ]
    if not eligible:
        return None
    return min(
        eligible,
        key=lambda pool: (
            pool.distance(reference_price),
            pool.first_available_at_ms,
            pool.liquidity_pool_id,
        ),
    )


def liquidity_events(pools: Sequence[LiquidityPool]) -> list[LiquidityEvent]:
    return sorted(
        (event for pool in pools for event in pool.events),
        key=liquidity_event_sort_key,
    )


def latest_liquidity_event(
    pools: Sequence[LiquidityPool],
    *,
    side: LiquiditySide,
    event_type: LiquidityEventType,
) -> LiquidityEvent | None:
    matching = [
        event
        for event in liquidity_events(pools)
        if event.direction == side.value and event.event_type is event_type
    ]
    return None if not matching else matching[-1]


def buy_side_pools(pools: Sequence[LiquidityPool]) -> list[LiquidityPool]:
    return [pool for pool in pools if pool.side is LiquiditySide.BUY_SIDE]


def sell_side_pools(pools: Sequence[LiquidityPool]) -> list[LiquidityPool]:
    return [pool for pool in pools if pool.side is LiquiditySide.SELL_SIDE]
