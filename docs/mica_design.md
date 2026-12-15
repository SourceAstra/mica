# 脉格（Mica）总体设计文档

> **让知识主动到来，让知识创造价值。**
>
> 脉格（Mica）—— 装在你电脑上的个人 AI 智库（取“理知识之**脉**，格证据之**格**”之意，亦如云母层理分明、通透可鉴）：单机运行，零 Docker，SQLite 加内容寻址对象库（CAS），配独立两级 FTS5 派生检索库。它围绕用户确认的方向持续追踪信源，把高价值变化筛出来、讲清楚、送到手边；再让读过的每一条知识带着原文位置与核验状态进入问答、写作和 IDE，并在新证据动摇旧结论时指出受影响的成果。

| 文档属性 | 内容 |
| --- | --- |
| 架构代际 | v5.0 模块化架构 + 零配置分层配置中心 + 10W 级存储检索底座加固（`backend/mica/__init__.py` 当前待发版号 `0.1.10`） |
| 审查基线 | 2026-12-14，实码基线 `f3b1c74`（整合 v5.0 三壳一核重构、零配置与 `runtime.toml` 配置中心、定向深挖与问题追踪重构、10W 级存储与检索加固） |
| 规模 | 后端 `backend/mica` 161 个 Python 文件约 7.3 万行（含 66 个测试文件）；前端 `frontend/src` 100 个文件约 5.6 万行；主库 `runtime.sqlite` 106 张表 + 独立派生检索库 `search_index.db`；API 路由模块 17 个（另含 `channels/api.py` 与 `main.py`）；常驻后台调度器 10 个；标准 MCP 工具 8 个 |
| 证据口径 | 未加标注的描述均来自 `f3b1c74` 源码与自动化回归核对（642/642 业务用例通过）；标「目标」或「待验收」的为后续演进与压测项，第 8 章集中列出已知边界 |
| 相关文档 | `README.md` · `mica_taste_sleep_design.md`（认知画像与每日睡梦专题） · `mica_mobile_design.md`（手机连接、IM 通道与远程运维专题） |

## 1. 核心理念

### 1.1 为谁解决什么

Mica 服务「事实错误代价高、需要结合自身约束做专业判断或深度表达」的专业人士：研发工程师、架构师、独立研究者、知识创作者。它不服务泛资讯消费，也不做通用聊天。

它解决两个首尾相接的问题：

- **在还有决策窗口时知道发生了什么。** 用户给出关注领域、掌握深度和待解问题。Mica 按早晚双档节奏采集、两段异步接力筛选，把报道同一变化的多篇材料聚成一条，说清发生了什么、为什么与你有关、证据看到哪一步；对细分专题和久攻不下的问题，按需触发基线感知的「定向深挖」。
- **在做判断、写方案、维护既有成果时拿到可复核的依据。** 读过的内容不是存进收藏夹就结束，而是带着原文修订、段落与页码位置成为知识页，经统一证据契约进入问答、写作、问题追踪和 IDE。新证据动摇旧结论时，Mica 指出哪些成果受影响。

Mica 不替用户下判断。它承诺持续获得值得了解、能够使用、可以信任的专业知识；不承诺全网覆盖、全自动专家判断或零幻觉。

### 1.2 两句主张是同一个闭环

```mermaid
flowchart TB
    subgraph IN["输入"]
        P["人物画像<br/>职业 · 领域 · 深度 · 任务"]
        D["发现方向与专题深挖<br/>匹配词 · 补充关键字 · 校准样本"]
        Q["问题追踪<br/>待解问题 · 0-Token 巡检"]
        LOCAL["本机资料<br/>local_only"]
    end
    subgraph ENG["Engine · 让知识主动到来"]
        EXT["公开信源<br/>RSS · 网页 · arXiv · OpenAlex · PubMed · Releases · 搜索"] --> C["采集 Collect<br/>早晚双档 · 异步并发"] -->|"feed_candidates 水位线 + screen_wake"| S["筛选 Screen<br/>L1 规则闸门 → 模型提炼"] --> B["聚簇排序 Briefing<br/>五因子 · T0 至 T3"]
        D -.->|"按需出击"| DI["定向深挖 DeepIntel<br/>基线感知增量搜证"]
        Q -.->|"一键升级外搜"| DI
        DI -->|"暂存资料 → 精读入库"| R
    end
    P --> C
    D --> S
    Q --> B
    B --> T["今日 / 发现"]
    T --> R["精读伴读<br/>原文对照 · 段落与页码定位 · 证据核验"]
    R --> K["收入智库<br/>不可变修订 · 双轴信任状态"]
    LOCAL --> K
    K --> V["知识页修订<br/>证据门禁"]
    V -->|"0-Token 刷新命中"| Q

    subgraph STU["Studio · 让知识创造价值"]
        V --> W["有据问答 · 8 原语 MCP · 创作工坊"]
        W --> O["定稿 · 审计 · 发布"]
    end
    V -->|"知识发布事件"| I["活文档影响提醒"]
    O -.->|"定稿引用关系"| I
    T --> L["使用账本<br/>评价 · 收藏 · 引用 · 读取"]
    R --> L
    W --> L
    L --> TM["认知画像<br/>30 天全量重放 · 版本化"]
    L --> Z["每日睡梦巩固<br/>跨文章软规则 · 夜间补搜 · AI 寻源"]
    Z --> TM
    Z --> TU["睡梦调优引擎<br/>排除词增量 · Query 重写 · 低价值源屏蔽"]
    TU -->|"用户显式勾选并确认"| S
    TU -->|"用户显式勾选并确认"| C
    TM -->|"深度 · 偏好 · 软规则"| S
    TM -->|"排序与探索配额"| B
    Z -->|"补搜 · 寻源缺口"| C
    T --> PU["分级送达 · 飞书 / 微信"]
    I --> PU
    Q -->|"问题回响"| PU
```

