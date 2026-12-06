"""Deterministic NMPA veto severity precedence and SQLite WAL optimistic-locked epochs."""

from __future__ import annotations

import json
import sqlite3
from typing import Callable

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
    )


def publish_cert_epoch_wal(
    ledger: ImplantLedgerDB,
    edition_name: str,
    policy: DentalPolicySettings,
    decisions: dict[str, CertVetoDecision],
    eval_ts: int,
    expected_optimistic_ver: int | None = None,
    channel_key: str = "nmpa_main",
) -> CertEpochSnapshot:
    """Atomically commit NMPA cert veto epoch under SQLite WAL optimistic lock."""
    vetoed_ids = sorted(fid for fid, dec in decisions.items() if dec.vetoed)
    severity_map = {fid: decisions[fid].severity_code for fid in vetoed_ids}
    cfg_hash = sha256_canonical(
        {
            "catalog_policy_id": policy.catalog_policy_id,
            "edition_name": edition_name,
            "severity_map": severity_map,
            "eval_ts": eval_ts,
        }
    )

    with ledger.atomic_ledger_tx(write_lock=True) as conn:
        head = conn.execute(
            "SELECT active_cert_epoch, optimistic_ver FROM cert_head_state WHERE channel_key = ?",
            (channel_key,),
        ).fetchone()
        cur_ver = int(head["optimistic_ver"]) if head is not None else 0
        if expected_optimistic_ver is not None and expected_optimistic_ver != cur_ver:
            raise CertVersionConflict(
                "STALE_CERT_EPOCH_LOCK",
                f"expected optimistic_ver={expected_optimistic_ver}, actual={cur_ver}",
            )

        try:
            cur = conn.execute(
                "INSERT INTO nmpa_cert_versions "
                "(edition_name, config_hash, vetoed_fixtures_json, severity_map_json, eval_ts) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    edition_name,
                    cfg_hash,
                    json.dumps(vetoed_ids, ensure_ascii=False),
                    json.dumps(severity_map, sort_keys=True, ensure_ascii=False),
                    eval_ts,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise CertVersionConflict("DUPLICATE_EDITION_NAME", f"edition={edition_name} exists") from exc

        epoch_id = int(cur.lastrowid)
        next_ver = cur_ver + 1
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

    return CertEpochSnapshot(
        cert_epoch=epoch_id,
        edition_name=edition_name,
        config_hash=cfg_hash,
        optimistic_ver=next_ver,
        vetoed_fixtures=frozenset(vetoed_ids),
        decisions=decisions,
        eval_ts=eval_ts,
    )
