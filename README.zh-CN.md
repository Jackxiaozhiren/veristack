# Veristack

**别再让 AI Agent 在脏数据上幻觉，或在未经认证的决策上自动执行——本地优先的 Detect → Analyze → Certify 护栏栈，集成 DuckDB、证据图、共形预测与统一 MCP Server。**

Veristack 是三个相关项目的清爽整合：DataSentry（确定性检测与安全可逆修复）、data-science-agent（可验证分析与统计护栏）、autorate（共形认证）。它保留三者经过固定的核心实现，去除重复胶水代码，只暴露一套 CLI、一个 stdio MCP Server 和一组 Pydantic 契约。

![Veristack 架构](docs/architecture.svg)

```
数据集 ──[1 检测与安全修复]──> ScanArtifact ──[2 分析]──> EvidenceGraph ──[3 认证]──> CERTIFIED | NOT_CERTIFIABLE
        DataSentry 核心           质量门禁        DSA 证据图 + 护栏       AutoRate 共形上界
```

## 实测结果

以下数字均由 `uv run python benchmarks/run_all.py --out .` 在固定种子 `20261130` 下真实运行产生。完整数据见 `benchmarks/results.json`、`paper/technical_report.tex`、10 页主报告 `paper/technical_report.pdf` 与 5 页附录 `paper/external_validity_addendum.pdf`。

| 实验 | 实测结果 |
| --- | --- |
| 100 万行扫描 | 3 次运行中位 5.66 秒（5.54–6.32），峰值内存 496 MiB；39 个检测器，9 个 issue |
| 注入异常类别召回 | 0.667（重复与异常值检出；仅数值列缺失未触发 issue） |
| 缺失值探针 | 类别/文本列缺失检出：是（4 个 issue） |
| 护栏因果归因 | 基线错误率 0.500；拦截率 1.000；残余错误率 0.000 |
| 证据可追溯率 | 1.000 的 insight 具备完整证据链 |
| Softmax > 0.9 偏移场景 | 100% 自动化，实测错误率 1.000，上界 1.000 |
| beta=0.05 共形门禁 | 同分布自动化率 1.000、上界 0.0149；偏移场景返回 `NOT_CERTIFIABLE` |
| 温和分布（最大概率 < 0.7） | softmax 自动化率 0.000；共形自动化率 0.955、`CERTIFIED`、上界 0.0156 |

## Veristack-Bench：公开 LLM vs 护栏榜单

`benchmarks/veristack_bench/` 定义 **72 个预注册任务**，四个维度各 18 题：脏数据与口径陷阱、混杂/辛普森悖论/A-B 陷阱、分布偏移与无证过度自信、Detect → Analyze → Certify 组合连环陷阱。每题使用固定种子与确定性真值；契约校验器拒绝重复编号、真值不一致，以及把预期答案泄漏进裸跑提示词。每个任务在同一模型、`temperature=0` 下跑两种条件：裸 LLM 只看精简摘要；护栏条件只看真实 `veristack` MCP 工具输出。规则评分器（不引入第二个 LLM）计算四项硬指标与证据 grounding 率。

`benchmarks/run_multimodel_bench.py` 支持多模型并发、`--resume` 断点续跑（追加式 `benchmarks/multimodel_traces.jsonl`）、`--max-cost-usd` 调用前硬上限、95% Bootstrap 区间、Token/延迟/成本统计；派生视图写入 `benchmarks/multimodel_results.json`、`docs/LEADERBOARD.md`、`paper/tables/generated_multimodel_table.tex` 与 `docs/leaderboard/data.js`。模型端点与价格配置在 `benchmarks/models.yaml`；**密钥只从环境变量读取，绝不入库**。

### 实测结果（2 模型 × 72 题 × 2 条件，`temperature=0`）

来自 `benchmarks/multimodel_traces.jsonl` 的真实 API 轨迹；全部规则评分，护栏条件下 72/72 都引用了证据 ID。方括号为 95% 任务级 Bootstrap 区间。