前半环由 **Engine** 支柱兑现「让知识主动到来」：输入 → 采集 → 异步接力筛选 → 聚簇排序 → 送达 → 阅读，并辅以「专题深挖 + 问题追踪」的主动搜证闭环。后半环由 **Studio** 支柱兑现「让知识创造价值」：统一证据契约检索 → 问答/写作/MCP → 产出 → 活文档守卫。

连接两半的是**使用账本**，它是系统里唯一的反馈总线。顶部导航「今日 → 发现 → 智库 → 工坊」即对应这条闭环的顺序。

### 1.3 推演公式与核心设计公理

**智库推演价值 = 持续核验的外部一手证据 × 用户本地一手资料与私有约束上下文**

| 公理 | 含义 | 在代码里的落点 |
| --- | --- | --- |
| 领域无关 | 内核不绑定任何学科，领域只是配置 | 内置知识源目录为数据层 TOML（`packs/catalog.d`）；人物画像的 `domains` 与发现方向由用户给定 |
| 分层配置化 | 界面设置与底层运行参数严格分离，一类键只归一层 | 界面设置存 SQLite `workspace_settings`；59 个底层数值与上限统一收口至 `config/defaults.toml` + `<数据目录>/runtime.toml` 热生效 |
| 零配置开箱即用 | 填 1 个模型 Key、选领域即可在几分钟内首采并出结果 | 引导激活后自动首采（每源 5 条）→ `screen_wake` 即时筛选；每日费用上限默认 `¥1`；睡梦用模型与 AI 寻源默认开启 |
| 主动获取与精准狙击 | 订阅增量、夜间补搜、问题追踪盯防、基线感知定向深挖 | 10 个常驻调度器；`questions.py` 0-Token 巡检；`deep_intel.py` 对照专题基线只留真增量 |
| 少而精 | 以相对已有知识的有效增量为目标，控制重复、低质和注意力成本 | 两级筛选漏斗 → 跨源聚簇 → 每日 6 条头条加探索位 → T0 每日上限；睡梦调优将高频垃圾前移到 L1 |
| 持续建设与可撤销 | 新证据更新既有知识，策略随反馈演进，重大修改可回滚 | 认知画像按版本保存；睡梦调优单事务原子提交与一键差量撤销；资料全文升级走不可变新 `item_revisions` |
| 开放消费 | 数据属于用户，不强制用 Mica 界面 | 只读 MCP 8 个原语（强制 `public_source` 过滤）、Markdown 导出、配置包、外部知识库只读接入 |
| 单机奥卡姆剃刀 | 无 GPU、少依赖、无模型可降级 | SQLite WAL + CAS 对象库 + 独立两级 FTS5 索引；规则闸门、词法检索与调优本地底座 0 Token |
| 独立内核与单向依赖 | 自有知识库是唯一发布权威，后端五层严格单向依赖 | `KnowledgeStore.publish` 为知识页唯一入口；`WorkspaceStore` 为 `items` 单写者；8 条 AST 架构守卫自动拦截越权依赖 |
| 以使用定义价值 | 价值由被阅读、引用、用于决策与产出的程度衡量 | 使用账本动作权重；每周被使用的有效知识（`weekly_uvk`）；聊天仅按实际引用编号计使用事件 |

### 1.4 三条产品信条与 AI 分工原则

| 信条 | 反对的做法 | 实现 |
| --- | --- | --- |
| 已知 ≠ 不感兴趣 | 黑盒推荐把「跳过入门科普」当成「不感兴趣」，把硬核领域一并降权 | 「已知」仅记录熟悉度惩罚；「太浅」抬高深度水位 `+0.5`；「没兴趣」取消自动概念硬抑制，改为 `_keyword_feedback` 温和降权与显式调优确认 |
| 没有原文位置的 AI 总结只是新垃圾 | 收藏即吃灰，AI 结论无法核证，概览回退冒充精准证据 | 流式 Markdown 伴读落库前经 `_verify_markdown_evidence` 严校 `[pN]`、引文与数值并防降级覆写；所有检索消费者共用 `retrieval_evidence.py` 契约，区分 `evidence_hit` 与 `overview_fallback` |
| 私有文档不该为云端模型打工 | 把本机资料喂给公网模型换取便利 | `local_only` 材料仅可路由至私有边界模型，否则 403「P01 隐私拦截」；睡梦调优与定向深挖出站报文剥离本地 `reason` 与私有正文 |

