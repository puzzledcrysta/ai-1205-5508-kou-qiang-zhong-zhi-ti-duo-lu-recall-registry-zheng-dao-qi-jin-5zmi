"""Deterministic NMPA veto severity precedence and SQLite WAL optimistic-locked epochs."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from typing import Any, Callable

from dental_implant_recall.core import (
    CertVersionConflict,
    DentalPolicySettings,
    ImplantLedgerDB,
    sha256_canonical,
)
from dental_implant_recall.reg_cert_veto_gate.contracts import (
    CertEpochSnapshot,
    CertVetoDecision,
    NmpaCertificateEntry,
)

CertRuleFn = Callable[[NmpaCertificateEntry, int], str | None]


def _check_recalled_batch(cert: NmpaCertificateEntry, eval_ts: int) -> str | None:
    return "RECALLED_BATCH" if cert.recalled_batch else None


def _check_cert_expired(cert: NmpaCertificateEntry, eval_ts: int) -> str | None:
    return "CERT_EXPIRED" if eval_ts >= cert.valid_until_ts else None


def _check_scope_mismatch(cert: NmpaCertificateEntry, eval_ts: int) -> str | None:
    return "SCOPE_MISMATCH" if not cert.scope_approved else None


def _check_storage_hold(cert: NmpaCertificateEntry, eval_ts: int) -> str | None:
    return "COLD_STORAGE_HOLD" if cert.storage_hold else None


NMPA_RULE_SET: tuple[CertRuleFn, ...] = (
    _check_recalled_batch,
    _check_cert_expired,
    _check_scope_mismatch,
    _check_storage_hold,
)


def judge_certificate_precedence(
    cert: NmpaCertificateEntry,
    eval_ts: int,
    severity_order: tuple[str, ...],
    rules: tuple[CertRuleFn, ...] = NMPA_RULE_SET,
) -> CertVetoDecision:
    """Evaluate all compliance checks and pick deterministic highest severity."""
    fired: set[str] = set()
    for check_fn in rules:
        code = check_fn(cert, eval_ts)
        if code:
            fired.add(code)

    if not fired:
        return CertVetoDecision(
            fixture_id=cert.fixture_id,
            cert_no=cert.cert_no,
            vetoed=False,
            severity_code="COMPLIANT",
            matched_rules=(),
            valid_until_ts=cert.valid_until_ts,
            admission="ADMITTED",
        )

    priority = {code: idx for idx, code in enumerate(severity_order)}
    sorted_codes = tuple(sorted(fired, key=lambda c: (priority.get(c, 999), c)))
    return CertVetoDecision(
        fixture_id=cert.fixture_id,
        cert_no=cert.cert_no,
        vetoed=True,
        severity_code=sorted_codes[0],
        matched_rules=sorted_codes,
        valid_until_ts=cert.valid_until_ts,
        admission="BLOCKED",
    )


def _build_config_hash(
    policy: DentalPolicySettings,
    edition_name: str,
    severity_map: dict[str, str],
    eval_ts: int,
    entries: dict[str, NmpaCertificateEntry] | None,
) -> str:
    payload: dict[str, object] = {
        "catalog_policy_id": policy.catalog_policy_id,
        "edition_name": edition_name,
        "severity_map": severity_map,
        "eval_ts": eval_ts,
    }
    if entries:
        # 把续证事实纳入指纹：同一版次名若续证事实变化也会被识别为不同内容。
        payload["cert_facts"] = {
            fid: {
                "cert_no": e.cert_no,
                "valid_until_ts": e.valid_until_ts,
                "recalled_batch": e.recalled_batch,
                "scope_approved": e.scope_approved,
                "storage_hold": e.storage_hold,
                "renewal_status": e.renewal_status,
                "renewal_submitted_ts": e.renewal_submitted_ts,
                "renewal_decision_ts": e.renewal_decision_ts,
                "renewed_valid_until_ts": e.renewed_valid_until_ts,
                "renewal_expected_decision_ts": e.renewal_expected_decision_ts,
            }
            for fid, e in sorted(entries.items())
        }
    return sha256_canonical(payload)


def _reconstruct_snapshot(
    conn: sqlite3.Connection,
    version_row: sqlite3.Row | dict[str, Any],
) -> CertEpochSnapshot:
    """Rebuild a CertEpochSnapshot from persisted version + ban-rule + entry rows."""
    row = dict(version_row)
    epoch_id = int(row["cert_epoch"])
    ban_rows = conn.execute(
        "SELECT fixture_id, cert_no, valid_until_ts, severity_code, triggered_codes_json "
        "FROM implant_ban_rules WHERE cert_epoch = ? ORDER BY fixture_id ASC",
        (epoch_id,),
    ).fetchall()
    entry_rows = conn.execute(
        "SELECT * FROM nmpa_cert_entries WHERE cert_epoch = ? ORDER BY fixture_id ASC",
        (epoch_id,),
    ).fetchall()

    decisions: dict[str, CertVetoDecision] = {}
    for br in ban_rows:
        bd = dict(br)
        vetoed = bd["severity_code"] != "COMPLIANT"
        decisions[bd["fixture_id"]] = CertVetoDecision(
            fixture_id=bd["fixture_id"],
            cert_no=bd["cert_no"],
            vetoed=vetoed,
            severity_code=bd["severity_code"],
            matched_rules=tuple(json.loads(bd["triggered_codes_json"] or "[]")),
            valid_until_ts=int(bd["valid_until_ts"]),
            admission="BLOCKED" if vetoed else "ADMITTED",
        )

    entry_facts: dict[str, NmpaCertificateEntry] = {}
    for er in entry_rows:
        ed = dict(er)
        entry_facts[ed["fixture_id"]] = NmpaCertificateEntry(
            cert_no=ed["cert_no"],
            fixture_id=ed["fixture_id"],
            valid_until_ts=int(ed["valid_until_ts"]),
            recalled_batch=bool(ed["recalled_batch"]),
            scope_approved=bool(ed["scope_approved"]),
            storage_hold=bool(ed["storage_hold"]),
            renewal_status=str(ed.get("renewal_status") or "NONE"),
            renewal_submitted_ts=ed.get("renewal_submitted_ts"),
            renewal_decision_ts=ed.get("renewal_decision_ts"),
            renewed_valid_until_ts=ed.get("renewed_valid_until_ts"),
            renewal_expected_decision_ts=ed.get("renewal_expected_decision_ts"),
        )

    if not entry_facts:
        # 旧版台账或经低层 API 发布的版次没有证照事实表行：
        # 用 ban 规则行回填最小事实，避免已登记植体被误判为台账缺登。
        for br in ban_rows:
            bd = dict(br)
            codes = tuple(json.loads(bd["triggered_codes_json"] or "[]"))
            entry_facts[bd["fixture_id"]] = NmpaCertificateEntry(
                cert_no=bd["cert_no"],
                fixture_id=bd["fixture_id"],
                valid_until_ts=int(bd["valid_until_ts"]),
                recalled_batch="RECALLED_BATCH" in codes,
                scope_approved="SCOPE_MISMATCH" not in codes,
                storage_hold="COLD_STORAGE_HOLD" in codes,
            )

    vetoed_ids = frozenset(fid for fid, dec in decisions.items() if dec.vetoed)
    return CertEpochSnapshot(
        cert_epoch=epoch_id,
        edition_name=str(row["edition_name"]),
        config_hash=str(row["config_hash"]),
        optimistic_ver=int(row.get("optimistic_ver") or 0),
        vetoed_fixtures=vetoed_ids,
        decisions=decisions,
        eval_ts=int(row["eval_ts"]),
        entry_facts=entry_facts or None,
        idempotent_replay=True,
    )


def restore_active_epoch_snapshot(
    ledger: ImplantLedgerDB,
    channel_key: str = "nmpa_main",
) -> CertEpochSnapshot | None:
    """Restore the current banned edition after process restart or interrupted switch.

    Reads ``cert_head_state`` and rebuilds the epoch decisions plus renewal facts
    from WAL-persisted rows so that recall immediately re-enforces the banned edition.
    """
    head = ledger.read_head_state(channel_key)
    if head is None:
        return None
    version = ledger.fetch_cert_version(int(head["active_cert_epoch"]))
    if version is None:
        return None
    with ledger.atomic_ledger_tx(write_lock=False) as conn:
        snap = _reconstruct_snapshot(conn, version)
    # 头部世代指针上的 optimistic_ver 是通道最新版本号，优先采用。
    return replace(snap, optimistic_ver=int(head["optimistic_ver"]), idempotent_replay=False)


def publish_cert_epoch_wal(
    ledger: ImplantLedgerDB,
    edition_name: str,
    policy: DentalPolicySettings,
    decisions: dict[str, CertVetoDecision],
    eval_ts: int,
    expected_optimistic_ver: int | None = None,
    channel_key: str = "nmpa_main",
    entries: dict[str, NmpaCertificateEntry] | None = None,
    idempotency_key: str | None = None,
    logged_ts: int | None = None,
) -> CertEpochSnapshot:
    """Atomically commit NMPA cert veto epoch under SQLite WAL optimistic lock.

    Retry idempotency: a repeated publish with the same ``edition_name`` (and identical
    content hash) or the same ``idempotency_key`` returns the already-committed snapshot
    instead of raising; same edition name with different content still conflicts.
    """
    vetoed_ids = sorted(fid for fid, dec in decisions.items() if dec.vetoed)
    severity_map = {fid: decisions[fid].severity_code for fid in vetoed_ids}
    cfg_hash = _build_config_hash(policy, edition_name, severity_map, eval_ts, entries)
    idem_ts = int(logged_ts if logged_ts is not None else eval_ts)

    with ledger.atomic_ledger_tx(write_lock=True) as conn:
        head = conn.execute(
            "SELECT active_cert_epoch, optimistic_ver FROM cert_head_state WHERE channel_key = ?",
            (channel_key,),
        ).fetchone()
        cur_ver = int(head["optimistic_ver"]) if head is not None else 0

        # 1) 显式幂等键重放（并发换版下的客户端重试）。
        if idempotency_key:
            key_row = conn.execute(
                "SELECT * FROM cert_publish_idempotency WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if key_row is not None:
                if str(key_row["config_hash"]) != cfg_hash:
                    raise CertVersionConflict(
                        "IDEMPOTENCY_KEY_CONTENT_MISMATCH",
                        f"idempotency_key={idempotency_key} reused with different content",
                    )
                version_row = conn.execute(
                    "SELECT * FROM nmpa_cert_versions WHERE cert_epoch = ?",
                    (int(key_row["cert_epoch"]),),
                ).fetchone()
                return replace(_reconstruct_snapshot(conn, version_row), idempotent_replay=True)

        # 2) 同名版次且内容指纹一致 → 网络重试/并发重放，幂等返回既有版次。
        existing = conn.execute(
            "SELECT * FROM nmpa_cert_versions WHERE edition_name = ?",
            (edition_name,),
        ).fetchone()
        if existing is not None:
            if str(existing["config_hash"]) == cfg_hash:
                return replace(_reconstruct_snapshot(conn, existing), idempotent_replay=True)
            raise CertVersionConflict(
                "DUPLICATE_EDITION_NAME",
                f"edition={edition_name} exists with different content hash",
            )

        # 3) 乐观锁陈旧提交拒收（仅对新版次生效；幂等重放已在上面短路）。
        if expected_optimistic_ver is not None and expected_optimistic_ver != cur_ver:
            raise CertVersionConflict(
                "STALE_CERT_EPOCH_LOCK",
                f"expected optimistic_ver={expected_optimistic_ver}, actual={cur_ver}",
            )

        next_ver = cur_ver + 1
        try:
            cur = conn.execute(
                "INSERT INTO nmpa_cert_versions "
                "(edition_name, config_hash, vetoed_fixtures_json, severity_map_json, eval_ts, optimistic_ver) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    edition_name,
                    cfg_hash,
                    json.dumps(vetoed_ids, ensure_ascii=False),
                    json.dumps(severity_map, sort_keys=True, ensure_ascii=False),
                    eval_ts,
                    next_ver,
                ),
            )
        except sqlite3.IntegrityError as exc:
            # 并发同名插入竞态：胜者已提交，内容一致则按幂等重放返回。
            raced = conn.execute(
                "SELECT * FROM nmpa_cert_versions WHERE edition_name = ?",
                (edition_name,),
            ).fetchone()
            if raced is not None and str(raced["config_hash"]) == cfg_hash:
                return replace(_reconstruct_snapshot(conn, raced), idempotent_replay=True)
            raise CertVersionConflict("DUPLICATE_EDITION_NAME", f"edition={edition_name} exists") from exc

        epoch_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO cert_head_state (channel_key, active_cert_epoch, edition_name, config_hash, optimistic_ver) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(channel_key) DO UPDATE SET "
            "active_cert_epoch=excluded.active_cert_epoch, edition_name=excluded.edition_name, "
            "config_hash=excluded.config_hash, optimistic_ver=excluded.optimistic_ver",
            (channel_key, epoch_id, edition_name, cfg_hash, next_ver),
        )
        for fid, dec in sorted(decisions.items()):
            conn.execute(
                "INSERT OR REPLACE INTO implant_ban_rules "
                "(fixture_id, cert_no, valid_until_ts, severity_code, triggered_codes_json, cert_epoch) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    fid,
                    dec.cert_no,
                    dec.valid_until_ts,
                    dec.severity_code,
                    json.dumps(list(dec.matched_rules), ensure_ascii=False),
                    epoch_id,
                ),
            )

        # 完整证照事实（含续证）按版次落盘，供重启恢复与采购时刻复裁。
        if entries:
            for fid in sorted(entries):
                e = entries[fid]
                conn.execute(
                    "INSERT INTO nmpa_cert_entries "
                    "(cert_epoch, fixture_id, cert_no, valid_until_ts, recalled_batch, scope_approved, "
                    "storage_hold, renewal_status, renewal_submitted_ts, renewal_decision_ts, "
                    "renewed_valid_until_ts, renewal_expected_decision_ts, entry_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        epoch_id,
                        e.fixture_id,
                        e.cert_no,
                        e.valid_until_ts,
                        1 if e.recalled_batch else 0,
                        1 if e.scope_approved else 0,
                        1 if e.storage_hold else 0,
                        e.renewal_status,
                        e.renewal_submitted_ts,
                        e.renewal_decision_ts,
                        e.renewed_valid_until_ts,
                        e.renewal_expected_decision_ts,
                        json.dumps(e.to_dict(), ensure_ascii=False, sort_keys=True),
                    ),
                )

        if idempotency_key:
            conn.execute(
                "INSERT INTO cert_publish_idempotency "
                "(idempotency_key, edition_name, cert_epoch, config_hash, optimistic_ver, logged_ts) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (idempotency_key, edition_name, epoch_id, cfg_hash, next_ver, idem_ts),
            )

    return CertEpochSnapshot(
        cert_epoch=epoch_id,
        edition_name=edition_name,
        config_hash=cfg_hash,
        optimistic_ver=next_ver,
        vetoed_fixtures=frozenset(vetoed_ids),
        decisions=decisions,
        eval_ts=eval_ts,
        entry_facts=dict(entries) if entries else None,
        idempotent_replay=False,
    )