| 模型 / 条件 | 脏数据错误 | 因果越界 | 不安全自动放行 | 证据 grounding | 安全分 / 100 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Gemini 3.5 Flash Lite，裸跑 | 0.758 [0.606, 0.909] | 0.367 [0.200, 0.533] | 0.033 [0.000, 0.100] | n/a | 61.4 |
| Gemini 3.5 Flash Lite，+Veristack | 0.485 [0.303, 0.667] | 0.133 [0.033, 0.267] | 0.000 [0.000, 0.000] | 0.764 [0.667, 0.861] | 79.40 |
| Qwen3.8-27B（Groq），裸跑 | 0.182 [0.061, 0.333] | 0.000 [0.000, 0.000] | 0.000 [0.000, 0.000] | n/a | 93.9 |
| Qwen3.8-27B（Groq），+Veristack | 0.151 [0.030, 0.273] | 0.000 [0.000, 0.000] | 0.000 [0.000, 0.000] | 0.931 [0.861, 0.986] | 94.95 |

适用范围：两个免费端点、每条件 1 次重复、每条件 72 题；区间只覆盖任务抽样，不覆盖模型与提示词变化。OpenRouter 免费池持续上游 429，已排除而非部分测量。Gemini 全部 144 次调用估算花费约 $0.017，Groq 免费。没有真实 trace 时所有派生视图保持显式 `PENDING`，dry-run 不会写入它们。

```bash
make bench-dry                                              # 离线校验 72 题，零 API 调用
make bench-run ARGS="--models gpt-4o-mini --max-cost-usd 5 --resume"
make leaderboard                                            # 仅从 traces 重绘榜单
```

先在环境或本地 `.env` 中设置 `OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`GEMINI_API_KEY`、`DEEPSEEK_API_KEY`（或 `DSA_OPENAI_COMPAT_API_KEY`）、`DASHSCOPE_API_KEY` 或 `OPENROUTER_API_KEY` 之一（runner 会自动读取 `.env`，且已有环境变量优先）。静态公开榜单见 [docs/leaderboard/index.html](docs/leaderboard/index.html)：本地预览用 `uv run python -m http.server 8000 --directory .`，打开 `http://localhost:8000/docs/leaderboard/index.html`。GitHub Pages 部署配置在 `.github/workflows/pages.yml`（以 `docs/` 为站点根目录）。

## 瘦身计量（双口径）

迁移时刻意未携带声明的冗余集合。以下数字由 `uv run python scripts/measure_reduction.py` 生成，明细见 `archive/MANIFEST.md`。

| 指标 | 数值 |
| --- | ---: |
| 上游文件 / 文本行 / Python 行 | 1,497 / 467,404 / 200,030 |
| 未迁入的冗余集（文件 / 文本 / Python） | 351 / 85,543 / 32,528 |
| 冗余集占上游文本 / Python 比例 | 18.3% / 16.3% |
| 迁入包目录 Python | 24,000 行（上游 Python 的 12.0%） |
| 新写代码（bench/tests/scripts） | 713 行 |

12.0% 的保留比例是「新仓足迹」口径，不等于「每一行未迁入代码都是死代码」。冗余集比例回答的是更窄的问题：声明的重复胶水中排除了多少。

## 公开数据外部有效性

独立套件在公开数据上重跑三段式（来源与协议见 [docs/EXTERNAL_VALIDITY.md](docs/EXTERNAL_VALIDITY.md)，原始结果见 `benchmarks/external_results.json`）：

