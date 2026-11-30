# Mica V5.0 — 个人 AI 智库改造设计规范

**Your Personal AI Think Tank · Make Knowledge Matter.**  
**让知识主动到来，让知识创造价值 / Let knowledge find you. Turn knowledge into value.**  
**Engine & Studio · Open Source · Self-Hosted · Evidence-Backed · Independent Core, Open Ecosystem**

| 文档属性 | 内容 |
|---|---|
| 版本 | V5.0 Redesign（基于 V4.5 Final 代码基座的增量演化设计） |
| 日期 | 2026-11-29 |
| 性质 | 版本改造产品、架构、数据模型、API 与界面实施规范（内嵌高保真效果图） |
| 锚定基线 | `backend/mica/*`、`frontend/src/workspace/*`、V4.5 Final 六项工程决议（P01–P06） |
| 实施方式 | 增量演进：复用既有 SQLite `WorkspaceStore`、Starlette 调度循环、`VerificationGate` 与 `MicaMCPService`，不另起服务、不破坏 SSOT |
| 原型画廊 | [docs/v5/prototype/index.html](v5/prototype/index.html)（含 6 张可交互 HTML 与 `mica-v5.css`） |

> **规范约定**：`MUST` 为硬性工程约束，`SHOULD` 为默认建议，`MAY` 为可选扩展。本文所有对 V4.5 现状的诊断均精确锚定仓库当前源码与数据表；全部效果图由共享 HTML/CSS（`docs/v5/prototype/`）于 `1536×1000 @2x` 实际渲染生成，用于冻结 V5.0 信息架构与交互契约。

---

## 目录

1. 版本定位、现状根因诊断与设计公理
2. 核心机制一：统一行为账本与 Living Taste Model（AI 持续学习飞轮）
3. 核心机制二：四阶段后台认知提纯管线（Intelligence Distillation Funnel）
4. 核心机制三：渐进式可信分层（L1 / L2 / L3）与一键无痛沉淀
5. 信息架构与全套页面改造规范（含 6 张高保真效果图）
6. SQLite 增量数据模型与零破坏迁移方案
7. API 契约、后台调度挂载与 MCP 扩展
8. 隐私安全红线（P01）、无 LLM 降级模式与成本预算
9. 三阶段增量实施路线图（精确到源码文件清单）
10. 产品价值验收指标（Outcome Metrics）

---

## 1. 版本定位、现状根因诊断与设计公理

### 1.1 为什么 V4.5 的产品体验达不到「个人 AI 智库」标准

对标 `Your Personal AI Think Tank · Make Knowledge Matter.` 的终极目标，审查当前仓库 `backend/mica` 与 `frontend/src/workspace` 的真实代码，可以定位出 **4 处结构性断层**：

| 断层维度 | V4.5 代码级现状实证 | 造成的真实产品痛点 |
|---|---|---|
| **1. 首页对采集管线失明** | `frontend/src/workspace/TodayView.tsx`（L87–L110）仅拉取 `/knowledge`、`/inbox`、`/questions` 与本机 `todayItems`，**完全不消费** `/discovery/candidates`。外部动态想登上首页必须走 `发现页看线索 → keep_candidate → 打开 ItemDetailView → 手动复制精确摘录核对 → 填表发布正式知识`（`ItemDetailView.tsx` L87–L151）。 | 后台采集与模型预处理算力全部沉淀在次级页面里；首页要么展示昨天手工发过的旧知识，要么只剩「导入第一份资料」空态，「知识主动到来」断裂。 |
| **2. 预处理只做逐条复述，无高价值判别** | `backend/mica/knowledge/intelligence.py`（L130–L147）的 `preprocess_batch` 只输出 `keep: bool` 与单条摘要，Prompt **未注入用户当前画像、待解探针、历史反馈与库内已有认知**；`intelligence_feed.py`（L91–L97）直接按 `ORDER BY seen_at DESC` 时间倒序平铺，无跨源聚簇与价值排序。 | 一篇泛泛的博客新闻与一条推翻技术选型的基准测试在前端权重完全相同，同时多源重复报道同一事件时反复刷屏。 |
| **3. 行为数据「只写不学」** | `backend/mica/knowledge/usage.py` 已建立 `usage_events`、`feedback_records`、`miss_events` 三张表，但它们在全库仅被写入、**没有任何一处反向注入**到 `discovery.py`、`intelligence.py` 或 `studio.py`；`IntelligenceCard.tsx`（L63–L70）无任何反馈按钮；`studio.py`（L796–L817）的 `generate_idea_batch` 使用硬编码静态权重打分。 | 用户看什么、点什么、跳过什么、在工坊写什么、MCP Agent 调什么，AI 一概不学习，系统用了半年依然像第一天一样陌生。 |
| **4. 信息架构按数据库表切分而非认知流切分** | `DiscoveryFeed.tsx`（L19–L25）把内部队列（`待预处理 / 待补摘要 / 已过滤`）暴露为一级 Tab；`routes.ts`（L1–L7）将认知资产硬拆为线索、原始资料、已发布知识、笔记四套心智；`inbox.py`（L170–L191）把「待人工核对摘录」作为低优待办持续打扰用户。 | 用户每天打开软件像在巡检一个合规文档管理后台与爬虫控制台，而非在消费一位研究助理替自己提纯好的认知增量。 |

### 1.2 从 V4.5 到 V5.0 的核心范式跃迁

```mermaid
flowchart LR
    subgraph V45["V4.5 现状：手工驱动的文档流水线"]
        direction TB
        A1["订阅源采集 → 逐条二值筛选"] --> A2["停留在发现页等待肉眼翻找"]
        A2 --> A3["手动保存线索 → 手动复制摘录 → 手动发布"]
        A3 --> A4["首页只显示手工发布后的结果"]
    end
    subgraph V50["V5.0 目标：AI 持续学习的认知提纯闭环"]
        direction TB
        B1["订阅源采集 + TasteModel/探针/已有智库上下文"] --> B2["多维打分 + 跨源聚簇 + 冲突/命中探测"]
        B2 --> B3["每日晨报综述 + Top 3–5 信号直达首页 & 推送渠道"]
        B3 --> B4["一键收入智库（L2 自动锚定）+ 轻反馈 + 写作/MCP 消费"]
        B4 -->|"持续演化主题热度与深度水位"| B1
    end
    V45 -.->|"增量重构 · 保留独立内核与门禁"| V50
```

