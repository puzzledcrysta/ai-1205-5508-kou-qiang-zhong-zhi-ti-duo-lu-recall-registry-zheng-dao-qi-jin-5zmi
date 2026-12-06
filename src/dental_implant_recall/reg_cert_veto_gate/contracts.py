"""Contracts for NMPA registration certificates, veto verdicts, and epoch snapshots."""

from __future__ import annotations

import dataclasses
from typing import Any


@dataclasses.dataclass(frozen=True)
class NmpaCertificateEntry:
    cert_no: str
    fixture_id: str
    valid_until_ts: int
    recalled_batch: bool
    scope_approved: bool
    storage_hold: bool

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> NmpaCertificateEntry:
        return cls(
            cert_no=str(raw["cert_no"]).strip().upper(),
            fixture_id=str(raw["fixture_id"]).strip().upper(),
            valid_until_ts=int(raw["valid_until_ts"]),
            recalled_batch=bool(raw.get("recalled_batch", False)),
            scope_approved=bool(raw.get("scope_approved", True)),
            storage_hold=bool(raw.get("storage_hold", False)),
        )


@dataclasses.dataclass(frozen=True)
class CertVetoDecision:
    fixture_id: str
    cert_no: str
    vetoed: bool
    severity_code: str
    matched_rules: tuple[str, ...]
    valid_until_ts: int


@dataclasses.dataclass(frozen=True)
class CertEpochSnapshot:
    cert_epoch: int
    edition_name: str
    config_hash: str
    optimistic_ver: int
    vetoed_fixtures: frozenset[str]
    decisions: dict[str, CertVetoDecision]
    eval_ts: int
