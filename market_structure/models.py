from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from math import isfinite
from statistics import mean, median
from typing import Any


class PivotKind(str, Enum):
    HIGH = "HIGH"
    LOW = "LOW"


class LiquiditySide(str, Enum):
    BUY_SIDE = "BUY_SIDE"
    SELL_SIDE = "SELL_SIDE"


class LiquidityPoolStatus(str, Enum):
    ACTIVE = "ACTIVE"
    SWEPT = "SWEPT"
    RECLAIMED = "RECLAIMED"
    TAKEN = "TAKEN"


class LiquidityEventType(str, Enum):
    TOUCH = "TOUCH"
    SWEEP = "SWEEP"
    RECLAIM = "RECLAIM"
    TAKEN = "TAKEN"


class LiquidityCurrentContext(str, Enum):
    BELOW_POOL = "BELOW_POOL"
    ABOVE_POOL = "ABOVE_POOL"
    INSIDE_POOL = "INSIDE_POOL"
    ABOVE_POOL_UNCONFIRMED = "ABOVE_POOL_UNCONFIRMED"
    BELOW_POOL_UNCONFIRMED = "BELOW_POOL_UNCONFIRMED"


class ZoneState(str, Enum):
    ACTIVE_SUPPORT = "ACTIVE_SUPPORT"
    ACTIVE_RESISTANCE = "ACTIVE_RESISTANCE"
    BROKEN_SUPPORT = "BROKEN_SUPPORT"
    BROKEN_RESISTANCE = "BROKEN_RESISTANCE"
    RECLAIMED_SUPPORT = "RECLAIMED_SUPPORT"
    RECLAIMED_RESISTANCE = "RECLAIMED_RESISTANCE"
    FLIPPED_TO_SUPPORT = "FLIPPED_TO_SUPPORT"
    FLIPPED_TO_RESISTANCE = "FLIPPED_TO_RESISTANCE"


class ZoneSemanticClass(str, Enum):
    """Deprecated V1.2 compatibility classification.

    CHOP is intentionally retained as a wire-compatible enum member, but V1.3
    no longer emits it from ``SupportResistanceZone.semantic_class``. Repeated
    role flips are represented by ``DirectionalState.CONTESTED`` instead.
    """

    FRESH = "FRESH"
    VALIDATED = "VALIDATED"
    FLIP = "FLIP"
    CHOP = "CHOP"
    BROKEN = "BROKEN"