### 1.3 V5.0 必须坚守的 6 条基座红线（Inherited Invariants）

1. **SSOT（单一真实源）**：知识本体、证据锚点与版本历史仍以 `knowledge_pages` / `knowledge_revisions` / `items` 为唯一权威；`TasteModel` 与 `DailyBriefing` 为可重算的派生认知层，不复制第二套知识库。
2. **P01 隐私边界守恒**：所有 `local_only` 文档内容、`private_constraints` 与本地压测数据 **MUST NOT** 外发任何公网模型；外发给预处理模型的仅限于脱敏后的公开主题权重与公开筛选条款。
3. **证据门禁不降级**：`VerificationGate` 对对外定稿、公开分享与高风险决策的精确行号校验继续生效；V5.0 通过「L1/L2/L3 渐进可信分层」消除日常摩擦，而非削弱权威定稿的审计标准。
4. **低频权威源保护**：延续 `usage.py`（L281–L350）对 `locked=1` 源和「8 周候选 &lt; 3 条」低频权威源（如期刊、标准组织）的免淘汰保护。
5. **单机奥卡姆剃刀**：全量运行于本地 SQLite + Starlette 进程内调度，不引入外部向量数据库、消息队列或重型聚类服务；无 LLM 配置时须能退化为规则算法并可用。
6. **多出口一致**：Web 首页、飞书/邮件/RSS 推送、MCP Server 共享同一批经过提纯与门禁核验的数据，不维护多套口径。

---

## 2. 核心机制一：统一行为账本与 Living Taste Model（AI 持续学习飞轮）

工程师与专业创作者不是「静态表单里写的样子」，而是**由其每天阅读、收藏、嫌弃太浅、写进方案、让 AI Agent 查询的真实行为所定义**。

### 2.1 全生命周期统一行为账本（扩展 `usage.py`）

将现有 `usage_events` 与 `feedback_records` 从只针对 `knowledge_page` 扩展到覆盖信号流全生命周期：
- `target_type` 扩展为：`signal_cluster` | `candidate` | `knowledge_page` | `source` | `idea`
- 统一采集 10 类隐式与显式信号，按严格数学权重记账：

| 行为动作 `action` | 信号性质 | 默认权重 | 对「主题热度」影响 | 对「深度水位」影响 | 对「信源 SNR」影响 |
|---|---|---|---|---|---|
| `cited_in_output`（工坊文稿引用） | 极强正反馈 | `+1.0` | 大幅上调 | 锁定专业深度 | 强正向计入采纳 |
| `kept_to_vault`（一键收入智库） | 强正反馈 | `+0.8` | 明显上调 | 匹配当前深度 | 计入核心采纳 |
| `cited_in_answer`（有据问答引用） | 正反馈 | `+0.6` | 小幅上调 | 无 | 计入有效产出 |
| `mcp_fetched`（外部 Agent 调取） | 强实用信号 | `+0.5` | 上调实用权重 | 偏好可机读结构 | 计入外部消费 |
| `feedback_useful`（点「有启发」） | 显式正反馈 | `+0.5` | 上调 | 强化当前表述密度 | 正向 |
| `opened_original`（点击读原文） | 弱正反馈 | `+0.2` | 轻度上调 | 无 | 轻度正向 |
| `feedback_known`（点「已知」） | **水位校准** | **`0.0`（热度不降）** | **保持不变** | **↑ 提高该主题深度底线** | **中性（不惩罚信源）** |
| `feedback_too_shallow`（点「太浅」） | 质量惩罚 | `-0.4` | 保持或微调 | **↑ 提高深度底线 + 惩罚科普模板** | **强负向（拉低 SNR）** |
| `feedback_irrelevant`（点「不相关」） | 主题负反馈 | `-0.6` | **↓ 显著下调细分主题** | 无 | 负向 |
| `qa_miss` / `mcp_miss`（提问未命中） | 缺口信号 | 缺口权重 `+0.9` | **急迫上升（触发推荐/探针）** | 要求实证补齐 | 驱动发现新信源 |

### 2.2 核心算法设计：三类负反馈的严格数学解耦

当前市面常见推荐系统最大的错误，是把「我已经知道了」当成「我不感兴趣」。对于资深工程师，**你越懂一个领域，越容易对入门科普点跳过**。V5.0 对每个细分主题 $t$ 维护两个正交状态变量：
- **关注热度 $A_t \in [0, 1]$**：代表「我关不关心这个方向」（初始由 `profile.domains` 与 `high_keywords` 赋予 $0.65$）。
- **认知水位（Depth Floor）$D_t \in \{1, 2, 3, 4\}$**：代表「该主题必须达到什么信息深度才值得打扰我」：
  - `L1` 概念普及/新闻通稿 · `L2` 工具教程/特性列表 · `L3` 工程实践/架构权衡/故障复盘 · `L4` 源码级/论文实证/Benchmark/硬件边界。

随时间衰减（30 天半衰期 $\lambda = \ln 2 / 30$）与行为更新公式：

$$A_t^{(n+1)} = \text{clip}\Big(A_t^{(n)} \cdot e^{-\lambda \Delta \text{days}} + \eta_A \cdot \Delta_{\text{topic}}, \; 0.05, \; 1.0\Big)$$

其中：
- 正向行为（`cited_in_output`、`kept_to_vault`、`feedback_useful`、`mcp_fetched`）使 $\Delta_{\text{topic}} > 0$；
- **`feedback_known` 使 $\Delta_{\text{topic}} = 0$（绝不降低主题关注度），同时令 $D_t = \min(4, D_t + 0.5)$（每两次「已知」即实质抬高 1 级深度底线）**；
- `feedback_too_shallow` 在抬高 $D_t$ 的同时，触发风格惩罚条款；
- `feedback_irrelevant` 使 $\Delta_{\text{topic}} = -0.25$，快速抑制真正偏离工作范围的噪声主题。

