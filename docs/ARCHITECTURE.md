# 架构与核心设计 · 消防验收规范对话检索与辖区权限版本失效 (`fire_code_rag`)

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）
- **核心机制**：面向消防监督员多轮验收规范追问，在召回前完成支队/大队辖区与涉密场所 ACL 前置裁剪、按半开生效区间 `[eff_from, eff_to)` 解析规范修订链、执行稀疏条文号+稠密语义混合检索与自由能 OOD 拒识，并逐句核查在效条文精确 span 与零引用作废条文，依托 SQLite WAL 乐观锁与 `config_hash` 跨模块广播实现全流程可溯源核查依据单输出。
- **业务场景**：消防监督员在现场验收多轮追问中依据现行规范检索核查依据，以及规范维护人员在条文修订、废止与版本回退时保证下游权限缓存与历史台账不出现陈旧复用。

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| `多轮对话指代消解改写` | 解析建筑分类、耐火等级与全角/Emoji 精确字节偏移 | `src/fire_code_rag/fire_dialog_rewriter/dialog_rewriter.py` `src/fire_code_rag/fire_dialog_rewriter/contracts.py` `src/fire_code_rag/fire_dialog_rewriter/service.py` | `tests/test_fire_dialog_rewriter.py` |
| 在召回前按支队/大队辖区与密级裁剪候选集并绑定 `config_hash` | `POST /api/v1/fire-rag/ask` | `src/fire_code_rag/district_acl_pruner/acl_prefilter.py` `src/fire_code_rag/district_acl_pruner/contracts.py` `src/fire_code_rag/district_acl_pruner/service.py` | `tests/test_district_acl_pruner.py` |
| 校验半开区间 `[eff_from, eff_to)` 与重叠版本冲突并剔除废止条文 | `POST /api/v1/fire-rag/ask` | `src/fire_code_rag/code_revision_chain/revision_timeline.py` `src/fire_code_rag/code_revision_chain/contracts.py` `src/fire_code_rag/code_revision_chain/service.py` | `tests/test_code_revision_chain.py` |
| `混合检索校准与 OOD 拒识` | 稀疏条文号+稠密向量检索、max-shift Softmax 与自由能拒识 | `src/fire_code_rag/clause_hybrid_retriever/clause_scorer.py` `src/fire_code_rag/clause_hybrid_retriever/contracts.py` `src/fire_code_rag/clause_hybrid_retriever/service.py` | `tests/test_clause_hybrid_retriever.py` |
| `逐句引文精确 Span 核查` | 校验核查依据单逐句引文是否精确命中在效条文原串且零引用作废条文 | `src/fire_code_rag/citation_grounding_check/grounding_auditor.py` `src/fire_code_rag/citation_grounding_check/contracts.py` `src/fire_code_rag/citation_grounding_check/service.py` | `tests/test_citation_grounding_check.py` |
| 执行 `BEGIN IMMEDIATE` 修订/废止/回退并广播新 `config_hash` | `POST /api/v1/fire-rag/corpus/revise` | `src/fire_code_rag/fire_corpus_version_db/corpus_wal_db.py` `src/fire_code_rag/fire_corpus_version_db/contracts.py` `src/fire_code_rag/fire_corpus_version_db/service.py` | `tests/test_fire_corpus_version_db.py` |
| `溯源依据单与原子台账导出` | 记录权限裁剪审计、依据单到 SQLite 并原子导出 JSON 快照 | `src/fire_code_rag/fire_rag_transcript/transcript_ledger.py` `src/fire_code_rag/fire_rag_transcript/contracts.py` `src/fire_code_rag/fire_rag_transcript/service.py` | `tests/test_fire_rag_transcript.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | 规范新旧版本在 `2023-06-01T00:00:00Z` 切换：统一按半开区间 `[eff_from, eff_to)` 在 UTC 精确判定归属 | `src/fire_code_rag/code_revision_chain/revision_timeline.py:25` | `tests/test_code_revision_chain.py::TestCodeRevisionChain::test_half_open_interval_exact_boundary_handoff` |
| INV-02 | 同条款号出现重叠生效时间段：按条款号排序检测 `[from, to)` 交集并标记 `REVISION_INTERVAL_OVERLAP` 拦截 | `src/fire_code_rag/code_revision_chain/revision_timeline.py:65` | `tests/test_code_revision_chain.py::TestCodeRevisionChain::test_overlapping_effective_windows_detected_and_rejected` |
| INV-03 | 并发提交陈旧 `expected_revision` 修改条文：SQLite WAL `BEGIN IMMEDIATE` 校验 `expected_revision` 并在失配时抛 `STALE_REVISION_CONFLICT` | `src/fire_code_rag/fire_corpus_version_db/corpus_wal_db.py:100` | `tests/test_fire_corpus_version_db.py::TestFireCorpusVersionDb::test_stale_revision_revise_and_revoke_rejected` |
| INV-04 | 混合打分极端 Logits 达 `±500`：采用 max-shift Softmax 与 LogSumExp，与 50 位 Decimal 参考误差 `< 1e-6` | `src/fire_code_rag/clause_hybrid_retriever/clause_scorer.py:96` | `tests/test_clause_hybrid_retriever.py::TestClauseHybridRetriever::test_extreme_logits_softmax_parity_against_decimal_oracle` |
| INV-05 | 空授权条文集或评测全空正样本集合：显式短路返回 `EMPTY_AUTHORIZED_CORPUS` 并单独统计 `empty_positive_queries` | `src/fire_code_rag/clause_hybrid_retriever/clause_scorer.py:294` | `tests/test_clause_hybrid_retriever.py::TestClauseHybridRetriever::test_empty_authorized_corpus_and_empty_positive_eval_safe` |
| INV-06 | 域外非消防噪声提问与未校准置信度：温度缩放降低 ECE，并按归一化自由能与对齐双门限触发 `OOD_OUT_OF_DOMAIN` 拒识 | `src/fire_code_rag/clause_hybrid_retriever/clause_scorer.py:112` | `tests/test_clause_hybrid_retriever.py::TestClauseHybridRetriever::test_ood_free_energy_rejection_and_temperature_calibration_ece` |
| INV-07 | 含全角数字、4 字节 Emoji 与组合字符混排提问：构造逐字符与 UTF-8 字节 `[byte_start, byte_end)` 映射表并合并组合标记 | `src/fire_code_rag/fire_dialog_rewriter/dialog_rewriter.py:65` | `tests/test_fire_dialog_rewriter.py::TestFireDialogRewriter::test_fullwidth_emoji_combining_utf8_byte_offset_exactness` |
| INV-08 | 语料修订或废止后下游模块沿用旧缓存：每次提交重算 `config_hash` 并广播至三模块失效缓存，跨阶段校验不匹配即拦截 | `src/fire_code_rag/fire_corpus_version_db/service.py:31` | `tests/test_fire_corpus_version_db.py::TestFireCorpusVersionDb::test_revise_broadcasts_new_config_hash_to_three_modules` |
| INV-09 | 旧楼复盘沿用原验收日期版本、新验收误带旧日期：按问法与日期裁决版本基准，复盘锁定原验收日期生效的 `SUPERSEDED` 原版本，新验收旧日期标记 `STALE_ACCEPTANCE_DATE_FOR_NEW_ACCEPTANCE` 并回退现行版本 | `src/fire_code_rag/code_revision_chain/acceptance_basis.py` | `tests/test_acceptance_date_and_supersession.py::TestAcceptanceBasis` `tests/test_acceptance_date_and_supersession.py::TestRetroReviewPipeline` |
| INV-10 | 问法与日期冲突（复盘时点要求现行版 / 新验收要求旧版）：不锁定版本并返回 `ACCEPTANCE_DATE_PHRASING_CONFLICT`，核查单显式标注冲突 | `src/fire_code_rag/code_revision_chain/acceptance_basis.py` | `tests/test_acceptance_date_and_supersession.py::TestAcceptanceBasis::test_wording_date_conflict_current_version_for_retro` |
| INV-11 | 按旧条号检索时沿 `supersedes_id` 正向找到继任条文并防越权：多跳 as-of 链遍历，每跳须在授权集合内，越权返回 `SUPERSESSION_SUCCESSOR_ACL_DENIED` | `src/fire_code_rag/code_revision_chain/supersession.py` | `tests/test_acceptance_date_and_supersession.py::TestSupersessionChain` |
| INV-12 | 修订已废止或已被替代的条文：拒绝发布（`REVISE_RETIRED_CLAUSE_REJECTED`），不写库、不改 revision，保留原替代链与历史依据 | `src/fire_code_rag/fire_corpus_version_db/corpus_wal_db.py` | `tests/test_acceptance_date_and_supersession.py::TestRefuseReviseRetiredClause` |
