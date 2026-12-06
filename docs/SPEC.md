# 技术规格契约 (`dental_implant_recall`)

## 1. 三路异构召回与规格归一契约

- **品牌与规格词法路 (`fixture_lex_channel`)**：通过正则将 `Ø4.1x10mm` / `4.1*10` 统一映射为 `d41_l10`，再基于连通分量图 (`SpecAliasGraph`) 将中英文品牌简写（`Straumann BLT` <-> `士卓曼骨水平`）归并至字典序最小代表元，保证输入顺序无关性。
- **锥度与骨密度几何路 (`taper_spec_channel`)**：采用直径差与长度差高斯 RBF 核结合骨质分级（`D1..D4`）及锥形/内六角接口族兼容性计算物理匹配分。
- **诊所历史亲和路 (`clinic_hist_channel`)**：使用经验贝叶斯平滑成功率和对数全球销量先验估计诊所偏好的种植体亲和度，冷启动诊所平滑退化至全局先验。

## 2. NMPA 注册证效期门禁与版本传播契约

- **确定性严重度优先级**：`RECALLED_BATCH > CERT_EXPIRED > SCOPE_MISMATCH > COLD_STORAGE_HOLD`，在多条违规并发触发时输出完全确定的主拦截码。
- **SQLite WAL 乐观锁**：`publish_cert_epoch_wal` 在 `BEGIN IMMEDIATE` 中比对 `expected_optimistic_ver`，并生成绑定台账规则的 SHA-256 `config_hash`。
- **跨模块缓存失效**：`implant_rrf_merger` 与 `dental_ips_debiaser` 的缓存键均绑定 `config_hash`，注册证过期或吊销升版后自动失效旧缓存。

## 2.1 临期续证裁定与台账缺登契约（M8）

- **事实模型**：证照条目在既有字段外携带续证事实 `renewal_status`（`NONE` / `PENDING_REVIEW` / `APPROVED` / `REJECTED`，兼容 `renewal_pending`、`renewed` 等布尔与中英文别名）、`renewal_submitted_ts`、`renewal_decision_ts`、`renewed_valid_until_ts`、`renewal_expected_decision_ts`；完整事实随版次落盘 `nmpa_cert_entries`。
- **采购时刻锚点**：诊所召回/下单请求可传 `purchase_ts`（兼容 `order_ts`/`procurement_ts`/`buy_ts`）；缺省时以当前版次 `eval_ts` 为锚，保证同版次重放缓存稳定。可选 `surgery_ts`（兼容 `operation_ts`/`use_by_ts`）声明手术日；未提供时保护截止日 `D = purchase_ts + renewal_pending_cover_seconds`。
- **裁定口径**（`renewal_policy.adjudicate_order_gate`，口径号 `NMPA-NEAR-EXPIRY-RENEWAL-LEDGER-V1`）：
  1. 活跃证版次无该植体登记 → `CERT_LEDGER_MISSING` 硬拦，台账缺登植体不得进入可采结果；
  2. `purchase_ts >= valid_until_ts` → `CERT_EXPIRED`，自然到期即刻失效拦下（边界含等号）；
  3. 未过期且 `valid_until_ts - purchase_ts <= near_expiry_window_seconds` 判为临期：
     - `APPROVED`：凭续证获批事实（`renewed_valid_until_ts`）保留， advisory `NEAR_EXPIRY_RENEWAL_APPROVED_RETAINED`；
     - `REJECTED`：`CERT_RENEWAL_REJECTED` 拦截；
     - `PENDING_REVIEW`：`D <= valid_until_ts` 时现证覆盖手术/备货窗口，保留 `NEAR_EXPIRY_PENDING_COVERED_RETAINED`（不中断可安全备货排期）；`D > valid_until_ts` 且无获批事实时 `CERT_NEAR_EXPIRY_RENEWAL_PENDING` 拦截（不得把型号带到失效之后）；
  4. 硬违规与临期码并发时全量收集规则码，主码按扩展严重度序 `RECALLED_BATCH > CERT_EXPIRED > CERT_LEDGER_MISSING > CERT_RENEWAL_REJECTED > SCOPE_MISMATCH > COLD_STORAGE_HOLD > CERT_NEAR_EXPIRY_RENEWAL_PENDING` 确定性裁决。
- **审计单交待口径**：`ImplantFulfillAudit.gate_criteria`（含 `criteria_id`、中文 `criteria_summary`、阈值策略、时间锚点、规则表 `rules` 与一致性核对）与 `adjudication`（逐植体 `outcome/severity_code/matched_rules/advisory_codes/renewal_status/剩余效期/覆盖截止日/basis`）同时写入原子 JSON 审计文件与 `veto_exclusions.gate_criteria_json` / `adjudication_json` 列；HTTP `/dental/v1/recall` 响应与 `/dental/v1/audit/records` 原样回传。
- **重启恢复**：`DentalImplantProcurementEngine` 初始化即调用 `restore_active_epoch_snapshot`，从 `cert_head_state` + `nmpa_cert_versions` + `implant_ban_rules` + `nmpa_cert_entries` 重建当前禁售版次的裁决与续证事实；重启或换版中断后召回入口立即恢复禁售版次。
- **并发换版重试幂等**：发布在同一 `BEGIN IMMEDIATE` 事务内先查 `cert_publish_idempotency` 键与同名版次指纹；同 `idempotency_key` 或同 `edition_name`+同 `config_hash` 的重试返回既有快照（`idempotent_replay=true`），不新增版次、不推进 `optimistic_ver`；同名不同内容报 `DUPLICATE_EDITION_NAME`，同键不同内容报 `IDEMPOTENCY_KEY_CONTENT_MISMATCH`；陈旧 `expected_optimistic_ver` 对新版次仍报 `STALE_CERT_EPOCH_LOCK`，`publish_cert_edition_with_retry` 重读头部版本后重试。

## 3. 标准化融合、IPS 纠偏与指标安全契约

- **中心化方差标准化**：先求均值中心化差值 `d = x - mu`，再算方差 `sum(d^2) / N`，分母取 `sqrt(max(var, 0) + eps)`，防止 `1e5` 大偏置相消和零方差除零。
- **异构融合与稳定 Softmax**：采用平滑参数 `k=25` 的 RRF 结合标准化得分，并使用最大值平移 Softmax，保证极端 ±500 分值无 `NaN/Inf`。
- **Gamma 截断 IPS 纠偏**：`ips_multiplier = (1 / max(propensity, floor)) ** ips_gamma`（归一化），恢复深坑位高临床评分种植体曝光。
- **空集安全指标**：合规列表或相关标签为空时显式记录 `empty_compliant_count` 并返回 `NO_COMPLIANT_FIXTURES`。