**防信息茧房「探索槽」机制**：每日与每周雷达保留 **10% 探索配额**（至少保留 1 个高潜力邻域/反常识信号在雷达页展示，标明 `探索槽推荐`），避免算法收敛成回音室。

### 2.3 `Living Taste Model` 白盒化数据结构与演化流程

系统每 24 小时（或在累计新增 ≥ 5 次显式反馈后）将行为账本结合当前活跃课题与 `knowledge_questions` 提炼为一份人类可读、可编辑、可锁定的白盒配置快照（存储于 `taste_models` 表）：

```json
{
  "revision": 14,
  "computed_at": "2026-11-29T03:12:00Z",
  "signal_count_30d": 68,
  "topics": [
    { "name": "KV Cache 与推理调度", "affinity": 0.96, "depth_floor": 4, "trend": "up" },
    { "name": "多 Die 交换芯片与拥塞控制", "affinity": 0.88, "depth_floor": 4, "trend": "flat" },
    { "name": "Agent Harness 工程", "affinity": 0.82, "depth_floor": 3, "trend": "up" },
    { "name": "泛行业融资与发布会通稿", "affinity": 0.12, "depth_floor": 2, "trend": "down" }
  ],
  "editorial_rules": [
    {
      "id": "rule_01",
      "polarity": "prefer",
      "text": "包含 P99/吞吐/显存实测对比、硬件边界条件或源码级分析的技术变动",
      "evidence": "由 7 次「收入智库」与 3 次「工坊引用」自动归纳",
      "locked": true
    },
    {
      "id": "rule_02",
      "polarity": "suppress",
      "text": "无实验数据支撑的概念科普、入门教程（LLM 量化入门、基础 RAG 介绍）",
      "evidence": "由 6 次「太浅」与 5 次「已知」归纳",
      "locked": false
    }
  ],
  "active_anchors": [
    "探针: KV Cache FP8 量化的精度崩溃边界",
    "课题: 下一代推理网关与多 Die 互联选型"
  ],
  "recent_deltas": [
    { "action": "known", "target": "FP8 量化基础知识汇总", "effect": "未降热度，量化深度底线由 L2 提至 L3" }
  ]
}
```

**用户控制权（Override）**：用户在抽屉中点击 `🔒 锁定`、`编辑` 或 `+ 手动补充条款` 时，带 `locked: true` 的条款在下一次后台自动演化时**绝对不会被覆盖或删除**，模型只能围绕锁定条款调整其余权重。

---

## 3. 核心机制二：四阶段后台认知提纯管线（Intelligence Distillation Funnel）

将现有的 `discovery.py`（采集 + 单步 `preprocess_batch`）升级为四阶段认知漏斗，让高算力、高噪筛选全部发生在夜间后台，白天呈现在用户面前的只有结晶后的高价值信号：

```mermaid
flowchart TB
    Raw["feed_candidates<br/>原始采集动态（如 142 条/夜）"] --> S0["Stage 0: 确定性硬规则降噪<br/>release_noise_reason · 排除词 · 历史去重"]
    S0 --> S1["Stage 1: 个性化多维打分与提取<br/>（BRIEF_VERSION = 3 · 注入脱敏 TasteModel + 活跃探针）"]
    S1 -->|"relevance / novelty / depth / signal_type / why_you / cluster_key"| S2["Stage 2: 跨源聚簇与交叉印证<br/>（同 cluster_key 聚合 · 多源印证加权 · 分层 T0/T1/T2/T3）"]
    S2 --> S3["Stage 3: 本地智库交叉比对<br/>（只在本机执行：探针命中 · Knowledge Delta · 冲突告警）"]
    S3 --> S4["Stage 4: 每日晨报综合（Daily Briefing）<br/>（跨信号态势综述 + Top 3–5 信号 + 值得动笔点）"]
    S4 --> Web["首页今日简报（TodayView）"]
    S4 --> Del["主动送达（delivery.py：飞书/邮件/RSS/Daily MD）"]
```

### 3.1 Stage 1：升级 `intelligence.py`（`BRIEF_VERSION = 3`）

废弃当前仅返回 `keep: bool` 的二值筛选。后台调用模型池时，向 System Prompt 注入**脱敏后的 `TasteModel` 公开视图**（主题热度、深度底线要求、锁定偏好条款、当前活跃 `knowledge_questions` 公开检索词），要求模型对每条有效材料输出严格的 JSON 结构：

- `relevance` (`0.0–5.0`)：与用户当前关注主题及活跃探针的相关度；
- `novelty` (`0.0–5.0`)：相对于用户在该主题的 `depth_floor` 是否带来真实认知增量（若内容深度低于 `depth_floor`，`novelty` 必须给低分）；
- `depth` (`1–4`)：实证深度等级（L1 科普 → L4 源码/论文实测/硬件边界）；
- `signal_type`：`breaking_change` | `benchmark` | `deep_dive` | `contradiction` | `trend` | `routine`；
- `why_you`（≤ 60 字）：**一句具体的个人相关性理由**，严禁空话；
- `cluster_key`（标准化英文短标识，如 `vllm-0.8-fp8-kv-cache`）：用于下一阶段跨源合并同一技术事件；
- `metrics`（字符串数组，≤ 4 个）：抽取原文中明确存在的量化变化与边界（严格沿用现有 `_NUMBER` 防幻觉数字校验逻辑，**未经原文提供的数字一律拒绝通过**）；
- `brief`：按共享输出语言生成的结论型标题、2–3 句增量摘要与逐字证据摘录 `key_points`。

### 3.2 Stage 2：单机轻量化跨源聚类与价值分层（T0–T3）

无需重型向量库，单机奥卡姆剃刀实现跨源聚簇：
1. 将近 48 小时内 `cluster_key` 相同（或标题标准化 Token Jaccard 相似度 $\ge 0.65$ 且同 domain）的候选归入同一个 `signal_cluster`。
2. 选择证据最扎实（`depth` 最高 + 摘录最完整）的一条作为簇主卡，其余挂入 `signal_cluster_members` 作为交叉印证来源胶囊。
3. **综合价值分公式**（满分 10.0）：