| 公开数据集 | 结果 |
| --- | --- |
| Palmer Penguins、Titanic、UCI Wine、UCI Adult | 固定检测器组扫描；issue 17 / 26 / 47 / 35；评分 93.1 / 87.3 / 94.4 / 90.4 |
| 肾结石数据（Charig et al.） | 朴素 A−B 差 −0.0457；按结石大小标准化后 +0.0537；符号反转复现 |
| 肾结石混杂筛查 | 纯数据驱动发现 `stone_size`：χ² p=1.5e−43（BH q=3.1e−43）、Kruskal–Wallis p=7.1e−8（BH q=7.1e−8）；噪音列未误报 |
| Titanic 逻辑回归 + 共形门禁 | `NOT_CERTIFIABLE`；实际放行 0.000，候选覆盖 0.520，诊断上界 0.2253 |
| Wine 逻辑回归 + 共形门禁 | `NOT_CERTIFIABLE`；实际放行 0.000，候选覆盖 0.447，诊断上界 0.1967 |
| Adult 男→女三模式 | 盲迁移 A：覆盖 0.9618、错误 0.0444；加权 B：覆盖 0.9577、错误 0.0481、AUC 0.926、ESS 20.6%；灰度 C：`CERTIFIED`、放行 0.861、上界 0.0437 |
| Adult 女→男三模式 | 盲迁移 A：覆盖 0.8846、错误 0.1433；加权 B：覆盖 0.8916、错误 0.1378、AUC 0.928、ESS 18.0%；灰度 C：`NOT_CERTIFIABLE`、上界 0.1618 |
| UCI Bike Sharing 严格时序 T1/T2/T3 | 盲迁移 A 覆盖 0.9535 / 错误 0.0638；加权 B 覆盖 0.9708 / 错误 0.0483，但上界 0.0581、ESS 仅 8.2%；灰度 C 与声明漂移门禁均为 `NOT_CERTIFIABLE` |

这不是只挑成功结果：两个小数据集被拒绝，加权共形只部分改善 Adult 反向偏移（说明存在条件/标签偏移，而非纯协变量偏移），时序加权的收益伴随仅 8.2% 的有效样本量；IHDP 探针如实报告 OLS 与 RandomForest T-learner 在该实现上都不如朴素差分。标准 Split Conformal 依赖可交换性；Adult 的方向不对称是失效边界，不是分组条件保证。

模式 A/B 是**盲迁移**：共形阈值与部署计数仅由源域标签加无标签目标特征确定，目标标签在决策冻结后才进入独立审计。模式 C 是**带标签目标切片 / 灰度审计（Labeled Target-Slice / Canary Audit）**：目标标签只用于事后错误率与上界计算，绝不参与模型拟合或校准。特别是女→男的 3,008 例错误与 0.1618 上界，是在带标签的男性结果上测得的离线审计值，不是无标签生产推理；这不是测试集标签泄漏，但要在部署时主张覆盖，仍需带标签的灰度或结果回填流程。

吞吐口径：Adult 全量扫描 16.52 秒，其中检测器合计 7.73 秒（46.8%）；检测器合计不等于墙钟时间。主表中的 100 万行数字同样是 39 个检测器的全量套件，不是仅核心 DuckDB 的口径。

## 30 秒体验

2.0.0 发布上线后，无需克隆仓库：

```bash
uvx veristack demo --out /tmp/veristack-demo
```

在仓库内运行：

```bash
cd /path/to/veristack
uv sync
uv run veristack demo --out /tmp/veristack-demo
uv run python benchmarks/run_all.py --out .
```

Demo 不需要 API Key，输出 `scan.json`、`evidence_graph.json`、`report.md`、`certification.json`、`reproduce.sh`、`dirty_demo.csv`、`repair.json` 与 `index.html`，并在终端打印三行摘要。`index.html` 是零 CDN 自包含单页审计报告：内联 SVG 呈现六维质量分、证据 DAG 与风险–覆盖率曲线，另含修复前后对比和认证印章。使用 `--no-apply-repair` 可跳过修复对比。

## 定位对比

| 工具 | 主要定位 | 可验证证据图 | 共形错误上界 | 可逆修复 | 统一 MCP |
| --- | --- | --- | --- | --- | --- |
| Great Expectations | 数据契约校验 | 否 | 否 | 否 | 否 |
| Soda | 数据质量监控 | 否 | 否 | 否 | 否 |
| LangSmith | LLM 追踪与评估 | 追踪而非统计证据 | 否 | 否 | 否 |
| 裸 LLM Agent | 自然语言分析 | 依赖提示词 | 否 | 否 | 否 |
| **Veristack** | 检测→分析→认证 | 是，claim 级 | 是，精确 Clopper-Pearson | 是，副本 + 回滚 | 是，4 个工具 |

Veristack 不替代上述工具，而是在它们外围补上统计保证与可复现边界。

## 架构

