"""Public service facade for NMPA-gated IPS exposure debiasing."""

from __future__ import annotations

from dental_implant_recall.core import DentalPolicySettings, load_dental_policy
from dental_implant_recall.dental_ips_debiaser.contracts import (
    DebiasedImplantPool,
    ImplantEvalMetrics,
)
from dental_implant_recall.dental_ips_debiaser.position_debiaser import (
    filter_and_debias_implants,
    safe_implant_eval_metrics,
)
from dental_implant_recall.fixture_lex_channel.contracts import ImplantSkuSpec
from dental_implant_recall.implant_rrf_merger.contracts import MergedImplantPool
from dental_implant_recall.reg_cert_veto_gate.contracts import CertEpochSnapshot, OrderGateResult


class DentalIpsDebiaserService:
    """Applies NMPA certificate veto filtering and IPS position debiasing with cache invalidation."""

    def __init__(self, policy: DentalPolicySettings | None = None) -> None:
        self._policy = policy or load_dental_policy()
        self._pool_memo: dict[str, DebiasedImplantPool] = {}
        self._memo_cfg_hash: str | None = None

    def _evict_if_cert_changed(self, config_hash: str) -> None:
        if self._memo_cfg_hash != config_hash:
            self._pool_memo.clear()
            self._memo_cfg_hash = config_hash

    def debias_and_gate(
        self,
        clinic_id: str,
        merged_pool: MergedImplantPool,
        catalog: dict[str, ImplantSkuSpec],
        cert_epoch: CertEpochSnapshot | None,
        use_cache: bool = True,
        order_gate: OrderGateResult | None = None,
    ) -> DebiasedImplantPool:
        cfg_hash = cert_epoch.config_hash if cert_epoch else merged_pool.config_hash
        epoch_num = cert_epoch.cert_epoch if cert_epoch else merged_pool.cert_epoch
        self._evict_if_cert_changed(cfg_hash)

        key = f"{cfg_hash}:{clinic_id}:{merged_pool.query_id}"
        if order_gate is not None:
            # 采购时刻/手术日/阈值不同会改变临期裁定，缓存键必须绑定订单口径指纹。
            key = f"{key}:og:{order_gate.cache_fragment}"
        if use_cache and key in self._pool_memo:
            prev = self._pool_memo[key]
            return DebiasedImplantPool(
                query_id=merged_pool.query_id,
                clinic_id=clinic_id,
                cert_epoch=prev.cert_epoch,
                config_hash=prev.config_hash,
                gate_status=prev.gate_status,
                from_cache=True,
                compliant_choices=prev.compliant_choices,
                vetoed_fixtures=prev.vetoed_fixtures,
                veto_severities=prev.veto_severities,
            )

        choices, vetoed, severities = filter_and_debias_implants(
            merged_items=list(merged_pool.items),
            catalog=catalog,
            cert_epoch=cert_epoch,
            policy=self._policy,
            order_gate=order_gate,
        )
        gate_status = "COMPLIANT_AVAILABLE" if choices else "NO_COMPLIANT_FIXTURES"
        pool = DebiasedImplantPool(
            query_id=merged_pool.query_id,
            clinic_id=clinic_id,
            cert_epoch=epoch_num,
            config_hash=cfg_hash,
            gate_status=gate_status,
            from_cache=False,
            compliant_choices=tuple(choices),
            vetoed_fixtures=tuple(vetoed),
            veto_severities=severities,
        )
        if use_cache:
            self._pool_memo[key] = pool
        return pool

    def evaluate(
        self,
        pools: list[DebiasedImplantPool],
        relevant_map: dict[str, tuple[str, ...]],
        k: int = 5,
    ) -> ImplantEvalMetrics:
        pairs = [
            (list(p.compliant_choices), relevant_map.get(p.query_id, ()))
            for p in pools
        ]
        return safe_implant_eval_metrics(pairs, k=k)

    def memo_size(self) -> int:
        return len(self._pool_memo)