$$\text{ClusterScore} = 0.35 \cdot R_{\text{weighted}} + 0.30 \cdot N_{\text{novelty}} + 0.20 \cdot \text{CorroborationBonus} + 0.15 \cdot \text{SourceSNR}$$

其中 $\text{CorroborationBonus} = \min(5.0, \; 2.5 + 1.25 \cdot (\text{独立来源数} - 1))$；若在本机 Stage 3 命中活跃问题探针或与现有 `knowledge_pages` 发生冲突，额外触发 `+1.5` 置顶加权（封顶 `10.0`）。

4. **自动分层策略（严格控制用户注意力预算）**：
   - **T0 即时触达（Score ≥ 9.0 且命中冲突/紧急盯防）**：立即进入现有 `delivery.py` T0 队列（遵守 `t0_daily_cap` 上限）并置顶首页；
   - **T1 每日晨报精选（Top 3–5 条，Score ≥ 8.0）**：进入首页 `今日简报` 主流与每日 `08:00` 定时汇总推送；
   - **T2 雷达备查（Score 6.5–7.9）**：不打扰首页，沉淀在「雷达」页按主题簇展示，供用户按需深潜；
   - **T3 静默归档（Score &lt; 6.5 或 `routine`）**：仅计入漏斗统计数字（如 `已过滤 95.8% 常规噪音`），折叠进「雷达 → 管线日志」备查。

### 3.3 Stage 3：本地智库交叉核验（全本地零外发）

此阶段**完全在本机 SQLite 与本地私有模型（如配置）内运行**，绝不向外部 API 传输私有库内容：
1. **探针命中检测**：将新聚簇的 `signal_cluster` 与 `knowledge_questions`（状态为 `open`/`active`）进行关键词 + 语义匹配；命中后标记 `matched_probe_ids`，并在侧栏探针卡片亮起 `今日命中` 徽章（延续 P04 原则：探针本身仅在过门禁并入库后才标 `satisfied`，信号阶段标为 `candidate_hit` 引导用户一键收入）。
2. **认知冲突 / Delta 探测**：与用户 `knowledge_pages` 同领域近期条目的 `claims` 与 `conditions` 进行比对；若新实证推翻或限定了既有结论边界，标记 `conflict_page_id` 与对比摘要，并检查 `studio` 中的 `output_claim_refs`，提前预警受影响的在写/定稿文稿。

### 3.4 Stage 4：每日跨源态势综述（Daily Briefing Synthesis）

每天在 `screening` 完成后（默认 `07:15`），将当天 Top 3–5 信号簇输入模型一次调用，合成 **Daily Synthesis（3–5 句跨源综合洞察）** 以及 **2 个「今日值得动笔 / 深入」的创作切入点**（取代 `studio.py` 里原有的硬编码假分数模板）：
- 若当日无任何 Score ≥ 8.0 的信号簇，系统**诚实输出「今日无重大认知增量，已静默归档 N 条常规动态」**，坚决不降格凑数。

---

## 4. 核心机制三：渐进式可信分层（L1 / L2 / L3）与一键无痛沉淀

解决 V4.5 最大交互阻碍（`保存线索 → 手动打开详情 → 手动复制精确摘录 → 填表发布`）的核心设计，在于将可信度拆为**渐进三层**：

```mermaid
stateDiagram-v2
    [*] --> L1_Signal: 后台四阶段提纯完成
    L1_Signal: L1 · 提纯信号 (Signal Cluster)<br/>带多源摘要 + Why You + 关键指标
    L1_Signal --> L2_Anchored: 用户一键点击「＋ 收入智库」
    L2_Anchored: L2 · AI 自动锚定资产 (ai_anchored)<br/>后台自动抓取原文 · 定位起止行号 · 自动过 Gate 基础检查<br/>可供有据问答 / 个人参考 / MCP 检索（带 tier 标记）
    L2_Anchored --> L3_Verified: 需要用于对外发布/关键决策时<br/>人工核对一次或发起仲裁
    L3_Verified: L3 · 人工核验权威 (human_verified)<br/>完全满足现有 VerificationGate 最高审计红线
```

### 4.1 「一键收入智库（L2 自动锚定）」后台工作流

当用户在首页或雷达页点击 `＋ 收入智库`：
1. 前端即刻乐观反馈「正在沉淀并锚定原文…」，记录 `kept_to_vault`（`+0.8` 权重）至行为账本，**无需跳转离开当前阅读流**。
2. 后台复用并扩展 `sources.py` 的抓取器与 `Item` 存储：
   - 若对应候选项仅有短摘，先自动抓取公开网页全文并存入内容寻址对象库（`workspace-data/objects`），按行切分文本。
   - **自动行号锚定**：用信号卡片中由模型摘出的逐字 `key_points`（或主结论句）在原文中执行精确子串匹配，计算准确的 `start_line`、`end_line` 与 `source_sha256`（若精确匹配未命中，则退化使用模糊窗口定位并在表内标记 `anchor_confidence='fuzzy'`，待人工复核）。
   - 自动创建 `Item`（状态记为 `ai_anchored`，不再塞进「待办」催促用户！）并派生发布为一张 `trust_tier = 'ai_anchored'` 的 `KnowledgePage`。
3. **与既有门禁的边界契约**：
   - **有据问答（QA）与 MCP Server**：可检索 `L2 (ai_anchored)` 与 `L3 (human_verified)`，但在返回结构与引文中显式附带 `trust_tier` 标签，让用户和外部 Coding Agent 明确知晓该条证据属于「AI 自动锚定」还是「人工核验权威」。
   - **Studio 对外定稿与高风险决策记录**：`StudioStore._inspect`（`studio.py` L209–L250）保持严格审计红线——若文稿引用了 `L2` 资产，在最终点击「通过门禁并定稿」时提示一键复核该条行号摘录，确认后即可原地升格为 `L3 (human_verified)`，既不丢失工程严谨性，又彻底消灭日常收藏摩擦。

---

## 5. 信息架构与全套页面改造规范（含 6 张高保真效果图）

### 5.1 导航收敛对照（V4.5 → V5.0）

