"""临期续证与台账缺登的订单时刻裁定口径（确定性纯函数）。

裁定锚点是诊所下单的**采购时刻** ``purchase_ts``（P），并结合证照台账中的
**续证事实**（续证状态、提交时刻、获批新效期、预计裁决时刻）与订单声明的
手术日 / 安全备货覆盖窗口，决定临期型号能否留在可采结果：

1. 台账缺登（活跃证版次无该植体登记）→ ``CERT_LEDGER_MISSING`` 硬拦；
2. 批件召回 / 超范围 / 冷链hold 按既有严重度优先序裁决；
3. ``P >= valid_until_ts`` 自然到期，即刻 ``CERT_EXPIRED`` 拦下（边界含等号）；
4. 尚未过期且落入临期窗口时：
   - 续证已获批 → 凭续证事实保留（``NEAR_EXPIRY_RENEWAL_APPROVED_RETAINED``）；
   - 续证被拒 → ``CERT_RENEWAL_REJECTED``；
   - 续证审核未决 → 以手术日（缺省为 P + 安全备货覆盖时长）为保护截止日 D：
     * ``D <= valid_until_ts``：现证效期覆盖手术/备货窗口，保留
       （``NEAR_EXPIRY_PENDING_COVERED_RETAINED``），不中断可安全备货排期；
     * ``D > valid_until_ts`` 且无获批事实 → ``CERT_NEAR_EXPIRY_RENEWAL_PENDING``
       拦截，避免把型号带到失效之后。

所有结论同时写入 ``CertVetoDecision.detail`` 与审计单 ``gate_criteria`` /
``adjudication``，保证口径可复核。
"""

from __future__ import annotations

from typing import Any, Mapping

from dental_implant_recall.core import DentalPolicySettings
from dental_implant_recall.reg_cert_veto_gate.contracts import (
    ADMISSION_ADMITTED,
    ADMISSION_BLOCKED,
    ADVISORY_NEAR_APPROVED,
    ADVISORY_NEAR_NO_RENEWAL_COVERED,
    ADVISORY_NEAR_PENDING_COVERED,
    CERT_LEDGER_MISSING,
    CERT_NEAR_EXPIRY_RENEWAL_PENDING,
    CERT_RENEWAL_REJECTED,
    GATE_CRITERIA_ID,
    RENEWAL_STATUS_APPROVED,
    RENEWAL_STATUS_NONE,
    RENEWAL_STATUS_PENDING,
    RENEWAL_STATUS_REJECTED,
    CertVetoDecision,
    NmpaCertificateEntry,
    OrderGateContext,
    OrderGateResult,
)

# 订单时刻裁决的严重度优先序（新码插入既有序列之后的合理位置）
ORDER_GATE_SEVERITY_ORDER: tuple[str, ...] = (
    "RECALLED_BATCH",
    "CERT_EXPIRED",
    CERT_LEDGER_MISSING,
    CERT_RENEWAL_REJECTED,
    "SCOPE_MISMATCH",
    "COLD_STORAGE_HOLD",
    CERT_NEAR_EXPIRY_RENEWAL_PENDING,
    "CERT_NEAR_EXPIRY_COVERAGE_GAP",
    "CATALOG_MASTER_MISSING",
    "COMPLIANT",
)

