"""Contracts for dental implant fulfillment audit logs and NMPA exclusion records."""

from __future__ import annotations

import dataclasses
from typing import Any


@dataclasses.dataclass(frozen=True)
class FulfillExclusionEntry:
    fixture_id: str
    severity_code: str
    cert_no: str


@dataclasses.dataclass(frozen=True)
class ImplantFulfillAudit:
    audit_ref: str
    query_id: str
    clinic_id: str
    cert_epoch: int
    config_hash: str
    gate_status: str
    pre_gate_total: int
    compliant_fixtures: tuple[str, ...]
    exclusions: tuple[FulfillExclusionEntry, ...]
    partition_conserved: bool
    cert_compliance_ok: bool
    logged_ts: int
    audit_json_path: str | None = None
    # 审计单交待的裁定口径（临期续证/台账缺登规则、阈值、时间锚点）与逐植体裁决明细
    gate_criteria: dict[str, Any] = dataclasses.field(default_factory=dict)
    adjudication: tuple[dict[str, Any], ...] = ()
    order_gate_consistent: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "audit_ref": self.audit_ref,
            "query_id": self.query_id,
            "clinic_id": self.clinic_id,
            "cert_epoch": self.cert_epoch,
            "config_hash": self.config_hash,
            "gate_status": self.gate_status,
            "pre_gate_total": self.pre_gate_total,
            "compliant_fixtures": list(self.compliant_fixtures),
            "exclusions": [
                {"fixture_id": e.fixture_id, "severity_code": e.severity_code, "cert_no": e.cert_no}
                for e in self.exclusions
            ],
            "partition_conserved": self.partition_conserved,
            "cert_compliance_ok": self.cert_compliance_ok,
            "logged_ts": self.logged_ts,
            "audit_json_path": self.audit_json_path,
            "gate_criteria": self.gate_criteria,
            "decision_criteria": self.gate_criteria,
            "criteria_summary": (self.gate_criteria or {}).get("criteria_summary", ""),
            "adjudication": list(self.adjudication),
            "order_gate_consistent": self.order_gate_consistent,
        }