| 一级入口 | V4.5 原定位与问题 | V5.0 新定位与核心职责 |
|---|---|---|
| **今日简报** (`#today`) | 7 种异构卡片双栏堆砌，只看人工发过的旧知识 | **AI 晨报式主入口**：漏斗指标 + 跨源态势综述 + 严格限额 Top 3–5 `Why You` 信号 + 全套轻反馈 + 快捷探针 |
| **雷达** (`#discover`) | 直接暴露 `待预处理/待补摘要/已过滤` 爬虫状态机 | **宽视野聚类与信源治理**：按事件聚合的 T2 信号簇 + 10% 探索槽 + 信源 30 日 SNR 体检与推荐（队列日志收纳进右上角抽屉） |
| **智库** (`#library`) | 把资料/知识/笔记/问答硬拆成 5 个 Tab | **第二大脑与价值中心**：「有据问答」置顶（未命中一键挂探针）+ 统一资产视图（L2/L3 分层 + 产出引用 & MCP 调取统计） |
| **工坊** (`#outputs`) | 6 个碎片 Tab，选题依赖硬编码静态模板 | **3 阶段证据化创作台**：选题台（今日高分信号驱动）→ 证据化写作台（直连信号与行内锚点）→ 定稿与活文档冲突追踪 |
| **高优待办** (`#inbox`) | 被「待人工核对摘录」大量低优琐事淹没 | **纯高优决策收件箱**：仅保留活文档冲突预警、disputed 证据仲裁、锁定权威源连续失败 |
| **AI 认知画像**（全局抽屉） | 不存在（仅有一次性静态表单） | **白盒学习控制中心**：随时查看主题热度、深度水位、可编辑/锁定的 AI 筛选条款与近期行为变化明细 |

---

### 5.2 首页：「今日简报」（图 01 & 图 06）

- **交互原型**：[01-today-briefing.html](v5/prototype/01-today-briefing.html) ｜ [深色模式原型](v5/prototype/06-today-dark.html)
- **核心设计要点**：
  1. **Hero 与漏斗脉搏**：用一行量化漏斗（`扫描 18 源 · 142 动态 → 过滤 95.8% 噪音 → 提纯 3 条高价值信号`）建立用户对后台算力的直观感知。右上角保留精致克制的云母波纹与 `.md` 晨报一键导出。
  2. **置顶跨源态势综述（Daily Synthesis）**：解决单条阅读「只见树木不见森林」的痛点，点明跨领域信号间的内在技术联系。
  3. **高价值信号卡（Top 3–5 严格限额）**：
     - **因果徽章先行**：`🎯 命中探针` / `⚡ 与智库结论冲突` / `🔗 3 个独立来源交叉印证` / `🔥 贴合近期高频关注`，让「为什么推给我」一眼看穿；
     - **冲突对比双栏框**：当信号动摇已有认知时，直接在卡片内并列展示「你库中旧结论 vs 最新实证边界」；
     - **底部单行闭环**：左侧行动（`＋ 收入智库（自动锚定证据）`、`展开对比原文`、`转入工坊写作`），右侧轻反馈（`👍 有启发`、`✓ 已知（提水位）`、`↓ 太浅`、`✕ 不相关`）。点击负反馈后卡片优雅收起，并弹出 3 秒可撤销的 Toast 提示学习结果。
  4. **精简三卡侧栏**：`当前聚焦与问题探针`（内置单行回车挂起新探针）+ `今日值得动笔 / 深入` + `需你拍板（仅高优）`。

![图 01：Mica V5.0 首页「今日简报」（亮色模式，1536×1000 @2x）](v5/assets/01-today-briefing.png)

![图 06：Mica V5.0 首页「今日简报」（深色工作台模式，1536×1000 @2x）](v5/assets/06-today-dark.png)

---

### 5.3 全局抽屉：「AI 对我的认知画像 · Living Taste Model」（图 02）

- **交互原型**：[02-taste-model-drawer.html](v5/prototype/02-taste-model-drawer.html)
- **核心设计要点**：
  1. 从顶部全局栏 `✦ AI 认知画像 v14` 随时唤出，让「AI 在不断学习你」这件事彻底**白盒化、可解释、可干预**。
  2. 明确展示隐私守恒边界（P01）：哪些留在本机，哪些以脱敏公开规则参与筛选。
  3. **动态主题热度与深度底线并列可视化**：直观展示「4 次点『已知』如何把该领域深度底线拉高到 L4，而没有降低主题关注度」。
  4. **自然语言筛选条款**：支持用户**编辑、删除、手动补充或 🔒 锁定**，用户锁定的条款拥有绝对最高优先级。
  5. **最近行为学习明细**：让用户每次点击轻反馈、工坊引用或通过 Cursor/Claude 调用 MCP 后，都能看到正向闭环的即时回响。

![图 02：Mica V5.0 白盒学习抽屉「AI 对我的认知画像」（1536×1000 @2x）](v5/assets/02-taste-model-drawer.png)

---

### 5.4 「雷达」：跨源信号簇与信源信噪比体检（图 03）

- **交互原型**：[03-radar-clusters.html](v5/prototype/03-radar-clusters.html)
- **核心设计要点**：
  1. 彻底把 `待预处理`、`待补摘要`、`已过滤` 等底层爬虫队列收纳至右上角 `⚙ 管线队列日志` 抽屉，避免工程状态噪音污染认知界面。
  2. 左栏展示 **T2 候补信号簇**（已跨源合并去重，含 10% `探索槽` 突破信息茧房），卡片交互与首页保持 100% 肌肉记忆一致。
  3. 右栏上线 **知识源信噪比（SNR）30 日体检表**，将 `usage.py` 中的 `source_contributions()` 转化为直觉清晰的治理面板：高亮核心高价值源，严格保护锁定源与 8 周低频源，并对长期高噪低采纳源给出 `建议降频 / 暂停` 的一键操作按钮。下方紧接基于近期行为自动挖掘的候选推荐源。

![图 03：Mica V5.0「雷达」页：跨源聚类与信源 SNR 体检（1536×1000 @2x）](v5/assets/03-radar-clusters.png)

---

### 5.5 「智库」：置顶有据问答与统一认知资产（图 04）