GATE_RULE_STATEMENTS: tuple[tuple[str, str], ...] = (
    (
        CERT_LEDGER_MISSING,
        "台账缺登：活跃注册证台账版次中查无该植体登记，不得进入可采结果，直接硬拦。",
    ),
    (
        "RECALLED_BATCH",
        "批件召回：该植体存在召回批次，按最高严重度即刻禁售。",
    ),
    (
        "CERT_EXPIRED",
        "自然到期：采购时刻 P 已满足 P ≥ valid_until_ts（边界含等号），注册证即刻失效并拦下。",
    ),
    (
        CERT_RENEWAL_REJECTED,
        "续证被拒：临期注册证的延续申请已被驳回，到期后无合法效期，拦截。",
    ),
    (
        "SCOPE_MISMATCH",
        "超范围经营：证照经营范围不含该植体，拦截。",
    ),
    (
        "COLD_STORAGE_HOLD",
        "冷链封存：存在冷链存储管控 hold，拦截。",
    ),
    (
        ADVISORY_NEAR_PENDING_COVERED,
        "临期续证未决但可安全备货：保护截止日 D（手术日；未提供则为采购时刻 P+安全备货覆盖时长）"
        "不晚于现证到期日 V（D ≤ V），本批采购与手术/备货窗口均在效期内，裁定留在可采结果。",
    ),
    (
        CERT_NEAR_EXPIRY_RENEWAL_PENDING,
        "临期续证审核未决且窗口越期：D > V，采购/手术或备货窗口将越过现证失效日，"
        "又无续证获批事实，继续放行可能把型号带到失效之后，裁定拦截。",
    ),
    (
        "CERT_NEAR_EXPIRY_COVERAGE_GAP",
        "临期且无有效续证事实，保护截止日 D 越过现证到期日 V，裁定拦截。",
    ),
    (
        ADVISORY_NEAR_APPROVED,
        "临期续证已获批：续证事实落地（含 renewed_valid_until_ts 新效期），失效风险已由新证承接，保留。",
    ),
    (
        ADVISORY_NEAR_NO_RENEWAL_COVERED,
        "临期但现证效期覆盖保护窗口（D ≤ V），暂无需续证即可安全备货，保留并持续跟踪续证。",
    ),
)

CRITERIA_SUMMARY = (
    "注册证门禁与诊所召回入口统一按采购时刻 P 复裁："
    "①台账缺登植体（活跃证版次无登记）一律 CERT_LEDGER_MISSING 硬拦，不得进入可采结果；"
    "②P≥valid_until_ts 自然到期即刻 CERT_EXPIRED 拦下（边界含等号）；"
    "③尚未过期且剩余效期≤near_expiry_window_seconds 判为临期，结合续证事实裁定："
    "续证已获批(APPROVED)凭新效期保留；续证被拒(REJECTED)拦截；续证审核未决(PENDING_REVIEW)时，"
    "以手术日 surgery_ts 为保护截止日，未提供则取 P+renewal_pending_cover_seconds 的安全备货截止 D，"
    "D≤V 表示现证覆盖手术/备货窗口，保留(NEAR_EXPIRY_PENDING_COVERED_RETAINED)，"
    "避免提前全拦中断可安全备货排期；D>V 且无获批事实则拦截(CERT_NEAR_EXPIRY_RENEWAL_PENDING)，"
    "不得把型号带到失效之后；④批件召回/超范围/冷链hold按严重度优先序 "
    "RECALLED_BATCH>CERT_EXPIRED>CERT_LEDGER_MISSING>CERT_RENEWAL_REJECTED>SCOPE_MISMATCH>"
    "COLD_STORAGE_HOLD>临期续证未决 裁决主码。"
)


def gate_policy_params(policy: DentalPolicySettings | Mapping[str, Any] | None) -> dict[str, Any]:
    """Extract the threshold subset that participates in the order-time ruling."""
    if policy is None:
        return {
            "near_expiry_window_seconds": int(
                DentalPolicySettings.__dataclass_fields__["near_expiry_window_seconds"].default
            ),
            "renewal_pending_cover_seconds": int(
                DentalPolicySettings.__dataclass_fields__["renewal_pending_cover_seconds"].default
            ),
            "renewal_pending_block_on_coverage_gap": True,
            "enforce_ledger_registration": True,
            "veto_severity_order": list(ORDER_GATE_SEVERITY_ORDER),
        }
    if isinstance(policy, Mapping):
        return {
            "near_expiry_window_seconds": int(policy.get("near_expiry_window_seconds", 2_592_000)),
            "renewal_pending_cover_seconds": int(policy.get("renewal_pending_cover_seconds", 2_592_000)),
            "renewal_pending_block_on_coverage_gap": bool(
                policy.get("renewal_pending_block_on_coverage_gap", True)
            ),
            "enforce_ledger_registration": bool(policy.get("enforce_ledger_registration", True)),
            "veto_severity_order": list(policy.get("veto_severity_order", ORDER_GATE_SEVERITY_ORDER)),
        }
    return {
        "near_expiry_window_seconds": int(policy.near_expiry_window_seconds),
        "renewal_pending_cover_seconds": int(policy.renewal_pending_cover_seconds),
        "renewal_pending_block_on_coverage_gap": bool(policy.renewal_pending_block_on_coverage_gap),
        "enforce_ledger_registration": bool(policy.enforce_ledger_registration),
        "veto_severity_order": list(policy.veto_severity_order),
    }


