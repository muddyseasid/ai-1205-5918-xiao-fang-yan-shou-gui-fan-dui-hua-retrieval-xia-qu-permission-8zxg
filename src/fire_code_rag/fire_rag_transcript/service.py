"""Service facade for transcript persistence, atomic JSON export, and hash invalidation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..core import FireWalStore
from .contracts import TranscriptAssembleRequest, TranscriptExportResult, TranscriptRecord
from .transcript_ledger import (
    TranscriptLedgerCache,
    assemble_transcript_record,
    export_record_atomic,
)


class FireRagTranscriptService:
    """Persists and exports traceable inspection verification transcripts bound to config_hash."""

    def __init__(self, store: FireWalStore | None = None) -> None:
        self.store = store
        self._cache = TranscriptLedgerCache()

    def on_corpus_config_updated(self, new_revision: int, new_config_hash: str) -> None:
        """Broadcast hook invoked when corpus version changes; invalidates transcript summary cache."""
        _ = new_revision
        self._cache.invalidate(new_config_hash)

    @property
    def cache_invalidations(self) -> int:
        return self._cache.invalidations

    @property
    def active_config_hash(self) -> str:
        return self._cache.active_config_hash

    def record_transcript(
        self,
        request: TranscriptAssembleRequest,
        export_path: str | Path | None = None,
    ) -> TranscriptRecord:
        """Assemble, validate config_hash parity, persist to SQLite WAL, and optionally export JSON."""
        record = assemble_transcript_record(request)
        if self.store is not None:
            self.store.insert_transcript(
                transcript_id=record.transcript_id,
                session_id=record.session_id,
                brigade_id=record.brigade_id,
                battalion_id=record.battalion_id,
                role=record.role,
                corpus_revision=record.corpus_revision,
                config_hash=record.config_hash,
                status_code=record.status_code,
                payload=record.payload,
            )
        self._cache.active_config_hash = record.config_hash
        self._cache.cached_ids.append(record.transcript_id)
        if export_path is not None:
            export_record_atomic(record, export_path)
        return record

    def export_atomic(self, record: TranscriptRecord, output_path: str | Path) -> TranscriptExportResult:
        """Export an assembled transcript atomically to JSON."""
        return export_record_atomic(record, output_path)

    def recent_transcripts(self, limit: int = 20) -> list[dict[str, Any]]:
        """Query recent transcripts from SQLite WAL storage."""
        if self.store is None:
            return []
        return self.store.fetch_recent_transcripts(limit=limit)