**AI 提出策略，确定性程序执行。** 模型只做需要理解、比较和推理的部分；规则闸门、预算扣减与预留、租约、证据校验、0 误杀回放、检索词编解码、双轴信任状态与排序送达全部由确定性代码执行。

### 1.5 自治分级

| 级别 | 行为 | 现状 |
| --- | --- | --- |
| 默认自动 | 规则筛选、采集后异步接力筛选、聚簇排序、简报生成、问题追踪刷新、封面补抓、关联图队列维护、送达队列处理 | 10 个后台调度器（每 60 秒一拍，`AI筛选与提炼` 另挂专属 `screen_wake` 即时唤醒） |
| 一次授权后自动 | 早晚双档定时采集（默认 `06:30`/`18:30`）；每日睡梦（默认 `00:30`，含睡梦巩固、睡梦调优与 AI 寻源推荐，默认用模型）；手机推送 | 均有开关、时间与每日费用/次数护栏；无模型时自动静默降级为本地规则 |
| 逐项授权 | 问题追踪的公开检索词须确认后才参与外搜；睡梦调优所有排除词/改词/屏蔽建议默认不勾选，由用户按区显式勾选应用 | 未授权项留在本机 |
| 准入门槛 | AI 撰稿首次定稿须审计通过；推送到公众号须显式确认公开；手机远程运维的高危动作须 60 秒内输入 4 位验证码 | 代码硬拦截 |
| 可撤回 | 评价可撤销（tombstone 防复活），画像可回滚到任意历史版本，睡梦调优支持一键差量撤销，知识页可撤回，问题追踪可重开 | 均产生新版本或差量回退，不破坏历史 |

## 2. 核心价值与度量

### 2.1 四大核心能力

- **零配置白盒认知画像、睡梦巩固与睡梦调优**：填 1 个模型 Key 即可跑通完整闭环；画像可读、可改、可回滚；夜间「睡梦巩固」跨文章归纳正向软规则、补搜线索并衔接 AI 寻源，「睡梦调优」聚焦去噪与源头提纯，由用户在双 Tab 抽屉中显式勾选、分区独立应用并支持一键差量撤销。
- **砍掉噪音，冲突、专题深挖与问题追踪闭环**：报道同一变化的多篇材料聚成信号卡；智库答不出或写稿缺证据的问题挂成「问题追踪」0-Token 持续巡检，久攻不下可一键转「定向深挖」对照专题基线去外网狙击一手增量，暂存精读发布后反向点亮问题并推送「问题回响」。
- **双模伴读、结构定位与双轴信任模型**：内置流式伴读与外部 Chrome Gemini 伴读双轨并存；PDF 抽取保留页码、半开字符区间与结构对象（独立存 CAS）；来源属性（`origin`）与核验状态（`verification_state` / `trust_tier`）显式解耦，未核验导入不再冒充人工核验。
- **让知识变成产出**：从高分信号、知识页或本机资料起草，经审计、定稿、多平台发布，定稿由活文档守卫盯防前提变化；8 原语只读 MCP 与声明式 `skills/` 注册表让写作、伴读与 IDE Agent 共用同一套可热调试的知识与提示词体系。

### 2.2 三类长期资产与价值度量

| 资产 | 内容 | 落在哪里 |
| --- | --- | --- |
| 个人知识资产 | 原始资料、结构化抽取对象、精读报告、知识页修订、证据、笔记、问题追踪 | `items`、`item_revisions`、`reading_reports`、`knowledge_pages`、`knowledge_revisions`、`knowledge_claims`、`user_notes`、`knowledge_questions` |
| 知识获取能力资产 | 人物画像、发现方向、专题深挖与补充关键字、知识源网络、认知画像、调优批次、信源健康 | `profile_configs`、`domain_branches`、`feed_sources`、`taste_models`、`sleep_review_queries`、`sleep_tuning_batches`、`deep_intel_findings` |
| 知识产出与作品资产 | 文稿修订、审计记录、不可变定稿、渠道变体、配图、论点与证据引用关系、使用谱系 | `outputs`、`output_revisions`、`studio_audits`、`studio_releases`、`channel_variants`、`figure_groups`、`output_claim_refs`、`usage_events` |

北极星指标维持**每周被使用的有效知识（`weekly_uvk`）**（`backend/mica/knowledge/usage.py`）：近 7 天发布且处于稳定期的有效知识修订中，30 天内累计使用权重不低于 `0.5` 的条数（定稿引用/人工核证 `1.0`、收藏/深挖采纳/高价值评价 `0.8–0.9`、问答实际引用/MCP 取用/有用评价 `0.5–0.6`、打开/追问 `0.2–0.4`、已知 `0`、负评/撤回 `-0.3 至 -0.8`）。聊天仅按答案中实际引用的编号记录使用事件，防止检索曝光虚高统计。