def _priority_order(policy_params: Mapping[str, Any]) -> tuple[str, ...]:
    configured = tuple(str(c) for c in policy_params.get("veto_severity_order", ()))
    # 配置序优先，新增码补齐到尾部规范序，保证多违规并发时主码确定。
    tail = tuple(c for c in ORDER_GATE_SEVERITY_ORDER if c not in configured)
    return configured + tail


def _decision(
    *,
    fixture_id: str,
    cert_no: str,
    vetoed: bool,
    fired: set[str],
    advisory: tuple[str, ...],
    valid_until_ts: int,
    policy_params: Mapping[str, Any],
    detail: dict[str, Any],
    basis: tuple[str, ...],
) -> CertVetoDecision:
    if not fired:
        return CertVetoDecision(
            fixture_id=fixture_id,
            cert_no=cert_no,
            vetoed=False,
            severity_code="COMPLIANT",
            matched_rules=(),
            valid_until_ts=valid_until_ts,
            admission=ADMISSION_ADMITTED,
            advisory_codes=advisory,
            detail={**detail, "basis": list(basis)},
        )
    order = _priority_order(policy_params)
    priority = {code: idx for idx, code in enumerate(order)}
    sorted_codes = tuple(sorted(fired, key=lambda c: (priority.get(c, 999), c)))
    primary = sorted_codes[0]
    statements = dict(GATE_RULE_STATEMENTS)
    basis_lines = list(basis)
    for code in sorted_codes:
        statement = statements.get(code)
        if statement and statement not in basis_lines:
            basis_lines.append(statement)
    return CertVetoDecision(
        fixture_id=fixture_id,
        cert_no=cert_no,
        vetoed=True,
        severity_code=primary,
        matched_rules=sorted_codes,
        valid_until_ts=valid_until_ts,
        admission=ADMISSION_BLOCKED,
        advisory_codes=advisory,
        detail={**detail, "basis": basis_lines},
    )


