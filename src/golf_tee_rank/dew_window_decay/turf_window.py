from __future__ import annotations

import math
from datetime import datetime, tzinfo, timezone
from zoneinfo import ZoneInfo

from golf_tee_rank.core.tee_sqlite_vault import CorruptTeeSlotFault
from golf_tee_rank.course_rank_versioner.contracts import DewDecayParams
from golf_tee_rank.dew_window_decay.contracts import (
    DewDecayEvaluation,
    LoopClosure,
    MaintenanceWindow,
)
from golf_tee_rank.fairway_utility_scorer.contracts import ScoredTeeSlot


def resolve_course_tz(tz_name: str | None) -> tzinfo:
    """Resolve the course-local IANA zone; the golden-hour band must use local wall time."""
    if not tz_name or tz_name.upper() == "UTC":
        return timezone.utc
    try:
        return ZoneInfo(tz_name)
    except Exception as exc:  # ZoneInfoNotFoundError and friends
        raise CorruptTeeSlotFault(f"Unknown course timezone '{tz_name}': {exc}") from exc


class TurfWindowDecayModel:
    """Half-open maintenance interval evaluator and golden-hour tee decay model."""

    def __init__(self) -> None:
        self._active_hash: str = ""
        self._curve_cache: dict[int, float] = {}
        self.invalidation_counter: int = 0

    def sync_cache(self, config_hash: str, params: DewDecayParams) -> None:
        if self._active_hash == config_hash and self._curve_cache:
            return
        self._curve_cache.clear()
        for bucket_min in range(0, 721, 15):
            self._curve_cache[bucket_min] = math.pow(0.5, bucket_min / params.decay_half_life_min)
        self._active_hash = config_hash
        self.invalidation_counter += 1

    def invalidate_for_hash(self, new_hash: str) -> None:
        if new_hash != self._active_hash:
            self._curve_cache.clear()
            self._active_hash = ""
            self.invalidation_counter += 1

    @staticmethod
    def find_blocking_window(
        windows: list[MaintenanceWindow],
        tee_ts: int,
    ) -> MaintenanceWindow | None:
        for win in windows:
            if win.blocks_instant(tee_ts):
                return win
        return None

    @staticmethod
    def _basis_for(
        closure: LoopClosure | None,
        fallback_window: MaintenanceWindow | None,
        course_loop: str,
    ) -> tuple[str, frozenset[str], str]:
        if closure is not None:
            return (
                closure.label,
                frozenset(closure.affected_loops if not closure.course_wide else frozenset()),
                f"{closure.label} blocks loop {course_loop}: {closure.basis_note}",
            )
        if fallback_window is not None:
            return fallback_window.label, frozenset(), f"{fallback_window.label} half-open blackout hit"
        return "", frozenset(), ""

    def evaluate_tee(
        self,
        scored: ScoredTeeSlot,
        now_ts: int,
        windows: list[MaintenanceWindow],
        params: DewDecayParams,
        config_hash: str,
        closures: list[LoopClosure] | None = None,
        tzinfo_obj: tzinfo | None = None,
    ) -> DewDecayEvaluation:
        self.sync_cache(config_hash=config_hash, params=params)
        slot = scored.slot
        tz_obj = tzinfo_obj if tzinfo_obj is not None else timezone.utc
        local_hour = datetime.fromtimestamp(slot.tee_ts, tz=tz_obj).hour
        delta_min = (slot.tee_ts - now_ts) / 60.0
        past = delta_min <= 0.0

        if closures is not None:
            blocker_closure = next(
                (c for c in closures if c.blocks(slot.tee_ts, slot.course_loop)),
                None,
            )
            legacy_window = None
        else:
            blocker_closure = None
            legacy_window = self.find_blocking_window(windows, slot.tee_ts)
        blocked = blocker_closure is not None or legacy_window is not None
        if past or blocked:
            label, blocking_loops, basis = self._basis_for(
                blocker_closure, legacy_window, slot.course_loop
            )
            return DewDecayEvaluation(
                scored=scored,
                minutes_from_now=round(delta_min, 2),
                in_maintenance_blackout=blocked,
                blackout_label=label,
                past_tee_time=past,
                dew_decay_factor=0.0,
                decayed_utility_score=0.0,
                config_hash=config_hash,
                local_hour=local_hour,
                prime_band_local=False,
                blocking_loops=blocking_loops,
                blackout_basis=basis,
            )

        # Golden-hour premium is computed on course-local wall time, never on a shared UTC clock.
        in_prime_band = params.prime_hour_start <= local_hour < params.prime_hour_end
        decay = math.pow(0.5, delta_min / params.decay_half_life_min)
        factor = 0.70 + 0.45 * decay + (params.prime_lift if in_prime_band else 0.0)
        if scored.ood_blocked:
            factor *= 0.40
        return DewDecayEvaluation(
            scored=scored,
            minutes_from_now=round(delta_min, 2),
            in_maintenance_blackout=False,
            blackout_label="",
            past_tee_time=False,
            dew_decay_factor=round(factor, 6),
            decayed_utility_score=round(scored.calibrated_prob * factor, 6),
            config_hash=config_hash,
            local_hour=local_hour,
            prime_band_local=in_prime_band,
        )
