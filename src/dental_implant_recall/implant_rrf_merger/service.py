"""Public service facade for multi-channel implant RRF merger with cert-epoch cache invalidation."""

from __future__ import annotations

from dental_implant_recall.clinic_hist_channel.contracts import ClinicHistoryHit
from dental_implant_recall.core import DentalPolicySettings, load_dental_policy
from dental_implant_recall.fixture_lex_channel.contracts import LexicalRecallHit
from dental_implant_recall.implant_rrf_merger.contracts import MergedImplantPool
from dental_implant_recall.implant_rrf_merger.rrf_calibrator import (
    centered_zscore,
    merge_implant_channels,
    shifted_softmax,
)
from dental_implant_recall.reg_cert_veto_gate.contracts import CertEpochSnapshot
from dental_implant_recall.taper_spec_channel.contracts import TaperSpecHit


class ImplantRrfMergerService:
    """Merges 3 dental recall channels and invalidates cached merges on cert config_hash updates."""

    def __init__(self, policy: DentalPolicySettings | None = None) -> None:
        self._policy = policy or load_dental_policy()
        self._merge_cache: dict[str, MergedImplantPool] = {}
        self._epoch_hash: str | None = None

    def _invalidate_stale_epoch(self, config_hash: str) -> None:
        if self._epoch_hash != config_hash:
            self._merge_cache.clear()
            self._epoch_hash = config_hash

    def merge(
        self,
        query_id: str,
        lex_hits: list[LexicalRecallHit],
        taper_hits: list[TaperSpecHit],
        hist_hits: list[ClinicHistoryHit],
        cert_epoch: CertEpochSnapshot | None = None,
        use_cache: bool = True,
    ) -> MergedImplantPool:
        epoch_id = cert_epoch.cert_epoch if cert_epoch else 0
        cfg_hash = cert_epoch.config_hash if cert_epoch else "no-cert-gate"
        self._invalidate_stale_epoch(cfg_hash)

        cache_key = f"{cfg_hash}:{query_id}"
        if use_cache and cache_key in self._merge_cache:
            cached = self._merge_cache[cache_key]
            return MergedImplantPool(
                query_id=query_id,
                cert_epoch=cached.cert_epoch,
                config_hash=cached.config_hash,
                from_cache=True,
                items=cached.items,
            )

        items = merge_implant_channels(
            lex_hits=lex_hits,
            taper_hits=taper_hits,
            hist_hits=hist_hits,
            policy=self._policy,
        )
        pool = MergedImplantPool(
            query_id=query_id,
            cert_epoch=epoch_id,
            config_hash=cfg_hash,
            from_cache=False,
            items=tuple(items),
        )
        if use_cache:
            self._merge_cache[cache_key] = pool
        return pool

    def cache_count(self) -> int:
        return len(self._merge_cache)

    @staticmethod
    def zscore_centered(samples: list[float], eps: float = 1e-8) -> list[float]:
        return centered_zscore(samples, eps=eps)

    @staticmethod
    def softmax_stable(scores: list[float], temperature: float = 1.0) -> list[float]:
        return shifted_softmax(scores, temperature=temperature)