## 3. 总体架构（v5.0 “三壳一核”五层单向依赖）

### 3.1 五层架构全景

```mermaid
flowchart TB
    subgraph L4["L4 驱动入口层"]
        API["api/ (17 业务路由模块，含 search.py · skills.py · sleep_tuning.py)"]
        IM["channels/ (飞书 · 微信 · 钉钉 · 企微 + commands.py 注册表)"]
        MCP["mcp_server.py (8 标准只读工具)"]
        SCH["10 个后台调度器 (含专属 screen_wake)"]
    end
    subgraph L3["L3 领域业务层 · knowledge/"]
        ENG["discovery · sources · deep_intel · briefing · questions"]
        LRN["usage · taste + taste_scoring · sleep_review · sleep_tuning + query_codec · profile"]
        LIB["reading_sources · reading_reports · releases · retrieval_evidence · chat · relations"]
        STU["studio + studio_service · delivery · inbox · workspace_service · settings (+ops/prompts/tavily)"]
    end
    subgraph L2["L2 轻扩展层"]
        SRCH["search/ (5 槽位插件化检索微内核 · search_index.db)"]
        SKL["skills/ (3 域声明式模板注册表 · reader/studio/ppt)"]
        PCK["packs/ (配置化知识源目录 catalog.d)"]
        CFG["config/ (defaults.toml + runtime.toml 分层配置中心)"]
    end
    subgraph L1["L1 基础设施层"]
        WSP["WorkspaceStore (items 单写者 · SQLite WAL + CAS)"]
        ING["ingest/ (http_client 安全网关 · html_clean · doc_extract)"]
        LLM["llm/ (providers 热加载 · runtime 分片与路由)"]
    end
    subgraph L0["L0 零依赖内核层 · core/"]
        CORE["primitives · schema (共享表唯一 DDL) · events (EventBus) · ext (HotDirectoryLoader · PluginRegistry)"]
    end

    L4 --> L3
    L3 --> L2
    L3 --> L1
    L2 --> L1
    L1 --> L0
    L2 --> L0
    L3 --> L0
```

### 3.2 目录与职责分布（`f3b1c74` 实测）

| 层级 | 目录 / 文件 | 职责 | 规模 |
| --- | --- | --- | --- |
| L0 | `backend/mica/core/` | 共享错误原语、共享表唯一 DDL（`schema.py` + `search_changelog` v4 触发器）、线程安全 `EventBus`、`HotDirectoryLoader` 与 `PluginRegistry` | 5 文件 |
| L1 | `backend/mica/ingest/` · `llm/` · `knowledge/workspace.py` | 唯一外部 HTTP 安全网关（SSRF 防护）、HTML 清洗、结构化 PDF/DOCX 抽取；自定义厂商 TOML/JSON 热加载与 LLM 分片路由；`WorkspaceStore`（`items` 单写者） | 8 文件 |
| L2 | `backend/mica/search/` · `skills/` · `packs/` · `config/` | 5 槽位检索微内核（`search_index.db`）；3 域 14 文件声明式 Skills 注册表；8 大类知识源目录；59 键 `defaults.toml` + `runtime.toml` 热配置中心 | 40+ 文件 |
| L3 | `backend/mica/knowledge/` | 发现、画像与纯函数打分（`taste_scoring.py`）、睡梦巩固与调优、定向深挖、问题追踪、伴读与统一证据契约、知识发布、问答、工坊编排（`studio_service.py`）、引导（`workspace_service.py`）与配置拆分 | 67 文件 |
| L4 | `backend/mica/api/` · `channels/` · `mcp_server.py` · `main.py` | 17 个核心 API 路由模块（`api/skills.py` 严格只读）、IM 通道子系统（28 文件，含 `commands.py` 声明式指令注册表）、8 原语 MCP、应用装配与 10 调度器 | 47 文件 |
| 前端 | `frontend/src/workspace/` · `channels/` | React 19 + TypeScript 5.7 + Vite 6 单页应用，5 组 + 折叠高级设置页、专题深挖与问题追踪同页闭环、双 Tab 认知画像与睡梦调优面板 | 100 文件，约 5.6 万行 |
| 运维工具 | `backup.py` · `gc.py` · `migrate_legacy.py` | v1/v2/v3 流式分卷备份与恢复（带 `.backup-holds` GC 删除屏障）、可达性 GC、旧版迁移 | 3 文件 |

### 3.3 8 条 AST 架构守卫（`tests/test_architecture_guards.py`）

后端五层单向依赖由自动化 AST 守卫在每次回归中强制校验：

1. 非 `api/` 包禁止反向 `import mica.api`；
2. `mica/api/` 禁止执行 `INSERT/UPDATE/DELETE` 写库 SQL；
3. 除 `knowledge/workspace.py` 外禁止直写 `items` 表（`items` 单写者）；
4. 全库非 `__init__` 模块顶层循环依赖 = 0（Tarjan SCC）；
5. `channels/engine.py` 与 `channels/control.py` 禁止硬编码 `if intent/action ==` 分发链；
6. L0–L3 模块禁止依赖 `starlette`；
7. `mica/api/studio.py` 禁止直连 `invoke_pool_model` / `stream_pool_model` / `WeChatMPClient`；
8. 除 `ingest/http_client.py` 外禁止构造裸 `httpx.Client` 或 `urlopen`。