- **交互原型**：[04-vault-qa.html](v5/prototype/04-vault-qa.html)
- **核心设计要点**：
  1. **有据问答置顶为首屏主交互**：提问后直接返回带精确行号引用芯片（含 `L2` 与 `local_only` 来源标识）的严谨答案；一旦触发 `QA Miss`（知识缺口），右侧即刻生成脱敏公开检索词与一键 `＋ 挂起为后台问题探针` 按钮，形成「发现缺口 → 自动盯防 → 命中后主动送达首页」的完整闭环。
  2. **统一认知资产视图**：将原有割裂的资料库与知识页统一为按可信度分层过滤的资产清单（`L2 AI 自动锚定` / `L3 人工核验权威` / `disputed 冲突` / `local_only 私有`）。
  3. **知识价值谱系显性化**：每条知识行直接展示 **被工坊产出引用次数** 与 **被 MCP 外部 Agent 调取次数**，顶部汇总本周 **UVK（有价值知识转化数）**，真正兑现 `Make Knowledge Matter.`。

![图 04：Mica V5.0「智库」页：置顶有据问答与统一资产价值谱系（1536×1000 @2x）](v5/assets/04-vault-qa.png)

---

### 5.6 「工坊」：信号驱动的 3 阶段证据化创作台（图 05）

- **交互原型**：[05-studio-workbench.html](v5/prototype/05-studio-workbench.html)
- **核心设计要点**：
  1. 将原 `StudioView.tsx` 6 个碎片 Tab 收敛为线性清晰的 3 个阶段：`1. 选题台` → `2. 证据化写作台` → `3. 定稿与活文档`。
  2. 写作台采用三栏协同布局：左栏盯紧章节结构与**活文档上游引用冲突预警**；中栏实现带可点击精确行号脚注 `[^1: vLLM 0.8 · L42–L58]` 的沉浸编辑；右栏直连**今日高分信号**（一键插入引用，同时向 `TasteModel` 回写 `+1.0` 最高权重）与带严格防幻觉约束的 AI 协同助手。

![图 05：Mica V5.0「工坊」页：高分信号驱动的证据化写作台（1536×1000 @2x）](v5/assets/05-studio-workbench.png)

---

### 5.7 视觉 Token 与响应式断点击穿规范

- **统一 CSS 变量体系**：完整复用并扩展 `docs/v5/prototype/mica-v5.css` 中的亮色/深色 Token；禁止在单页样式中另起蓝色主色调或非标准渐变。
- **响应式断点**：
  - `≥ 1280px`（桌面宽屏）：`72px` 左侧图标轨道 + `68px` 顶栏 + 双栏/三栏工作台；
  - `760px – 1279px`（平板/半屏）：隐藏右侧固定栏为可折叠抽屉或流式下沉，保持 `1.92fr` 主阅读区宽度在 `720–920px` 最佳可读区间；
  - `< 760px`（移动端）：隐藏左侧轨道，切换底部 4 入口导航，卡片反馈栏自动折行且保证按钮触控高度 `≥ 40px`。

---

## 6. SQLite 增量数据模型与零破坏迁移方案

遵循单机轻量原则，**不改动现有核心表语义**，仅在 `WorkspaceStore` 现有 SQLite 库中新增 **4 张表**，并对 **3 张已有表**做向后兼容的 `ALTER TABLE ADD COLUMN` 增量扩展：

### 6.1 新增核心表 DDL

```sql
-- 1. 跨源聚合信号簇（Stage 2 产物，首页与雷达的一等公民）
CREATE TABLE IF NOT EXISTS signal_clusters (
    id TEXT PRIMARY KEY,
    cluster_key TEXT NOT NULL,
    day TEXT NOT NULL,                      -- 归属本地自然日 YYYY-MM-DD
    domain TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    signal_type TEXT NOT NULL,              -- breaking_change|benchmark|deep_dive|contradiction|trend|routine
    why_you TEXT NOT NULL,                  -- 个性化因果说明
    metrics_json TEXT NOT NULL DEFAULT '[]',-- 抽取的量化变化胶囊
    depth INTEGER NOT NULL DEFAULT 2,       -- 1..4
    relevance REAL NOT NULL DEFAULT 0.0,
    novelty REAL NOT NULL DEFAULT 0.0,
    score REAL NOT NULL DEFAULT 0.0,        -- 综合价值分 0.0..10.0
    tier TEXT NOT NULL DEFAULT 'T2',        -- T0|T1|T2|T3
    is_exploration INTEGER NOT NULL DEFAULT 0,
    matched_probes_json TEXT NOT NULL DEFAULT '[]',
    conflict_page_id TEXT,                  -- 若与现有知识冲突则关联 page_id
    conflict_summary TEXT NOT NULL DEFAULT '',
    kept_item_id TEXT,                      -- 用户一键收入智库后回填 item_id
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(day, cluster_key)
);
CREATE INDEX IF NOT EXISTS idx_signal_clusters_day_tier
    ON signal_clusters(day, tier, score DESC);

-- 2. 信号簇成员映射（多源交叉印证）
CREATE TABLE IF NOT EXISTS signal_cluster_members (
    cluster_id TEXT NOT NULL REFERENCES signal_clusters(id) ON DELETE CASCADE,
    candidate_id TEXT NOT NULL REFERENCES feed_candidates(id) ON DELETE CASCADE,
    is_primary INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (cluster_id, candidate_id)
);

-- 3. 每日智库晨报（Stage 4 综合产物，SSOT 派生快照）
CREATE TABLE IF NOT EXISTS daily_briefings (
    day TEXT PRIMARY KEY,                   -- YYYY-MM-DD
    scanned_sources INTEGER NOT NULL DEFAULT 0,
    raw_candidates INTEGER NOT NULL DEFAULT 0,
    filtered_count INTEGER NOT NULL DEFAULT 0,
    top_cluster_ids_json TEXT NOT NULL DEFAULT '[]',
    synthesis_text TEXT NOT NULL DEFAULT '',
    ideas_json TEXT NOT NULL DEFAULT '[]',  -- 基于今日信号派生的动笔/深入切入点
    taste_revision INTEGER NOT NULL DEFAULT 0,
    model_uid TEXT NOT NULL DEFAULT '',
    generated_at TEXT NOT NULL
);

-- 4. 个人认知偏好模型（Living Taste Model，按修订版本留档支持回滚）
CREATE TABLE IF NOT EXISTS taste_models (
    revision INTEGER PRIMARY KEY AUTOINCREMENT,
    payload_json TEXT NOT NULL,             -- 见 §2.3 结构（主题权重、深度底线、白盒条款）
    signal_count_30d INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
```