def adjudicate_certificate_at_purchase(
    fixture_id: str,
    entry: NmpaCertificateEntry | None,
    context: OrderGateContext,
    policy: DentalPolicySettings | Mapping[str, Any] | None = None,
) -> CertVetoDecision:
    """Ruled a single fixture against the order purchase moment and renewal facts."""
    params = gate_policy_params(policy)
    cover_seconds = context.resolved_cover_seconds(params["renewal_pending_cover_seconds"])
    deadline = context.coverage_deadline_ts(params["renewal_pending_cover_seconds"])
    base_detail: dict[str, Any] = {
        "purchase_ts": context.purchase_ts,
        "purchase_ts_source": context.purchase_ts_source,
        "surgery_ts": context.surgery_ts,
        "stock_cover_seconds": cover_seconds,
        "coverage_deadline_ts": deadline,
        "near_expiry_window_seconds": params["near_expiry_window_seconds"],
    }

    if entry is None:
        return _decision(
            fixture_id=fixture_id,
            cert_no="UNKNOWN_CERT",
            vetoed=True,
            fired={CERT_LEDGER_MISSING},
            advisory=(),
            valid_until_ts=0,
            policy_params=params,
            detail={**base_detail, "ledger_registered": False, "renewal_status": RENEWAL_STATUS_NONE},
            basis=(GATE_RULE_STATEMENTS[0][1],),
        )

    fired: set[str] = set()
    if entry.recalled_batch:
        fired.add("RECALLED_BATCH")
    if not entry.scope_approved:
        fired.add("SCOPE_MISMATCH")
    if entry.storage_hold:
        fired.add("COLD_STORAGE_HOLD")

    expired_at_purchase = context.purchase_ts >= entry.valid_until_ts
    if expired_at_purchase:
        fired.add("CERT_EXPIRED")

    remaining = entry.valid_until_ts - context.purchase_ts
    near_expiry = (not expired_at_purchase) and remaining <= int(params["near_expiry_window_seconds"])
    covers_deadline_now = deadline <= entry.valid_until_ts
    timely_filed = (
        entry.renewal_submitted_ts is not None
        and entry.renewal_submitted_ts <= entry.valid_until_ts
    )

    detail: dict[str, Any] = {
        **base_detail,
        "ledger_registered": True,
        "cert_no": entry.cert_no,
        "valid_until_ts": entry.valid_until_ts,
        "remaining_valid_seconds": remaining,
        "near_expiry": bool(near_expiry),
        "coverage_within_validity": bool(covers_deadline_now),
        "renewal_status": entry.renewal_status,
        "renewal_submitted_ts": entry.renewal_submitted_ts,
        "renewal_decision_ts": entry.renewal_decision_ts,
        "renewed_valid_until_ts": entry.renewed_valid_until_ts,
        "renewal_expected_decision_ts": entry.renewal_expected_decision_ts,
        "renewal_timely_filed": bool(timely_filed),
        "recalled_batch": entry.recalled_batch,
        "scope_approved": entry.scope_approved,
        "storage_hold": entry.storage_hold,
    }
    advisory: tuple[str, ...] = ()
    basis: list[str] = []

    # 临期续证裁定独立计算：即使同时触发更高严重度硬违规，也收集全部规则码，
    # 最终主码仍由确定性严重度优先序裁决（与 nmpa_veto_rules 的全量评估一致）。
    if near_expiry:
        status = entry.renewal_status
        if status == RENEWAL_STATUS_APPROVED:
            advisory = (ADVISORY_NEAR_APPROVED,)
            new_v = entry.renewed_valid_until_ts
            detail["renewal_covers_deadline"] = new_v is None or new_v >= deadline
            basis.append(GATE_RULE_STATEMENTS[8][1])
        elif status == RENEWAL_STATUS_REJECTED:
            fired.add(CERT_RENEWAL_REJECTED)
        elif status == RENEWAL_STATUS_PENDING:
            if covers_deadline_now:
                advisory = (ADVISORY_NEAR_PENDING_COVERED,)
                basis.append(GATE_RULE_STATEMENTS[6][1])
            elif params["renewal_pending_block_on_coverage_gap"]:
                fired.add(CERT_NEAR_EXPIRY_RENEWAL_PENDING)
            else:
                # 策略显式允许：到期前已提交续证的在途申请可附条件保留（仅采购时刻仍有效）。
                advisory = ("NEAR_EXPIRY_PENDING_CONDITIONAL_RETAINED",)
                basis.append(
                    "策略 renewal_pending_block_on_coverage_gap=false：续证审核未决但已在到期前提交，"
                    "采购时刻证仍有效，附条件保留并限制备货/使用不得晚于现证到期日。"
                )
        else:
            if covers_deadline_now:
                advisory = (ADVISORY_NEAR_NO_RENEWAL_COVERED,)
                basis.append(GATE_RULE_STATEMENTS[10][1])
            else:
                fired.add("CERT_NEAR_EXPIRY_COVERAGE_GAP")

    decision = _decision(
        fixture_id=fixture_id,
        cert_no=entry.cert_no,
        vetoed=bool(fired),
        fired=fired,
        advisory=advisory,
        valid_until_ts=entry.valid_until_ts,
        policy_params=params,
        detail=detail,
        basis=tuple(basis),
    )
    return decision