class StructuralImportance(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    KEY_LEVEL = "KEY_LEVEL"


class StructuralRelevance(str, Enum):
    """Snapshot-time relevance of a structurally learned level.

    This is intentionally separate from lifetime ``StructuralImportance``.
    No ATR/time-decay threshold is embedded in this enum or its base policy.
    """

    ACTIVE = "ACTIVE"
    CONTEXTUAL = "CONTEXTUAL"
    DORMANT = "DORMANT"


class DirectionalState(str, Enum):
    SUPPORT = "SUPPORT"
    RESISTANCE = "RESISTANCE"
    CONTESTED = "CONTESTED"
    BROKEN = "BROKEN"
    UNRESOLVED = "UNRESOLVED"


class ReactionStatus(str, Enum):
    TOUCH_STARTED = "TOUCH_STARTED"
    REACTION_TRACKING = "REACTION_TRACKING"
    REACTION_CONFIRMED = "REACTION_CONFIRMED"
    REACTION_FAILED = "REACTION_FAILED"


class FVGDirection(str, Enum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"


class FVGStatus(str, Enum):
    """V1.2 lifecycle compatibility values."""

    OPEN = "OPEN"
    PARTIALLY_MITIGATED = "PARTIALLY_MITIGATED"
    FULLY_MITIGATED = "FULLY_MITIGATED"
    INVALIDATED = "INVALIDATED"


class ImbalanceLifecycleStatus(str, Enum):
    OPEN = "OPEN"
    PARTIALLY_MITIGATED = "PARTIALLY_MITIGATED"
    MITIGATED = "MITIGATED"
    INVALIDATED = "INVALIDATED"


class ImbalanceRelevanceStatus(str, Enum):
    RELEVANT = "RELEVANT"
    DORMANT = "DORMANT"


class ImbalanceType(str, Enum):
    ACTIONABLE_FVG = "ACTIONABLE_FVG"
    MICRO_IMBALANCE = "MICRO_IMBALANCE"
    LIQUIDITY_VOID = "LIQUIDITY_VOID"


@dataclass(frozen=True, slots=True)
class Candle:
    open_time_ms: int
    close_time_ms: int
    open: float
    high: float
    low: float
    close: float
    quote_volume: float | None = None
    taker_buy_quote_volume: float | None = None

    def __post_init__(self) -> None:
        if self.open_time_ms < 0 or self.close_time_ms <= self.open_time_ms:
            raise ValueError("Candle zaman aralığı geçersiz.")
        values = (self.open, self.high, self.low, self.close)
        if not all(isfinite(v) and v > 0 for v in values):
            raise ValueError("OHLC değerleri pozitif ve sonlu olmalıdır.")
        if self.high < max(self.open, self.close) or self.low > min(self.open, self.close):
            raise ValueError("OHLC geometrisi geçersiz.")
        if self.high < self.low:
            raise ValueError("Candle high, low değerinden küçük olamaz.")
        for value in (self.quote_volume, self.taker_buy_quote_volume):
            if value is not None and (not isfinite(value) or value < 0):
                raise ValueError("Volume değerleri negatif veya sonsuz olamaz.")
        if (
            self.quote_volume is not None
            and self.taker_buy_quote_volume is not None
            and self.taker_buy_quote_volume > self.quote_volume + 1e-12
        ):
            raise ValueError("Taker buy quote volume toplam quote volume değerini aşamaz.")

    @property
    def close_boundary_ms(self) -> int:
        """Exclusive bar-close boundary / first knowable millisecond."""

        return self.close_time_ms + 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class Pivot:
    pivot_id: str
    timeframe: str
    kind: PivotKind
    price: float
    pivot_index: int
    pivot_time_ms: int
    confirmed_at_ms: int
    confirmation_index: int
    atr_at_confirmation: float
    confirmation_bar_open_time_ms: int | None = None
    confirmation_bar_close_time_ms: int | None = None
    previous_20_high: float | None = None
    previous_20_low: float | None = None
    range_percentile_20: float | None = None
    volume_percentile_20: float | None = None
    is_previous_20_extreme: bool | None = None
    distance_beyond_previous_extreme_atr: float | None = None

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["kind"] = self.kind.value
        # Explicit timestamp semantics: source bar is the confirmation bar,
        # sourceBarCloseTimeMs is the exclusive close boundary.
        result["sourceBarOpenTimeMs"] = self.confirmation_bar_open_time_ms
        result["sourceBarCloseTimeMs"] = self.confirmation_bar_close_time_ms
        result["confirmedAtMs"] = self.confirmed_at_ms
        result["sourceBarOpenTime"] = self.confirmation_bar_open_time_ms
        result["sourceBarCloseTime"] = self.confirmation_bar_close_time_ms
        result["confirmedAt"] = self.confirmed_at_ms
        result["previous20High"] = self.previous_20_high
        result["previous20Low"] = self.previous_20_low
        result["pivotRangePercentile20"] = self.range_percentile_20
        result["pivotVolumePercentile20"] = self.volume_percentile_20
        result["pivotIsPrevious20Extreme"] = self.is_previous_20_extreme
        result["pivotDistanceBeyondPreviousExtremeAtr"] = (
            self.distance_beyond_previous_extreme_atr
        )
        return result


@dataclass(frozen=True, slots=True)
class LiquidityEvent:
    """Immutable candle evidence plus its topology-derived interpretation."""

    event_id: str
    pool_id: str
    event_type: LiquidityEventType
    semantic_type: str
    available_at_ms: int
    source_bar_open_time_ms: int
    source_bar_close_time_ms: int
    price: float
    pool_low: float
    pool_high: float
    wick_extension: float | None
    wick_extension_atr: float | None
    wick_extension_pct: float | None
    close_relation: str
    close_distance_from_pool_atr: float | None
    candle_range_atr: float | None
    body_atr: float | None
    body_fraction: float | None
    direction: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "eventId": self.event_id,
            "poolId": self.pool_id,
            "eventType": self.event_type.value,
            "semanticType": self.semantic_type,
            "availableAtMs": self.available_at_ms,
            "sourceBarOpenTimeMs": self.source_bar_open_time_ms,
            "sourceBarCloseTimeMs": self.source_bar_close_time_ms,
            "price": self.price,
            "poolLow": self.pool_low,
            "poolHigh": self.pool_high,
            "wickExtension": self.wick_extension,
            "wickExtensionAtr": self.wick_extension_atr,
            "wickExtensionPct": self.wick_extension_pct,
            "closeRelation": self.close_relation,
            "closeDistanceFromPoolAtr": self.close_distance_from_pool_atr,
            "candleRangeAtr": self.candle_range_atr,
            "bodyAtr": self.body_atr,
            "bodyFraction": self.body_fraction,
            "direction": self.direction,
        }


@dataclass(slots=True)
class LiquidityPool:
    """A confirmed-pivot liquidity cluster, independent from an S/R zone.

    Stage 1 initializes every pool as ACTIVE.  The remaining lifecycle states
    are part of the domain contract now, but transitions and events belong to
    the later sweep/reclaim stage.
    """

    liquidity_pool_id: str
    timeframe: str
    side: LiquiditySide
    low: float
    high: float
    center: float
    source_pivot_ids: list[str]
    source_prices: list[float]
    first_available_at_ms: int
    last_updated_at_ms: int
    status: LiquidityPoolStatus
    touch_count: int = 0
    sweep_count: int = 0
    reclaim_count: int = 0
    taken_count: int = 0
    last_touch_at_ms: int | None = None
    last_sweep_at_ms: int | None = None
    last_reclaim_at_ms: int | None = None
    taken_at_ms: int | None = None
    events: list[LiquidityEvent] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.liquidity_pool_id:
            raise ValueError("Liquidity pool ID boş olamaz.")
        if not self.timeframe:
            raise ValueError("Liquidity pool timeframe boş olamaz.")
        if not all(isfinite(value) and value > 0 for value in (self.low, self.high, self.center)):
            raise ValueError("Liquidity pool geometrisi pozitif ve sonlu olmalıdır.")
        if self.low > self.center or self.center > self.high:
            raise ValueError("Liquidity pool low/center/high geometrisi geçersiz.")
        if not self.source_pivot_ids or len(self.source_pivot_ids) != len(self.source_prices):
            raise ValueError("Liquidity pool kaynak pivot/price sözleşmesi geçersiz.")
        if self.first_available_at_ms <= 0 or self.last_updated_at_ms < self.first_available_at_ms:
            raise ValueError("Liquidity pool availability zamanları geçersiz.")

    def price_relation(self, reference_price: float | None) -> str | None:
        if reference_price is None or reference_price <= 0:
            return None
        if reference_price < self.low:
            return "BELOW_POOL"
        if reference_price > self.high:
            return "ABOVE_POOL"
        return "INSIDE_POOL"

    def current_context(
        self,
        reference_price: float | None,
    ) -> LiquidityCurrentContext | None:
        relation = self.price_relation(reference_price)
        if relation is None:
            return None
        if relation == "INSIDE_POOL":
            return LiquidityCurrentContext.INSIDE_POOL
        if self.side is LiquiditySide.BUY_SIDE:
            return (
                LiquidityCurrentContext.ABOVE_POOL_UNCONFIRMED
                if relation == "ABOVE_POOL" and self.status is not LiquidityPoolStatus.TAKEN
                else LiquidityCurrentContext.BELOW_POOL
                if relation == "BELOW_POOL"
                else LiquidityCurrentContext.ABOVE_POOL
            )
        return (
            LiquidityCurrentContext.BELOW_POOL_UNCONFIRMED
            if relation == "BELOW_POOL" and self.status is not LiquidityPoolStatus.TAKEN
            else LiquidityCurrentContext.ABOVE_POOL
            if relation == "ABOVE_POOL"
            else LiquidityCurrentContext.BELOW_POOL
        )

    def distance(self, reference_price: float | None) -> float | None:
        if reference_price is None or reference_price <= 0:
            return None
        if reference_price < self.low:
            return self.low - reference_price
        if reference_price > self.high:
            return reference_price - self.high
        return 0.0

    def to_dict(
        self,
        *,
        reference_price: float | None = None,
        reference_atr: float | None = None,
    ) -> dict[str, Any]:
        distance = self.distance(reference_price)
        distance_pct = (
            None
            if distance is None or reference_price is None or reference_price <= 0
            else distance / reference_price * 100.0
        )
        distance_atr = (
            None
            if distance is None or reference_atr is None or reference_atr <= 0
            else distance / reference_atr
        )
        context = self.current_context(reference_price)
        return {
            "liquidityPoolId": self.liquidity_pool_id,
            "timeframe": self.timeframe,
            "side": self.side.value,
            "low": self.low,
            "high": self.high,
            "center": self.center,
            "sourcePivotIds": list(self.source_pivot_ids),
            "sourcePrices": list(self.source_prices),
            "sourcePivotCount": len(self.source_pivot_ids),
            "firstAvailableAtMs": self.first_available_at_ms,
            "lastUpdatedAtMs": self.last_updated_at_ms,
            "status": self.status.value,
            "touchCount": self.touch_count,
            "sweepCount": self.sweep_count,
            "reclaimCount": self.reclaim_count,
            "takenCount": self.taken_count,
            "lastTouchAtMs": self.last_touch_at_ms,
            "lastSweepAtMs": self.last_sweep_at_ms,
            "lastReclaimAtMs": self.last_reclaim_at_ms,
            "takenAtMs": self.taken_at_ms,
            "priceRelation": self.price_relation(reference_price),
            "currentContext": None if context is None else context.value,
            "distancePct": distance_pct,
            "distanceAtr": distance_atr,
            "events": [event.to_dict() for event in self.events],
        }


@dataclass(slots=True)
class StructuralEvent:
    event: str
    source_bar_open_time_ms: int
    source_bar_close_time_ms: int
    confirmed_at_ms: int
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event": self.event,
            "sourceBarOpenTimeMs": self.source_bar_open_time_ms,
            "sourceBarCloseTimeMs": self.source_bar_close_time_ms,
            "confirmedAtMs": self.confirmed_at_ms,
            # Exact semantic aliases requested by V1.3. Values remain epoch ms.
            "sourceBarOpenTime": self.source_bar_open_time_ms,
            "sourceBarCloseTime": self.source_bar_close_time_ms,
            "confirmedAt": self.confirmed_at_ms,
            **self.metadata,
        }


