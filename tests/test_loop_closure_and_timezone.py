from __future__ import annotations

import unittest

from golf_tee_rank.core.tee_sqlite_vault import CorruptTeeSlotFault
from golf_tee_rank.dew_window_decay import (
    DewWindowDecayService,
    LoopClosureResolver,
    LoopTopology,
    MaintenanceWindow,
)
from golf_tee_rank.fairway_utility_scorer import FairwayUtilityScorerService, TeeSlotCandidate


def _topology() -> LoopTopology:
    return LoopTopology.from_payload(
        {
            "north_18": [f"fw_north_{i:02d}" for i in range(1, 19)],
            "south_9": [f"fw_south_{i:02d}" for i in range(1, 10)],
            "east_links": [f"fw_east_{i:02d}" for i in range(1, 19)],
        }
    )


def _slot(tee_id: str, loop: str, tee_ts: int) -> TeeSlotCandidate:
    return TeeSlotCandidate.from_payload(
        {
            "tee_id": tee_id,
            "course_loop": loop,
            "tee_block": "morning_prime",
            "par_tier": "championship",
            "tee_ts": tee_ts,
            "open_spots": 4,
            "frost_hold": False,
            "cart_path_only": False,
            "booking_cvr_prior": 0.32,
            "handicap_slope_fit": 0.86,
            "pace_of_play_score": 0.84,
            "green_fee_value": 0.80,
            "weather_comfort": 0.88,
            "cart_friction": 0.15,
        }
    )


class TestLoopClosureResolver(unittest.TestCase):
    def setUp(self) -> None:
        self.topology = _topology()
        self.win_start = 1733382000
        self.win_end = 1733385600

    def test_north_dew_sweep_closes_north_loop_but_keeps_south_and_east_sellable(self) -> None:
        window = MaintenanceWindow(
            label="dew_mow_north",
            start_ts=self.win_start,
            end_ts=self.win_end,
            closed_fairways=frozenset({"fw_north_01", "fw_north_18"}),
        )
        closures = LoopClosureResolver.resolve([window], self.topology)
        closure = closures[0]
        self.assertFalse(closure.course_wide)
        self.assertEqual(closure.affected_loops, frozenset({"north_18"}))
        self.assertEqual(closure.derived_loops, frozenset({"north_18"}))
        self.assertTrue(closure.blocks(self.win_start, "north_18"))
        self.assertFalse(closure.blocks(self.win_start, "south_9"))
        self.assertFalse(closure.blocks(self.win_start, "east_links"))
        # half-open boundary: exact end_ts opens again
        self.assertFalse(closure.blocks(self.win_end, "north_18"))

    def test_east_aerification_does_not_leak_closed_hole_into_north_18_ranking(self) -> None:
        window = MaintenanceWindow(
            label="aerify_east",
            start_ts=self.win_start,
            end_ts=self.win_end,
            closed_fairways=frozenset({"fw_east_05"}),
        )
        closures = LoopClosureResolver.resolve([window], self.topology)
        closure = closures[0]
        self.assertEqual(closure.affected_loops, frozenset({"east_links"}))
        self.assertFalse(closure.blocks(self.win_start + 600, "north_18"))

    def test_unscoped_window_remains_whole_course_blackout(self) -> None:
        window = MaintenanceWindow(label="full_stop", start_ts=self.win_start, end_ts=self.win_end)
        closures = LoopClosureResolver.resolve([window], self.topology)
        closure = closures[0]
        self.assertTrue(closure.course_wide)
        for loop in ("north_18", "south_9", "east_links"):
            self.assertTrue(closure.blocks(self.win_start + 60, loop))

    def test_explicit_loop_unknown_to_topology_is_still_honored(self) -> None:
        window = MaintenanceWindow(
            label="custom_closure",
            start_ts=self.win_start,
            end_ts=self.win_end,
            course_loops=frozenset({"west_exec"}),
        )
        closure = LoopClosureResolver.resolve([window], self.topology)[0]
        self.assertTrue(closure.covers_loop("west_exec"))
        self.assertIn("loops absent from topology honored explicitly: west_exec", closure.basis_note)

    def test_end_to_end_service_blocks_only_affected_loop_tees(self) -> None:
        scorer = FairwayUtilityScorerService()
        dew = DewWindowDecayService()
        window = MaintenanceWindow(
            label="dew_mow_north",
            start_ts=self.win_start,
            end_ts=self.win_end,
            closed_fairways=frozenset({"fw_north_09"}),
        )
        inside = self.win_start + 600
        slots = [
            _slot("north_t", "north_18", inside),
            _slot("south_t", "south_9", inside),
        ]
        evals = dew.evaluate_tee_windows(
            scorer.score_tee_batch(slots),
            now_ts=self.win_start,
            windows=[window],
            topology=self.topology,
        )
        self.assertTrue(evals[0].in_maintenance_blackout)
        self.assertEqual(evals[0].blackout_label, "dew_mow_north")
        self.assertFalse(evals[1].in_maintenance_blackout)
        self.assertGreater(evals[1].decayed_utility_score, 0.0)


class TestLocalTimezonePrimeBand(unittest.TestCase):
    def setUp(self) -> None:
        self.scorer = FairwayUtilityScorerService()
        self.dew = DewWindowDecayService()
        # 1733385600 = 2024-12-05 08:00 UTC
        self.prime_utc_ts = 1733385600
        self.now_ts = 1733382000

    def _eval(self, tz_name: str | None):
        scored = self.scorer.score_tee_batch([_slot("tz_t", "north_18", self.prime_utc_ts)])
        return self.dew.evaluate_tee_windows(
            scored,
            now_ts=self.now_ts,
            windows=[],
            course_tz_name=tz_name,
        )[0]

    def test_utc_sees_prime_band_but_shanghai_does_not(self) -> None:
        utc_eval = self._eval("UTC")
        cn_eval = self._eval("Asia/Shanghai")
        self.assertEqual(utc_eval.local_hour, 8)
        self.assertTrue(utc_eval.prime_band_local)
        self.assertEqual(cn_eval.local_hour, 16)
        self.assertFalse(cn_eval.prime_band_local)
        self.assertGreater(utc_eval.dew_decay_factor, cn_eval.dew_decay_factor)

    def test_unknown_timezone_raises_fault(self) -> None:
        with self.assertRaises(CorruptTeeSlotFault):
            self._eval("Mars/Olympus_Mons")


if __name__ == "__main__":
    unittest.main()
