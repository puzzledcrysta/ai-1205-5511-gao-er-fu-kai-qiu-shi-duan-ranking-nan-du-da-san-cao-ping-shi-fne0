from __future__ import annotations

import json
import time
from typing import Any

from golf_tee_rank.core.tee_sqlite_vault import (
    SheetGenerationConflictFault,
    TeeVaultStore,
)
from golf_tee_rank.golf_rerank_ledger.contracts import SheetGenerationSnapshot

STATUS_RESERVED = "reserved"
STATUS_COMPLETED = "completed"


class SheetGenerationStore:
    """Idempotent per-sheet generation ledger guarding concurrent strategy cutovers.

    A sheet_id has exactly one authoritative generation. Retries of the same request
    replay the original valid result (no extra ranking rows, no extra ledger entries);
    a request carrying a different payload or arriving under another epoch is rejected
    so a stale strategy can never append fresh sellable results to an existing sheet.
    """

    def __init__(self, vault: TeeVaultStore) -> None:
        self._vault = vault

    @staticmethod
    def _hydrate(row: Any) -> SheetGenerationSnapshot:
        result_raw = row["result_json"]
        return SheetGenerationSnapshot(
            sheet_id=str(row["sheet_id"]),
            course_id=str(row["course_id"]),
            epoch_num=int(row["epoch_num"]),
            config_hash=str(row["config_hash"]),
            request_hash=str(row["request_hash"]),
            generation_status=str(row["generation_status"]),
            result=json.loads(result_raw) if result_raw else None,
            ledger_seq=int(row["ledger_seq"]) if row["ledger_seq"] is not None else None,
            created_ts=int(row["created_ts"]),
            updated_ts=int(row["updated_ts"]),
        )

    def reserve_generation(
        self,
        sheet_id: str,
        course_id: str,
        epoch_num: int,
        config_hash: str,
        request_hash: str,
        now_ts: int | None = None,
    ) -> SheetGenerationSnapshot | None:
        """Insert a reservation or return the existing snapshot for an identical request.

        Returns None when a new reservation was created. A completed/in-flight row with
        the same (epoch, request_hash) is returned for replay; any mismatch raises.
        """
        ts_val = int(time.time()) if now_ts is None else int(now_ts)
        conn = self._vault.open_conn()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT * FROM tee_sheet_generation_snapshots WHERE sheet_id = ?",
                (sheet_id,),
            ).fetchone()
            if row is not None:
                snapshot = self._hydrate(row)
                if snapshot.epoch_num != epoch_num or snapshot.config_hash != config_hash:
                    raise SheetGenerationConflictFault(
                        f"Sheet {sheet_id} was generated under epoch {snapshot.epoch_num}"
                        f"({snapshot.config_hash}); refusing new sellable results under epoch"
                        f" {epoch_num}({config_hash})"
                    )
                if snapshot.request_hash != request_hash:
                    raise SheetGenerationConflictFault(
                        f"Sheet {sheet_id} request payload changed (request_hash mismatch);"
                        " the original valid result remains authoritative"
                    )
                conn.execute("COMMIT;")
                return snapshot
            conn.execute(
                """
                INSERT INTO tee_sheet_generation_snapshots (
                    sheet_id, course_id, epoch_num, config_hash, request_hash,
                    generation_status, result_json, ledger_seq, created_ts, updated_ts
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)
                """,
                (sheet_id, course_id, epoch_num, config_hash, request_hash,
                 STATUS_RESERVED, ts_val, ts_val),
            )
            conn.execute("COMMIT;")
            return None
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def complete_generation(
        self,
        sheet_id: str,
        result: dict[str, Any],
        ledger_seq: int | None,
        now_ts: int | None = None,
    ) -> SheetGenerationSnapshot:
        ts_val = int(time.time()) if now_ts is None else int(now_ts)
        conn = self._vault.open_conn()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT * FROM tee_sheet_generation_snapshots WHERE sheet_id = ?",
                (sheet_id,),
            ).fetchone()
            if row is None:
                raise SheetGenerationConflictFault(
                    f"Cannot complete unknown sheet generation {sheet_id}"
                )
            conn.execute(
                """
                UPDATE tee_sheet_generation_snapshots
                SET generation_status = ?, result_json = ?, ledger_seq = ?, updated_ts = ?
                WHERE sheet_id = ?
                """,
                (STATUS_COMPLETED, json.dumps(result, ensure_ascii=False, sort_keys=True),
                 ledger_seq, ts_val, sheet_id),
            )
            conn.execute("COMMIT;")
            refreshed = conn.execute(
                "SELECT * FROM tee_sheet_generation_snapshots WHERE sheet_id = ?",
                (sheet_id,),
            ).fetchone()
            return self._hydrate(refreshed)
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def load_generation(self, sheet_id: str) -> SheetGenerationSnapshot | None:
        conn = self._vault.open_conn()
        try:
            row = conn.execute(
                "SELECT * FROM tee_sheet_generation_snapshots WHERE sheet_id = ?",
                (sheet_id,),
            ).fetchone()
            return self._hydrate(row) if row is not None else None
        finally:
            conn.close()
