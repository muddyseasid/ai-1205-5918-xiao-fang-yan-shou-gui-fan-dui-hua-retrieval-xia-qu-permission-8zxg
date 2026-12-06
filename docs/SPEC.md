# 技术规格说明书 · `fire_code_rag`

## 1. 系统架构与有向无环依赖（DAG）

系统由 `core/fire_wal_store.py` 与 7 个物理隔离的领域子包组成，依赖关系为严格 DAG：

1. `fire_dialog_rewriter`（仅依赖标准库）：多轮建筑属性继承与全角/Emoji/组合字符 UTF-8 字节偏移对齐。
2. `district_acl_pruner`（依赖 `core`）：支队/大队辖区及涉密等级前置裁剪与 `config_hash` 绑定缓存。
3. `code_revision_chain`（依赖 `core`）：半开区间 `[eff_from, eff_to)` 裁决、重叠窗口检测与时间线缓存。
4. `clause_hybrid_retriever`（依赖 `core`、前三者公开 `contracts`）：稀疏 BM25 + 32 维语义余弦打分、max-shift Softmax、空集合安全返回与自由能 OOD 拒识。
5. `citation_grounding_check`（依赖 `core`、修订链与检索 `contracts`）：逐句引文 span 与字节偏移精确核查。
6. `fire_rag_transcript`（依赖 `core` 及上游 `contracts`）：多阶段 `config_hash` 校验、SQLite 持久化与 `tempfile + os.replace` 原子 JSON 导出。
7. `fire_corpus_version_db`（依赖 `core` 及 `district_acl_pruner`、`code_revision_chain`、`fire_rag_transcript` 公开 `service`）：SQLite WAL `BEGIN IMMEDIATE` 乐观锁修订/废止/回退及 `config_hash` 广播。

## 2. 数学公式与数值容限

- **Max-shift Softmax 与 LogSumExp**：
  给定温度 $T > 0$ 与打分向量 $z \in \mathbb{R}^N$：
  $$m = \max_i (z_i / T), \quad \text{LSE}(z/T) = m + \ln \sum_{i=1}^N e^{z_i / T - m}, \quad P_i = \frac{e^{z_i / T - m}}{\sum_{j=1}^N e^{z_j / T - m}}$$
  相对 50 位 `Decimal` 高精度参考实现的最大绝对误差容限：$\le 10^{-6}$。
- **归一化自由能 OOD 门限**：
  $$E_{\text{norm}}(x) = -T \left(\text{LSE}(z/T) - \ln N\right)$$
  当 $E_{\text{norm}}(x) > 0.45$ 且最大稀疏/语义对齐度 $< 0.40$ 时，触发 `OOD_OUT_OF_DOMAIN` 拒识。
- **期望校准误差（ECE）**：按 10 个等宽置信度分桶统计加权平均 $|\text{acc}(B_m) - \text{conf}(B_m)|$，空桶自动跳过。

## 3. 状态迁移与版本广播机制

1. 语料库在 `corpus_meta` 表维护单调递增 `revision` 与 24 位十六进制 SHA-256 `config_hash`。
2. 任何 `REVISE`、`REVOKE`、`ROLLBACK` 操作必须在 `BEGIN IMMEDIATE` 事务内校验 `expected_revision == current_revision`，否则回滚并返回 `409 STALE_REVISION_CONFLICT`。
3. 提交成功后立即调用下游三模块的 `on_corpus_config_updated(to_revision, new_config_hash)` 使旧缓存失效，并在后续请求中校验 `expected_config_hash` 一致性。

## 4. 退化原因码表

