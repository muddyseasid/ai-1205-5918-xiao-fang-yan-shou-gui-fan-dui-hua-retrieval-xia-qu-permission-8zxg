"""Standard-library ThreadingHTTPServer JSON API and pure-Python request dispatcher."""

from __future__ import annotations

import argparse
import json
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .citation_grounding_check import CitationGroundingCheckService
from .clause_hybrid_retriever import ClauseHybridRetrieverService, RetrievalRequest
from .code_revision_chain import CodeRevisionChainService, RevisionFilterRequest
from .core import FireRagError, FireWalStore, utc_now_iso
from .district_acl_pruner import AclPruneRequest, DistrictAclPrunerService, InspectorPrincipal
from .fire_corpus_version_db import (
    FireCorpusVersionDbService,
    ReviseClauseRequest,
    RevokeClauseRequest,
    RollbackVersionRequest,
)
from .fire_dialog_rewriter import DialogRewriteRequest, FireDialogRewriterService
from .fire_rag_transcript import FireRagTranscriptService, TranscriptAssembleRequest


class FireRagRouter:
    """Pure-Python JSON router orchestrating the 7 fire-code RAG subsystems."""

    ROUTES: tuple[dict[str, str], ...] = (
        {"method": "GET", "path": "/healthz", "description": "Service and active corpus version health"},
        {"method": "GET", "path": "/routes", "description": "List available JSON HTTP endpoints"},
        {"method": "POST", "path": "/api/v1/fire-rag/ask", "description": "Run multi-turn fire-code RAG with ACL pre-pruning"},
        {"method": "POST", "path": "/api/v1/fire-rag/corpus/revise", "description": "Revise or revoke clause with optimistic lock"},
        {"method": "POST", "path": "/api/v1/fire-rag/corpus/rollback", "description": "Rollback corpus to prior snapshot revision"},
        {"method": "GET", "path": "/api/v1/fire-rag/transcripts/recent", "description": "Fetch recent traceable verification transcripts"},
    )

    def __init__(self, db_path: str | Path | None = None, sample_dir: str | Path | None = None) -> None:
        self.store = FireWalStore(db_path=db_path)
        self.store.ensure_seeded(sample_dir=sample_dir)
        self.defaults = self.store.load_defaults_config()

        self.rewriter = FireDialogRewriterService()
        self.acl_pruner = DistrictAclPrunerService(store=self.store)
        self.revision_chain = CodeRevisionChainService(store=self.store)
        ret_cfg = self.defaults.get("retrieval", {})
        self.retriever = ClauseHybridRetrieverService(
            sparse_weight=float(ret_cfg.get("sparse_weight", 0.58)),
            dense_weight=float(ret_cfg.get("dense_weight", 0.42)),
            clause_number_boost=float(ret_cfg.get("clause_number_boost", 3.5)),
        )
        self.grounding = CitationGroundingCheckService()
        self.transcripts = FireRagTranscriptService(store=self.store)
        self.version_db = FireCorpusVersionDbService(
            store=self.store,
            acl_pruner=self.acl_pruner,
            revision_chain=self.revision_chain,
            transcript_service=self.transcripts,
        )

    def ask_pipeline(self, payload: dict[str, Any], export_path: str | Path | None = None) -> dict[str, Any]:
        """Execute full 7-module conversational fire-code inspection retrieval pipeline."""
        utterance = str(payload.get("query") or payload.get("utterance") or "").strip()
        if not utterance:
            raise ValueError("query/utterance must be non-empty")

        session_id = str(payload.get("session_id") or f"sess-{uuid.uuid4().hex[:8]}")
        history = tuple(str(t) for t in payload.get("history_turns", []))
        brigade_id = str(payload.get("brigade_id") or "HZ-ZHIDUI-01")
        battalion_id = str(payload.get("battalion_id") or "XH-DADUI-01")
        role = str(payload.get("role") or "FIELD_INSPECTOR")
        inspector_id = str(payload.get("inspector_id") or "inspector-cli")
        query_time = str(payload.get("query_time") or utc_now_iso())
        expected_hash = str(payload.get("expected_config_hash") or "")

        meta = self.store.get_meta()
        active_rev = int(meta["revision"])
        active_hash = str(meta["config_hash"])
        if expected_hash and expected_hash != active_hash:
            raise FireRagError(
                f"Caller expected config_hash {expected_hash} != active {active_hash}",
                reason_code="STALE_CONFIG_HASH_MISMATCH",
                status_code=409,
            )

        rewrite_res = self.rewriter.rewrite(
            DialogRewriteRequest(session_id=session_id, utterance=utterance, history_turns=history)
        )

        principal = InspectorPrincipal(
            brigade_id=brigade_id,
            battalion_id=battalion_id,
            role=role,
            inspector_id=inspector_id,
        )
        acl_res = self.acl_pruner.prune(
            AclPruneRequest(principal=principal, expected_config_hash=active_hash)
        )

        rev_res = self.revision_chain.filter_effective(
            RevisionFilterRequest(
                query_time=query_time,
                allowed_clause_ids=acl_res.authorized_clause_ids,
                expected_config_hash=active_hash,
            )
        )

        ret_cfg = self.defaults.get("retrieval", {})
        retrieval_res = self.retriever.retrieve(
            RetrievalRequest(
                rewritten_query=rewrite_res.rewritten_query,
                authorized_active_clauses=rev_res.active_clauses,
                config_hash=active_hash,
                top_k=int(payload.get("top_k") or ret_cfg.get("top_k", 5)),
                temperature=float(ret_cfg.get("calibration_temperature", 1.35)),
                ood_energy_threshold=float(ret_cfg.get("ood_energy_threshold", 0.45)),
                ood_min_alignment=float(ret_cfg.get("ood_min_alignment", 0.40)),
            )
        )

        all_clauses = tuple(self.store.load_all_clauses())
        grounding_res = self.grounding.synthesize_and_verify(
            retrieval_result=retrieval_res,
            active_clauses=rev_res.active_clauses,
            all_clauses=all_clauses,
        )

        transcript_id = str(payload.get("transcript_id") or f"tr-{uuid.uuid4().hex[:12]}")
        record = self.transcripts.record_transcript(
            TranscriptAssembleRequest(
                transcript_id=transcript_id,
                query_time=query_time,
                corpus_revision=active_rev,
                active_config_hash=active_hash,
                rewrite_result=rewrite_res,
                acl_result=acl_res,
                revision_result=rev_res,
                retrieval_result=retrieval_res,
                grounding_result=grounding_res,
            ),
            export_path=export_path,
        )
        return record.to_dict()

    def dispatch(self, method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        """Dispatch HTTP method/path without socket binding for unit testing and server reuse."""
        parsed = urlparse(path)
        route_path = parsed.path
        query_params = parse_qs(parsed.query)
        body = payload or {}

        try:
            if method == "GET" and route_path == "/healthz":
                meta = self.store.get_meta()
                return 200, {
                    "status": "ok",
                    "service": "fire-code-rag",
                    "corpus_revision": meta["revision"],
                    "config_hash": meta["config_hash"],
                }

            if method == "GET" and route_path == "/routes":
                return 200, {"routes": list(self.ROUTES)}

            if method == "POST" and route_path == "/api/v1/fire-rag/ask":
                return 200, self.ask_pipeline(body)

            if method == "POST" and route_path == "/api/v1/fire-rag/corpus/revise":
                action = str(body.get("action") or "REVISE").upper()
                if action == "REVOKE":
                    mutation = self.version_db.revoke_clause(
                        RevokeClauseRequest(
                            expected_revision=int(body["expected_revision"]),
                            clause_id=str(body["clause_id"]),
                            effective_at=str(body.get("effective_at") or utc_now_iso()),
                            actor=str(body.get("actor") or "api-supervisor"),
                            reason=str(body.get("reason") or "API条文废止"),
                        )
                    )
                else:
                    mutation = self.version_db.revise_clause(
                        ReviseClauseRequest(
                            expected_revision=int(body["expected_revision"]),
                            target_clause_id=str(body["target_clause_id"]),
                            new_clause_id=str(body["new_clause_id"]),
                            new_version_tag=str(body.get("new_version_tag") or "2026.rev"),
                            new_raw_text=str(body["new_raw_text"]),
                            effective_at=str(body.get("effective_at") or utc_now_iso()),
                            eff_to=body.get("eff_to"),
                            actor=str(body.get("actor") or "api-editor"),
                            reason=str(body.get("reason") or "API条文修订"),
                        )
                    )
                return 200, mutation.to_dict()

            if method == "POST" and route_path == "/api/v1/fire-rag/corpus/rollback":
                mutation = self.version_db.rollback_version(
                    RollbackVersionRequest(
                        expected_revision=int(body["expected_revision"]),
                        target_revision=int(body["target_revision"]),
                        actor=str(body.get("actor") or "api-supervisor"),
                        reason=str(body.get("reason") or "API版本回退"),
                    )
                )
                return 200, mutation.to_dict()

            if method == "GET" and route_path == "/api/v1/fire-rag/transcripts/recent":
                limit_vals = query_params.get("limit", ["20"])
                limit = max(1, min(100, int(limit_vals[0])))
                items = self.transcripts.recent_transcripts(limit=limit)
                return 200, {"count": len(items), "transcripts": items}

            return 404, {"error": f"Route not found: {method} {route_path}", "reason_code": "ROUTE_NOT_FOUND"}

        except FireRagError as exc:
            return exc.status_code, {"error": exc.message, "reason_code": exc.reason_code}
        except (KeyError, ValueError, TypeError) as exc:
            return 400, {"error": str(exc), "reason_code": "INVALID_REQUEST"}


def create_app(db_path: str | Path | None = None, sample_dir: str | Path | None = None) -> FireRagRouter:
    """Create initialized FireRagRouter application."""
    return FireRagRouter(db_path=db_path, sample_dir=sample_dir)


def create_http_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: str | Path | None = None,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer bound to host:port using FireRagRouter."""
    router = create_app(db_path=db_path)

    class _Handler(BaseHTTPRequestHandler):
        def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
            encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            status_code, payload = router.dispatch("GET", self.path)
            self._send_json(status_code, payload)

        def do_POST(self) -> None:
            content_len = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(content_len) if content_len > 0 else b"{}"
            try:
                parsed = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except json.JSONDecodeError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Malformed JSON: {exc}"})
                return
            status_code, payload = router.dispatch("POST", self.path, parsed)
            self._send_json(status_code, payload)

        def log_message(self, format: str, *args: Any) -> None:
            return

    return ThreadingHTTPServer((host, port), _Handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fire Code RAG HTTP Server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db-path", default=None)
    args = parser.parse_args(argv)

    server = create_http_server(host=args.host, port=args.port, db_path=args.db_path)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
