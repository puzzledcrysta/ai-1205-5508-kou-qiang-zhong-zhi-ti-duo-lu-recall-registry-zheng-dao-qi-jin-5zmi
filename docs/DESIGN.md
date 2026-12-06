# 系统设计文档 · 口腔种植体多路召回与注册证到期禁售联动（`dental_implant_recall`）

## 1. 系统定位与架构概览

- 领域：AI/ML - 搜索与推荐
- 核心机制：融合品牌规格词法召回、几何锥度骨密度匹配与诊所历史亲和度三路异构召回；经中心化 Z-Score 校准与 RRF 秩融合后，联动 SQLite WAL 乐观锁维护的 NMPA 注册证效期/批件召回门禁执行确定性剔除、Gamma-IPS 曝光位置纠偏与版本哈希缓存失效，并生成合规采购审计清单。
- 使用者与场景：口腔诊所采购平台在种植体型号混写检索与 NMPA 注册证临期/批件召回场景下确保零过期器械流出。
- **业务对象与输出**：对象：口腔诊所种植体型号检索与医疗注册证效期台账；结果：位置纠偏多路可采种植体单与过期批件禁售剔除记录
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| 种植体词法路 (`fixture_lex_channel`) | 尺寸正则规范化、顺序无关连通分量别名归一与 TF-IDF 余弦召回 | 模块门面 `service.py` | `src/dental_implant_recall/fixture_lex_channel/contracts.py` `src/dental_implant_recall/fixture_lex_channel/lexical_matcher.py` `src/dental_implant_recall/fixture_lex_channel/service.py` | `tests/test_fixture_lex_channel.py` |
| 锥度规格路 (`taper_spec_channel`) | 基于直径/长度 RBF 核、骨密度分级与接口族匹配度评分召回 | 模块门面 `service.py` | `src/dental_implant_recall/taper_spec_channel/contracts.py` `src/dental_implant_recall/taper_spec_channel/geometry_scorer.py` `src/dental_implant_recall/taper_spec_channel/service.py` | `tests/test_taper_spec_channel.py` |
| 诊所历史路 (`clinic_hist_channel`) | 诊所历史种植体订单经验贝叶斯成功率与冷启动全局先验召回 | 模块门面 `service.py` | `src/dental_implant_recall/clinic_hist_channel/contracts.py` `src/dental_implant_recall/clinic_hist_channel/prosthetic_affinity.py` `src/dental_implant_recall/clinic_hist_channel/service.py` | `tests/test_clinic_hist_channel.py` |
| 注册证门禁 (`reg_cert_veto_gate`) | NMPA 注册证效期/召回批件确定性优先级裁决、SQLite WAL 乐观锁发布与配置哈希生成 | 模块门面 `service.py` | `src/dental_implant_recall/reg_cert_veto_gate/contracts.py` `src/dental_implant_recall/reg_cert_veto_gate/nmpa_veto_rules.py` `src/dental_implant_recall/reg_cert_veto_gate/service.py` | `tests/test_reg_cert_veto_gate.py` |
| 多路融合器 (`implant_rrf_merger`) | 中心化方差标准化、RRF 异构融合、最大值平移稳定 Softmax 与哈希缓存失效 | 模块门面 `service.py` | `src/dental_implant_recall/implant_rrf_merger/contracts.py` `src/dental_implant_recall/implant_rrf_merger/rrf_calibrator.py` `src/dental_implant_recall/implant_rrf_merger/service.py` | `tests/test_implant_rrf_merger.py` |
| 采购位置纠偏 (`dental_ips_debiaser`) | 执行 NMPA 禁售剔除、Gamma 截断 IPS 曝光纠偏、空池安全指标评估与哈希缓存失效 | 模块门面 `service.py` | `src/dental_implant_recall/dental_ips_debiaser/contracts.py` `src/dental_implant_recall/dental_ips_debiaser/position_debiaser.py` `src/dental_implant_recall/dental_ips_debiaser/service.py` | `tests/test_dental_ips_debiaser.py` |
| 合规履约台账 (`implant_fulfill_log`) | 校验可采与剔除划分守恒及零过期证照泄露，落盘 WAL 与原子 JSON 审计记录 | 模块门面 `service.py` | `src/dental_implant_recall/implant_fulfill_log/contracts.py` `src/dental_implant_recall/implant_fulfill_log/exclusion_auditor.py` `src/dental_implant_recall/implant_fulfill_log/service.py` | `tests/test_implant_fulfill_log.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 规则优先级冲突仲裁 (M4) | 同一种植体同时存在批件召回、注册证过期与超范围经营时主拦截码随规则顺序漂移；常见误区：按 `if/elif` 书写顺序提前返回或覆盖原因码 | 按严格严重度序列 `RECALLED_BATCH > CERT_EXPIRED > SCOPE_MISMATCH > COLD_STORAGE_HOLD` 裁决主码 | `src/dental_implant_recall/reg_cert_veto_gate/nmpa_veto_rules.py:48` | `tests/test_reg_cert_veto_gate.py::TestRegCertVetoGate::test_veto_severity_order_invariant_under_rule_permutation` |
| 实体等价类归并一致性 (M1) | `Ø4.1x10mm`、`4.1*10` 与 `士卓曼骨水平` / `Straumann BLT` 因输入顺序不同生成不同规范名；常见误区：依赖插入顺序写入别名表导致乱序后检索不匹配 | 正则规范化尺寸后经 `SpecAliasGraph` 连通分量取最小字典序代表元 | `src/dental_implant_recall/fixture_lex_channel/lexical_matcher.py:20` | `tests/test_fixture_lex_channel.py::TestFixtureLexChannel::test_brand_and_dimension_alias_order_invariance` |
| 并发更新乐观锁冲突拦截 (M4) | 并发吊销注册证与常规证照续期提交时发生陈旧版次覆盖；常见误区：无锁直接更新 `cert_head_state` 导致已吊销器械恢复可采 | 在 SQLite WAL `BEGIN IMMEDIATE` 中比对 `expected_optimistic_ver` 并拒收陈旧提交 | `src/dental_implant_recall/reg_cert_veto_gate/nmpa_veto_rules.py:83` | `tests/test_reg_cert_veto_gate.py::TestRegCertVetoGate::test_optimistic_lock_rejects_stale_cert_epoch` |
| 极端得分数值溢出稳定性 (M5) | 极端融合打分（±500）下 Softmax 上溢 `inf` 或全零除零；常见误区：直接 `exp(score)` 求和触发溢出或 `NaN` | 采用最大值平移及下界截断的 `shifted_softmax`，相对 Decimal 误差 `<1e-6` | `src/dental_implant_recall/implant_rrf_merger/rrf_calibrator.py:26` | `tests/test_implant_rrf_merger.py::TestImplantRrfMerger::test_shifted_softmax_against_decimal_oracle` |
| 单趟方差归约与零方差保护 (M5) | 大偏置得分（`1e5 + delta`）或全常数通道分造成方差相消负数或除零崩溃；常见误区：朴素 `E[x^2]-E[x]^2` 开方得 `NaN` 或零标准差除零 | 两趟中心化均值方差计算并将 `eps` 置于 `sqrt(max(var, 0) + eps)` 内 | `src/dental_implant_recall/implant_rrf_merger/rrf_calibrator.py:14` | `tests/test_implant_rrf_merger.py::TestImplantRrfMerger::test_centered_zscore_stability_at_large_offset_and_constant` |
| 空集与零正样本安全评测 (M6) | 注册证全部过期导致合规可采列表为空时 NDCG/MRR/F1 除零报错；常见误区：未判空直接按列表长度或命中数计算指标 | 显式统计 `empty_compliant_count` 并返回 `NO_COMPLIANT_FIXTURES` 安全状态 | `src/dental_implant_recall/dental_ips_debiaser/position_debiaser.py:79` | `tests/test_dental_ips_debiaser.py::TestDentalIpsDebiaser::test_empty_compliant_pool_safe_metrics` |
| 多路异构分数融合与位置纠偏 (M5 / M6) | 词法/几何/历史分数尺度悬殊直接相加失真，且采购门户首屏高曝光老品牌压制深坑位高临床评分新品；常见误区：直接累加原始分且忽略门户坑位曝光倾向偏差 | 采用 RRF + 中心化 Z-Score 融合（放大千倍不变）与 Gamma 截断 IPS 位置纠偏 | `src/dental_implant_recall/dental_ips_debiaser/position_debiaser.py:17` | `tests/test_dental_ips_debiaser.py::TestDentalIpsDebiaser::test_ips_debiasing_elevates_high_clinical_tail_implant` |
| 版本与参数变更缓存自动失效 (M5 / M6) | 注册证效期台账升版或批件吊销后，下游融合器与纠偏器仍命中旧版缓存；常见误区：缓存键未绑定台账 `config_hash` 导致过期器械漏过门禁 | 检测 `config_hash` 变更后自动清空上游融合及下游纠偏缓存并重新裁决 | `src/dental_implant_recall/implant_rrf_merger/service.py:26` | `tests/test_implant_rrf_merger.py::TestImplantRrfMerger::test_cert_epoch_config_hash_invalidates_merge_cache` |
| 临期续证未决的备货/手术取舍 (M8) | 尚未过期但续证审核未决时，提前全拦可保证手术日在效期内却中断可安全备货排期；盲目放行可能把型号带到失效之后；常见误区：对 PENDING 一律拦截或一律放行 | 以采购时刻 P 为锚、手术日（缺省 P+安全备货窗口）为保护截止 D，结合续证状态/提交/获批事实裁定：`D≤V` 保留、`D>V` 且无获批事实拦截，口径与逐植体依据写入审计单 | `src/dental_implant_recall/reg_cert_veto_gate/renewal_policy.py:96` | `tests/test_renewal_ledger_gate.py::TestRenewalAdjudicator` |
| 台账缺登与自然到期 (M8) | 召回候选在注册证台账无登记，或采购时刻已到/越过 `valid_until_ts`；常见误区：仅按商品主数据 `cert_no` 放行或把缺登项静默丢弃导致划分不守恒 | 缺登一律 `CERT_LEDGER_MISSING` 硬拦且不得进入可采结果；`P≥V` 即刻 `CERT_EXPIRED`（边界含等号）；缺主数据候选记 `CATALOG_MASTER_MISSING` 并参与剔除留痕 | `src/dental_implant_recall/reg_cert_veto_gate/renewal_policy.py:150` | `tests/test_renewal_ledger_gate.py::TestEngineRenewalFlow::test_recall_entry_blocks_ledger_missing_and_rules_pending` |
| 重启恢复禁售版次与并发重试幂等 (M8) | 重启/换版中断后引擎内存世代丢失；并发换版下客户端重试产生重复版次或陈旧覆盖；常见误区：仅依赖内存快照或重试即新建同名版次 | 引擎初始化从 SQLite 头部+版次+规则+证照事实重建活跃禁售版次；发布事务内对 `idempotency_key` 与同名同指纹版次幂等重放，陈旧锁对新版次拒收并支持重读头部重试 | `src/dental_implant_recall/reg_cert_veto_gate/nmpa_veto_rules.py:128` | `tests/test_renewal_ledger_gate.py::TestEngineRenewalFlow::test_restart_restores_banned_edition_and_renewal_facts`、`test_concurrent_same_edition_retries_are_idempotent` |

## 4. 核心不变式与一致性约束

- **版本与缓存一致性**：每次策略、词典、特征契约或权限配置发生发布或回滚，均生成确定性配置指纹并同步失效关联子系统缓存。
- **并发写原子性**：所有状态切换均在 SQLite WAL 事务内执行版本校验与原子落盘，过期提交直接拒绝并保留错误码。
- **数值与边界稳定性**：概率归一化、方差归约与空集指标计算均经过极端值保护，确保无 `NaN` / `Inf` 或除零异常。

## 5. 运行边界与非目标范围

- 本系统定位为单机离线自足的检索/推荐核心引擎（CLI + 标准库 HTTP 服务），不依赖外部消息队列、分布式向量库或第三方 Python 运行时包。
- 持久化状态默认写入本地 SQLite WAL 数据库与原子 JSON 快照文件；容器部署支持纯标准库跨架构（`arm64` / `amd64`）无网运行。
