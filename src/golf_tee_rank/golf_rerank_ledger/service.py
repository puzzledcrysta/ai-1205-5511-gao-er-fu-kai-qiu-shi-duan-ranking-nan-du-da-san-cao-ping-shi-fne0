from __future__ import annotations

from golf_tee_rank.core.tee_sqlite_vault import TeeVaultStore
from golf_tee_rank.golf_rerank_ledger.contracts import (
    SheetGenerationSnapshot,
    TeeBucketMetrics,
    TeeLedgerEntry,
)
from golf_tee_rank.golf_rerank_ledger.sheet_generation_store import SheetGenerationStore
from golf_tee_rank.golf_rerank_ledger.tee_eval_metrics import TeeEvalMetricsEngine
from golf_tee_rank.par_tier_spread.contracts import SpreadTeePosition


class GolfRerankLedgerService:
    """Public service for evaluating tee-sheet reranking buckets and recording WAL ledger entries."""

    def __init__(self, vault: TeeVaultStore | None = None) -> None:
        self._vault = vault
        self._engine = TeeEvalMetricsEngine()
        self._generation_store = SheetGenerationStore(vault) if vault is not None else None

    def reserve_generation(
        self,
        sheet_id: str,
        course_id: str,
        epoch_num: int,
        config_hash: str,
        request_hash: str,
        now_ts: int | None = None,
    ) -> SheetGenerationSnapshot | None:
        if self._generation_store is None:
            return None
        return self._generation_store.reserve_generation(
            sheet_id=sheet_id,
            course_id=course_id,
            epoch_num=epoch_num,
            config_hash=config_hash,
            request_hash=request_hash,
            now_ts=now_ts,
        )

    def complete_generation(
        self,
        sheet_id: str,
        result: dict,
        ledger_seq: int | None,
        now_ts: int | None = None,
    ) -> SheetGenerationSnapshot:
        if self._generation_store is None:
            raise RuntimeError("Sheet generation persistence requires a TeeVaultStore")
        return self._generation_store.complete_generation(sheet_id, result, ledger_seq, now_ts=now_ts)

    def load_generation(self, sheet_id: str) -> SheetGenerationSnapshot | None:
        if self._generation_store is None:
            return None
        return self._generation_store.load_generation(sheet_id)

    def record_bucket_eval(
        self,
        sheet_id: str,
        course_id: str,
        positions: list[SpreadTeePosition],
        closed_count: int,
        relevant_ids: list[str] | set[str],
        epoch_num: int,
        config_hash: str,
        top_k: int = 8,
        persist: bool = True,
        now_ts: int | None = None,
    ) -> tuple[TeeBucketMetrics, int | None]:
        metrics = self._engine.evaluate_sheet(
            sheet_id=sheet_id,
            positions=positions,
            closed_count=closed_count,
            relevant_ids=set(relevant_ids),
            epoch_num=epoch_num,
            config_hash=config_hash,
            top_k=top_k,
        )
        seq: int | None = None
        if persist and self._vault is not None:
            seq = self._engine.insert_ledger(
                vault=self._vault,
                course_id=course_id,
                metrics=metrics,
                now_ts=now_ts,
            )
        return metrics, seq

    def recent_entries(self, limit: int = 20) -> list[TeeLedgerEntry]:
        if self._vault is None:
            return []
        return self._engine.query_ledger(self._vault, limit=limit)
