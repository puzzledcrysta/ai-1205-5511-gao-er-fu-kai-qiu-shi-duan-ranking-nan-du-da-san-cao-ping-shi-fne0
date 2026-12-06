from __future__ import annotations

from datetime import tzinfo
from typing import Any

from golf_tee_rank.course_rank_versioner.contracts import CourseEpochSpec, DewDecayParams
from golf_tee_rank.dew_window_decay.contracts import (
    DewDecayEvaluation,
    LoopClosure,
    LoopTopology,
    MaintenanceWindow,
)
from golf_tee_rank.dew_window_decay.loop_closure import LoopClosureResolver
from golf_tee_rank.dew_window_decay.turf_window import TurfWindowDecayModel, resolve_course_tz
from golf_tee_rank.fairway_utility_scorer.contracts import ScoredTeeSlot


class DewWindowDecayService:
    """Public service for maintenance blackout window checks and dew-time decay."""

    def __init__(self) -> None:
        self._model = TurfWindowDecayModel()

    @property
    def invalidation_counter(self) -> int:
        return self._model.invalidation_counter

    @property
    def cached_config_hash(self) -> str:
        return self._model._active_hash

    def on_epoch_invalidated(self, new_config_hash: str) -> None:
        self._model.invalidate_for_hash(new_config_hash)

    def parse_windows(self, raw_windows: list[dict[str, Any]]) -> list[MaintenanceWindow]:
        return [MaintenanceWindow.from_dict(item) for item in raw_windows]

    @staticmethod
    def parse_topology(raw_topology: Any) -> LoopTopology:
        return LoopTopology.from_payload(raw_topology)

    @staticmethod
    def resolve_closures(
        windows: list[MaintenanceWindow],
        topology: LoopTopology,
    ) -> list[LoopClosure]:
        return LoopClosureResolver.resolve(windows, topology)

    @staticmethod
    def resolve_timezone(tz_name: str | None) -> tzinfo:
        return resolve_course_tz(tz_name)

    def evaluate_tee_windows(
        self,
        scored_tees: list[ScoredTeeSlot],
        now_ts: int,
        windows: list[MaintenanceWindow],
        epoch_spec: CourseEpochSpec | None = None,
        topology: LoopTopology | None = None,
        course_tz_name: str | None = None,
    ) -> list[DewDecayEvaluation]:
        if epoch_spec is not None:
            params = epoch_spec.dew_decay
            cfg_hash = epoch_spec.config_hash
            tz_name = course_tz_name or getattr(epoch_spec, "course_timezone", None) or "UTC"
        else:
            params = DewDecayParams(7, 11, 180.0, 0.35)
            cfg_hash = "default"
            tz_name = course_tz_name or "UTC"
        closures: list[LoopClosure] | None = None
        if topology is not None:
            closures = self.resolve_closures(windows, topology)
        tz_obj = self.resolve_timezone(tz_name)
        return [
            self._model.evaluate_tee(
                scored=item,
                now_ts=now_ts,
                windows=windows,
                params=params,
                config_hash=cfg_hash,
                closures=closures,
                tzinfo_obj=tz_obj,
            )
            for item in scored_tees
        ]
