> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 消防验收规范对话检索与辖区权限版本失效 (`fire_code_rag`)

基于 Python 3.11 纯标准库实现的消防监督验收多轮对话检索与规范版本治理系统。系统在召回前强制执行支队/大队辖区及涉密等级 ACL 裁剪，结合半开生效区间 `[eff_from, eff_to)` 过滤废止与替代条文，通过混合打分、自由能 OOD 拒识及逐句精确 span 核查生成可溯源核查依据单，并以 SQLite WAL 乐观锁与 `config_hash` 广播保证跨模块版本一致性。

## 核心子系统（7 个独立子包）

1. `fire_dialog_rewriter`：多轮建筑分类、耐火等级、建筑高度指代消解改写，维护全角/Emoji/组合字符到原文 UTF-8 字节偏移的精确映射。
2. `district_acl_pruner`：在检索之前按支队/大队辖区和涉密级别完成前置 ACL 裁剪，缓存绑定语料 `config_hash`。
3. `code_revision_chain`：按半开区间 `[eff_from, eff_to)` 解析规范修订链，检测重叠生效区间冲突并隔离废止条文。
4. `clause_hybrid_retriever`：稀疏条文号+BM25 与 32 维语义余弦混合检索，含 max-shift Softmax、空授权集合安全返回与归一化自由能 OOD 拒识。
5. `citation_grounding_check`：合成并逐句核查核查依据单是否精确命中在效条文原串及字节偏移，保证零引用作废条文。
6. `fire_corpus_version_db`：基于 SQLite WAL `BEGIN IMMEDIATE` 乐观锁处理条文修订、废止与回退，并向下游三模块广播 `config_hash`。
7. `fire_rag_transcript`：组装跨阶段核查依据单与权限裁剪审计台账，持久化至 SQLite 并支持 `tempfile + os.replace` 原子 JSON 导出。

## 快速运行（零第三方依赖）

### 1. 运行全量单元测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 2. CLI 子命令

```bash
# 正常多轮验收对话演示（输出 JSON）
PYTHONPATH=src python3 -m fire_code_rag.cli demo

# 脏数据与边界退化场景演示（输出 JSON）
PYTHONPATH=src python3 -m fire_code_rag.cli degraded

# 单次消防条文问询
PYTHONPATH=src python3 -m fire_code_rag.cli ask-code \
  --query "请核查该建筑地上防火分区最大允许建筑面积" \
  --history-json '["正在验收西湖区某58米一级耐火等级一类高层公共建筑，地上已设自动喷水灭火系统。"]' \
  --brigade HZ-ZHIDUI-01 --battalion XH-DADUI-01 --role FIELD_INSPECTOR

# 旧楼复盘（沿用原验收日期生效版本；核查单标注适用版本）
PYTHONPATH=src python3 -m fire_code_rag.cli ask-code \
  --query "请复盘2018年6月1日验收的旧楼，按4.1.4核查地上防火分区面积" \
  --acceptance-date 2018-06-01T00:00:00Z --review-time 2026-12-06T10:00:00Z

# 乐观锁废止条文
PYTHONPATH=src python3 -m fire_code_rag.cli revoke-clause \
  --clause-id GB55037-2022-7.1.4 --expected-revision 1
```

### 3. 启动标准库 HTTP API 服务

```bash
PYTHONPATH=src python3 -m fire_code_rag.server --host 0.0.0.0 --port 8000
```

或使用容器编排启动（映射宿主机端口 `18718`）：

```bash
docker compose up --build
```

主要接口：
- `GET /healthz`：健康检查与当前激活 `revision` / `config_hash`
- `GET /routes`：路由清单
- `POST /api/v1/fire-rag/ask`：多轮消防规范检索与核查依据单生成
- `POST /api/v1/fire-rag/corpus/revise`：乐观锁条文修订/废止并广播 `config_hash`
- `POST /api/v1/fire-rag/corpus/rollback`：乐观锁回退至历史版本快照
- `GET /api/v1/fire-rag/transcripts/recent`：查询最近核查依据单审计台账

## 详细设计文档

- [技术规格说明书](docs/SPEC.md)
- `docs/ARCHITECTURE.md`：子系统边界、关键工程约束与回归测试索引。
- [数据字典](docs/DATA-DICTIONARY.md)
