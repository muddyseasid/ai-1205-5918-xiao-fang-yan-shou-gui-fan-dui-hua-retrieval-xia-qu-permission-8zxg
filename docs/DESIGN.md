# 系统设计文档 · 消防验收规范对话检索与辖区权限版本失效（`fire_code_rag`）

## 1. 系统定位与架构概览

- **领域**：AI/ML - 搜索与推荐
- **核心机制**：面向消防监督员多轮验收规范追问，在召回前完成支队/大队辖区与涉密场所 ACL 前置裁剪、按半开生效区间 `[eff_from, eff_to)` 解析规范修订链、执行稀疏条文号+稠密语义混合检索与自由能 OOD 拒识，并逐句核查在效条文精确 span 与零引用作废条文，依托 SQLite WAL 乐观锁与 `config_hash` 跨模块广播实现全流程可溯源核查依据单输出。
- **使用者与场景**：消防监督员在现场验收多轮追问中依据现行规范检索核查依据，以及规范维护人员在条文修订、废止与版本回退时保证下游权限缓存与历史台账不出现陈旧复用。
- **业务对象与输出**：对象：消防监督员多轮验收条文追问与规范修订链及辖区 ACL；结果：辖区前置裁剪且零引用作废条文的可溯源核查依据单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| 多轮对话指代消解改写 | 解析建筑分类、耐火等级与全角/Emoji 精确字节偏移 | `POST /api/v1/fire-rag/ask` | `src/fire_code_rag/fire_dialog_rewriter/dialog_rewriter.py` `src/fire_code_rag/fire_dialog_rewriter/contracts.py` `src/fire_code_rag/fire_dialog_rewriter/service.py` | `tests/test_fire_dialog_rewriter.py` |
| 辖区与涉密前置 ACL 裁剪 | 在召回前按支队/大队辖区与密级裁剪候选集并绑定 `config_hash` | `POST /api/v1/fire-rag/ask` | `src/fire_code_rag/district_acl_pruner/acl_prefilter.py` `src/fire_code_rag/district_acl_pruner/contracts.py` `src/fire_code_rag/district_acl_pruner/service.py` | `tests/test_district_acl_pruner.py` |
| 规范修订链与生效窗口解析 | 校验半开区间 `[eff_from, eff_to)` 与重叠版本冲突并剔除废止条文 | `POST /api/v1/fire-rag/ask` | `src/fire_code_rag/code_revision_chain/revision_timeline.py` `src/fire_code_rag/code_revision_chain/contracts.py` `src/fire_code_rag/code_revision_chain/service.py` | `tests/test_code_revision_chain.py` |
| 混合检索校准与 OOD 拒识 | 稀疏条文号+稠密向量检索、max-shift Softmax 与自由能拒识 | `POST /api/v1/fire-rag/ask` | `src/fire_code_rag/clause_hybrid_retriever/clause_scorer.py` `src/fire_code_rag/clause_hybrid_retriever/contracts.py` `src/fire_code_rag/clause_hybrid_retriever/service.py` | `tests/test_clause_hybrid_retriever.py` |
| 逐句引文精确 Span 核查 | 校验核查依据单逐句引文是否精确命中在效条文原串且零引用作废条文 | `POST /api/v1/fire-rag/ask` | `src/fire_code_rag/citation_grounding_check/grounding_auditor.py` `src/fire_code_rag/citation_grounding_check/contracts.py` `src/fire_code_rag/citation_grounding_check/service.py` | `tests/test_citation_grounding_check.py` |
| 语料 WAL 版本乐观锁与广播 | 执行 `BEGIN IMMEDIATE` 修订/废止/回退并广播新 `config_hash` | `POST /api/v1/fire-rag/corpus/revise` | `src/fire_code_rag/fire_corpus_version_db/corpus_wal_db.py` `src/fire_code_rag/fire_corpus_version_db/contracts.py` `src/fire_code_rag/fire_corpus_version_db/service.py` | `tests/test_fire_corpus_version_db.py` |
| 溯源依据单与原子台账导出 | 记录权限裁剪审计、依据单到 SQLite 并原子导出 JSON 快照 | `GET /api/v1/fire-rag/transcripts/recent` | `src/fire_code_rag/fire_rag_transcript/transcript_ledger.py` `src/fire_code_rag/fire_rag_transcript/contracts.py` `src/fire_code_rag/fire_rag_transcript/service.py` | `tests/test_fire_rag_transcript.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 半开时间与数值区间边界 | 规范新旧版本在 `2023-06-01T00:00:00Z` 切换；直觉处理易导致：闭区间两端同时命中或同时漏算 | 统一按半开区间 `[eff_from, eff_to)` 在 UTC 精确判定归属 | `src/fire_code_rag/code_revision_chain/revision_timeline.py:25` | `tests/test_code_revision_chain.py::TestCodeRevisionChain::test_half_open_interval_exact_boundary_handoff` |
| 版本生效时间窗重叠控制 | 同条款号出现重叠生效时间段；直觉处理易导致：随机返回某版或混排输出 | 按条款号排序检测 `[from, to)` 交集并标记 `REVISION_INTERVAL_OVERLAP` 拦截 | `src/fire_code_rag/code_revision_chain/revision_timeline.py:65` | `tests/test_code_revision_chain.py::TestCodeRevisionChain::test_overlapping_effective_windows_detected_and_rejected` |
| 并发更新乐观锁冲突拦截 (并发提交陈旧 `expected_revision` 修改条文) | 后写直接覆盖最新规范版本 | SQLite WAL `BEGIN IMMEDIATE` 校验 `expected_revision` 并在失配时抛 `STALE_REVISION_CONFLICT` | `src/fire_code_rag/fire_corpus_version_db/corpus_wal_db.py:100` | `tests/test_fire_corpus_version_db.py::TestFireCorpusVersionDb::test_stale_revision_revise_and_revoke_rejected` |
| 极端得分数值溢出稳定性 | 混合打分极端 Logits 达 `±500`；直觉处理易导致：直接 `exp(x)` 上溢 `inf` 或 `0/0` 得 `NaN` | 采用 max-shift Softmax 与 LogSumExp，与 50 位 Decimal 参考误差 `< 1e-6` | `src/fire_code_rag/clause_hybrid_retriever/clause_scorer.py:96` | `tests/test_clause_hybrid_retriever.py::TestClauseHybridRetriever::test_extreme_logits_softmax_parity_against_decimal_oracle` |
| 空集与零正样本安全评测 | 空授权条文集或评测全空正样本集合；直觉处理易导致：`max([])` 抛异常或 `0/0` 除零崩溃 | 显式短路返回 `EMPTY_AUTHORIZED_CORPUS` 并单独统计 `empty_positive_queries` | `src/fire_code_rag/clause_hybrid_retriever/clause_scorer.py:294` | `tests/test_clause_hybrid_retriever.py::TestClauseHybridRetriever::test_empty_authorized_corpus_and_empty_positive_eval_safe` |
| 置信度校准与分布外拒识 | 域外非消防噪声提问与未校准置信度；直觉处理易导致：未校准 Softmax 对域外问题给出高置信误引 | 温度缩放降低 ECE，并按归一化自由能与对齐双门限触发 `OOD_OUT_OF_DOMAIN` 拒识 | `src/fire_code_rag/clause_hybrid_retriever/clause_scorer.py:112` | `tests/test_clause_hybrid_retriever.py::TestClauseHybridRetriever::test_ood_free_energy_rejection_and_temperature_calibration_ece` |
| 多字节混排与偏移映射保真 | 含全角数字、4 字节 Emoji 与组合字符混排提问；直觉处理易导致：NFKC 折叠后实体 span 切回原文偏移错位 | 构造逐字符与 UTF-8 字节 `[byte_start, byte_end)` 映射表并合并组合标记 | `src/fire_code_rag/fire_dialog_rewriter/dialog_rewriter.py:65` | `tests/test_fire_dialog_rewriter.py::TestFireDialogRewriter::test_fullwidth_emoji_combining_utf8_byte_offset_exactness` |
| 版本与参数变更缓存自动失效 | 语料修订或废止后下游模块沿用旧缓存；直觉处理易导致：ACL/修订链仍用陈旧快照导致作废条文漏过 | 每次提交重算 `config_hash` 并广播至三模块失效缓存，跨阶段校验不匹配即拦截 | `src/fire_code_rag/fire_corpus_version_db/service.py:31` | `tests/test_fire_corpus_version_db.py::TestFireCorpusVersionDb::test_revise_broadcasts_new_config_hash_to_three_modules` |

## 4. 核心不变式与一致性约束

- 权限前置裁剪不变量：所有请求先由 `district_acl_pruner` 裁剪出授权条文集合，再交由 `code_revision_chain` 与 `clause_hybrid_retriever` 评分；未授权或涉密条文绝不进入召回排序阶段。
- 零引用废止条文不变量：`citation_grounding_check` 对每条核查依据逐句核对 `clause_id` 状态与 `[span_char_start, span_char_end)` / `[span_byte_start, span_byte_end)` 原串匹配，`revoked_citation_count` 恒为 `0`。
- 数值精度不变量：max-shift Softmax 对 `[-500, 500]` 极端输入相对 50 位 `Decimal` 参考实现最大绝对误差 `< 1e-6`。
- 版本广播一致性：`fire_corpus_version_db` 每次提交更新后同步广播 `config_hash` 至 `district_acl_pruner`、`code_revision_chain` 与 `fire_rag_transcript`。
- 版本基准裁决不变量：旧楼复盘以原验收日期为版本基准并锁定当时生效版本（含 `SUPERSEDED` 原版本，`REVOKED` 除外）；新验收旧日期或问法/日期冲突不锁定版本，绝不引用旧版。
- 替代链越权不变量：沿 `supersedes_id` 链召回继任条文的每一跳必须落在授权集合内，越权即 `SUPERSESSION_SUCCESSOR_ACL_DENIED`。修订 `REVOKED`/`SUPERSEDED` 条文被拒绝，替代链不可被误删。

## 5. 运行边界与非目标范围

- 当前版本基于 Python 3.11 纯标准库 CPU 离线运行，不包含外部向量数据库集群或 GPU 大模型本地权重推理。