| 原因码 | HTTP 状态 | 触发条件 |
|---|---:|---|
| `OK` | 200 | 检索、核查与台账记录正常完成 |
| `EMPTY_AUTHORIZED_CORPUS` | 200 | 前置 ACL 或生效窗口裁剪后无可用在效条文 |
| `OOD_OUT_OF_DOMAIN` | 200 | 提问超出消防验收规范范围触发自由能拒识 |
| `STALE_REVISION_CONFLICT` | 409 | 修订/废止/回退提交的 `expected_revision` 落后于库内版本 |
| `STALE_CONFIG_HASH_MISMATCH` | 409 | 调用方或中间阶段持有的 `config_hash` 与当前激活版本不一致 |
| `REVISION_INTERVAL_OVERLAP` | 409 | 同条款号版本存在生效区间 `[eff_from, eff_to)` 重叠 |
| `GROUNDING_REVOKED_CLAUSE_CITED` | 200 | 核查单引用了已废止或已替代条文 |
| `GROUNDING_SPAN_MISMATCH` | 200 | 核查单引文片段或字节偏移与原文不一致 |
| `ACCEPTANCE_DATE_REQUIRED` | 200 | 复盘请求缺少原验收日期，拒绝锁定历史版本 |
| `INVALID_ACCEPTANCE_DATE` | 400 | 验收日期无法解析为 ISO-8601 |
| `ACCEPTANCE_DATE_IN_FUTURE` | 200 | 验收/复盘基准日期晚于复核时刻 |
| `STALE_ACCEPTANCE_DATE_FOR_NEW_ACCEPTANCE` | 200 | 新验收误带旧验收日期或要求旧版，拒绝旧版召回并回退现行版本 |
| `ACCEPTANCE_DATE_PHRASING_CONFLICT` | 200 | 问法与日期冲突（复盘时点却要求现行版本，或新验收却要求旧版） |
| `NO_VERSION_EFFECTIVE_AT_ACCEPTANCE_DATE` | 200 | 基准日期上无任何在效版本 |
| `SUPERSESSION_SUCCESSOR_ACL_DENIED` | 403 | 替代链的继任条文超出调用方辖区/密级授权（越权拦截） |
| `SUPERSESSION_TERMINAL_REVOKED` | 200 | 替代链终点为已废止条文 |
| `REVISE_RETIRED_CLAUSE_REJECTED` | 409 | 试图修订已废止或已被替代的条文，拒绝发布并保留原替代链 |

## 5. 验收日期与版本基准裁决

1. **版本基准日期**：`query_time` 默认即版本基准日期；对旧楼复盘必须提供 `acceptance_date`（原验收日期），系统将基准日期锁定为原验收日期，并允许召回/核验该日期生效的 `SUPERSEDED` 原版本。
2. **复盘沿用原版本**：`retro_review=true` 或问法含复盘标记（复盘/复查/回顾/原验收等）且可解析原验收日期时，`AcceptanceBasis.version_locked=true`；原版本仍遵守半开区间 `[eff_from, eff_to)`，`REVOKED` 一律不可引用。
3. **新验收不带旧日期**：新验收问法一律使用复核时刻的现行版本；若携带的 `acceptance_date` 早于最新版本切换点，标记 `STALE_ACCEPTANCE_DATE_FOR_NEW_ACCEPTANCE`，基准日期回退至最新生效切换点，绝不引用旧版。
4. **问法与日期冲突**：复盘时点却要求“现行/最新版”，或新验收却要求“旧版/已废止”，标记 `ACCEPTANCE_DATE_PHRASING_CONFLICT` 且不锁定版本，核查单显式标注冲突并回退现行版本。
5. **替代链检索**：现行要求下按旧条号检索时，沿 `supersedes_id` 链正向定位继任条文（支持多跳、按基准日期的 as-of 语义）；每一跳均须在 `authorized_clause_ids` 内，越权即返回 `403 SUPERSESSION_SUCCESSOR_ACL_DENIED`。
6. **核查单适用版本**：依据单逐句标注 `（版本X·现行版本/原版本）`，并在复盘时标注“适用：复盘原验收日期 … 生效版本”，使核查单可直接标明其适用版本。

## 6. 修订保护

对 `REVOKED` 或已被 `SUPERSEDED` 的条文提交 `REVISE` 一律拒绝（`409 REVISE_RETIRED_CLAUSE_REJECTED`），不写入任何修订、不改变 `revision`，原 `supersedes_id` 替代链与历史依据完整保留；只允许在链条当前 `ACTIVE` 版本之上继续修订。