def adjudicate_order_gate(
    candidate_fixture_ids: list[str] | tuple[str, ...],
    entries_by_fixture: Mapping[str, NmpaCertificateEntry] | None,
    context: OrderGateContext,
    policy: DentalPolicySettings | Mapping[str, Any] | None = None,
) -> OrderGateResult:
    """Adjudicate every recall candidate for one clinic order and build the audit-ready result."""
    params = gate_policy_params(policy)
    entries = dict(entries_by_fixture or {})
    decisions: dict[str, CertVetoDecision] = {}
    rows: list[dict[str, Any]] = []
    vetoed: set[str] = set()
    admitted: list[str] = []
    severity_map: dict[str, str] = {}

    for fid in sorted({str(f).strip().upper() for f in candidate_fixture_ids if str(f).strip()}):
        decision = adjudicate_certificate_at_purchase(fid, entries.get(fid), context, params)
        decisions[fid] = decision
        rows.append(
            {
                "fixture_id": fid,
                "cert_no": decision.cert_no,
                "outcome": decision.admission,
                "severity_code": decision.severity_code,
                "vetoed": decision.vetoed,
                "matched_rules": list(decision.matched_rules),
                "advisory_codes": list(decision.advisory_codes),
                "valid_until_ts": decision.valid_until_ts,
                "renewal_status": decision.detail.get("renewal_status", RENEWAL_STATUS_NONE),
                "purchase_ts": context.purchase_ts,
                "surgery_ts": context.surgery_ts,
                "coverage_deadline_ts": decision.detail.get("coverage_deadline_ts"),
                "remaining_valid_seconds": decision.detail.get("remaining_valid_seconds"),
                "near_expiry": decision.detail.get("near_expiry", False),
                "coverage_within_validity": decision.detail.get("coverage_within_validity"),
                "renewal_timely_filed": decision.detail.get("renewal_timely_filed"),
                "basis": list(decision.detail.get("basis", ())),
            }
        )
        if decision.vetoed:
            vetoed.add(fid)
            severity_map[fid] = decision.severity_code
        else:
            admitted.append(fid)
            if decision.advisory_codes:
                severity_map[fid] = decision.severity_code

    fragment = context.fingerprint(
        {
            "near_expiry_window_seconds": params["near_expiry_window_seconds"],
            "renewal_pending_cover_seconds": params["renewal_pending_cover_seconds"],
            "renewal_pending_block_on_coverage_gap": params[
                "renewal_pending_block_on_coverage_gap"
            ],
            "enforce_ledger_registration": params["enforce_ledger_registration"],
            "criteria_id": GATE_CRITERIA_ID,
        }
    )
    return OrderGateResult(
        context=context,
        coverage_deadline_ts=context.coverage_deadline_ts(params["renewal_pending_cover_seconds"]),
        criteria_id=GATE_CRITERIA_ID,
        criteria_summary=CRITERIA_SUMMARY,
        policy_params=params,
        decisions=decisions,
        vetoed_fixtures=frozenset(vetoed),
        severity_map=severity_map,
        admitted_fixtures=tuple(admitted),
        adjudication_rows=tuple(rows),
        cache_fragment=fragment,
    )


# 便于外部以更直观的名字调用的别名
adjudicate_near_expiry_renewal = adjudicate_certificate_at_purchase
evaluate_order_renewal_gate = adjudicate_order_gate
adjudicate_renewal = adjudicate_certificate_at_purchase
evaluate_near_expiry = adjudicate_certificate_at_purchase
resolve_near_expiry_decision = adjudicate_certificate_at_purchase
adjudicate_renewal_order = adjudicate_order_gate
evaluate_renewal_admission = adjudicate_order_gate