### 3.4 全库单一真相源（SSOT）与技术栈

- **SSOT 收口**：共享表 DDL 收口至 `core/schema.py`；技能槽位白名单收口至 `skills/spec.py:VALID_SKILL_SLOTS`（动态驱动 MCP Schema 与 `backup.py` 白名单）；公开 URL 归一化收口至 `usage.py:canonical_signal_url()`；检索源库读连接收口至 `IndexCoordinator._open_source_db()`；LLM JSON 解析收口至 `llm/runtime.py:parse_json_block()`；外部 HTTP 请求收口至 `ingest/http_client.py:build_http_client()`；全部底层数值参数收口至 `config/runtime_config.py`。
- **技术栈**：Python 3.12、Starlette、uvicorn、httpx、PyMuPDF、SQLite（WAL + FTS5）+ CAS；前端 React 19、TypeScript 5.7、Vite 6、KaTeX、lucide-react；Cython 编译后端交付 NSIS/zip/deb。

## 4. 核心技术

### 4.1 分层配置中心与零配置流水线

界面设置与运行参数严格分层、键集不重叠：

- **SQLite `workspace_settings`（界面设置）**：模型池、每日费用上限（默认 **`¥1`**，未定价模型统一按 `¥0` 放行并受次数保护）、知识源、早晚双档采集时间（`collection.times`，默认 `06:30`/`18:30`）、睡梦开关与时间、推送、语言与显示、创作台、领域关注词、联网搜索、自治模式、**4 场景模型路由**（`screening`/`reading`/`writing`/`sleep`，已摘除 `collection` 槽位）。
- **`config/defaults.toml` + `<数据目录>/runtime.toml`（运行参数，59 键）**：涵盖 `[schedule]`、`[collection]`、`[screening]`、`[jobs]`、`[budget]`（`daily_requests_cap = 500`，`budgets.read_limit(db, "model")` 纯读 TOML 不再被旧库遮蔽）、`[sleep]`、`[workers]`、`[briefing]`、`[channels]`、`[reading]`、`[writing]`、`[browser]`。按 `mtime_ns` 热生效，语法错或越界回退默认值并告警，可在「设置 → 数据与关于」只读查看诊断。
- **采集→筛选两段异步接力**：对外合为一条「自动更新」流水线，对内保留独立协程。筛选端以 `feed_candidates` 满足待筛条件的 `MAX(seen_at)` 作唯一事实源水位线；定时档位内若仍有到期源且积压未满 `screening.round_limit`（80）则攒批防简报重复合成；手动采集（后台异步并发，支持停止取消）、首次试采（每源 5 条）及保存模型池后，通过前置 `clear()` 的专属 `screen_wake` 事件即时唤醒开筛。

### 4.2 两级筛选漏斗、跨源聚簇与五因子排序

候选先过零 Token L1 规则闸门（已确认方向校准样本 → 版本发布噪音 → `domain_policy.py` 动态合并全局与领域增量排除词 → 通用商业噪音 → 宽泛综合源正向门禁），再由模型提炼 22 字段 JSON 并执行数字与引文核验。

`BriefingService.build_due` 在 72 小时窗口内构建信号簇，按五因子 + 睡梦校准与睡梦证据加分（`+0.35`，封顶 `9.9`）划分 T0–T3，MMR 贪心选 6 条头条加跨界探索位，并由 `reading_sources.backfill_web_covers` 非阻塞补抓高分辨率图文封面（缺图时前端以 `MetricCover.tsx` 兜底）。

### 4.3 认知画像、每日睡梦巩固与睡梦调优

- **白盒认知画像（`taste.py` + `taste_scoring.py`）**：投影版本 `6`，五态互斥反馈统一触发 30 天公开账本全量重放（`revoked_at` 作 tombstone 防复活）；纯函数打分引擎已抽离至 `taste_scoring.py`。
- **每日睡梦巩固（`sleep_review.py`）** 与 **睡梦调优（`sleep_tuning.py` + `query_codec.py`）**：默认 `00:30` 运行且默认开启用模型（无模型时一次降级不重试）。`discovery.sleep_due()` 顺序串联：睡梦巩固（正向软规则 + 补搜）→ 睡梦调优（外层 `try/except` 隔离，3 个最高 ROI 去噪动作：领域排除词增量、检索源保参改词、低价值源屏蔽，双 Tab 抽屉显式勾选分区应用与一键差量撤销）→ AI 寻源推荐（`recommend_due`，走 `app="sleep"` 模型路由）。专题展开见 `mica_taste_sleep_design.md`。

### 4.4 定向深挖与问题追踪闭环

原「关注领域」「问题探针」统一收敛为「**专题深挖**」与「**问题追踪**」，并移除功能重叠的 `WatchTargetStore`（`/watch-targets`）：

