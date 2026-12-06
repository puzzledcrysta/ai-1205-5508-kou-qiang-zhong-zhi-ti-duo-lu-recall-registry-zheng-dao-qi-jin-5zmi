# 架构与核心设计 · 口腔种植体多路召回与注册证到期禁售联动 (`dental_implant_recall`)

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）
- **核心机制**：融合品牌规格词法召回、几何锥度骨密度匹配与诊所历史亲和度三路异构召回；经中心化 Z-Score 校准与 RRF 秩融合后，联动 SQLite WAL 乐观锁维护的 NMPA 注册证效期/批件召回门禁执行确定性剔除、Gamma-IPS 曝光位置纠偏与版本哈希缓存失效，并生成合规采购审计清单。
- **业务场景**：口腔诊所采购平台在种植体型号混写检索与 NMPA 注册证临期/批件召回场景下确保零过期器械流出。

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| 种植体词法路 (`fixture_lex_channel`) | 尺寸正则规范化、顺序无关连通分量别名归一与 TF-IDF 余弦召回 | `src/dental_implant_recall/fixture_lex_channel/contracts.py` `src/dental_implant_recall/fixture_lex_channel/lexical_matcher.py` `src/dental_implant_recall/fixture_lex_channel/service.py` | `tests/test_fixture_lex_channel.py` |
| 锥度规格路 (`taper_spec_channel`) | 基于直径/长度 RBF 核、骨密度分级与接口族匹配度评分召回 | `src/dental_implant_recall/taper_spec_channel/contracts.py` `src/dental_implant_recall/taper_spec_channel/geometry_scorer.py` `src/dental_implant_recall/taper_spec_channel/service.py` | `tests/test_taper_spec_channel.py` |
| 诊所历史路 (`clinic_hist_channel`) | 诊所历史种植体订单经验贝叶斯成功率与冷启动全局先验召回 | `src/dental_implant_recall/clinic_hist_channel/contracts.py` `src/dental_implant_recall/clinic_hist_channel/prosthetic_affinity.py` `src/dental_implant_recall/clinic_hist_channel/service.py` | `tests/test_clinic_hist_channel.py` |
| 注册证门禁 (`reg_cert_veto_gate`) | NMPA 注册证效期/召回批件确定性优先级裁决、SQLite WAL 乐观锁发布与配置哈希生成 | `src/dental_implant_recall/reg_cert_veto_gate/contracts.py` `src/dental_implant_recall/reg_cert_veto_gate/nmpa_veto_rules.py` `src/dental_implant_recall/reg_cert_veto_gate/service.py` | `tests/test_reg_cert_veto_gate.py` |
| 多路融合器 (`implant_rrf_merger`) | 中心化方差标准化、RRF 异构融合、最大值平移稳定 Softmax 与哈希缓存失效 | `src/dental_implant_recall/implant_rrf_merger/contracts.py` `src/dental_implant_recall/implant_rrf_merger/rrf_calibrator.py` `src/dental_implant_recall/implant_rrf_merger/service.py` | `tests/test_implant_rrf_merger.py` |
| 采购位置纠偏 (`dental_ips_debiaser`) | 执行 NMPA 禁售剔除、Gamma 截断 IPS 曝光纠偏、空池安全指标评估与哈希缓存失效 | `src/dental_implant_recall/dental_ips_debiaser/contracts.py` `src/dental_implant_recall/dental_ips_debiaser/position_debiaser.py` `src/dental_implant_recall/dental_ips_debiaser/service.py` | `tests/test_dental_ips_debiaser.py` |
| 合规履约台账 (`implant_fulfill_log`) | 校验可采与剔除划分守恒及零过期证照泄露，落盘 WAL 与原子 JSON 审计记录 | `src/dental_implant_recall/implant_fulfill_log/contracts.py` `src/dental_implant_recall/implant_fulfill_log/exclusion_auditor.py` `src/dental_implant_recall/implant_fulfill_log/service.py` | `tests/test_implant_fulfill_log.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | M4：同一种植体同时存在批件召回、注册证过期与超范围经营时主拦截码随规则顺序漂移：按严格严重度序列 `RECALLED_BATCH > CERT_EXPIRED > SCOPE_MISMATCH > COLD_STORAGE_HOLD` 裁决主码 | `src/dental_implant_recall/reg_cert_veto_gate/nmpa_veto_rules.py:48` | `tests/test_reg_cert_veto_gate.py::TestRegCertVetoGate::test_veto_severity_order_invariant_under_rule_permutation` |
| INV-02 | M1：`Ø4.1x10mm`、`4.1*10` 与 `士卓曼骨水平` / `Straumann BLT` 因输入顺序不同生成不同规范名：正则规范化尺寸后经 `SpecAliasGraph` 连通分量取最小字典序代表元 | `src/dental_implant_recall/fixture_lex_channel/lexical_matcher.py:20` | `tests/test_fixture_lex_channel.py::TestFixtureLexChannel::test_brand_and_dimension_alias_order_invariance` |
| INV-03 | M4：并发吊销注册证与常规证照续期提交时发生陈旧版次覆盖：在 SQLite WAL `BEGIN IMMEDIATE` 中比对 `expected_optimistic_ver` 并拒收陈旧提交 | `src/dental_implant_recall/reg_cert_veto_gate/nmpa_veto_rules.py:83` | `tests/test_reg_cert_veto_gate.py::TestRegCertVetoGate::test_optimistic_lock_rejects_stale_cert_epoch` |
| INV-04 | M5：极端融合打分（±500）下 Softmax 上溢 `inf` 或全零除零：采用最大值平移及下界截断的 `shifted_softmax`，相对 Decimal 误差 `<1e-6` | `src/dental_implant_recall/implant_rrf_merger/rrf_calibrator.py:26` | `tests/test_implant_rrf_merger.py::TestImplantRrfMerger::test_shifted_softmax_against_decimal_oracle` |
| INV-05 | M5：大偏置得分（`1e5 + delta`）或全常数通道分造成方差相消负数或除零崩溃：两趟中心化均值方差计算并将 `eps` 置于 `sqrt(max(var, 0) + eps)` 内 | `src/dental_implant_recall/implant_rrf_merger/rrf_calibrator.py:14` | `tests/test_implant_rrf_merger.py::TestImplantRrfMerger::test_centered_zscore_stability_at_large_offset_and_constant` |
| INV-06 | M6：注册证全部过期导致合规可采列表为空时 NDCG/MRR/F1 除零报错：显式统计 `empty_compliant_count` 并返回 `NO_COMPLIANT_FIXTURES` 安全状态 | `src/dental_implant_recall/dental_ips_debiaser/position_debiaser.py:79` | `tests/test_dental_ips_debiaser.py::TestDentalIpsDebiaser::test_empty_compliant_pool_safe_metrics` |
| INV-07 | M5 / M6：词法/几何/历史分数尺度悬殊直接相加失真，且采购门户首屏高曝光老品牌压制深坑位高临床评分新品：采用 RRF + 中心化 Z-Score 融合（放大千倍不变）与 Gamma 截断 IPS 位置纠偏 | `src/dental_implant_recall/dental_ips_debiaser/position_debiaser.py:17` | `tests/test_dental_ips_debiaser.py::TestDentalIpsDebiaser::test_ips_debiasing_elevates_high_clinical_tail_implant` |
| INV-08 | M5 / M6：注册证效期台账升版或批件吊销后，下游融合器与纠偏器仍命中旧版缓存：检测 `config_hash` 变更后自动清空上游融合及下游纠偏缓存并重新裁决 | `src/dental_implant_recall/implant_rrf_merger/service.py:26` | `tests/test_implant_rrf_merger.py::TestImplantRrfMerger::test_cert_epoch_config_hash_invalidates_merge_cache` |
