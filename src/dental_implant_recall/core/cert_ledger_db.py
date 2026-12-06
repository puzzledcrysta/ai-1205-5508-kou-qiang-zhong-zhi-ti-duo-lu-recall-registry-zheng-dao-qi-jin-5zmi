"""SQLite WAL ledger, atomic JSON manifest writer, and dental catalog policy loader."""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Iterator


class DentalRecallError(Exception):
    """Base domain exception for dental implant recall and NMPA veto engine."""

    def __init__(self, err_tag: str, summary: str) -> None:
        super().__init__(summary)
        self.err_tag = err_tag
        self.summary = summary


class CertVersionConflict(DentalRecallError):
    """Raised when optimistic epoch check fails on NMPA certificate publication."""


class ComplianceGateFailure(DentalRecallError):
    """Raised when compliance gate invariants are violated."""


class SpecCanonicalizationError(DentalRecallError):
    """Raised when implant spec alias graph has invalid parameters."""


@dataclasses.dataclass(frozen=True)
class DentalPolicySettings:
    catalog_policy_id: str
    rrf_smooth_k: int
    channel_blend: dict[str, float]
    ips_propensity_floor: float
    ips_gamma: float
    variance_eps: float
    softmax_temperature: float
    veto_severity_order: tuple[str, ...]
    # 临期续证与台账缺登裁定口径（均带默认值，旧测试以 8 参位置构造仍可用）
    near_expiry_window_seconds: int = 2_592_000
    renewal_pending_cover_seconds: int = 2_592_000
    renewal_pending_block_on_coverage_gap: bool = True
    enforce_ledger_registration: bool = True
    idempotent_edition_replay: bool = True


def load_dental_policy(policy_file: str | Path | None = None) -> DentalPolicySettings:
    target = policy_file or os.environ.get("IMPLANT_POLICY_JSON")
    if target is None:
        target = Path(__file__).resolve().parents[3] / "configs" / "implant_catalog_policy.json"
    raw = json.loads(Path(target).read_text(encoding="utf-8"))
    return DentalPolicySettings(
        catalog_policy_id=str(raw["catalog_policy_id"]),
        rrf_smooth_k=int(raw["rrf_smooth_k"]),
        channel_blend={str(k): float(v) for k, v in raw["channel_blend"].items()},
        ips_propensity_floor=float(raw["ips_propensity_floor"]),
        ips_gamma=float(raw["ips_gamma"]),
        variance_eps=float(raw["variance_eps"]),
        softmax_temperature=float(raw["softmax_temperature"]),
        veto_severity_order=tuple(str(s) for s in raw["veto_severity_order"]),
        near_expiry_window_seconds=int(raw.get("near_expiry_window_seconds", 2_592_000)),
        renewal_pending_cover_seconds=int(raw.get("renewal_pending_cover_seconds", 2_592_000)),
        renewal_pending_block_on_coverage_gap=bool(
            raw.get("renewal_pending_block_on_coverage_gap", True)
        ),
        enforce_ledger_registration=bool(raw.get("enforce_ledger_registration", True)),
        idempotent_edition_replay=bool(raw.get("idempotent_edition_replay", True)),
    )


