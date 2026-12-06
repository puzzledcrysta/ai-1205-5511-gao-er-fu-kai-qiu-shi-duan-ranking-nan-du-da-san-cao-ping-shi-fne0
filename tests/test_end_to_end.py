from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from golf_tee_rank import GolfTeeCoordinator, locate_samples_folder
from golf_tee_rank.core.tee_sqlite_vault import load_json_dict
from golf_tee_rank.server import build_http_server


class TestEndToEndGolfTeeRank(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.coord = GolfTeeCoordinator(
            sqlite_path=self.root / "e2e_golf.db",
            snapshot_path=self.root / "e2e_epoch.json",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_end_to_end_tee_sheet_rerank_and_quota_conservation(self) -> None:
        out = self.coord.run_fixture("tee_sheet_pool.json")
        self.assertEqual(out["epoch_num"], 1)
        self.assertTrue(out["quota_conservation_ok"])
        self.assertEqual(out["bucket_metrics"]["bucket_status"], "OK")
        closed_ids = [item["tee_id"] for item in out["closed_tees"]]
        self.assertIn("tee_05", closed_ids)

    def test_same_sheet_retry_replays_original_result_without_new_rank_or_ledger_row(self) -> None:
        first = self.coord.run_fixture("tee_sheet_pool.json")
        ledger_before = self.coord.ledger.recent_entries(limit=20)
        second = self.coord.run_fixture("tee_sheet_pool.json")
        ledger_after = self.coord.ledger.recent_entries(limit=20)
        self.assertFalse(first["idempotent_replay"])
        self.assertTrue(second["idempotent_replay"])
        self.assertEqual(second["ledger_seq"], first["ledger_seq"])
        self.assertEqual(
            [t["tee_id"] for t in second["ranked_tees"]],
            [t["tee_id"] for t in first["ranked_tees"]],
        )
        self.assertEqual(len(ledger_after), len(ledger_before))

    def test_scoped_maintenance_keeps_unaffected_loops_sellable_and_documents_basis(self) -> None:
        out = self.coord.run_fixture("tee_sheet_pool.json")
        # East aerification only closes the east_links loop; north/south/west remain sellable.
        closed = {item["tee_id"]: item for item in out["closed_tees"]}
        self.assertEqual(set(closed), {"tee_05"})
        self.assertEqual(closed["tee_05"]["course_loop"], "east_links")
        self.assertEqual(closed["tee_05"]["blackout_label"], "aerify_east")
        self.assertEqual(closed["tee_05"]["blocking_loops"], ["east_links"])
        ranked_loops = {t["course_loop"] for t in out["ranked_tees"]}
        self.assertIn("south_9", ranked_loops)
        self.assertIn("north_18", ranked_loops)
        closures = {c["label"]: c for c in out["closure_basis"]["window_closures"]}
        self.assertEqual(closures["aerify_east"]["affected_loops"], ["east_links"])
        self.assertEqual(closures["dew_mow_north"]["affected_loops"], ["north_18"])
        self.assertFalse(closures["aerify_east"]["course_wide"])

    def test_golden_hour_lift_uses_course_local_wall_time(self) -> None:
        out = self.coord.run_fixture("tee_sheet_pool.json")
        self.assertEqual(out["timezone_basis"]["course_timezone"], "Asia/Shanghai")
        all_tees = {t["tee_id"]: t for t in out["ranked_tees"]}
        all_tees.update({t["tee_id"]: t for t in out["closed_tees"]})
        # 1733385600 is 08:00 UTC -> 16:00 Shanghai, outside the local [7, 11) prime band.
        self.assertEqual(all_tees["tee_01"]["local_hour"], 16)
        self.assertFalse(any(t["prime_band_local"] for t in out["ranked_tees"] if t["tee_id"] == "tee_01"))
        for tee in out["ranked_tees"]:
            self.assertGreaterEqual(tee["local_hour"], 0)

    def test_epoch_rollout_invalidates_three_downstream_caches_and_updates_ledger(self) -> None:
        # epoch update changes config_hash and invalidates dew_decay, par_spread, tee_allocator caches
        e1 = self.coord.run_fixture("tee_sheet_pool.json")
        inv_before = dict(e1["cache_invalidations"])

        new_spec = self.coord.versioner.rollout_epoch(
            course_id="pebble_ridge_links",
            patch={
                "dew_decay": {"prime_hour_start": 7, "prime_hour_end": 12, "decay_half_life_min": 120.0, "prime_lift": 0.65},
                "par_spread": {"window_len": 4, "max_same_tier": 1, "tier_penalty": 0.50},
                "tee_quotas": {"sheet_slots": 6, "block_ratios": {"morning_prime": 0.5, "midday_flow": 0.3, "twilight_value": 0.2}},
            },
            expected_epoch=1,
            author_tag="e2e_test",
        )
        sheet2 = load_json_dict(locate_samples_folder() / "tee_sheet_pool.json")
        sheet2["sheet_id"] = "sheet-pebble-morning-01-epoch2"
        e2 = self.coord.rerank_tee_sheet(sheet2)
        self.assertEqual(e2["epoch_num"], 2)
        self.assertEqual(e2["config_hash"], new_spec.config_hash)
        self.assertNotEqual(e1["config_hash"], e2["config_hash"])
        for key in ("dew_decay", "par_spread", "tee_allocator"):
            self.assertGreater(e2["cache_invalidations"][key], inv_before[key])
        entries = self.coord.ledger.recent_entries(limit=5)
        self.assertEqual(entries[0].config_hash, new_spec.config_hash)

    def test_same_sheet_under_new_epoch_is_rejected_not_appended(self) -> None:
        from golf_tee_rank.core.tee_sqlite_vault import SheetGenerationConflictFault

        self.coord.run_fixture("tee_sheet_pool.json")
        self.coord.versioner.rollout_epoch(
            course_id="pebble_ridge_links",
            patch={"softmax_temperature": 1.6},
            expected_epoch=1,
            author_tag="crossover_guard",
        )
        with self.assertRaises(SheetGenerationConflictFault):
            self.coord.run_fixture("tee_sheet_pool.json")
        # The original epoch-1 generation remains the single authoritative result.
        snap = self.coord.ledger.load_generation("sheet-pebble-morning-01")
        self.assertEqual(snap.epoch_num, 1)
        self.assertEqual(snap.generation_status, "completed")
        self.assertIsNotNone(snap.result)


    def test_degraded_tee_sheet_isolates_dew_window_frost_ood_and_empty_labels(self) -> None:
        out = self.coord.run_fixture("degraded_tee_sheet.json")
        closed = {item["tee_id"]: item["closed_reason"] for item in out["closed_tees"]}
        self.assertEqual(closed["tee_in_dew_start"], "maintenance_blackout")
        self.assertEqual(closed["tee_closed_frost"], "frost_hold")
        ranked_map = {item["tee_id"]: item for item in out["ranked_tees"]}
        self.assertTrue(ranked_map["tee_ood_anomaly"]["ood_blocked"])
        self.assertEqual(out["bucket_metrics"]["bucket_status"], "EMPTY_RELEVANT_SET")

    def test_cli_demo_and_degraded_subcommands_emit_json(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        env = {"PYTHONPATH": str(repo_root / "src"), "PATH": "/usr/bin:/bin:/usr/local/bin"}
        for subcmd in ("demo", "degraded"):
            proc = subprocess.run(
                [sys.executable, "-m", "golf_tee_rank.cli", subcmd],
                cwd=str(repo_root),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            doc = json.loads(proc.stdout)
            self.assertEqual(doc["mode"], subcmd)

    def test_live_http_endpoints_and_route_listing(self) -> None:
        srv = build_http_server(
            bind="127.0.0.1",
            port=0,
            db_path=self.root / "http.db",
            snapshot_path=self.root / "http_snap.json",
        )
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            def req_json(method: str, path: str, payload: dict | None = None):
                data = json.dumps(payload).encode("utf-8") if payload is not None else None
                headers = {"Content-Type": "application/json"} if payload is not None else {}
                req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))

            code, hz = req_json("GET", "/healthz")
            self.assertEqual(code, 200)
            self.assertEqual(hz["wal_mode"], "wal")

            code, rts = req_json("GET", "/routes")
            self.assertEqual(code, 200)
            self.assertGreaterEqual(len(rts["routes"]), 8)

            sheet = load_json_dict(locate_samples_folder() / "tee_sheet_pool.json")
            code, rr = req_json("POST", "/api/v1/tees/rerank", sheet)
            self.assertEqual(code, 200)
            self.assertEqual(rr["epoch_num"], 1)

            cal_obs = load_json_dict(locate_samples_folder() / "booking_calibration.json")
            code, cal = req_json("POST", "/api/v1/booking/calibrate", cal_obs)
            self.assertEqual(code, 200)
            self.assertIn("fitted_temperature", cal["calibration_summary"])

            code, ep2 = req_json(
                "POST",
                "/api/v1/course/epoch/rollout",
                {"course_id": "pebble_ridge_links", "expected_epoch": 1, "patch": {"softmax_temperature": 1.6}},
            )
            self.assertEqual(code, 200)
            self.assertEqual(ep2["epoch_num"], 2)

            code, led = req_json("GET", "/api/v1/ledger/entries?limit=5")
            self.assertEqual(code, 200)
            self.assertEqual(len(led["entries"]), 1)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_http_rollout_conflict_returns_409(self) -> None:
        srv = build_http_server(
            bind="127.0.0.1",
            port=0,
            db_path=self.root / "conflict.db",
            snapshot_path=self.root / "conflict_snap.json",
        )
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            body = json.dumps(
                {"course_id": "pebble_ridge_links", "expected_epoch": 77, "patch": {"softmax_temperature": 1.4}}
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/course/epoch/rollout",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 409)
            ctx.exception.close()
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
