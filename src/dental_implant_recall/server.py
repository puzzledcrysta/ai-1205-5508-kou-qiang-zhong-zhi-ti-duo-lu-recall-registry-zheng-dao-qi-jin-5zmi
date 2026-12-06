"""Standard-library ThreadingHTTPServer API for dental_implant_recall."""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import tempfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from dental_implant_recall import DentalImplantProcurementEngine
from dental_implant_recall.core import DentalRecallError


class DentalApiDispatcher:
    """Endpoint registry and JSON response envelope builder for dental implant recall."""

    def __init__(self, engine: DentalImplantProcurementEngine) -> None:
        self.engine = engine
        if not self.engine.implant_catalog:
            skus_doc = self.engine.load_sample_doc("implant_skus.json")
            self.engine.load_implant_master(
                raw_implants=skus_doc["implants"],
                alias_equivalences=skus_doc["alias_equivalences"],
                clinic_orders=skus_doc["clinic_orders"],
            )
        self._endpoints: dict[tuple[str, str], tuple[str, Callable[[dict[str, Any]], tuple[int, dict[str, Any]]]]] = {
            ("GET", "/healthz"): ("Service health and cert head", self._ep_healthz),
            ("GET", "/routes"): ("API route inventory", self._ep_routes),
            ("POST", "/dental/v1/recall"): ("Multi-channel implant recall with NMPA gating", self._ep_recall),
            ("POST", "/dental/v1/certs/publish"): ("Publish NMPA certificate ledger epoch", self._ep_publish_certs),
            ("POST", "/dental/v1/certs/revoke"): ("Revoke or expire specific implant batches", self._ep_revoke_certs),
            ("POST", "/dental/v1/gate/adjudicate"): ("Order-time near-expiry renewal and ledger-missing ruling", self._ep_adjudicate_gate),
            ("POST", "/dental/v1/aliases/normalize"): ("Normalize diameter and brand aliases", self._ep_normalize_aliases),
            ("POST", "/dental/v1/eval/metrics"): ("Evaluate compliant recall pool metrics", self._ep_eval_metrics),
            ("GET", "/dental/v1/audit/records"): ("Fetch NMPA exclusion audit records", self._ep_audit_records),
        }

    def dispatch(self, method: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        clean = path.split("?", 1)[0]
        entry = self._endpoints.get((method, clean))
        if entry is None:
            return HTTPStatus.NOT_FOUND, {"ok": False, "code": "UNKNOWN_ENDPOINT", "data": {"path": clean}}
        _, fn = entry
        try:
            status, data = fn(body)
            return status, {"ok": True, "code": "SUCCESS", "data": data}
        except DentalRecallError as exc:
            st = HTTPStatus.CONFLICT if "LOCK" in exc.err_tag or "DUPLICATE" in exc.err_tag else HTTPStatus.BAD_REQUEST
            return st, {"ok": False, "code": exc.err_tag, "data": {"summary": exc.summary}}
        except (KeyError, ValueError, json.JSONDecodeError) as exc:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "code": "BAD_INPUT", "data": {"summary": str(exc)}}

    def _ep_healthz(self, _: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        active = self.engine.sync_active_epoch()
        return HTTPStatus.OK, {
            "service": "dental_implant_recall",
            "cert_head": self.engine.cert_gate.current_head(),
            "active_epoch_restored": active is not None,
            "active_cert_epoch": (
                {
                    "cert_epoch": active.cert_epoch,
                    "edition_name": active.edition_name,
                    "config_hash": active.config_hash,
                    "optimistic_ver": active.optimistic_ver,
                    "vetoed_fixture_count": len(active.vetoed_fixtures),
                }
                if active is not None
                else None
            ),
        }

    def _ep_routes(self, _: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return HTTPStatus.OK, {
            "routes": [
                {"method": m, "path": p, "description": desc}
                for (m, p), (desc, _) in sorted(self._endpoints.items())
            ]
        }

    def _ep_recall(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        merged, deb, aud = self.engine.recall_for_clinic(
            query_doc=body,
            logged_ts=int(body.get("logged_ts", 1768000200)),
            top_k=int(body.get("top_k", 10)),
            use_cache=bool(body.get("use_cache", True)),
        )
        return HTTPStatus.OK, {
            "cert_epoch": deb.cert_epoch,
            "config_hash": deb.config_hash,
            "gate_status": deb.gate_status,
            "from_cache": deb.from_cache,
            "merged_count": len(merged.items),
            "compliant_choices": [c.to_dict() for c in deb.compliant_choices],
            "vetoed_fixtures": list(deb.vetoed_fixtures),
            "gate_criteria": aud.gate_criteria,
            "adjudication": list(aud.adjudication),
            "order_gate_consistent": aud.order_gate_consistent,
            "audit": aud.to_dict(),
        }

    def _ep_publish_certs(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        snap = self.engine.publish_nmpa_certs(
            edition_name=str(body["edition_name"]),
            raw_certs=body["certificates"],
            eval_ts=int(body.get("eval_ts", 1768000000)),
            expected_optimistic_ver=body.get("expected_optimistic_ver"),
            idempotency_key=body.get("idempotency_key"),
        )
        return HTTPStatus.OK, {
            "cert_epoch": snap.cert_epoch,
            "edition_name": snap.edition_name,
            "config_hash": snap.config_hash,
            "optimistic_ver": snap.optimistic_ver,
            "idempotent_replay": snap.idempotent_replay,
            "vetoed_fixtures": sorted(snap.vetoed_fixtures),
        }

    def _ep_revoke_certs(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        eval_ts = int(body.get("eval_ts", 1768001000))
        renewal_keys = (
            "renewal_status",
            "renewal_submitted_ts",
            "renewal_decision_ts",
            "renewed_valid_until_ts",
            "renewal_expected_decision_ts",
            "renewal_pending",
            "renewal_approved",
            "renewed",
            "renewal_rejected",
        )
        revoked_certs = []
        for item in body["revocations"]:
            cert = {
                "cert_no": str(item.get("cert_no", "NMPA-REVOKED")),
                "fixture_id": str(item["fixture_id"]),
                "valid_until_ts": int(item.get("valid_until_ts", eval_ts - 10)),
                "recalled_batch": bool(item.get("recalled_batch", True)),
                "scope_approved": bool(item.get("scope_approved", False)),
                "storage_hold": bool(item.get("storage_hold", False)),
            }
            for key in renewal_keys:
                if key in item and item[key] is not None:
                    cert[key] = item[key]
            revoked_certs.append(cert)
        snap = self.engine.publish_nmpa_certs(
            edition_name=str(body["edition_name"]),
            raw_certs=revoked_certs,
            eval_ts=eval_ts,
            expected_optimistic_ver=body.get("expected_optimistic_ver"),
            idempotency_key=body.get("idempotency_key"),
        )
        return HTTPStatus.OK, {
            "cert_epoch": snap.cert_epoch,
            "config_hash": snap.config_hash,
            "optimistic_ver": snap.optimistic_ver,
            "idempotent_replay": snap.idempotent_replay,
            "vetoed_fixtures": sorted(snap.vetoed_fixtures),
        }

    def _ep_adjudicate_gate(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        candidate_ids = (
            body.get("fixture_ids")
            or body.get("candidate_fixtures")
            or body.get("candidates")
            or body.get("fixtures")
            or []
        )
        if isinstance(candidate_ids, str):
            candidate_ids = [candidate_ids]
        normalized_ids: list[str] = []
        for item in candidate_ids:
            if isinstance(item, dict):
                fid = item.get("fixture_id") or item.get("id")
                if fid is not None:
                    normalized_ids.append(str(fid))
            else:
                normalized_ids.append(str(item))
        logged_ts = int(body.get("logged_ts", body.get("purchase_ts", 0)))
        result = self.engine.adjudicate_order(
            query_doc=body,
            candidate_fixture_ids=normalized_ids,
            logged_ts=logged_ts,
        )
        return HTTPStatus.OK, result.to_dict()

    def _ep_normalize_aliases(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if "alias_equivalences" in body:
            self.engine.lex_channel.load_alias_equivalences(body["alias_equivalences"])
        terms = [str(t) for t in body.get("terms", ())]
        return HTTPStatus.OK, {
            "normalized": {t: self.engine.lex_channel.canonicalize_spec(t) for t in terms},
        }

    def _ep_eval_metrics(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        pools, metrics = self.engine.evaluate_clinic_queries(
            queries=body["queries"],
            logged_ts=int(body.get("logged_ts", 1768000500)),
            k=int(body.get("k", 5)),
        )
        return HTTPStatus.OK, {
            "metrics": dataclasses.asdict(metrics),
            "gate_statuses": [p.gate_status for p in pools],
        }

    def _ep_audit_records(self, _: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return HTTPStatus.OK, {
            "audits": self.engine.fulfill_logger.list_audits(),
            "cert_editions": self.engine.cert_gate.list_editions(),
        }


def start_dental_http_server(
    address: str = "127.0.0.1",
    port: int = 8000,
    ledger_path: str | Path | None = None,
    audit_dir: str | Path | None = None,
) -> ThreadingHTTPServer:
    db = ledger_path or os.environ.get("DENTAL_CERT_DB")
    aud = audit_dir or os.environ.get("DENTAL_AUDIT_DIR")
    if not db:
        tmp = tempfile.mkdtemp(prefix="dental_srv_")
        db = str(Path(tmp) / "dental_certs.db")
        aud = aud or str(Path(tmp) / "audits")
    engine = DentalImplantProcurementEngine(ledger_path=db, audit_dir=aud)
    dispatcher = DentalApiDispatcher(engine)

    class DentalHttpHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _handle_req(self, method: str) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except json.JSONDecodeError:
                status, payload = HTTPStatus.BAD_REQUEST, {"ok": False, "code": "INVALID_JSON", "data": {}}
            else:
                status, payload = dispatcher.dispatch(method, self.path, body)
            resp_bytes = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(resp_bytes)))
            self.end_headers()
            self.wfile.write(resp_bytes)

        def do_GET(self) -> None:  # noqa: N802
            self._handle_req("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._handle_req("POST")

    return ThreadingHTTPServer((address, port), DentalHttpHandler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dental implant recall HTTP API server")
    parser.add_argument("--address", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    parser.add_argument("--ledger", default=None)
    parser.add_argument("--audit-dir", default=None)
    args = parser.parse_args(argv)

    srv = start_dental_http_server(
        address=args.address,
        port=args.port,
        ledger_path=args.ledger,
        audit_dir=args.audit_dir,
    )
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