- **定向深挖（`deep_intel.py`）**：
  - **基线感知真增量**：`_load_known_baseline()` 读取分支 `baseline_page_id` 及最多 4 条 `is_key=1` 的 `knowledge_claims`（无基线页时取同域相关性最高页面摘要，上限 800 字、0 额外模型调用），对照基线仅保留 `counter_evidence`/`data_update`/`gap_fill`/`new_evidence`。
  - **领域学术引擎路由与无通道引导**：`_resolve_academic_engines()` 仅在命中生物医学/理工特征词时启用 PubMed/arXiv，非理工非医学分支不再盲绑 arXiv；无联网搜索且无学术引擎时显式返回 `status="no_channel"` 引导配置。
  - **正交查询、放宽语法与补充关键字**：拆出主查询、缺口查询、子专题查询，arXiv 语法放宽为 `主词 AND (词2 OR 词3 OR 词4)` 并补 URL 编码；用户可通过 `domain_branches.keywords`（最多 4 个）追加独立检索词；`_add_hit()` 合并 `canonical_signal_url` 与标题 Jaccard `>= 0.8` 去重，支持 `target_type="branch" | "output" | "question"`。
- **问题追踪（`questions.py`）**：
  - 复用统一检索内核（`search_docs(..., limit=15)`）初筛 Top-15 正式知识页，再在固定读快照内执行**双语覆盖率校验**（英文/数字锚点命中率 `>= 0.8` 且中文 2-gram 覆盖率 `>= 0.6`）与 P04 哈希/行号核验，彻底解决中文无空格 0 命中与全表读盘问题。
  - 发现页 `DiscoveryFocus.tsx` 同页打通：「问题追踪」卡片一键发起「定向深挖」→ 暂存资料写入 `kept_item_id` → 一键「阅读正文」精读发布为 L3 知识页 → 自动触发 `questions.refresh_due()` 并推送「问题回响」；重点专题采用 `Pin`/`PinOff` 标识。

### 4.5 五槽位检索微内核与 10W 级存储检索底座

- **五槽位插件化架构（`mica/search/`）**：独立派生索引库 `search_index.db`（WAL + 256MB mmap + 64MB cache），提供 `processor`（`default_text` 2-gram + 英文词元）、`lexical`（两级 FTS5：`doc_fts` + 去标题 `chunk_fts`）、`vector`（默认 0 模型 `null` 占位，已预留 `doc_vectors`/`chunk_vectors` int8 量化表与 RRF 融合）、`ranker`（`bm25_business` + `mmr_diversity`）与 `relation`（`sqlite_idf_graph` 异步关联队列）。
- **并发召回与防挤占**：对支持并发读的 SQLite 插件并行查文档与块；全局块检索先做稀缺词分层（`_select_rare_expr`），再分轮排除已满作品防止长文刷屏。
- **持久化增量同步与代际校验**：`core/schema.py` 安装 `search-doc-v4` 触发器向 `search_changelog(seq, doc_key, op)` 记录 `items`、`knowledge_pages` 与间接关联的 `reading_reports`/`external_reading_reports` 变更；`IndexCoordinator.ensure_indexed()` 绑定 `(workspace_epoch, last_synced_seq)` 幂等增量消费，代际或签名变化时自动全量重建。
- **统一证据契约与不可变修订**：
  - 全文升级与 PDF 重抽取走不可变新 `item_revisions`（同步推进 `library_curation.revision_id`，保护历史知识页 P04 不断裂），显式分离来源属性（`origin`）与核验状态（`verification_state` / `trust_tier`）；
  - `doc_extract.py` 修复 PDF 超 2 MiB 静默返空问题，抽取结果附带页码、半开字符区间与结构信息（结构对象独立存 CAS）；
  - `retrieval_evidence.py` 统一问答、研究对话、伴读与工坊的证据契约，区分精准命中（`evidence_hit`）与单篇长文回退概览（`overview_fallback`），全库检索无命中严禁塞入无关正文；
  - `sqlite_idf_graph.py` 改为按 `doc_key` 分存概念并按作品有效成员确定性聚合，关联证据须在同修订正文中核对完整概念词元。
- **业务查询 SQL 化与分卷备份**：`relations.py`（`unified_library` / `topic_clusters`）与 `releases.py`（`qa` / `list_entries`）接入 SQL 分页、专题缓存与统一检索内核，消除 50 条盲区与全库 Python 分页；`backup.py` 新增 **`v3` 流式分卷归档（`SHARDED_FORMAT`）**，用 `.backup-holds/` 文件锁屏障隔离并发 GC 删除，恢复校验改用 SQLite 临时磁盘表替代全量内存 `set`，同时向后兼容 `v1`/`v2` 归档。

### 4.6 声明式 Skills 注册表、4 场景模型路由与知识源目录