### 6.2 存量表向后兼容扩展

```sql
-- discovery_screenings：存储 Stage 1 多维评分原始结果（兼容旧记录为 NULL）
ALTER TABLE discovery_screenings ADD COLUMN score_json TEXT;
ALTER TABLE discovery_screenings ADD COLUMN cluster_key TEXT;

-- items 与 knowledge_pages：支持 L2 自动锚定与 L3 人工核验渐进分层
-- 已有存量记录默认视作 'human_verified'（L3），保证存量数据 100% 平滑兼容
ALTER TABLE items ADD COLUMN trust_tier TEXT NOT NULL DEFAULT 'human_verified';
ALTER TABLE items ADD COLUMN anchor_confidence TEXT NOT NULL DEFAULT 'exact';
ALTER TABLE knowledge_pages ADD COLUMN trust_tier TEXT NOT NULL DEFAULT 'human_verified';

-- usage_events：扩展 target_type 允许 'signal_cluster' | 'candidate' | 'source' | 'idea'
-- （由于现有 usage.py 校验在 Python 层而非 SQL CHECK 约束，仅需更新 Python 白名单即可零迁移扩展）
```

---

## 7. API 契约、后台调度挂载与 MCP 扩展

### 7.1 核心新增 / 升级 REST 接口清单（前缀 `/api/v1`）

| 方法与路径 | 核心职责 | 关键请求 / 响应契约 |
|---|---|---|
| `GET /briefing/today?domain=` | **首页核心聚合接口**（替代分散调用） | 返回 `{ day, funnel: { scanned_sources, raw_candidates, filtered_count }, synthesis, signals: SignalCluster[], ideas: [], probes_hit: [], high_priority_inbox: [], taste_revision }` |
| `POST /signals/{cluster_id}/feedback` | **统一轻反馈入口** | Body: `{ verdict: "useful" \| "known" \| "too_shallow" \| "irrelevant", reason?: string }`；原子写入 `usage.py` 账本，并在达到阈值时触发 `TasteModel` 增量校准 |
| `POST /signals/{cluster_id}/keep` | **一键收入智库（L2 自动锚定）** | 幂等 `request_id`；自动抓取主源全文、精确行号匹配关键摘录、创建 `Item` (`trust_tier='ai_anchored'`) 并发布 L2 `KnowledgePage`，回写 `kept_to_vault (+0.8)` |
| `GET /radar/clusters?domain=&include_exploration=1` | **雷达页 T2 信号簇与探索槽** | 按价值分排序返回 T2 信号簇，同时返回聚合计数与折叠日志摘要 |
| `GET /sources/health` | **信源 30 日信噪比体检** | 扩展现有 `usage.source_contributions()`，补充 `captured_30d`、`selected_30d`、`adopted_30d`、`snr_pct`、`recommendation`（`keep` / `throttle` / `protected`） |
| `GET /taste-model` | **读取当前白盒认知画像** | 返回当前激活的 `TasteModel` 全量快照（主题、深度底线、可编辑/锁定条款、近 3 次学习明细） |
| `PUT /taste-model/rules` | **用户编辑/锁定筛选条款** | Body: `{ revision: number, rules: EditorialRule[] }`（带乐观锁 `409` 校验，保护用户显式指令） |

### 7.2 `backend/mica/main.py` 后台调度扩展

在现有 `lifespan` 的 `schedulers` 列表（`main.py` L239–L249）中保持单机轻量串行节奏，新增两项低频定时任务：
1. `("提炼个人认知画像", lambda _: taste_service.evolve_if_due())`：每 24 小时或累计新增 ≥ 5 条有效反馈时运行，重算主题热度、深度水位并利用模型归纳新的自然语言偏好条款（仅喂入脱敏行为摘要）。
2. `("跨源聚簇与合成每日简报", lambda _: briefing_service.build_due())`：在 `screening` 任务完成之后运行（默认 `07:15`），执行 Stage 2–4，生成 `daily_briefings` 并将 T0/T1 写入现有 `delivery.py` Outbox。

### 7.3 `backend/mica/mcp_server.py` 增量扩展

1. `search_knowledge`、`get_knowledge` 与 `get_domain_brief` 返回结果中新增 `trust_tier`（`ai_anchored` vs `human_verified`）与 `anchor_confidence` 字段，让外部 Coding Agent（如 Cursor / Antigravity / Claude）能自动区分证据权威等级。
2. 每次外部 Agent 调用 `get_knowledge` 或未命中触发 `mcp_miss` 时，在 `usage.py` 中以 `actor="mcp:<client>"` 记录对应事件（延续 1 次/日/目标防刷规则），直接反哺 `TasteModel`——**你在 IDE 里查得越多，Mica 后台就越知道该给你盯着什么领域**。

---

## 8. 隐私安全红线（P01）、无 LLM 降级模式与成本预算

### 8.1 外发清洗守恒（P01 Hard Boundary）

1. **严格隔离域**：`profile.private_constraints`、`items` 中 `visibility='local_only'` 的所有文档、本地压测报告、工坊内私有草稿，**物理禁止进入**调用外部模型的 `TasteModel` 归纳 Prompt、Stage 1 筛选 Prompt 与 Stage 4 简报 Prompt。
2. **允许外发的最小白名单**：仅限于公开领域名、脱敏的公开主题权重、公开筛选条款文本以及从 `knowledge_questions` 中经用户确认的 `public_query`。
3. **Stage 3 本地交叉比对**：`local_only` 私有资料参与的问答、冲突检查与工坊撰写，仅使用本机规则引擎或用户显式配置了 `is_private_boundary = True`（如本机 Ollama / 内网模型）的私有模型。

### 8.2 无 LLM 降级模式（Zero-LLM Fallback）

