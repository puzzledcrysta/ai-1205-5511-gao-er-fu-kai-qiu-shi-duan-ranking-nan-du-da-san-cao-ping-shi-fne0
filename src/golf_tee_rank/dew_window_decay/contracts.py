from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from golf_tee_rank.fairway_utility_scorer.contracts import ScoredTeeSlot


@dataclass(frozen=True)
class MaintenanceWindow:
    label: str
    start_ts: int
    end_ts: int
    # Fairways/holes taken out of play (e.g. north-course dew sweep, east aerification).
    closed_fairways: frozenset[str] = frozenset()
    # Loops explicitly closed by ops; loops that traverse closed_fairways are derived
    # from the course topology instead of being maintained manually here.
    course_loops: frozenset[str] = frozenset()

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "MaintenanceWindow":
        start_ts = int(raw.get("start_ts", 0))
        end_ts = int(raw.get("end_ts", start_ts))
        fairways = frozenset(str(x).strip().lower() for x in raw.get("closed_fairways", []) if str(x).strip())
        loops = frozenset(str(x).strip().lower() for x in raw.get("course_loops", []) if str(x).strip())
        return cls(
            label=str(raw.get("label", "turf_maint")),
            start_ts=start_ts,
            end_ts=end_ts,
            closed_fairways=fairways,
            course_loops=loops,
        )

    @property
    def is_course_wide(self) -> bool:
        # A window without fairway/loop scope is the legacy whole-course blackout.
        return not self.closed_fairways and not self.course_loops

    def blocks_instant(self, instant_ts: int) -> bool:
        return self.start_ts <= instant_ts < self.end_ts

    def as_basis_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "start_ts": self.start_ts,
            "end_ts": self.end_ts,
            "half_open_interval": f"[{self.start_ts}, {self.end_ts})",
            "closed_fairways": sorted(self.closed_fairways),
            "explicit_course_loops": sorted(self.course_loops),
            "course_wide": self.is_course_wide,
        }


@dataclass(frozen=True)
class LoopTopology:
    """Maps each playable course loop to the fairways/holes its 18-hole round traverses."""

    loop_fairways: dict[str, frozenset[str]]

    @classmethod
    def from_payload(cls, raw: Any) -> "LoopTopology":
        if raw is None:
            return cls({})
        if isinstance(raw, dict):
            mapping: dict[str, Any] = raw
        elif isinstance(raw, list):
            mapping = {str(item["course_loop"]): item["fairways"] for item in raw}
        else:
            raise TypeError("course_loop_topology must be an object mapping loop -> fairways or a list")
        normalized: dict[str, frozenset[str]] = {}
        for loop, fairways in mapping.items():
            loop_key = str(loop).strip().lower()
            if not loop_key:
                continue
            normalized[loop_key] = frozenset(str(x).strip().lower() for x in fairways if str(x).strip())
        return cls(normalized)

    def loops_touching_fairways(self, fairways: frozenset[str]) -> frozenset[str]:
        if not fairways:
            return frozenset()
        return frozenset(
            loop for loop, members in self.loop_fairways.items() if members & fairways
        )


@dataclass(frozen=True)
class LoopClosure:
    """Resolved blackout scope for one maintenance window against the course topology."""

    label: str
    start_ts: int
    end_ts: int
    closed_fairways: frozenset[str]
    affected_loops: frozenset[str]
    course_wide: bool
    derived_loops: frozenset[str] = field(default_factory=frozenset)
    basis_note: str = ""

    def covers_loop(self, course_loop: str) -> bool:
        if self.course_wide:
            return True
        return course_loop in self.affected_loops

    def blocks(self, tee_ts: int, course_loop: str) -> bool:
        if not (self.start_ts <= tee_ts < self.end_ts):
            return False
        return self.covers_loop(course_loop)

    def as_basis_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "half_open_interval": f"[{self.start_ts}, {self.end_ts})",
            "start_ts": self.start_ts,
            "end_ts": self.end_ts,
            "closed_fairways": sorted(self.closed_fairways),
            "affected_loops": sorted(self.affected_loops),
            "derived_loops": sorted(self.derived_loops),
            "course_wide": self.course_wide,
            "basis_note": self.basis_note,
        }


@dataclass(frozen=True)
class DewDecayEvaluation:
    scored: ScoredTeeSlot
    minutes_from_now: float
    in_maintenance_blackout: bool
    blackout_label: str
    past_tee_time: bool
    dew_decay_factor: float
    decayed_utility_score: float
    config_hash: str
    local_hour: int = -1
    prime_band_local: bool = False
    blocking_loops: frozenset[str] = frozenset()
    blackout_basis: str = ""