- **声明式 Skills（`mica/skills/`）**：`reader/`（技术/学术/财报伴读与 `references/chat_system.md`）、`studio/`（8 种写作体裁）、`ppt/`（`default_deck`）共 14 个内置 `.md` 文件按 `mtime_ns` 热加载，支持 `.data/skills` 局部覆盖自动回退内置引用与预设；`api/skills.py` 仅提供只读 `GET`，MCP 通过 `list_skills` / `get_skill` 暴露，纳入 `backup.py` 与双端打包。
- **4 场景模型路由与预算**：`SettingsStore` 收敛为 `screening`、`reading`（输入 128K / 单篇 80K 字符 / 超时 240s）、`writing`（输入 128K / 单篇 40K 字符）、`sleep`（重试 1 / 输入 32K / 输出 4K，承接睡梦巩固、睡梦调优与 AI 寻源）。支持主备故障切换与 `local_only` 私有边界硬拦截；每日费用上限默认 `¥1`，次数上限 `500`（纯读 TOML）。
- **知识源目录（`packs/catalog.d`）**：双层 TOML 热重载（内置层 + `.data/catalog.d` 用户层），Scopus/WoS/IEEE 授权数据库凭证走本机密钥库。

### 4.7 IM 通道、送达与独立审计

- **IM 通道（`channels/`）**：平台无关插件契约 + `channels/commands.py` 声明式指令注册表（含 `/skill` 桥接）+ 飞书（主力工作台）、个人微信（前置采集口）及钉钉/企微插件目录 + `enable_builtin_llm` 0-Token 门控 + `im:mobile_submit` 三轨分流 + 飞书公开 PDF 直传 + 远程运维（专题见 `mica_mobile_design.md`）。
- **独立审计与活文档守卫**：AI 审计与本地结构阻断隔离；定稿生成不可变 `studio_releases` 与 `output_claim_refs`；知识页变更或撤权触发 `detect_impact_from_delta`。

## 5. 模块串联关系与前端信息架构

### 5.1 10 个常驻后台调度器（`main.py`）

应用 `lifespan` 按依赖顺序初始化全部服务、注册 `EventBus` 钩子并启动 10 个后台循环：
1. **主动采集**（`discovery.collect_due`）
2. **AI筛选与提炼**（`discovery.screen_due`，挂专属 `screen_wake` 事件先 `clear()` 后 `tick()`）
3. **每日睡梦**（`discovery.sleep_due`，顺序串联 `sleep_review` → `sleep_tuning` → `recommend_due`）
4. **跨源聚簇与合成每日简报**（`briefing.build_due`）
5. **网页封面**（`reading_sources.backfill_web_covers`）
6. **整理本机资料**（`materials.process_pending`）
7. **检索索引维护**（`search.coordinator.drain_relation_queue`）
8. **刷新问题追踪**（`questions.refresh_due`）
9. **处理送达队列**（`delivery.process_outbox`）
10. **手机主动推送**（`channel_hub.run_push_tick`）

### 5.2 前端信息架构

前端为 React 19 + hash 路由单页应用，完成零配置与闭环体验定型：
- **今日与发现（`TodayView` / `DiscoverView` / `DiscoveryFocus`）**：默认未评价置顶、评价乐观高亮与跨页同步；空状态卡复用展示首采与筛选进度；「专题深挖」支持 `Pin`/`PinOff` 重点追踪与 `DigKeywordsModal` 补充关键字，「问题追踪」卡片直接发起「定向深挖」并可从已暂存证据一键跳转「阅读正文」。
- **统一阅读器、智库与工坊**：无边框沉浸式阅读器与 PDF 截断/扫描状态显式提示；智库专栏区分「精选文章」「手机投喂」等资产类型；创作工坊采用侧轨工作台。
- **精简设置页（5 组 + 折叠高级）**：
  1. **模型与费用**（模型池、默认 `¥1` 费用护栏、未定价弱提示、用量、联网搜索）
  2. **知识源与更新**（知识源与 AI 寻源开关、配置包、早晚双档自动定时、每日睡梦）
  3. **推送与手机**（IM 通道、主动推送、远程运维）
  4. **偏好与创作**（通用与显示、创作台、领域关注词）
  5. **数据与关于**（存储与备份、版本更新、`runtime.toml` 运行参数诊断面板）
  6. **高级（默认折叠）**（4 场景模型路由、MCP、自治模式）
  - 原「后台任务（`WorkerSettings.tsx`）」整页移除。

## 6. 数据模型与安全隐私

### 6.1 双库加对象存储模型

- **主库 `runtime.sqlite`（106 张表，WAL + `synchronous=FULL`）**：工作区唯一事实源，承载 `items`/`item_revisions`/`library_curation`、`reading_reports`、`knowledge_pages`/`knowledge_revisions`/`knowledge_claims`、`feed_sources`/`feed_candidates`/`discovery_screenings`/`daily_briefings`、`taste_models`/`sleep_review_*`/`sleep_tuning_*`、`domain_branches`/`knowledge_questions`/`deep_intel_findings`、`outputs`/`studio_*`、`im_*`/`mobile_inbox_items`、`search_changelog`、`workspace_meta`（`workspace_epoch`）与 `workspace_settings`。
- **内容寻址对象库 `objects/sha256/<2hex>/<62hex>`**：存放不可变原始文件、抽取正文与独立 PDF 结构 JSON。
- **派生索引库 `search_index.db`**：可随时删除重建，存放 `indexed_docs`、`doc_fts`、`chunks`、`chunk_fts`、`doc_domains`、`doc_concepts`、`doc_relations`、`topic_cluster_cache` 及预留的 `doc_vectors`/`chunk_vectors`。