def sha256_canonical(obj: Any) -> str:
    blob = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def dump_audit_json_atomic(dest_path: str | Path, payload: dict[str, Any]) -> str:
    target = Path(dest_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    fd, temp_name = tempfile.mkstemp(prefix=".nmpa_", suffix=".json.tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            fp.write(body)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(temp_name, target)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(temp_name)
        raise
    return str(target)


class ImplantLedgerDB:
    """Persistent SQLite WAL ledger for NMPA cert epochs, veto exclusions, and clinic audits."""

    def __init__(self, ledger_path: str | Path) -> None:
        self.ledger_path = Path(ledger_path)
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def _open_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.ledger_path), isolation_level=None, timeout=12.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    @contextlib.contextmanager
    def atomic_ledger_tx(self, write_lock: bool = True) -> Iterator[sqlite3.Connection]:
        conn = self._open_conn()
        try:
            conn.execute("BEGIN IMMEDIATE;" if write_lock else "BEGIN;")
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def _ensure_column(self, conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
        cols = {str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    def _ensure_schema(self) -> None:
        conn = self._open_conn()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS nmpa_cert_versions (
                    cert_epoch INTEGER PRIMARY KEY AUTOINCREMENT,
                    edition_name TEXT NOT NULL UNIQUE,
                    config_hash TEXT NOT NULL,
                    vetoed_fixtures_json TEXT NOT NULL,
                    severity_map_json TEXT NOT NULL,
                    eval_ts INTEGER NOT NULL,
                    optimistic_ver INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS cert_head_state (
                    channel_key TEXT PRIMARY KEY,
                    active_cert_epoch INTEGER NOT NULL,
                    edition_name TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    optimistic_ver INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS implant_ban_rules (
                    fixture_id TEXT PRIMARY KEY,
                    cert_no TEXT NOT NULL,
                    valid_until_ts INTEGER NOT NULL,
                    severity_code TEXT NOT NULL,
                    triggered_codes_json TEXT NOT NULL,
                    cert_epoch INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS veto_exclusions (
                    audit_ref TEXT PRIMARY KEY,
                    query_id TEXT NOT NULL,
                    clinic_id TEXT NOT NULL,
                    cert_epoch INTEGER NOT NULL,
                    config_hash TEXT NOT NULL,
                    compliant_fixtures_json TEXT NOT NULL,
                    excluded_fixtures_json TEXT NOT NULL,
                    logged_ts INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS nmpa_cert_entries (
                    cert_epoch INTEGER NOT NULL,
                    fixture_id TEXT NOT NULL,
                    cert_no TEXT NOT NULL,
                    valid_until_ts INTEGER NOT NULL,
                    recalled_batch INTEGER NOT NULL,
                    scope_approved INTEGER NOT NULL,
                    storage_hold INTEGER NOT NULL,
                    renewal_status TEXT NOT NULL DEFAULT 'NONE',
                    renewal_submitted_ts INTEGER,
                    renewal_decision_ts INTEGER,
                    renewed_valid_until_ts INTEGER,
                    renewal_expected_decision_ts INTEGER,
                    entry_json TEXT NOT NULL,
                    PRIMARY KEY (cert_epoch, fixture_id)
                );
                CREATE TABLE IF NOT EXISTS cert_publish_idempotency (
                    idempotency_key TEXT PRIMARY KEY,
                    edition_name TEXT NOT NULL,
                    cert_epoch INTEGER NOT NULL,
                    config_hash TEXT NOT NULL,
                    optimistic_ver INTEGER NOT NULL,
                    logged_ts INTEGER NOT NULL
                );
                """
            )
            # 旧库平滑升级：审计单口径列与版次乐观锁列
            self._ensure_column(conn, "veto_exclusions", "gate_criteria_json", "TEXT")
            self._ensure_column(conn, "veto_exclusions", "adjudication_json", "TEXT")
            self._ensure_column(conn, "nmpa_cert_versions", "optimistic_ver", "INTEGER NOT NULL DEFAULT 0")
        finally:
            conn.close()

    def read_head_state(self, channel_key: str = "nmpa_main") -> dict[str, Any] | None:
        with self.atomic_ledger_tx(write_lock=False) as conn:
            row = conn.execute(
                "SELECT channel_key, active_cert_epoch, edition_name, config_hash, optimistic_ver "
                "FROM cert_head_state WHERE channel_key = ?",
                (channel_key,),
            ).fetchone()
            return dict(row) if row is not None else None

    def fetch_cert_versions(self) -> list[dict[str, Any]]:
        with self.atomic_ledger_tx(write_lock=False) as conn:
            rows = conn.execute(
                "SELECT cert_epoch, edition_name, config_hash, vetoed_fixtures_json, severity_map_json, "
                "eval_ts, optimistic_ver FROM nmpa_cert_versions ORDER BY cert_epoch ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def fetch_ban_rules(self) -> list[dict[str, Any]]:
        with self.atomic_ledger_tx(write_lock=False) as conn:
            rows = conn.execute("SELECT * FROM implant_ban_rules ORDER BY fixture_id ASC").fetchall()
            return [dict(r) for r in rows]

    def write_exclusion_audit(
        self,
        audit_ref: str,
        query_id: str,
        clinic_id: str,
        cert_epoch: int,
        config_hash: str,
        compliant_fixtures: list[str],
        excluded_fixtures: list[dict[str, str]],
        logged_ts: int,
        gate_criteria_json: str | None = None,
        adjudication_json: str | None = None,
    ) -> None:
        with self.atomic_ledger_tx(write_lock=True) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO veto_exclusions "
                "(audit_ref, query_id, clinic_id, cert_epoch, config_hash, compliant_fixtures_json, "
                "excluded_fixtures_json, logged_ts, gate_criteria_json, adjudication_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    audit_ref,
                    query_id,
                    clinic_id,
                    cert_epoch,
                    config_hash,
                    json.dumps(compliant_fixtures, ensure_ascii=False),
                    json.dumps(excluded_fixtures, ensure_ascii=False),
                    logged_ts,
                    gate_criteria_json,
                    adjudication_json,
                ),
            )

    def fetch_exclusion_audits(self) -> list[dict[str, Any]]:
        with self.atomic_ledger_tx(write_lock=False) as conn:
            rows = conn.execute(
                "SELECT * FROM veto_exclusions ORDER BY logged_ts ASC, audit_ref ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def fetch_cert_version(self, cert_epoch: int) -> dict[str, Any] | None:
        with self.atomic_ledger_tx(write_lock=False) as conn:
            row = conn.execute(
                "SELECT cert_epoch, edition_name, config_hash, vetoed_fixtures_json, "
                "severity_map_json, eval_ts, optimistic_ver "
                "FROM nmpa_cert_versions WHERE cert_epoch = ?",
                (cert_epoch,),
            ).fetchone()
            return dict(row) if row is not None else None

    def fetch_cert_version_by_name(self, edition_name: str) -> dict[str, Any] | None:
        with self.atomic_ledger_tx(write_lock=False) as conn:
            row = conn.execute(
                "SELECT cert_epoch, edition_name, config_hash, vetoed_fixtures_json, "
                "severity_map_json, eval_ts, optimistic_ver "
                "FROM nmpa_cert_versions WHERE edition_name = ?",
                (edition_name,),
            ).fetchone()
            return dict(row) if row is not None else None

    def fetch_ban_rules_for_epoch(self, cert_epoch: int) -> list[dict[str, Any]]:
        with self.atomic_ledger_tx(write_lock=False) as conn:
            rows = conn.execute(
                "SELECT * FROM implant_ban_rules WHERE cert_epoch = ? ORDER BY fixture_id ASC",
                (cert_epoch,),
            ).fetchall()
            return [dict(r) for r in rows]

    def fetch_cert_entries_for_epoch(self, cert_epoch: int) -> list[dict[str, Any]]:
        with self.atomic_ledger_tx(write_lock=False) as conn:
            rows = conn.execute(
                "SELECT * FROM nmpa_cert_entries WHERE cert_epoch = ? ORDER BY fixture_id ASC",
                (cert_epoch,),
            ).fetchall()
            return [dict(r) for r in rows]

    def fetch_idempotency_key(self, idempotency_key: str) -> dict[str, Any] | None:
        with self.atomic_ledger_tx(write_lock=False) as conn:
            row = conn.execute(
                "SELECT * FROM cert_publish_idempotency WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            return dict(row) if row is not None else None