贯彻设计公理第 7 条，当用户未配置外部模型或配额耗尽时，系统仍可产出可用的「今日简报」：
- Stage 1 退化为：`high_keywords` + `TasteModel.topics` 权重词频命中 + 活跃探针关键词匹配 + `source_snr` 信源历史信誉分加权。
- Stage 2 退化为：基于标题标准化 Token 的 Jaccard 相似度（阈值 $\ge 0.65$）执行跨源聚簇。
- Stage 4 退化为：结构化模板汇总（`今日命中探针 X 条，高信誉源更新 Y 条`），仍正常渲染首页与推送每日 Markdown。

### 8.3 单机日均成本预算估算

按典型工程师每日订阅 20 个信源、约 150 条新动态估算：
- **Stage 0 规则去噪**（CI Tag、预发布版本号、排除词）：过滤 ~35%（0 Token）。
- **Stage 1 批量筛选与多维打分**（每次 8 条批处理，`BRIEF_VERSION = 3`）：约 12 批 × ~1.8k input / ~0.6k output tokens ≈ **22k in / 7k out**。
- **Stage 4 Daily Synthesis**（1 次/日）：约 **3k in / 0.8k out**。
- **TasteModel 演化**（1 次/日或增量）：约 **2k in / 0.6k out**。
- **单日总计**：约 27k input + 8.4k output tokens（采用轻量高性价比模型如 DeepSeek / GPT-4o-mini / Flash 级模型，**日均成本控制在人民币 0.05 元以内**），同时受限于现有 `discovery.py` 的单轮 `evaluated < 80` 与退避熔断保护。

---

## 9. 三阶段增量实施路线图（精确到源码文件清单）

每个阶段均可独立交付、独立验证体验跃迁，绝不搞「全部改完才能跑」的大爆炸重构：

| 阶段 | 核心交付目标 | 精确后端改造文件 | 精确前端改造文件 | 风险与回滚保障 |
|---|---|---|---|---|
| **Phase 1：首页焕新与认知提纯引擎上线** | 打通「后台提纯 → 今日简报首页 → 轻反馈」闭环，让用户一打开首页就能 5 分钟消费高价值增量 | `backend/mica/knowledge/intelligence.py`（升级 `BRIEF_VERSION=3`）<br/>`backend/mica/knowledge/briefing.py`（新增：聚类 + Daily Synthesis）<br/>`backend/mica/api/briefing.py`（新增 `/briefing/today` 与 `/signals/*/feedback`）<br/>`backend/mica/main.py`（挂载调度与路由） | `frontend/src/workspace/TodayView.tsx`（重构为图 01/06 简报流）<br/>`frontend/src/workspace/SignalCard.tsx`（新增）<br/>`frontend/src/workspace/styles.css` & `types.ts` | 保留旧 `/knowledge` 与 `/discovery/candidates` 接口不变；旧版 `discovery_screenings` 靠 `BRIEF_VERSION` 自动触发重算或回退 |
| **Phase 2：AI 持续学习飞轮与「雷达」页重构** | 打通全链路行为账本、`TasteModel` 白盒演化抽屉与信源 SNR 体检 | `backend/mica/knowledge/usage.py`（全目标类型扩展）<br/>`backend/mica/knowledge/taste.py`（新增：热度/深度水位公式 + 白盒演化）<br/>`backend/mica/api/taste.py` & `api/sources.py`（SNR 接口） | `frontend/src/workspace/TasteModelDrawer.tsx`（新增：图 02）<br/>`frontend/src/workspace/DiscoverView.tsx` & `DiscoveryFeed.tsx`（重构为图 03 雷达）<br/>`frontend/src/workspace/WorkspaceShell.tsx` | `taste_models` 表按 `revision` 自增留档，支持一键回滚到任意历史版本；用户锁定条款免于后台覆盖 |
| **Phase 3：L2 一键沉淀、「智库」与「工坊」闭环** | 彻底打通「一键收入智库 → 有据问答/探针 → 工坊证据写作/MCP 价值消费」 | `backend/mica/knowledge/sources.py`（L2 自动抓文与行号锚定）<br/>`backend/mica/knowledge/releases.py`（`trust_tier` 支持）<br/>`backend/mica/knowledge/studio.py`（基于今日信号重做选题引擎）<br/>`backend/mica/mcp_server.py`（返回 `trust_tier` & 回写权重） | `frontend/src/workspace/LibraryView.tsx`（重构为图 04 智库）<br/>`frontend/src/workspace/StudioView.tsx` & `StudioWorkbench.tsx`（重构为图 05 工坊）<br/>`frontend/src/workspace/InboxView.tsx`（移除待核对摘录琐事） | 存量 `items` 与 `knowledge_pages` 自动默认 `trust_tier='human_verified'`，零存量数据破坏；对外定稿门禁仍强制核对 L3 |

---

## 10. 产品价值验收指标（Outcome Metrics）

V5.0 上线后，不以「爬取了多少条新闻」或「界面有多少个按钮」衡量成败，而以以下 **5 项真实认知效率指标** 验收：

1. **首屏信息压缩比（Compression Ratio）**：每日进入首页的信号严格收敛在 **3–5 条**，相比原始采集动态降噪率稳定在 **93%–97%**，用户 5 分钟内完成每日浏览的比例 $\ge 80\%$。
2. **「不相关」下降斜率（Learning Velocity）**：连续使用 30 天后，首页信号被用户点击 `不相关` 的比例较首周下降 **50% 以上**；因「已知」推高深度底线后，`太浅` 反馈率持续走低。
3. **沉淀零摩擦转化率（Signal-to-Vault Rate）**：高价值信号一键收入智库（L2）的转化率较 V4.5 手动复制摘录流程提升 **3 倍以上**，且超过 80% 的 L2 资产能精确自动命中原文起止行号。
4. **有价值知识转化（UVK 升级版）**：每周新沉淀或更新的知识中，在 30 天内真实发生过 **工坊产出引用、有据问答引用或 MCP 外部 Agent 调取** 的比例 $\ge 35\%$。
5. **知识缺口闭环率（Gap Closure Rate）**：用户或 Agent 提问触发 `QA Miss / MCP Miss` 并挂起为问题探针后，后台主动在后续周期追踪命中并成功送达首页的比例可量化追踪且逐步提升。