### 6.2 安全与隐私红线

保持回环监听、Host/Origin 守卫、`ingest/http_client.py` 唯一外部网关与 SSRF 拦截、P01 私有边界模型硬拦截、MCP 全 8 原语强制 `public_source` 过滤、密钥隔离不进数据库明文、使用记录仅存本地；睡梦调优与定向深挖严格剔除本地 `reason` 与私有正文；`api/skills.py` 严格只读 405 防写盘，Skills 引用读取防御路径穿越与符号链接逃逸。

## 7. 实现现状与已知边界（2026-12-14 / `f3b1c74` 复核）

| 级别 | 事项 | 现状 | 下一步目标 |
| --- | --- | --- | --- |
| 已收口 | v5.0 模块化与 8 条 AST 架构守卫 | 五层单向依赖、L0–L2 新建子系统、SSOT 收口全部落地，全量 642 业务测试通过 | 保持 |
| 已收口 | 零配置与分层配置中心 | 59 键 `defaults.toml` + `runtime.toml` 热生效、5 组设置页、4 场景路由、¥1 费用护栏、两段异步接力全部落地；v0.1.10 存量库升级仿真实测通过 | 保持 |
| 已收口 | 定向深挖与问题追踪闭环 | SQL 500 修复、基线感知增量、领域路由、正交/放宽查询、补充关键字、双语覆盖率匹配、同页闭环落地，移除 `WatchTargetStore` | 保持 |
| 已收口 | 10W 级存储检索 P0 & P1-9 代码加固 | 不可变修订与双轴信任、并发双通道召回、结构化 PDF、`retrieval_evidence.py`、`search_changelog` v4 触发器、SQL 分页、v3 分卷备份与 GC 屏障全部合入 | 构造真实 10W 篇数据集执行端到端压测与人工标注集验收 |
| P1 待修 | `deep_intel.py:753` `keep_finding()` 幂等保护 | 重复点击「暂存」可能重复下载 PDF 并二次入库覆盖 `kept_item_id` | 入口校验 `status == 'kept'` 与现存 `kept_item_id` 直接返回 |
| P1 待修 | `search_changelog` 定期裁剪 | `search/pipeline.py` 只消费不删除，长期运行表体持续增长 | 在 `ensure_indexed()` 推进 `last_synced_seq` 后按安全水位定期清理旧日志 |
| P1 待修 | `discovery.py:584` `manual_round_limit` 上限与版本号同步 | 手动采集仍硬截断至 100（与 TOML 500 冲突）；`__version__` 仍为 `0.1.10` | 放开硬截断与 `SCHEMA` 对齐；打新 Tag 前同步更新版本号 |
| 中 | 推荐净增益 10/18 门禁与送达/IM 双管道统一 | 简报单来源硬上限 3 未区分聚合入口；`delivery.py` 与 `channels/` 仍为两套投递管道 | 区分聚合入口上限跑通真模型 A/B/C 门禁；统一持久投递队列 |
| P2 规划 | 可选多语言向量通道 | `search_index.db` 已预留 `doc_vectors`/`chunk_vectors` 与 RRF 融合，默认 `vector="none"`（纯词法 0 模型） | 1W 篇以上同义/跨语种语义召回需求明确时，接入轻量本地/API Embedding 插件挂入 `vector` 槽位 |

## 附录 术语表

- **分层配置中心（`runtime_config`）**：界面设置存 SQLite、59 个底层运行参数存 `defaults.toml` 并由 `<数据目录>/runtime.toml` 按 `mtime_ns` 局部覆写热生效的双层配置架构。
- **两段异步接力（`feed_candidates` 水位线 + `screen_wake`）**：采集与筛选对外合并为一条自动更新流水线，对内通过待筛最大 `seen_at` 水位线与专属 `asyncio.Event` 实现零竞态接力。
- **专题深挖（`deep_intel`）与问题追踪（`questions`）**：前者对照分支基线页与核心断言按需外搜真增量证据；后者在本地智库 0-Token 增量巡检待解问题，命中后推送「问题回响」。
- **睡梦巩固（`sleep_review`）与睡梦调优（`sleep_tuning`）**：夜间正交双层学习架构——前者管正向兴趣软权重与补搜，后者管去噪与源头提纯（领域排除词增量、检索源 Query 重写、低价值源屏蔽）。
- **声明式 Skills（`mica/skills/`）**：`reader`/`studio`/`ppt` 三域内置提示词模板热加载注册表，支持本地目录局部覆盖且只读暴露。
- **双轴信任模型**：将资料来源属性（`origin`）与核验状态（`verification_state` / `trust_tier`）分离，确保未核验导入不冒充人工核验参与检索排序加权。