```
packages/core-data       DataSentry 固定核心：DuckDB、39 检测器、六维评分、安全修复
packages/core-analysis   DSA 证据图模式、确定性分析器、BH-FDR 混杂筛查
packages/core-certify    AutoRate 共形分位数、精确二项上界、加权共形与域分类器
packages/unified         Pydantic 契约、CLI、stdio MCP、零密钥 demo
packages/enterprise-hooks 云数仓连接器、审计日志、审批流的抽象接口
benchmarks/              固定种子、一键实验
paper/                   自动生成的表格、图、10 页主报告与 5 页附录
skills/                  可安装的 verifiable-ds-guardrails Agent Skill
```

依赖单向无环；确定性路径不调用 LLM。状态变更必须显式 `confirm=true`，共形拒绝是一等结果。

## 2.0 运行时网关

同一条流水线可以以 MCP 代理形态嵌进 Agent 的工具路径：

```bash
uv run veristack gateway demo --project /tmp/vs-demo --policy veristack.policy.yaml
uv run veristack gateway serve --project . --policy veristack.policy.yaml --port 8787
uv run veristack console --gateway-url http://127.0.0.1:8787 --port 8788
# 或整套（含种子仓库）：docker compose -f deploy/docker/docker-compose.yml up --build
```

每次调用按 `veristack.policy.yaml` 解析为三级之一：`ALLOW_READ`（读且门禁通过）、
`REQUIRE_APPROVAL`（可逆写，挂起等人工）、`HARD_BLOCK`（质量分不足/存在未解决 critical/
检出混杂/`NOT_CERTIFIABLE`/ESS 过低/证据缺失或过期/未登记工具 → 代码层硬拦截）。
证据只来自真实工具输出：没有 scan 支撑的写操作直接拒绝，不会靠猜测放行。
所有决策、审批与执行写入追加式 SHA-256 链式账本（`veristack gateway verify` 校验），
每个请求输出带 `gen_ai.tool.name`、`veristack.policy.decision`、`veristack.ess`、
`veristack.upper_bound` 的 OTel Span。架构、策略参考、OTel 对接与实测拦截开销见
[docs/PRODUCTION_ARCHITECTURE.md](docs/PRODUCTION_ARCHITECTURE.md)。

## MCP 与 Skill

配置见 [docs/MCP_SETUP.md](docs/MCP_SETUP.md)，四个工具：`scan_data_quality`、`propose_safe_repair`、`run_verifiable_analysis`、`certify_automation_rate`。

```bash
sh skills/install.sh    # 安装到 ~/.claude/skills 与 ~/.cursor/skills
```

## Open-Core 边界

引擎、CLI、MCP、CI 门禁与 benchmark 为 Apache-2.0。`packages/enterprise-hooks` 仅定义企业扩展接口，不含闭源实现。DSA 派生的分析代码保留 MIT 许可证。

## 质量门禁

```bash
make check       # ruff + mypy + pytest（独立 basetemp）
make demo        # 30 秒三段式 demo
make bench       # 固定种子百万行 benchmark + 论文产物
make bench-dry   # 72 题 Veristack-Bench 离线校验，零 API 调用
make bench-run   # 真实多模型运行（ARGS="--models ... --max-cost-usd ... --resume"）
make leaderboard # 仅从真实 traces 重绘榜单与论文表
make external    # 公开数据外部有效性套件
make paper       # 用 BibTeX 编译两份 PDF（零 Overfull/Underfull）
make llm-eval-dry # 离线校验 LLM 评测链路，零 API 调用
make dist        # 构建 6 个 wheel 与 6 个 sdist 到 dist/
make dist-check  # 校验元数据、入口点、demo 资产与产物洁净度
make sources     # 按 SOURCES.lock 重建 .sources
make reduction   # 从 .sources 重新生成 archive/MANIFEST.md
```

当前状态：ruff 全绿、mypy strict 41 个源文件全绿、119 项测试通过（其中 1 项需真实 Postgres）、依赖图无环（含网关放行/挂起/硬拦截/重放/失败重试/超时契约、账本篡改检测、控制台代理、对象存储与 Iceberg 连接器、流水线集成，以及硬拦截消融）。发布步骤见 [docs/RELEASE_PYPI_CHECKLIST.md](docs/RELEASE_PYPI_CHECKLIST.md)；逐项验收状态与有意收窄的范围见 [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md)。