@dataclass(slots=True)
class ReactionRecord:
    role: str
    status: ReactionStatus
    touch_at_ms: int
    touch_source_bar_open_time_ms: int
    touch_source_bar_close_time_ms: int
    atr_at_touch: float
    zone_low_at_touch: float
    zone_high_at_touch: float
    touch_low: float
    touch_high: float
    reaction_anchor_price: float | None = None
    reaction_extreme: float | None = None
    reaction_atr: float | None = None
    reaction_pct: float | None = None
    resolved_at_ms: int | None = None
    resolution_source_bar_open_time_ms: int | None = None
    resolution_source_bar_close_time_ms: int | None = None
    status_history: list[ReactionStatus] = field(default_factory=list)
    reaction_observations: list[dict[str, float | int]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.status_history:
            self.status_history.append(self.status)

    def transition(self, status: ReactionStatus) -> None:
        self.status = status
        if not self.status_history or self.status_history[-1] is not status:
            self.status_history.append(status)

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "status": self.status.value,
            "lifecycleHistory": [status.value for status in self.status_history],
            "touchAtMs": self.touch_at_ms,
            "touchAt": self.touch_at_ms,
            "touchSourceBarOpenTimeMs": self.touch_source_bar_open_time_ms,
            "touchSourceBarCloseTimeMs": self.touch_source_bar_close_time_ms,
            "atrAtTouch": self.atr_at_touch,
            "zoneLowAtTouch": self.zone_low_at_touch,
            "zoneHighAtTouch": self.zone_high_at_touch,
            "touchLow": self.touch_low,
            "touchHigh": self.touch_high,
            "reactionAnchorPrice": self.reaction_anchor_price,
            "reactionExtreme": self.reaction_extreme,
            "reactionAtr": self.reaction_atr,
            "reactionPct": self.reaction_pct,
            "excursionAtr": self.reaction_atr,
            "excursionPct": self.reaction_pct,
            "resolvedAtMs": self.resolved_at_ms,
            "resolvedAt": self.resolved_at_ms,
            "resolutionSourceBarOpenTimeMs": self.resolution_source_bar_open_time_ms,
            "resolutionSourceBarCloseTimeMs": self.resolution_source_bar_close_time_ms,
            "reactionObservations": [dict(item) for item in self.reaction_observations],
        }


