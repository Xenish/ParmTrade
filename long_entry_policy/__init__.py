"""Long-entry-only policy contracts.

The package deliberately contains no scanner lifecycle or reverse-short code.  A
consumer may use these decisions to gate long admission, but must retain the
canonical candidate observation and its post-entry/reversal streams.
"""

from .prod4 import (
    PROD_4_ENFORCEMENT_SWITCH_VERSION,
    PROD_4_FILTER_MANIFEST,
    PROD_4_FILTER_MANIFEST_HASH,
    PROD_4_FILTER_MANIFEST_VERSION,
    build_prod4_candidate_contract,
    compute_rolling_1h_momentum_delta_30m_pct_points,
    compute_recovery_from_recent_low_atr,
    derive_prod4_feature_context,
    derive_path_features_from_closed_15m,
    evaluate_prod4,
    get_prod4_filter_manifest,
)
from .canonical import (
    CANDIDATE_OBSERVATION_VERSION,
    build_candidate_observation,
    candidate_observation_id,
)
from .lifecycle import (
    LONG_ELIGIBILITY_VERSION,
    LONG_LIVE_STORE_SCHEMA_VERSION,
    LONG_LIFECYCLE_VERSION,
    apply_long_lifecycle_step,
    long_live_store_identity,
    new_long_live_store,
    rebuild_long_lifecycles,
    validate_long_live_store,
)
from .views import (
    LONG_ENTRY_VIEWS_MANIFEST,
    LONG_ENTRY_VIEWS_MANIFEST_HASH,
    LONG_ENTRY_VIEWS_VERSION,
    build_long_entry_views,
    get_long_entry_views_manifest,
    referenced_result_indexes,
)

__all__ = [
    "PROD_4_FILTER_MANIFEST",
    "PROD_4_ENFORCEMENT_SWITCH_VERSION",
    "PROD_4_FILTER_MANIFEST_HASH",
    "PROD_4_FILTER_MANIFEST_VERSION",
    "build_prod4_candidate_contract",
    "compute_rolling_1h_momentum_delta_30m_pct_points",
    "compute_recovery_from_recent_low_atr",
    "derive_prod4_feature_context",
    "derive_path_features_from_closed_15m",
    "evaluate_prod4",
    "get_prod4_filter_manifest",
    "CANDIDATE_OBSERVATION_VERSION",
    "build_candidate_observation",
    "candidate_observation_id",
    "LONG_ELIGIBILITY_VERSION",
    "LONG_LIVE_STORE_SCHEMA_VERSION",
    "LONG_LIFECYCLE_VERSION",
    "apply_long_lifecycle_step",
    "long_live_store_identity",
    "new_long_live_store",
    "rebuild_long_lifecycles",
    "validate_long_live_store",
    "LONG_ENTRY_VIEWS_MANIFEST",
    "LONG_ENTRY_VIEWS_MANIFEST_HASH",
    "LONG_ENTRY_VIEWS_VERSION",
    "build_long_entry_views",
    "get_long_entry_views_manifest",
    "referenced_result_indexes",
]
