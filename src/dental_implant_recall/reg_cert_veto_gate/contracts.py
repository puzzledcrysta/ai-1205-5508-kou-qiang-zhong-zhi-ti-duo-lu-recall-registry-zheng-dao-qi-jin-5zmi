"""Contracts for NMPA registration certificates, veto verdicts, epochs, and order adjudication."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from typing import Any


# 续证事实状态（规范化后的四态）
RENEWAL_STATUS_NONE = "NONE"
RENEWAL_STATUS_PENDING = "PENDING_REVIEW"
RENEWAL_STATUS_APPROVED = "APPROVED"
RENEWAL_STATUS_REJECTED = "REJECTED"

_RENEWAL_STATUS_ALIASES: dict[str, str] = {
    "NONE": RENEWAL_STATUS_NONE,
    "NO_RENEWAL": RENEWAL_STATUS_NONE,
    "NOT_STARTED": RENEWAL_STATUS_NONE,
    "ABSENT": RENEWAL_STATUS_NONE,
    "PENDING": RENEWAL_STATUS_PENDING,
    "PENDING_REVIEW": RENEWAL_STATUS_PENDING,
    "REVIEW_PENDING": RENEWAL_STATUS_PENDING,
    "UNDER_REVIEW": RENEWAL_STATUS_PENDING,
    "IN_REVIEW": RENEWAL_STATUS_PENDING,
    "SUBMITTED": RENEWAL_STATUS_PENDING,
    "RENEWAL_SUBMITTED": RENEWAL_STATUS_PENDING,
    "RENEW_IN_PROGRESS": RENEWAL_STATUS_PENDING,
    "APPROVED": RENEWAL_STATUS_APPROVED,
    "GRANTED": RENEWAL_STATUS_APPROVED,
    "RENEWED": RENEWAL_STATUS_APPROVED,
    "RENEWAL_APPROVED": RENEWAL_STATUS_APPROVED,
    "RENEWAL_GRANTED": RENEWAL_STATUS_APPROVED,
    "ACCEPTED": RENEWAL_STATUS_APPROVED,
    "REJECTED": RENEWAL_STATUS_REJECTED,
    "DENIED": RENEWAL_STATUS_REJECTED,
    "REFUSED": RENEWAL_STATUS_REJECTED,
    "RENEWAL_REJECTED": RENEWAL_STATUS_REJECTED,
}

# 临期续证/台账缺登新增确定性裁决码
CERT_LEDGER_MISSING = "CERT_LEDGER_MISSING"
CERT_RENEWAL_REJECTED = "CERT_RENEWAL_REJECTED"
CERT_NEAR_EXPIRY_RENEWAL_PENDING = "CERT_NEAR_EXPIRY_RENEWAL_PENDING"
CATALOG_MASTER_MISSING = "CATALOG_MASTER_MISSING"

# 非否决性保留口径码（写入 advisory_codes 与审计单）
ADVISORY_NEAR_PENDING_COVERED = "NEAR_EXPIRY_PENDING_COVERED_RETAINED"
ADVISORY_NEAR_APPROVED = "NEAR_EXPIRY_RENEWAL_APPROVED_RETAINED"
ADVISORY_NEAR_NO_RENEWAL_COVERED = "NEAR_EXPIRY_COVERED_RETAINED"

ADMISSION_ADMITTED = "ADMITTED"
ADMISSION_BLOCKED = "BLOCKED"

GATE_CRITERIA_ID = "NMPA-NEAR-EXPIRY-RENEWAL-LEDGER-V1"


def normalize_renewal_status(raw: Any) -> str:
    """Normalize heterogeneous renewal status vocabulary to the canonical four states."""
    if raw is None:
        return RENEWAL_STATUS_NONE
    text = str(raw).strip().upper().replace(" ", "_").replace("-", "_")
    return _RENEWAL_STATUS_ALIASES.get(text, RENEWAL_STATUS_NONE)


def _as_optional_int(raw: dict[str, Any], keys: tuple[str, ...]) -> int | None:
    for key in keys:
        if key in raw and raw[key] is not None:
            try:
                return int(raw[key])
            except (TypeError, ValueError):
                continue
    return None


@dataclasses.dataclass(frozen=True)
class NmpaCertificateEntry:
    cert_no: str
    fixture_id: str
    valid_until_ts: int
    recalled_batch: bool
    scope_approved: bool
    storage_hold: bool
    # 临期续证事实（旧台账/旧报文缺省为 NONE，保持向后兼容）
    renewal_status: str = RENEWAL_STATUS_NONE
    renewal_submitted_ts: int | None = None
    renewal_decision_ts: int | None = None
    renewed_valid_until_ts: int | None = None
    renewal_expected_decision_ts: int | None = None

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> NmpaCertificateEntry:
        renewal_status = normalize_renewal_status(raw.get("renewal_status"))
        # 布尔快捷事实：renewal_pending / renewal_approved / renewed
        if renewal_status == RENEWAL_STATUS_NONE:
            if bool(raw.get("renewal_pending", raw.get("renewal_in_review", False))):
                renewal_status = RENEWAL_STATUS_PENDING
            elif bool(raw.get("renewal_approved", raw.get("renewed", raw.get("renewal_granted", False)))):
                renewal_status = RENEWAL_STATUS_APPROVED
            elif bool(raw.get("renewal_rejected", raw.get("renewal_denied", False))):
                renewal_status = RENEWAL_STATUS_REJECTED
        return cls(
            cert_no=str(raw["cert_no"]).strip().upper(),
            fixture_id=str(raw["fixture_id"]).strip().upper(),
            valid_until_ts=int(raw["valid_until_ts"]),
            recalled_batch=bool(raw.get("recalled_batch", False)),
            scope_approved=bool(raw.get("scope_approved", True)),
            storage_hold=bool(raw.get("storage_hold", False)),
            renewal_status=renewal_status,
            renewal_submitted_ts=_as_optional_int(
                raw, ("renewal_submitted_ts", "renewal_submit_ts", "renewal_applied_ts", "renewal_filed_ts")
            ),
            renewal_decision_ts=_as_optional_int(
                raw, ("renewal_decision_ts", "renewal_decided_ts", "renewal_result_ts")
            ),
            renewed_valid_until_ts=_as_optional_int(
                raw,
                ("renewed_valid_until_ts", "renewal_new_valid_until_ts", "new_valid_until_ts",
                 "renewal_valid_until_ts", "renewed_until_ts"),
            ),
            renewal_expected_decision_ts=_as_optional_int(
                raw,
                ("renewal_expected_decision_ts", "renewal_deadline_ts", "renewal_review_deadline_ts",
                 "renewal_expected_decision_at"),
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclasses.dataclass(frozen=True)
class CertVetoDecision:
    fixture_id: str
    cert_no: str
    vetoed: bool
    severity_code: str
    matched_rules: tuple[str, ...]
    valid_until_ts: int
    # 订单时刻裁定的附加口径（发布期裁决默认 ADMITTED/BLOCKED 且无明细）
    admission: str = ADMISSION_BLOCKED
    advisory_codes: tuple[str, ...] = ()
    detail: dict[str, Any] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True)
class CertEpochSnapshot:
    cert_epoch: int
    edition_name: str
    config_hash: str
    optimistic_ver: int
    vetoed_fixtures: frozenset[str]
    decisions: dict[str, CertVetoDecision]
    eval_ts: int
    # 活跃版次的完整证照事实（含续证字段），重启恢复与订单时刻复裁依赖它
    entry_facts: dict[str, NmpaCertificateEntry] | None = None
    idempotent_replay: bool = False


@dataclasses.dataclass(frozen=True)
class OrderGateContext:
    """诊所下单时刻的裁定上下文：采购时刻 + 可选手术日/备货覆盖窗口。"""

    purchase_ts: int
    surgery_ts: int | None = None
    stock_cover_seconds: int | None = None
    purchase_ts_source: str = "request"

    @classmethod
    def from_request(
        cls,
        doc: dict[str, Any],
        logged_ts: int,
        ledger_eval_ts: int | None = None,
    ) -> OrderGateContext:
        purchase_ts = _as_optional_int(
            doc,
            ("purchase_ts", "order_ts", "procurement_ts", "buy_ts", "purchase_at_ts", "ordered_ts"),
        )
        source = "request"
        if purchase_ts is None:
            # 未显式给出采购时刻时，以台账版次 as-of 时刻为裁定锚点，
            # 保证同一版次内重放（仅 logged_ts 不同）裁定与缓存键稳定。
            purchase_ts = int(ledger_eval_ts if ledger_eval_ts is not None else logged_ts)
            source = "ledger_eval_ts" if ledger_eval_ts is not None else "logged_ts"
        surgery_ts = _as_optional_int(
            doc,
            ("surgery_ts", "surgery_date_ts", "operation_ts", "operation_date_ts",
             "procedure_ts", "implantation_ts", "use_by_ts"),
        )
        cover = _as_optional_int(
            doc,
            ("stock_cover_seconds", "stock_horizon_seconds", "coverage_seconds",
             "renewal_pending_cover_seconds", "safe_stock_seconds"),
        )
        return cls(
            purchase_ts=purchase_ts,
            surgery_ts=surgery_ts,
            stock_cover_seconds=cover,
            purchase_ts_source=source,
        )

    def resolved_cover_seconds(self, policy_cover_seconds: int) -> int:
        return int(self.stock_cover_seconds if self.stock_cover_seconds is not None else policy_cover_seconds)

    def coverage_deadline_ts(self, policy_cover_seconds: int) -> int:
        if self.surgery_ts is not None:
            return int(self.surgery_ts)
        return self.purchase_ts + self.resolved_cover_seconds(policy_cover_seconds)

    def fingerprint(self, policy_params: dict[str, Any]) -> str:
        blob = json.dumps(
            {
                "purchase_ts": self.purchase_ts,
                "surgery_ts": self.surgery_ts,
                "stock_cover_seconds": self.stock_cover_seconds,
                "purchase_ts_source": self.purchase_ts_source,
                "policy": policy_params,
            },
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(blob).hexdigest()[:16]


@dataclasses.dataclass(frozen=True)
class OrderGateResult:
    context: OrderGateContext
    coverage_deadline_ts: int
    criteria_id: str
    criteria_summary: str
    policy_params: dict[str, Any]
    decisions: dict[str, CertVetoDecision]
    vetoed_fixtures: frozenset[str]
    severity_map: dict[str, str]
    admitted_fixtures: tuple[str, ...]
    adjudication_rows: tuple[dict[str, Any], ...]
    cache_fragment: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "criteria_id": self.criteria_id,
            "criteria_summary": self.criteria_summary,
            "purchase_ts": self.context.purchase_ts,
            "purchase_ts_source": self.context.purchase_ts_source,
            "surgery_ts": self.context.surgery_ts,
            "stock_cover_seconds": self.context.stock_cover_seconds,
            "coverage_deadline_ts": self.coverage_deadline_ts,
            "policy": self.policy_params,
            "vetoed_fixtures": sorted(self.vetoed_fixtures),
            "admitted_fixtures": list(self.admitted_fixtures),
            "severity_map": dict(sorted(self.severity_map.items())),
            "adjudication": list(self.adjudication_rows),
        }

    def criteria_payload(self) -> dict[str, Any]:
        from dental_implant_recall.reg_cert_veto_gate.renewal_policy import GATE_RULE_STATEMENTS

        return {
            "criteria_id": self.criteria_id,
            "criteria_title": "注册证临期续证与台账缺登裁定口径",
            "criteria_summary": self.criteria_summary,
            "decision_basis": self.criteria_summary,
            "policy_basis": self.criteria_summary,
            "purchase_ts": self.context.purchase_ts,
            "purchase_ts_source": self.context.purchase_ts_source,
            "surgery_ts": self.context.surgery_ts,
            "stock_cover_seconds": self.context.stock_cover_seconds,
            "coverage_deadline_ts": self.coverage_deadline_ts,
            "policy": dict(self.policy_params),
            "rules": [{"code": code, "statement": statement} for code, statement in GATE_RULE_STATEMENTS],
            "adjudication": list(self.adjudication_rows),
        }