@dataclass(slots=True)
class SupportResistanceZone:
    zone_id: str
    timeframe: str
    origin_kind: PivotKind
    state: ZoneState
    low: float
    high: float
    center: float
    first_confirmed_at_ms: int
    last_updated_at_ms: int
    first_confirmation_index: int
    last_updated_index: int
    pivot_ids: list[str] = field(default_factory=list)
    pivot_prices: list[float] = field(default_factory=list)
    pivot_atrs: list[float] = field(default_factory=list)
    pivot_kinds: list[PivotKind] = field(default_factory=list)
    pivot_is_previous_20_extremes: list[bool | None] = field(default_factory=list)
    reference_atr: float = 0.0

    # Immutable formation context from the first source pivot.
    previous_20_high: float | None = None
    previous_20_low: float | None = None
    pivot_range_percentile_20: float | None = None
    pivot_volume_percentile_20: float | None = None
    pivot_is_previous_20_extreme: bool | None = None
    pivot_distance_beyond_previous_extreme_atr: float | None = None

    # Causal validation restricted to the first 20 bars after confirmation.
    touch_episode_count_20: int = 0
    wick_rejection_count_20: int = 0
    close_rejection_count_20: int = 0
    reaction_count_20: int = 0
    max_reaction_atr_20: float = 0.0
    break_count_20: int = 0
    reclaim_count_20: int = 0
    role_flip_count_20: int = 0
    validated_at_ms: int | None = None
    validation_class: str = "RAW"

    # Immutable discovery geometry (initialized from the first source pivot).
    origin_low: float | None = None
    origin_high: float | None = None

    # Causally learned geometry from CONFIRMED reaction touch regions only.
    validated_low: float | None = None
    validated_high: float | None = None

    touch_count: int = 0
    wick_rejection_count: int = 0
    close_rejection_count: int = 0

    # V1.3: reaction_count is ALL resolved reactions; successful count is
    # separated explicitly. This removes the old pending/success conflation.
    reaction_count: int = 0
    successful_reaction_count: int = 0

    break_count: int = 0
    reclaim_count: int = 0
    role_flip_count: int = 0
    last_touch_index: int | None = None
    last_touch_time_ms: int | None = None
    last_break_time_ms: int | None = None
    last_reclaim_time_ms: int | None = None
    last_interaction_at_ms: int | None = None
    max_reaction_atr: float = 0.0
    reaction_history: list[ReactionRecord] = field(default_factory=list)
    structural_events: list[StructuralEvent] = field(default_factory=list)

    # V1.3.2: current directional semantics are an explicit state-machine
    # state. Historical counters (roleFlipCount, breakCount, ...) are evidence
    # only and never compute/lock the current role.
    directional_state: DirectionalState | None = None
    directional_state_since_ms: int | None = None
    directional_state_history: list[dict[str, Any]] = field(default_factory=list)
    last_role_flip_time_ms: int | None = None
    last_directional_validation_at_ms: int | None = None

    # Internal episode state. Legacy fields remain so integrations/tests that
    # inspect them do not fail abruptly during the V1.3 compatibility window.
    _reaction_role: str | None = None
    _reaction_atr: float | None = None
    _reaction_extreme: float | None = None
    _last_break_index: int | None = None
    _touch_role: str | None = None
    _touch_wick_rejected: bool = False
    _touch_close_rejected: bool = False
    _touch_rejection_event_recorded: bool = False
    _current_reaction: ReactionRecord | None = None

    def __post_init__(self) -> None:
        if self.origin_low is None:
            self.origin_low = self.low
        if self.origin_high is None:
            self.origin_high = self.high
        if self.last_interaction_at_ms is None:
            self.last_interaction_at_ms = self.first_confirmed_at_ms

        # Bootstrap the explicit directional state from the zone's discovery
        # role only once. From this point onward it changes only through
        # transition_directional_state(); lifetime counters cannot override it.
        if self.directional_state is None:
            if self.active_role == "SUPPORT":
                self.directional_state = DirectionalState.SUPPORT
            elif self.active_role == "RESISTANCE":
                self.directional_state = DirectionalState.RESISTANCE
            else:
                self.directional_state = DirectionalState.UNRESOLVED
        if self.directional_state_since_ms is None:
            self.directional_state_since_ms = self.first_confirmed_at_ms
        if not self.directional_state_history:
            self.directional_state_history.append(
                {
                    "state": self.directional_state.value,
                    "atMs": self.directional_state_since_ms,
                    "reason": "ZONE_INITIALIZED",
                }
            )

    @property
    def active_role(self) -> str | None:
        """Deprecated legacy role derived from the old ZoneState machine."""

        if self.state in {
            ZoneState.ACTIVE_SUPPORT,
            ZoneState.RECLAIMED_SUPPORT,
            ZoneState.FLIPPED_TO_SUPPORT,
        }:
            return "SUPPORT"
        if self.state in {
            ZoneState.ACTIVE_RESISTANCE,
            ZoneState.RECLAIMED_RESISTANCE,
            ZoneState.FLIPPED_TO_RESISTANCE,
        }:
            return "RESISTANCE"
        return None

    def transition_directional_state(
        self,
        state: DirectionalState,
        *,
        at_ms: int,
        reason: str,
    ) -> None:
        """Advance current directional semantics without consulting counters."""

        if self.directional_state is state:
            return
        self.directional_state = state
        self.directional_state_since_ms = at_ms
        self.directional_state_history.append(
            {"state": state.value, "atMs": at_ms, "reason": reason}
        )

    @property
    def confirmed_reaction_records(self) -> list[ReactionRecord]:
        """Terminal successful reaction episodes in causal order.

        One record represents one complete touch -> reaction lifecycle.  This
        matters for structural evidence: wick rejection, close rejection and
        the resulting reaction from the *same* visit are correlated observations
        and must not be counted as independent KEY_LEVEL evidence.
        """

        return sorted(
            (
                record
                for record in self.reaction_history
                if record.status is ReactionStatus.REACTION_CONFIRMED
            ),
            key=lambda record: (record.touch_at_ms, record.resolved_at_ms or record.touch_at_ms),
        )

    @property
    def confirmed_reaction_roles(self) -> set[str]:
        return {record.role for record in self.confirmed_reaction_records}

    @property
    def reaction_anchor_prices(self) -> list[float]:
        return [
            float(record.reaction_anchor_price)
            for record in self.confirmed_reaction_records
            if record.reaction_anchor_price is not None
        ]

    @property
    def successful_reactions_since_last_flip(self) -> int:
        if self.last_role_flip_time_ms is None:
            return self.successful_reaction_count
        return sum(
            1
            for record in self.confirmed_reaction_records
            if record.resolved_at_ms is not None
            and record.resolved_at_ms > self.last_role_flip_time_ms
        )

    @property
    def confirmed_reaction_episode_count(self) -> int:
        """Number of distinct, completed successful revisit episodes."""

        return len(self.confirmed_reaction_records)

    @property
    def temporal_revalidation(self) -> bool:
        """Whether the level was successfully revalidated on a later visit.

        No arbitrary ATR/hour threshold is introduced here.  A second
        ReactionRecord can exist only after the first lifecycle resolved and
        price revisited the zone, so two distinct confirmed touch timestamps are
        already causally separate validation episodes.  This prevents several
        observations from one touch from masquerading as temporal persistence.
        """

        touch_times = {record.touch_at_ms for record in self.confirmed_reaction_records}
        return len(touch_times) >= 2

    @property
    def confirmed_reaction_span_ms(self) -> int | None:
        records = self.confirmed_reaction_records
        if len(records) < 2:
            return None
        return max(0, records[-1].touch_at_ms - records[0].touch_at_ms)

    @property
    def confirmed_reaction_role_counts(self) -> dict[str, int]:
        """Distinct confirmed lifecycle episodes grouped by validated role."""

        counts = {"SUPPORT": 0, "RESISTANCE": 0}
        seen: set[tuple[str, int]] = set()
        for record in self.confirmed_reaction_records:
            key = (record.role, record.touch_at_ms)
            if key in seen:
                continue
            seen.add(key)
            if record.role in counts:
                counts[record.role] += 1
        return counts

    @property
    def same_role_revalidation_roles(self) -> list[str]:
        """Roles independently confirmed on at least two separate visits.

        This is deliberately stronger than generic reaction persistence.  A
        SUPPORT + RESISTANCE pair proves cross-role validation but does *not*
        also count as same-role revalidation.
        """

        return sorted(
            role for role, count in self.confirmed_reaction_role_counts.items() if count >= 2
        )

    @property
    def structural_evidence(self) -> dict[str, Any]:
        """Raw evidence plus logically independent KEY_LEVEL families.

        V1.3.4 fixes the dependency in the prior V1 model where
        ``polarityValidation`` practically implied ``reactionPersistence``.
        KEY qualification now requires three evidence families that are not
        logical consequences of each other:

        * sameRoleRevalidation: one role confirmed on >=2 separate visits;
        * pivotConfluence: more than one independent pivot source;
        * crossRoleValidation: confirmed reactions in SUPPORT and RESISTANCE.

        Therefore two reactions (one per role) plus several pivots are HIGH,
        not KEY.  A third reaction that revalidates either role is required.
        No new ATR, bar-count, or wall-clock calibration threshold is added.
        """

        confirmed_episode_count = self.confirmed_reaction_episode_count
        role_counts = self.confirmed_reaction_role_counts
        same_role_roles = self.same_role_revalidation_roles
        pivot_clustering = self.pivot_source_count >= 2
        reaction_evidence = self.successful_reaction_count >= 1
        repeated_meaningful_rejection = self.successful_reaction_count >= 3
        multi_role_reaction = len(self.confirmed_reaction_roles) >= 2
        transition_evidence = (
            self.break_count > 0 or self.reclaim_count > 0 or self.role_flip_count > 0
        )
        rejection_diversity = self.wick_rejection_count > 0 and self.close_rejection_count > 0

        # Independent KEY families. Generic temporal revalidation remains a
        # useful raw feature, but is no longer a qualification family because
        # cross-role validation can itself create two reaction episodes.
        same_role_revalidation_family = bool(same_role_roles)
        pivot_confluence_family = pivot_clustering
        cross_role_validation_family = multi_role_reaction

        family_flags = {
            "sameRoleRevalidation": same_role_revalidation_family,
            "pivotConfluence": pivot_confluence_family,
            "crossRoleValidation": cross_role_validation_family,
        }
        independent_family_count = sum(bool(value) for value in family_flags.values())

        dimensions = {
            "reactionEvidence": reaction_evidence,
            "pivotClustering": pivot_clustering,
            "multiRoleReaction": multi_role_reaction,
            "repeatedMeaningfulRejection": repeated_meaningful_rejection,
            "transitionEvidence": transition_evidence,
        }
        return {
            **dimensions,
            "evidenceDimensionCount": sum(bool(value) for value in dimensions.values()),
            "confirmedReactionRoles": sorted(self.confirmed_reaction_roles),
            "confirmedReactionRoleCounts": dict(role_counts),
            "sameRoleRevalidationRoles": same_role_roles,
            "successfulReactionsSinceLastFlip": self.successful_reactions_since_last_flip,
            "confirmedReactionEpisodeCount": confirmed_episode_count,
            "confirmedReactionSpanMs": self.confirmed_reaction_span_ms,
            # Raw/research feature retained, but intentionally not a KEY family.
            "temporalRevalidation": self.temporal_revalidation,
            "rejectionDiversity": rejection_diversity,
            "evidenceFamilies": {
                "sameRoleRevalidation": {
                    "qualified": same_role_revalidation_family,
                    "qualifiedRoles": same_role_roles,
                    "confirmedReactionRoleCounts": dict(role_counts),
                    "confirmedEpisodeCount": confirmed_episode_count,
                },
                "pivotConfluence": {
                    "qualified": pivot_confluence_family,
                    "pivotSourceCount": self.pivot_source_count,
                },
                "crossRoleValidation": {
                    "qualified": cross_role_validation_family,
                    "confirmedReactionRoles": sorted(self.confirmed_reaction_roles),
                    "transitionEvidence": transition_evidence,
                    "roleFlipCount": self.role_flip_count,
                },
            },
            "independentEvidenceFamilyCount": independent_family_count,
            "evidenceIndependenceBasis": (
                "SAME_ROLE_REVISIT_PLUS_PIVOT_CONFLUENCE_PLUS_CROSS_ROLE_VALIDATION"
            ),
            "keyQualification": {
                "qualified": independent_family_count == 3,
                "requiredFamilies": [
                    "sameRoleRevalidation",
                    "pivotConfluence",
                    "crossRoleValidation",
                ],
                "model": "INDEPENDENT_EVIDENCE_FAMILIES_V2",
            },
        }

    @property
    def structural_importance(self) -> StructuralImportance:
        """Evidence-family tiering; KEY_LEVEL is intentionally exceptional."""

        evidence = self.structural_evidence
        family_count = int(evidence["independentEvidenceFamilyCount"])

        # KEY is not a score threshold.  All three independent families must be
        # present, preventing one busy touch/transition cluster from promoting a
        # level merely because many correlated counters moved together.
        if evidence["keyQualification"]["qualified"]:
            return StructuralImportance.KEY_LEVEL

        # HIGH can represent strong but incomplete evidence.  Repeated reactions
        # remain useful, but they are not allowed to impersonate multiple
        # independent families for KEY qualification.
        if (
            family_count >= 2
            or evidence["repeatedMeaningfulRejection"]
            or evidence["multiRoleReaction"]
        ):
            return StructuralImportance.HIGH

        if (
            family_count >= 1
            or evidence["reactionEvidence"]
            or evidence["transitionEvidence"]
            or self.touch_count > 0
            or self.wick_rejection_count > 0
            or self.close_rejection_count > 0
        ):
            return StructuralImportance.MEDIUM
        return StructuralImportance.LOW

    @property
    def semantic_class(self) -> ZoneSemanticClass:
        """Deprecated V1.2 compatibility view.

        CHOP is intentionally no longer emitted. Consumers should migrate to
        ``structuralImportance`` + ``directionalState``.
        """

        if self.active_role is None:
            return ZoneSemanticClass.BROKEN
        if self.role_flip_count > 0:
            return ZoneSemanticClass.FLIP
        if (
            self.successful_reaction_count > 0
            or self.close_rejection_count > 0
            or self.wick_rejection_count > 0
        ):
            return ZoneSemanticClass.VALIDATED
        return ZoneSemanticClass.FRESH

    @property
    def directionally_relevant(self) -> bool:
        """Deprecated V1.2 alias for "has an unambiguous directional role"."""

        return self.directional_state in {
            DirectionalState.SUPPORT,
            DirectionalState.RESISTANCE,
        }

    @property
    def pivot_source_count(self) -> int:
        return len(self.pivot_ids)

    @property
    def pending_reaction_count(self) -> int:
        return 1 if self._current_reaction is not None else 0

    @property
    def reaction_atr_values(self) -> list[float]:
        return [
            float(item.reaction_atr)
            for item in self.reaction_history
            if item.reaction_atr is not None
        ]

    @property
    def reaction_atr_mean(self) -> float | None:
        values = self.reaction_atr_values
        return None if not values else float(mean(values))

    @property
    def reaction_atr_median(self) -> float | None:
        values = self.reaction_atr_values
        return None if not values else float(median(values))

    @property
    def current_reaction(self) -> ReactionRecord | None:
        return self._current_reaction

    def price_relation(self, reference_price: float | None) -> str | None:
        if reference_price is None or reference_price <= 0:
            return None
        if reference_price < self.low:
            return "BELOW"
        if reference_price > self.high:
            return "ABOVE"
        return "INSIDE"

    def current_price_context(self, reference_price: float | None) -> str | None:
        """V1.3 semantic price context based on the current state machine."""

        relation = self.price_relation(reference_price)
        if relation is None:
            return None
        if self.directional_state is DirectionalState.RESISTANCE and relation == "ABOVE":
            return "CROSSED_ABOVE_UNCONFIRMED"
        if self.directional_state is DirectionalState.SUPPORT and relation == "BELOW":
            return "CROSSED_BELOW_UNCONFIRMED"
        if relation == "INSIDE":
            return "INSIDE_ZONE"
        if self.directional_state in {DirectionalState.CONTESTED, DirectionalState.UNRESOLVED, DirectionalState.BROKEN}:
            return "NO_DIRECTIONAL_BIAS"
        return "ROLE_INTACT"

    def legacy_current_price_context(self, reference_price: float | None) -> str | None:
        relation = self.price_relation(reference_price)
        if relation is None:
            return None
        if self.active_role == "RESISTANCE" and relation == "ABOVE":
            return "CROSSED_ABOVE_UNCONFIRMED"
        if self.active_role == "SUPPORT" and relation == "BELOW":
            return "CROSSED_BELOW_UNCONFIRMED"
        if relation == "INSIDE":
            return "INSIDE_ZONE"
        if self.active_role is None:
            return "NO_ACTIVE_ROLE"
        return "ROLE_INTACT"

    def to_dict(
        self,
        *,
        current_index: int | None = None,
        reference_price: float | None = None,
        reference_atr: float | None = None,
        structural_relevance: StructuralRelevance | None = None,
    ) -> dict[str, Any]:
        age_bars = None if current_index is None else max(0, current_index - self.first_confirmation_index)
        last_touch_bars_ago = None
        if current_index is not None and self.last_touch_index is not None:
            last_touch_bars_ago = max(0, current_index - self.last_touch_index)
        distance_pct = distance_atr = None
        if reference_price and reference_price > 0:
            if reference_price < self.low:
                distance = self.low - reference_price
            elif reference_price > self.high:
                distance = reference_price - self.high
            else:
                distance = 0.0
            distance_pct = distance / reference_price * 100
            if reference_atr and reference_atr > 0:
                distance_atr = distance / reference_atr

        if structural_relevance is None:
            # Standalone serialization has no cross-zone topology. It can still
            # identify an active interaction; contextual relevance is assigned
            # by the engine where nearest directional zones are known.
            context = self.current_price_context(reference_price)
            if self.current_reaction is not None or context in {
                "INSIDE_ZONE",
                "CROSSED_ABOVE_UNCONFIRMED",
                "CROSSED_BELOW_UNCONFIRMED",
            }:
                structural_relevance = StructuralRelevance.ACTIVE
            else:
                structural_relevance = StructuralRelevance.DORMANT

        return {
            "zoneId": self.zone_id,
            "timeframe": self.timeframe,
            "originKind": self.origin_kind.value,
            "sourcePivotKinds": [kind.value for kind in self.pivot_kinds],
            "state": self.state.value,
            "activeRole": self.active_role,
            # V1.3 semantic split.
            "structuralImportance": self.structural_importance.value,
            "structuralRelevance": structural_relevance.value,
            "structuralRelevanceModel": "SNAPSHOT_TOPOLOGICAL_RELEVANCE_V1",
            "directionalState": self.directional_state.value,
            "directionalStateSinceMs": self.directional_state_since_ms,
            "directionalStateHistory": list(self.directional_state_history),
            "structuralEvidence": self.structural_evidence,
            "structuralImportanceModel": "INDEPENDENT_EVIDENCE_FAMILIES_V2",
            # Deprecated V1.2 compatibility fields.
            "semanticClass": self.semantic_class.value,
            "directionallyRelevant": self.directionally_relevant,
            "priceRelation": self.price_relation(reference_price),
            "currentPriceContext": self.current_price_context(reference_price),
            "legacyCurrentPriceContext": self.legacy_current_price_context(reference_price),
            # Legacy/current pivot-derived geometry.
            "low": self.low,
            "high": self.high,
            "center": self.center,
            # Immutable discovery geometry.
            "originLow": self.origin_low,
            "originHigh": self.origin_high,
            "originZone": {"low": self.origin_low, "high": self.origin_high},
            # Reaction-validated geometry, learned causally.
            "validatedLow": self.validated_low,
            "validatedHigh": self.validated_high,
            "validatedReactionZone": (
                None
                if self.validated_low is None or self.validated_high is None
                else {"low": self.validated_low, "high": self.validated_high}
            ),
            "firstConfirmedAtMs": self.first_confirmed_at_ms,
            "firstSeenAtMs": self.first_confirmed_at_ms,
            "firstSeenAt": self.first_confirmed_at_ms,
            "lastUpdatedAtMs": self.last_updated_at_ms,
            "lastInteractionAtMs": self.last_interaction_at_ms,
            "lastInteractionAt": self.last_interaction_at_ms,
            "pivotIds": list(self.pivot_ids),
            "pivotCount": len(self.pivot_ids),
            "pivotSourceCount": self.pivot_source_count,
            "pivotAtrs": list(self.pivot_atrs),
            "referenceAtr": self.reference_atr,
            "previous20High": self.previous_20_high,
            "previous20Low": self.previous_20_low,
            "pivotRangePercentile20": self.pivot_range_percentile_20,
            "pivotVolumePercentile20": self.pivot_volume_percentile_20,
            "pivotIsPrevious20Extreme": self.pivot_is_previous_20_extreme,
            "pivotDistanceBeyondPreviousExtremeAtr": (
                self.pivot_distance_beyond_previous_extreme_atr
            ),
            "zoneMergedPivotCount": len(self.pivot_ids),
            "zoneMergedExtremePivotCount": sum(
                value is True for value in self.pivot_is_previous_20_extremes
            ),
            "zoneMergedExtremeRatio": (
                None
                if not any(value is not None for value in self.pivot_is_previous_20_extremes)
                else sum(value is True for value in self.pivot_is_previous_20_extremes)
                / sum(value is not None for value in self.pivot_is_previous_20_extremes)
            ),
            "touchEpisodeCount20": self.touch_episode_count_20,
            "wickRejectionCount20": self.wick_rejection_count_20,
            "closeRejectionCount20": self.close_rejection_count_20,
            "reactionCount20": self.reaction_count_20,
            "maxReactionAtr20": self.max_reaction_atr_20,
            "breakCount20": self.break_count_20,
            "reclaimCount20": self.reclaim_count_20,
            "roleFlipCount20": self.role_flip_count_20,
            "validatedAtMs": self.validated_at_ms,
            "validationClass": self.validation_class,
            # Raw quality features.
            "touchCount": self.touch_count,
            "wickRejectionCount": self.wick_rejection_count,
            "closeRejectionCount": self.close_rejection_count,
            "reactionCount": self.reaction_count,
            "successfulReactionCount": self.successful_reaction_count,
            "pendingReactionCount": self.pending_reaction_count,
            "reactionAtrMax": self.max_reaction_atr,
            "reactionAtrMean": self.reaction_atr_mean,
            "reactionAtrMedian": self.reaction_atr_median,
            "reactionHistory": [item.to_dict() for item in self.reaction_history],
            "reactionAnchors": [
                {
                    "touchAtMs": item.touch_at_ms,
                    "resolvedAtMs": item.resolved_at_ms,
                    "role": item.role,
                    "anchorPrice": item.reaction_anchor_price,
                }
                for item in self.reaction_history
                if item.status is ReactionStatus.REACTION_CONFIRMED
                and item.reaction_anchor_price is not None
            ],
            "currentReaction": None if self._current_reaction is None else self._current_reaction.to_dict(),
            "breakCount": self.break_count,
            "reclaimCount": self.reclaim_count,
            "roleFlipCount": self.role_flip_count,
            "lastRoleFlipTimeMs": self.last_role_flip_time_ms,
            "lastDirectionalValidationAtMs": self.last_directional_validation_at_ms,
            "successfulReactionsSinceLastFlip": self.successful_reactions_since_last_flip,
            "transitionCount": self.break_count + self.reclaim_count + self.role_flip_count,
            "ageBars": age_bars,
            "lastTouchBarsAgo": last_touch_bars_ago,
            "lastTouchTimeMs": self.last_touch_time_ms,
            "lastBreakTimeMs": self.last_break_time_ms,
            "lastReclaimTimeMs": self.last_reclaim_time_ms,
            # V1.2 alias.
            "maxReactionAtr": self.max_reaction_atr,
            "distancePct": distance_pct,
            "distanceAtr": distance_atr,
            "structuralEvents": [event.to_dict() for event in self.structural_events],
        }


