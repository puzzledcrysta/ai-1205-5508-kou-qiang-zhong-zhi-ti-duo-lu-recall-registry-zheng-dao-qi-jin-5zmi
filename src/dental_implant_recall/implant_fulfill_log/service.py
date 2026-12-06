"""Public service facade for NMPA exclusion auditing and WAL persistence."""

from __future__ import annotations

from pathlib import Path

from dental_implant_recall.core import ImplantLedgerDB, dump_audit_json_atomic
from dental_implant_recall.dental_ips_debiaser.contracts import DebiasedImplantPool
from dental_implant_recall.fixture_lex_channel.contracts import ImplantSkuSpec
from dental_implant_recall.implant_fulfill_log.contracts import ImplantFulfillAudit
from dental_implant_recall.implant_fulfill_log.exclusion_auditor import verify_fulfillment_compliance
from dental_implant_recall.implant_rrf_merger.contracts import MergedImplantPool
from dental_implant_recall.reg_cert_veto_gate.contracts import CertEpochSnapshot


class ImplantFulfillLogService:
    """Verifies NMPA compliance exclusions and persists audit records to SQLite WAL & JSON."""

    def __init__(
        self,
        ledger: ImplantLedgerDB | None = None,
        audit_dir: str | Path | None = None,
    ) -> None:
        self._ledger = ledger
        self._audit_dir = Path(audit_dir) if audit_dir is not None else None

    def record_audit(
        self,
        merged_pool: MergedImplantPool,
        debiased_pool: DebiasedImplantPool,
        catalog: dict[str, ImplantSkuSpec],
        cert_epoch: CertEpochSnapshot | None,
        logged_ts: int,
    ) -> ImplantFulfillAudit:
        audit = verify_fulfillment_compliance(
            merged_pool=merged_pool,
            debiased_pool=debiased_pool,
            catalog=catalog,
            cert_epoch=cert_epoch,
            logged_ts=logged_ts,
        )
        json_path: str | None = None
        if self._audit_dir is not None:
            json_path = dump_audit_json_atomic(
                self._audit_dir / f"{audit.audit_ref}.json",
                audit.to_dict(),
            )
            audit = ImplantFulfillAudit(
                audit_ref=audit.audit_ref,
                query_id=audit.query_id,
                clinic_id=audit.clinic_id,
                cert_epoch=audit.cert_epoch,
                config_hash=audit.config_hash,
                gate_status=audit.gate_status,
                pre_gate_total=audit.pre_gate_total,
                compliant_fixtures=audit.compliant_fixtures,
                exclusions=audit.exclusions,
                partition_conserved=audit.partition_conserved,
                cert_compliance_ok=audit.cert_compliance_ok,
                logged_ts=audit.logged_ts,
                audit_json_path=json_path,
            )

        if self._ledger is not None:
            self._ledger.write_exclusion_audit(
                audit_ref=audit.audit_ref,
                query_id=audit.query_id,
                clinic_id=audit.clinic_id,
                cert_epoch=audit.cert_epoch,
                config_hash=audit.config_hash,
                compliant_fixtures=list(audit.compliant_fixtures),
                excluded_fixtures=[
                    {"fixture_id": e.fixture_id, "severity_code": e.severity_code, "cert_no": e.cert_no}
                    for e in audit.exclusions
                ],
                logged_ts=audit.logged_ts,
            )
        return audit

    def list_audits(self) -> list[dict]:
        if self._ledger is None:
            return []
        return self._ledger.fetch_exclusion_audits()
