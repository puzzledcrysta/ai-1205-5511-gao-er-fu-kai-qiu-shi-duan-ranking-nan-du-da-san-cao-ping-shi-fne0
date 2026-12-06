from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from golf_tee_rank.core.tee_sqlite_vault import SheetGenerationConflictFault, TeeVaultStore
from golf_tee_rank.golf_rerank_ledger import GolfRerankLedgerService, SheetGenerationStore


class TestSheetGenerationIdempotency(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = TeeVaultStore(Path(self.tmp.name) / "gen.db")
        self.store = SheetGenerationStore(self.vault)
        self.ledger = GolfRerankLedgerService(self.vault)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_retry_returns_existing_snapshot_and_creates_no_second_row(self) -> None:
        first = self.store.reserve_generation("sheet-a", "c", 1, "hash-1", "req-1")
        self.assertIsNone(first)
        snapshot = self.store.complete_generation("sheet-a", {"ranked_tees": []}, ledger_seq=7)
        self.assertEqual(snapshot.generation_status, "completed")
        retry = self.store.reserve_generation("sheet-a", "c", 1, "hash-1", "req-1")
        self.assertIsNotNone(retry)
        self.assertEqual(retry.ledger_seq, 7)
        self.assertEqual(retry.result, {"ranked_tees": []})
        conn = self.vault.open_conn()
        try:
            count = conn.execute(
                "SELECT COUNT(*) AS n FROM tee_sheet_generation_snapshots WHERE sheet_id = 'sheet-a'"
            ).fetchone()["n"]
        finally:
            conn.close()
        self.assertEqual(count, 1)

    def test_epoch_crossover_rejects_appending_new_sellable_results(self) -> None:
        self.store.reserve_generation("sheet-b", "c", 1, "hash-1", "req-1")
        self.store.complete_generation("sheet-b", {"ranked_tees": ["tee_1"]}, ledger_seq=1)
        with self.assertRaises(SheetGenerationConflictFault):
            self.store.reserve_generation("sheet-b", "c", 2, "hash-2", "req-1")

    def test_payload_drift_on_same_sheet_is_rejected(self) -> None:
        self.store.reserve_generation("sheet-c", "c", 1, "hash-1", "req-1")
        self.store.complete_generation("sheet-c", {"ranked_tees": []}, ledger_seq=2)
        with self.assertRaises(SheetGenerationConflictFault):
            self.store.reserve_generation("sheet-c", "c", 1, "hash-1", "req-drifted")

    def test_ledger_service_load_round_trips_snapshot(self) -> None:
        self.ledger.reserve_generation("sheet-d", "c", 1, "hash-1", "req-1")
        self.ledger.complete_generation("sheet-d", {"ranked_tees": ["tee_9"]}, ledger_seq=3)
        loaded = self.ledger.load_generation("sheet-d")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.request_hash, "req-1")
        self.assertEqual(loaded.result, {"ranked_tees": ["tee_9"]})


if __name__ == "__main__":
    unittest.main()