@dataclass(slots=True)
class RawImbalanceCandidate:
    candidate_id: str
    timeframe: str
    direction: FVGDirection
    lower: float
    upper: float
    created_from_a_open_time_ms: int
    created_from_b_open_time_ms: int
    created_from_c_open_time_ms: int
    available_at_ms: int
    creation_index: int
    width_pct: float
    width_atr: float | None
    atr_at_creation: float | None
    middle_candle_body_atr: float | None
    middle_candle_range_atr: float | None
    middle_candle_rvol: float | None
    middle_candle_direction_aligned: bool
    displacement_atr: float | None
    gap_to_displacement_ratio: float | None
    b_candle_previous_20_high: float | None = None
    b_candle_previous_20_low: float | None = None
    b_candle_range_percentile_20: float | None = None
    b_candle_volume_percentile_20: float | None = None
    b_candle_breaks_previous_20_high: bool | None = None
    b_candle_breaks_previous_20_low: bool | None = None
    b_candle_closes_through_previous_20_high: bool | None = None
    b_candle_closes_through_previous_20_low: bool | None = None
    # V1.3.5 research-only creation-time evidence.  These fields describe
    # whether the future gap price band had already been traded inside the
    # causal displacement leg before the 3-candle formation began.  They do
    # not participate in semantic classification yet.
    origin_cleanliness: str = "UNKNOWN"
    origin_cleanliness_basis: str = "LAST_CONFIRMED_DIRECTIONAL_PIVOT_BEFORE_FORMATION"
    origin_anchor_pivot_id: str | None = None
    origin_anchor_pivot_time_ms: int | None = None
    origin_prior_overlap_count: int | None = None
    origin_prior_wick_overlap_count: int | None = None
    origin_prior_body_overlap_count: int | None = None
    origin_prior_overlap_pct: float | None = None

    @property
    def middle_candle_body_fraction(self) -> float | None:
        if self.middle_candle_body_atr is None or self.middle_candle_range_atr is None:
            return None
        if self.middle_candle_range_atr <= 0:
            return None
        return self.middle_candle_body_atr / self.middle_candle_range_atr

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidateId": self.candidate_id,
            "timeframe": self.timeframe,
            "direction": self.direction.value,
            "originalLower": self.lower,
            "originalUpper": self.upper,
            "widthPct": self.width_pct,
            "widthAtr": self.width_atr,
            "createdFromAOpenTimeMs": self.created_from_a_open_time_ms,
            "createdFromBOpenTimeMs": self.created_from_b_open_time_ms,
            "createdFromCOpenTimeMs": self.created_from_c_open_time_ms,
            "availableAtMs": self.available_at_ms,
            "atrAtCreation": self.atr_at_creation,
            "middleBodyAtr": self.middle_candle_body_atr,
            "middleRangeAtr": self.middle_candle_range_atr,
            "bodyFraction": self.middle_candle_body_fraction,
            "rvol": self.middle_candle_rvol,
            "directionAlignment": self.middle_candle_direction_aligned,
            "displacementAtr": self.displacement_atr,
            "gapToDisplacementRatio": self.gap_to_displacement_ratio,
            "bCandlePrevious20High": self.b_candle_previous_20_high,
            "bCandlePrevious20Low": self.b_candle_previous_20_low,
            "bCandleRangePercentile20": self.b_candle_range_percentile_20,
            "bCandleVolumePercentile20": self.b_candle_volume_percentile_20,
            "bCandleBreaksPrevious20High": self.b_candle_breaks_previous_20_high,
            "bCandleBreaksPrevious20Low": self.b_candle_breaks_previous_20_low,
            "bCandleBreaksPrevious20Extreme": (
                None
                if self.b_candle_breaks_previous_20_high is None
                or self.b_candle_breaks_previous_20_low is None
                else self.b_candle_breaks_previous_20_high
                or self.b_candle_breaks_previous_20_low
            ),
            "bCandleClosesThroughPrevious20High": (
                self.b_candle_closes_through_previous_20_high
            ),
            "bCandleClosesThroughPrevious20Low": (
                self.b_candle_closes_through_previous_20_low
            ),
            "originCleanliness": self.origin_cleanliness,
            "originCleanlinessBasis": self.origin_cleanliness_basis,
            "originAnchorPivotId": self.origin_anchor_pivot_id,
            "originAnchorPivotTimeMs": self.origin_anchor_pivot_time_ms,
            "originPriorOverlapCount": self.origin_prior_overlap_count,
            "originPriorWickOverlapCount": self.origin_prior_wick_overlap_count,
            "originPriorBodyOverlapCount": self.origin_prior_body_overlap_count,
            "originPriorOverlapPct": self.origin_prior_overlap_pct,
        }


@dataclass(frozen=True, slots=True)
class ImbalanceObservation:
    """Post-creation observation kept separate from immutable raw features.

    ``RawImbalanceCandidate`` is creation-time data only.  Follow-through and
    next-bar invalidation become knowable one closed bar later and therefore
    live here with an explicit availability timestamp.
    """

    candidate_id: str
    observed_at_ms: int
    source_bar_open_time_ms: int
    source_bar_close_time_ms: int
    follow_through_atr: float | None
    invalidated_on_next_bar: bool | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidateId": self.candidate_id,
            "observedAtMs": self.observed_at_ms,
            "sourceBarOpenTimeMs": self.source_bar_open_time_ms,
            "sourceBarCloseTimeMs": self.source_bar_close_time_ms,
            "followThroughAtr": self.follow_through_atr,
            "invalidatedOnNextBar": self.invalidated_on_next_bar,
        }


@dataclass(slots=True)
class FairValueGap:
    """Semantic imbalance entity; name retained for V1.2 API compatibility."""

    fvg_id: str
    timeframe: str
    direction: FVGDirection
    lower: float
    upper: float
    created_from_a_open_time_ms: int
    created_from_b_open_time_ms: int
    created_from_c_open_time_ms: int
    available_at_ms: int
    creation_index: int
    width_pct: float
    width_atr: float
    atr_at_creation: float
    middle_candle_body_atr: float
    middle_candle_range_atr: float
    middle_candle_rvol: float | None
    middle_candle_direction_aligned: bool = False
    status: FVGStatus = FVGStatus.OPEN
    mitigation_pct: float = 0.0
    first_mitigation_time_ms: int | None = None
    fully_mitigated_at_ms: int | None = None
    invalidated_at_ms: int | None = None
    imbalance_type: ImbalanceType = ImbalanceType.ACTIONABLE_FVG
    relevance_status: ImbalanceRelevanceStatus = ImbalanceRelevanceStatus.RELEVANT
    displacement_atr: float | None = None
    gap_to_displacement_ratio: float | None = None
    follow_through_atr: float | None = None
    follow_through_available_at_ms: int | None = None
    invalidated_on_next_bar: bool | None = None
    raw_candidate_id: str | None = None
    b_candle_previous_20_high: float | None = None
    b_candle_previous_20_low: float | None = None
    b_candle_range_percentile_20: float | None = None
    b_candle_volume_percentile_20: float | None = None
    b_candle_breaks_previous_20_high: bool | None = None
    b_candle_breaks_previous_20_low: bool | None = None
    b_candle_closes_through_previous_20_high: bool | None = None
    b_candle_closes_through_previous_20_low: bool | None = None
    first_touch_at_ms: int | None = None
    bars_to_first_touch: int | None = None
    first_touch_mitigation_pct: float | None = None
    max_mitigation_pct: float = 0.0
    reaction_atr_5_bars: float | None = None
    reaction_atr_10_bars: float | None = None
    reaction_atr_20_bars: float | None = None
    max_reaction_atr_before_invalidation: float = 0.0
    reaction_threshold_hit: bool = False
    bars_to_reaction_threshold: int | None = None
    bars_to_full_mitigation: int | None = None
    bars_to_invalidation: int | None = None
    validation_class: str = "RAW"
    _first_touch_index: int | None = None
    _reaction_anchor_price: float | None = None
    _reaction_extreme_price: float | None = None
    # Research-only origin cleanliness evidence copied from the immutable raw
    # candidate.  Classification intentionally ignores these fields.
    origin_cleanliness: str = "UNKNOWN"
    origin_cleanliness_basis: str = "LAST_CONFIRMED_DIRECTIONAL_PIVOT_BEFORE_FORMATION"
    origin_anchor_pivot_id: str | None = None
    origin_anchor_pivot_time_ms: int | None = None
    origin_prior_overlap_count: int | None = None
    origin_prior_wick_overlap_count: int | None = None
    origin_prior_body_overlap_count: int | None = None
    origin_prior_overlap_pct: float | None = None

    @property
    def lifecycle_status(self) -> ImbalanceLifecycleStatus:
        mapping = {
            FVGStatus.OPEN: ImbalanceLifecycleStatus.OPEN,
            FVGStatus.PARTIALLY_MITIGATED: ImbalanceLifecycleStatus.PARTIALLY_MITIGATED,
            FVGStatus.FULLY_MITIGATED: ImbalanceLifecycleStatus.MITIGATED,
            FVGStatus.INVALIDATED: ImbalanceLifecycleStatus.INVALIDATED,
        }
        return mapping[self.status]

    @property
    def is_active(self) -> bool:
        return self.status in {FVGStatus.OPEN, FVGStatus.PARTIALLY_MITIGATED}

    @property
    def remaining_pct(self) -> float:
        if self.status in {FVGStatus.FULLY_MITIGATED, FVGStatus.INVALIDATED}:
            return 0.0
        return max(0.0, 100.0 - self.mitigation_pct)

    @property
    def remaining_bounds(self) -> tuple[float, float] | None:
        if not self.is_active:
            return None
        width = self.upper - self.lower
        penetration = width * min(100.0, max(0.0, self.mitigation_pct)) / 100.0
        if self.direction is FVGDirection.BULLISH:
            return self.lower, max(self.lower, self.upper - penetration)
        return min(self.upper, self.lower + penetration), self.upper

    @property
    def middle_candle_body_fraction(self) -> float | None:
        if self.middle_candle_range_atr <= 0:
            return None
        return self.middle_candle_body_atr / self.middle_candle_range_atr

    def remaining_distance(
        self,
        *,
        reference_price: float | None,
        reference_atr: float | None,
    ) -> tuple[float | None, float | None]:
        remaining = self.remaining_bounds
        if remaining is None or reference_price is None or reference_price <= 0:
            return None, None
        lower, upper = remaining
        if reference_price < lower:
            distance = lower - reference_price
        elif reference_price > upper:
            distance = reference_price - upper
        else:
            distance = 0.0
        distance_pct = distance / reference_price * 100
        distance_atr = None
        if reference_atr is not None and reference_atr > 0:
            distance_atr = distance / reference_atr
        return distance_pct, distance_atr

    def to_dict(
        self,
        *,
        current_index: int | None = None,
        reference_price: float | None = None,
        reference_atr: float | None = None,
    ) -> dict[str, Any]:
        age_bars = None if current_index is None else max(0, current_index - self.creation_index)
        distance_pct = distance_atr = None
        if reference_price and reference_price > 0:
            if reference_price < self.lower:
                distance = self.lower - reference_price
            elif reference_price > self.upper:
                distance = reference_price - self.upper
            else:
                distance = 0.0
            distance_pct = distance / reference_price * 100
            if reference_atr and reference_atr > 0:
                distance_atr = distance / reference_atr

        remaining_lower = remaining_upper = None
        remaining = self.remaining_bounds
        if remaining is not None:
            remaining_lower, remaining_upper = remaining
        remaining_distance_pct, remaining_distance_atr = self.remaining_distance(
            reference_price=reference_price,
            reference_atr=reference_atr,
        )

        return {
            # V1.3 identity and semantics.
            "imbalanceId": self.fvg_id,
            "imbalanceType": self.imbalance_type.value,
            "lifecycleStatus": self.lifecycle_status.value,
            "relevanceStatus": self.relevance_status.value,
            "rawCandidateId": self.raw_candidate_id,
            # V1.2 identity / compatibility.
            "fvgId": self.fvg_id,
            "timeframe": self.timeframe,
            "direction": self.direction.value,
            "lower": self.lower,
            "upper": self.upper,
            "originalLower": self.lower,
            "originalUpper": self.upper,
            "widthPct": self.width_pct,
            "widthAtr": self.width_atr,
            "createdFromAOpenTimeMs": self.created_from_a_open_time_ms,
            "createdFromBOpenTimeMs": self.created_from_b_open_time_ms,
            "createdFromCOpenTimeMs": self.created_from_c_open_time_ms,
            "availableAtMs": self.available_at_ms,
            "ageBars": age_bars,
            "status": self.status.value,
            "mitigationPct": self.mitigation_pct,
            "mitigatedPct": self.mitigation_pct,
            "remainingPct": self.remaining_pct,
            "remainingLower": remaining_lower,
            "remainingUpper": remaining_upper,
            "firstMitigationTimeMs": self.first_mitigation_time_ms,
            "fullyMitigatedAtMs": self.fully_mitigated_at_ms,
            "invalidatedAtMs": self.invalidated_at_ms,
            "firstTouchAtMs": self.first_touch_at_ms,
            "barsToFirstTouch": self.bars_to_first_touch,
            "firstTouchMitigationPct": self.first_touch_mitigation_pct,
            "maxMitigationPct": self.max_mitigation_pct,
            "reactionAtr5Bars": self.reaction_atr_5_bars,
            "reactionAtr10Bars": self.reaction_atr_10_bars,
            "reactionAtr20Bars": self.reaction_atr_20_bars,
            "maxReactionAtrBeforeInvalidation": (
                self.max_reaction_atr_before_invalidation
            ),
            "reactionThresholdHit": self.reaction_threshold_hit,
            "barsToReactionThreshold": self.bars_to_reaction_threshold,
            "barsToFullMitigation": self.bars_to_full_mitigation,
            "barsToInvalidation": self.bars_to_invalidation,
            "validationClass": self.validation_class,
            # Feature layer.
            "atrAtCreation": self.atr_at_creation,
            "middleCandleBodyAtr": self.middle_candle_body_atr,
            "middleCandleRangeAtr": self.middle_candle_range_atr,
            "middleCandleRvol": self.middle_candle_rvol,
            "middleCandleDirectionAligned": self.middle_candle_direction_aligned,
            "middleCandleBodyFraction": self.middle_candle_body_fraction,
            "displacementAtr": self.displacement_atr,
            "gapToDisplacementRatio": self.gap_to_displacement_ratio,
            "bCandlePrevious20High": self.b_candle_previous_20_high,
            "bCandlePrevious20Low": self.b_candle_previous_20_low,
            "bCandleRangePercentile20": self.b_candle_range_percentile_20,
            "bCandleVolumePercentile20": self.b_candle_volume_percentile_20,
            "bCandleBreaksPrevious20High": self.b_candle_breaks_previous_20_high,
            "bCandleBreaksPrevious20Low": self.b_candle_breaks_previous_20_low,
            "bCandleBreaksPrevious20Extreme": (
                None
                if self.b_candle_breaks_previous_20_high is None
                or self.b_candle_breaks_previous_20_low is None
                else self.b_candle_breaks_previous_20_high
                or self.b_candle_breaks_previous_20_low
            ),
            "bCandleClosesThroughPrevious20High": (
                self.b_candle_closes_through_previous_20_high
            ),
            "bCandleClosesThroughPrevious20Low": (
                self.b_candle_closes_through_previous_20_low
            ),
            "followThroughAtr": self.follow_through_atr,
            "followThroughAvailableAtMs": self.follow_through_available_at_ms,
            "invalidatedOnNextBar": self.invalidated_on_next_bar,
            "originCleanliness": self.origin_cleanliness,
            "originCleanlinessBasis": self.origin_cleanliness_basis,
            "originAnchorPivotId": self.origin_anchor_pivot_id,
            "originAnchorPivotTimeMs": self.origin_anchor_pivot_time_ms,
            "originPriorOverlapCount": self.origin_prior_overlap_count,
            "originPriorWickOverlapCount": self.origin_prior_wick_overlap_count,
            "originPriorBodyOverlapCount": self.origin_prior_body_overlap_count,
            "originPriorOverlapPct": self.origin_prior_overlap_pct,
            "distancePct": distance_pct,
            "distanceAtr": distance_atr,
            "remainingDistancePct": remaining_distance_pct,
            "remainingDistanceAtr": remaining_distance_atr,
        }


@dataclass(frozen=True, slots=True)
class MarketStructureSnapshot:
    schema_version: str
    engine_version: str
    config_hash: str
    config: dict[str, Any]
    analysis_time_ms: int
    reference_price: float | None
    timeframes: dict[str, Any]
    diagnostics: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": self.schema_version,
            "engineVersion": self.engine_version,
            "configHash": self.config_hash,
            "config": self.config,
            "analysisTimeMs": self.analysis_time_ms,
            "referencePrice": self.reference_price,
            # V1.3 unified namespace.
            "marketStructure": {"timeframes": self.timeframes},
            # V1.2 compatibility alias.
            "timeframes": self.timeframes,
            "diagnostics": self.diagnostics,
        }
