# 脉格（Mica）设计文档

> **让知识主动到来，让知识创造价值。**
>
> 脉格（Mica）—— 装在你电脑上的个人 AI 智库（取“理知识之**脉**，格证据之**格**”之意，亦如云母层理分明、通透可鉴）：单机运行，零 Docker，SQLite 加内容寻址对象库。它围绕用户确认的方向持续追踪信源，把高价值变化筛出来、讲清楚、送到手边；再让读过的每一条知识带着原文行号进入问答、写作和 IDE，并在新证据动摇旧结论时指出受影响的成果。

| 文档属性 | 内容 |
| --- | --- |
| 产品版本 | v0.1.9，版本号的唯一来源是 `backend/mica/__init__.py` 的 `__version__` |
| 审查基线 | 2026-12-11，基线 `9c40f32` 及 v0.1.9 统一阅读器、封面后台补抓、通用与显示设置、手机投喂归类与未评价默认置顶补丁 |
| 规模 | 后端 `backend/mica` 106 个 Python 文件约 6.0 万行（含 42 个测试文件共 148 文件约 7.9 万行）；前端 `frontend/src` 95 个文件约 5.3 万行；数据库 111 张表（含 `mobile_inbox_items`）；API 路由模块 15 个（另含 `channels/api.py` 与 `main.py`） |
| 证据口径 | 未加标注的描述均来自源码与调用链核对。标「目标」的是设计意图，尚未落地。第 8 章集中列出实现与设计的差距 |
| 相关文档 | `README.md` · `mica_taste_sleep_design.md`（认知画像与睡梦专题） · `mica_mobile_design.md`（IM 通道与远程运维专题） |

**章节**：[1 核心理念](#1-核心理念) · [2 核心价值](#2-核心价值) · [3 总体架构](#3-总体架构) · [4 核心技术](#4-核心技术) · [5 模块串联关系](#5-模块串联关系) · [6 数据模型](#6-数据模型) · [7 安全与隐私](#7-安全与隐私) · [8 实现现状与已知边界](#8-实现现状与已知边界) · [9 演进约束与验收](#9-演进约束与验收) · [附录](#附录-a-术语表)

## 1. 核心理念

### 1.1 为谁解决什么

Mica 服务「事实错误代价高、需要结合自身约束做专业判断或深度表达」的专业人士：研发工程师、架构师、独立研究者、知识创作者。它不服务泛资讯消费，也不做通用聊天。

它解决两个首尾相接的问题：

- **在还有决策窗口时知道发生了什么。** 用户给出关注领域、掌握深度和待解问题。Mica 按节奏采集、筛选，把报道同一变化的多篇材料聚成一条，说清发生了什么、为什么与你有关、证据看到哪一步。
- **在做判断、写方案、维护既有成果时拿到可复核的依据。** 读过的内容不是存进收藏夹就结束，而是带着原文行号成为知识页，被问答、写作和 IDE 引用。新证据动摇旧结论时，Mica 指出哪些成果受影响。

Mica 不替用户下判断。它承诺持续获得值得了解、能够使用、可以信任的专业知识；不承诺全网覆盖、全自动专家判断或零幻觉。

### 1.2 两句主张是同一个闭环

```mermaid
flowchart TB
    subgraph IN["输入"]
        P["人物画像<br/>职业 · 领域 · 深度 · 任务"]
        D["发现方向<br/>匹配词 · 校准样本 · 公开检索词"]
        Q["问题探针<br/>待解问题"]
        LOCAL["本机资料<br/>local_only"]
    end
    subgraph ENG["Engine · 让知识主动到来"]
        EXT["公开信源<br/>RSS · 网页 · arXiv · OpenAlex · PubMed · Releases · 搜索"] --> C["采集 Collect"] --> S["筛选 Screen<br/>规则闸门 → 模型提炼"] --> B["聚簇排序 Briefing<br/>五因子 · T0 至 T3"]
    end
    P --> C
    D --> S
    Q --> B
    B --> T["今日 / 发现"]
    T --> R["精读伴读<br/>原文对照 · 段落定位 · 证据核验"]
    R --> K["收入智库<br/>公开或本机资料，摘录加行号锚定"]
    LOCAL --> K
    K --> V["知识页修订<br/>证据门禁"]

    subgraph STU["Studio · 让知识创造价值"]
        V --> W["有据问答 · MCP · 创作工坊"]
        W --> O["定稿 · 审计 · 发布"]
    end
    V -->|"知识发布事件"| I["活文档影响提醒"]
    O -.->|"定稿引用关系"| I
    T --> L["使用账本<br/>评价 · 收藏 · 引用 · 读取"]
    R --> L
    W --> L
    L --> TM["认知画像<br/>30 天全量重放 · 版本化"]
    L --> Z["每日睡梦巩固<br/>跨文章软规则 · 夜间补搜"]
    Z --> TM
    Z --> TU["睡梦调优引擎<br/>排除词增量 · Query 重写 · 低价值源屏蔽"]
    TU -->|"用户显式勾选并确认"| S
    TU -->|"用户显式勾选并确认"| C
    TM -->|"深度 · 偏好 · 软规则"| S
    TM -->|"排序与探索配额"| B
    Z -->|"补搜 · 寻源缺口"| C
    T --> PU["分级送达 · 飞书 / 微信"]
    I --> PU
```

前半环由 **Engine** 支柱兑现「让知识主动到来」：输入 → 采集 → 筛选 → 聚簇排序 → 送达 → 阅读。后半环由 **Studio** 支柱兑现「让知识创造价值」：使用 → 产出 → 活文档守卫。

连接两半的是**使用账本**，它是系统里唯一的反馈总线。被实际使用的知识通过**认知画像**与**每日睡梦巩固**演进正向偏好与软规则，再通过**睡梦调优**将去噪与源头提纯落到显式配置（领域 L1 排除词增量、检索源 Query、低价值源启停），经用户确认后反哺下一轮采集与筛选。顶部导航「今日 → 发现 → 智库 → 工坊」就是这条闭环的顺序。

### 1.3 推演公式

**智库推演价值 = 持续核验的外部一手证据 × 用户本地一手资料与私有约束上下文**

写成乘法有两层意思。只有外部证据，得到的是人人都能搜到的资讯；只有本地约束，是闭门造车；相乘才是「结合我的环境该怎么判断」。它同时划出了隐私边界：乘号右侧永远不出本机，见第 7 章。

### 1.4 十条设计公理及其落点

| 公理 | 含义 | 在代码里的落点 |
| --- | --- | --- |
| 领域无关 | 内核不绑定任何学科，领域只是配置 | 内置知识源目录是数据层 TOML（8 大类、38 领域、214 源）；人物画像的 `domains` 与发现方向由用户给定 |
| 配置化 | 来源、术语、查询、质量偏好、调度都是可版本化的配置 | `workspace_settings` 承载模型池、发现策略、领域策略（含增量排除词覆盖）、后台参数等配置，带修订号做并发检查 |
| 主动获取 | 订阅增量、主动搜索、探针盯防，而不是只响应提问 | 9 个常驻调度器；问题探针；睡梦补搜与睡梦调优 |
| 少而精 | 以相对已有知识的有效增量为目标，控制重复、低质和注意力成本 | 两级筛选漏斗 → 跨源聚簇 → 每日 6 条头条加探索位 → T0 每日上限；睡梦调优将高频垃圾前移到 L1 |
| 持续建设 | 新证据更新既有知识，策略随反馈演进，重大修改可回滚 | 认知画像按版本保存；睡梦调优所有显式配置变更走单事务原子提交并支持一键差量撤销 |
| 开放消费 | 数据属于用户，不强制用 Mica 界面 | 只读 MCP 六个原语（强制 `public_source` 过滤）、Markdown 导出、配置包、外部知识库只读接入 |
| 单机奥卡姆剃刀 | 无 GPU、少依赖、无模型可降级 | SQLite WAL 加 CAS 对象库；规则闸门与调优本地底座 0 Token；综述、睡梦巩固与睡梦调优均有本地回退 |
| 独立内核 | 自有知识库是唯一发布权威，外围只读 | `KnowledgeStore.publish` 是知识页的唯一入口；外部连接器只读；导出单向 |
| 送达即服务 | 知识在恰当时间到达用户已在用的渠道才算完成获取 | T0 至 T3 分级、安静时段、每日上限、飞书与微信通道 |
| 以使用定义价值 | 价值由被阅读、引用、用于决策与产出的程度衡量 | 使用账本动作权重；每周被使用的有效知识；活文档影响提醒 |

### 1.5 三条产品信条

| 信条 | 反对的做法 | 实现 |
| --- | --- | --- |
| 已知 ≠ 不感兴趣 | 黑盒推荐把「跳过入门科普」当成「对这个领域没兴趣」，把整个硬核领域一并降权 | 「已知」仅记录已知去重与熟悉度惩罚，不降专题亲和度；「太浅」仅抬高深度水位 `+0.5`（不扣形态负权）；「没兴趣」已取消自动概念硬抑制，改为 `_keyword_feedback` 温和降权与显式调优确认 |
| 没有原文行号的 AI 总结只是新垃圾 | 收藏即吃灰，AI 结论无法核证 | 精读流式 Markdown 落库前经 `_verify_markdown_evidence` 严校段落、引文与数值并防降级覆写；收入智库时定位摘录起止行号，引用可点回原件 |
| 私有文档不该为云端模型打工 | 把本机资料喂给公网模型换取便利 | `local_only` 材料只能路由到标记为私有执行边界的模型，否则返回 403「P01 隐私拦截」；睡梦调优出站报文严格剥离本地 `reason` 备注 |

第一条的权重写在 `_VERDICT_WEIGHTS`（`backend/mica/knowledge/taste.py`，投影版本 `TASTE_PROJECTION_VERSION = 6`）：`high_value` 概念 `+1.5` / 形态 `+1.0` / 亲和度 `+0.04`；`useful` 概念 `+0.6` / 形态 `+0.4` / 亲和度 `+0.02`；`too_shallow` 深度 `+0.5`（概念与形态负权均为 `0`）；`known` 不进 `_VERDICT_WEIGHTS` 概念正权，独立记录熟悉度惩罚；`irrelevant` 概念负权已归零、形态负权 `-0.6`、连续负票降亲和度 `-0.03`。

### 1.6 AI 提出策略，确定性程序执行

Mica 对模型的使用有明确分工。模型只做需要理解、比较和推理的部分：判断一条候选值不值得看、提炼核心论点、伴读追问、复盘一天的反馈、起草调优建议和审计文稿。其余全部由确定性代码完成：规则闸门、硬门槛、预算扣减与发送前预留、租约、证据校验、0 误杀回放、检索词编解码、排序、路由和送达。

由此得到四条约束：

1. **模型输出是待校验的提议。** 筛选、睡梦巩固、睡梦调优、审计的输出都按固定结构解析，过不了硬门槛就不生效。睡梦巩固的软规则必须由同范围 ≥2 篇独立正评单条核验引文支撑；睡梦调优的排除词必须经正式 L1 口径做到 `false_kills == 0`。
2. **每个模型任务有边界。** 输入输出上限、每日请求上限、超时和停止条件都写在代码里；睡梦调优另设独立每晚预算账本（默认 12 次请求 / 32,000 Token）并在每次实际外发前经 `before_send` 原子校权与预留。
3. **AI 不能越过用户。** 模型不得修改安全规则、覆盖锁定条款或自行扩大检索授权。公开检索词、正式换词、排除词增删、低价值源屏蔽与对外发布均须用户显式勾选确认（默认不自动勾选）。
4. **无模型可用时降级而不停摆。** 规则闸门、本地重算、调优本地底座与规则文本综述保证基础链路可运行。

### 1.7 自治分级

| 级别 | 行为 | 现状 |
| --- | --- | --- |
| 默认自动 | 规则筛选、聚簇排序、简报生成、探针刷新、送达队列处理 | 后台调度器每 60 秒一拍 |
| 一次授权后自动 | 定时采集（默认未设时间）；模型筛选（无模型不开启，有模型须显式勾选）；每日睡梦（默认 00:30，仅本地重算）；AI 寻源（默认关）；手机推送 | 均有开关、时间与预算 |
| 逐项授权 | 探针的公开检索词须确认后才参与匹配与外发；睡梦送模 `sleep.use_model` 默认关闭（睡梦巩固与睡梦调优均强制校验）；睡梦调优所有建议默认不勾选、由用户按区显式勾选应用 | 未授权项留在本机 |
| 准入门槛 | AI 撰稿首次定稿须审计通过；推送到公众号须显式确认公开；手机远程运维的高危动作须 60 秒内输入 4 位验证码 | 代码硬拦截 |
| 可撤回 | 评价可撤销（tombstone 防复活），画像可回滚到任意历史版本，睡梦调优支持一键差量撤销（不覆盖中间手改），知识页可撤回，探针可重开 | 均产生新版本或差量回退，不破坏历史 |

## 2. 核心价值

### 2.1 四重内耗与对应价值

| 用户的日常 | 用 Mica 之后 | 由什么兑现 |
| --- | --- | --- |
| 订了几十个订阅与论文流，每天几百条未读，绝大多数是水文和小补丁 | 后台滤除噪音，每天只看少数真正改写认知的一手变化；高频噪声经睡梦调优前移到 L1 0-Token 拦截 | 两级筛选漏斗、跨源聚簇、每日头条上限、睡梦调优（排除词 + Query 重写 + 低价值源屏蔽） |
| 跳过几篇入门科普，推荐算法以为不感兴趣，整个硬核领域被降权 | 「已知」「太浅」只抬高深度门槛，方向热度不变 | 五态互斥反馈、30 天全量重放与认知画像 |
| 好文章存进笔记软件就再没打开，写方案时满世界重搜出处 | 一键入库并锚定行号，问答与写作的每句判断都能点回原文 | 来源版本、带核验门禁的精读报告、知识页修订、证据门禁 |
| 通用 AI 记不住研究语境，本机私有资料也不敢喂给云端 | 单机闭环，私有资料物理不出本机，MCP 直连 IDE | P01 隐私边界、模型池私有边界标记、强制公开过滤的只读 MCP |

### 2.2 四大核心能力

**白盒认知画像、睡梦巩固与睡梦调优。** 画像是可读、可改、可回滚的版本化配置；夜间「睡梦巩固」跨文章归纳正向软规则与补搜线索，「睡梦调优」聚焦去噪与源头提纯（领域排除词增量、检索源 Query 重写、低价值源屏蔽），由用户在双 Tab 抽屉中显式勾选、分区独立应用并支持一键差量撤销。

**砍掉噪音，冲突与缺口主动上门。** 报道同一变化的多篇材料聚成一张信号卡，写明五因子打分依据和「为什么推给你」。智库答不出的问题可以挂成探针持续盯防；新信号与智库已有结论边界冲突时直接标出。问答和 MCP 的未命中也记为知识缺口。

**双模伴读与行号锚定。** 复杂论文可以先看核心论点和实验条件再决定是否精读。内置流式伴读保存前自动核验段落 `[pN]`、引文与数值并防降级覆写，也可在 Chrome 侧栏用 Gemini 读完导回。收入智库时自动定位摘录行号，后续问答和写作里的引用都能点回原件。

**让知识变成产出。** 从高分信号、知识页或本机资料起草，经审计、定稿、多平台发布；文章定稿后由活文档守卫盯着它的前提。只读 MCP 让 IDE 里的 Agent 消费同一份经过核验的知识。

### 2.3 三类长期资产

| 资产 | 内容 | 落在哪里 |
| --- | --- | --- |
| 个人知识资产 | 原始资料、精读报告、知识页修订、证据、笔记、问题探针 | `items`、`reading_reports`、`knowledge_pages`、`knowledge_revisions`、`knowledge_claims`、`user_notes`、`knowledge_questions` |
| 知识获取能力资产 | 人物画像、发现方向、知识源网络、检索词、认知画像、调优批次、信源健康 | `profile_configs`、`feed_sources`、`taste_models`、`sleep_review_queries`、`sleep_tuning_batches`、采集批次与归因表 |
| 知识产出与作品资产 | 文稿修订、审计记录、不可变定稿、渠道变体、配图、论点与证据引用关系、使用谱系 | `outputs`、`output_revisions`、`studio_audits`、`studio_releases`、`channel_variants`、`figure_groups`、`output_claim_refs`、`usage_events` |

### 2.4 价值如何度量

北极星指标是**每周被使用的有效知识**（`weekly_uvk`）：近 7 天发布的、处于稳定期且有效的知识修订中，30 天内累计使用权重不低于 0.5 的条数。实现见 `backend/mica/knowledge/usage.py`。

使用权重按动作的真实含义分档，而不是按点击：

| 权重 | 动作 |
| --- | --- |
| 1.0 | 被定稿引用 `cited_in_output`、人工核证 `verify_l3` |
| 0.8 至 0.9 | 收藏入库、深度情报采纳、公众号推送、高价值评价 |
| 0.5 至 0.6 | 被问答回答引用、选题采纳、MCP 取用详情、有用评价 |
| 0.2 至 0.4 | 保存、伴读追问、打开详情、打开原文、探针关闭 |
| 0 | 已知、伴读完成 |
| −0.3 至 −0.8 | 没兴趣、无价值、撤回、探针被否、选题被弃 |

防失真规则：同一目标同一动作在窗口内只计一次，仅靠「打开详情」凑不够 0.5；基线期产物不计入；抓取量、摘要量、推送量、文章数不作为成功指标。所有使用记录只存本地。

### 2.5 工程价值

| 价值 | 实现 |
| --- | --- |
| 单机零重型依赖 | 一个 Python 进程加 SQLite，无 Docker、Redis、外部向量库和 GPU 要求 |
| 私有资料物理隔离 | 默认只监听回环地址；`local_only` 材料与公网模型之间有硬拦截；密钥不进数据库明文与接口回显；MCP 全原语强制 `public_source` 过滤 |
| 成本透明且可封顶 | 规则闸门先在 0 Token 下砍掉噪音；模型、搜索、抓取各有每日硬上限；睡梦调优另设每晚独立预算账本并发送前原子预留；Token 用量按应用分别统计并折算费用 |
| 不配模型也能用 | 采集、规则筛选、词法检索、导入、阅读、调优本地底座、导出都不依赖模型 |
| 可观测 | 结构化运行日志记录每次采集、筛选、模型调用的输入规模、耗时、结果与故障切换 |

## 3. 总体架构

### 3.1 逻辑分层

```mermaid
flowchart TB
    subgraph CH["接入"]
        WEB["React 工作区<br/>hash 路由单页应用"]
        IM["IM 通道<br/>飞书 · 微信"]
        IDE["IDE 与 Agent<br/>MCP stdio · HTTP"]
        DCH["送达渠道<br/>Webhook · SMTP · 私有 RSS · Markdown"]
    end
    subgraph API["API 层 · /api/v1"]
        RA["16 个 api 路由模块<br/>访问守卫 · 引导闸门 · 参数校验"]
    end
    subgraph ENG["发现引擎 Engine"]
        SRC["SourceStore"]
        DIS["DiscoveryService"]
        SLP["SleepReview"]
        TUN["SleepTuningService + query_codec"]
        BRF["BriefingService"]
        QST["QuestionStore"]
    end
    subgraph LRN["学习环"]
        USG["UsageStore"]
        TST["TasteModelService"]
        PRF["ProfileStore"]
    end
    subgraph LIB["智库"]
        RDS["ReadingSources 与 ReadingReports"]
        KNW["KnowledgeStore 与 VerificationGate"]
        CHT["ResearchChatService"]
    end
    subgraph STU["创作与送达"]
        STD["StudioStore"]
        DLV["DeliveryStore 与 InboxService"]
    end
    subgraph BASE["基座"]
        WSP["WorkspaceStore<br/>SQLite WAL 加 CAS 对象库"]
        SET["SettingsStore<br/>模型池 · 预算 · 策略"]
        SCH["调度器"]
        LOG["runlog"]
    end
    WEB --> RA
    IM --> RA
    IDE --> RA
    RA --> ENG
    RA --> LRN
    RA --> LIB
    RA --> STU
    ENG --> LRN
    LRN --> ENG
    ENG --> LIB
    LIB --> STU
    STU --> DCH
    SCH --> ENG
    ENG --> BASE
    LRN --> BASE
    LIB --> BASE
    STU --> BASE
```

### 3.2 目录与职责

| 层 | 目录 | 职责 | 规模（2026-12-09 实测） |
| --- | --- | --- | --- |
| 前端 | `frontend/src/workspace` | 工作区页面、统一阅读器、侧轨工坊、指标封面、字号缩放、睡梦调优面板 | 89 个文件，约 5.1 万行 |
| 前端 | `frontend/src/channels` | IM 通道、推送策略、远程运维设置页 | 4 个文件，约 1,300 行 |
| 入口 | `backend/mica/main.py` | 应用装配、请求管线、调度器、路由挂载 | 约 440 行 |
| API | `backend/mica/api/*.py` | 15 个核心业务路由模块（含 `api/sleep_tuning.py`），另含 `channels/api.py` | 约 7,200 行 |
| 领域服务 | `backend/mica/knowledge/` | 发现、画像、睡梦巩固、睡梦调优、编解码、封面抓取补抓、精读、知识、问答、创作、送达、存储 | 60 个文件，约 4.3 万行 |
| 通道 | `backend/mica/channels/` | IM 通道契约、引擎、虚拟采集源分流（`ingest.py`）、飞书与微信插件 | 20 个文件，约 6,200 行 |
| 适配出口 | `mcp_server.py`、`backup.py`、`gc.py`、`migrate_legacy.py` | stdio MCP 服务、备份恢复、垃圾回收、旧版迁移 | 4 个文件 |
| 构建发版 | `build.sh`、`publish.sh`、`release_bump.sh`、`release_sync.sh`、`publish_public.sh` | 构建安装包、同步版本、发布快照与发行版 | 仓库根目录 |

### 3.3 运行时装配

应用是一个 Starlette 实例，由 `create_app()`（`backend/mica/main.py`）创建。数据根取 `MICA_DATA_DIR`（默认 `.data`），前端目录取 `MICA_FRONTEND_DIR`（默认 `frontend/build`）。

`lifespan` 按依赖顺序逐个打开服务（含 `SleepTuningService`，注入 `profiles.update_direction_query`、`taste.screening_context` 与 `on_applied` 回调以在调优落库后局部刷新简报）。随后注册跨模块钩子、挂载 `app.state`、启动通道中心与九个后台调度器。关闭时依次停通道、取消调度器。

每个请求经过三层管线（`LocalWorkspaceAccess`）：回环 Host/来源与同源守卫 → 引导闸门（未激活画像返回 409 `onboarding_required`） → 响应缓存与安全头策略。

### 3.4 技术栈

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 后端 | Python 3.12、Starlette、uvicorn、httpx | 无 ORM、无框架级依赖注入；每个服务是普通类，靠构造参数注入 |
| 存储 | SQLite（WAL、外键开启、`synchronous=FULL`）加文件对象库 | 每次操作新建连接，写事务用 `BEGIN IMMEDIATE`；全文检索用 FTS5 |
| 前端 | React 19、TypeScript 5.7、Vite 6、KaTeX、lucide-react | 无状态库、无路由库；hash 路由加 `useState` |
| 模型 | OpenAI、Anthropic、Ollama 兼容协议 | 5 个应用槽位绑定模型池，支持云端与本机模型混用 |
| 外部协议 | MCP（stdio 与 HTTP JSON-RPC）、飞书长连接、微信长轮询、微信公众号草稿接口、NotebookLM CLI | 均为可插拔适配 |
| 交付 | Cython 编译后端、NSIS 安装器、deb、内嵌 Python 运行时 | 前端与脚本以 MIT 开放，后端以原生二进制分发 |

## 4. 核心技术

### 4.1 两级筛选漏斗

候选先过零 Token 的规则闸门（`intelligence.py`），再由模型做结构化提炼，最后由代码硬门槛裁决。

规则闸门按顺序检查：
1. 已确认方向的校准样本投票判为方向无关；
2. 版本发布噪音（CI、分支标签、预发布、小补丁）；
3. 领域排除词（`domain_policy.py` 按「全局默认 + `exclude_keywords_add` − `exclude_keywords_remove`」动态合并，应用领域新增词后不冻结全局词表继承，按标题 + 400 字摘要口径匹配，不提前拦截归属未定文章）；
4. 通用商业与非正文噪音正则（已取消自动概念硬抑制，改为 `_keyword_feedback` 温和降权）；
5. 正向专题门禁（仅对宽泛综合源生效）。

模型提炼输入 `index`、`title`、`excerpt`（截断到 4000 字符）和 `domain`，命中已确认方向时附带方向深度底线与睡梦软规则提示（`direction_guidance`）。输出 22 字段 JSON，过数字与引文逐字校验及硬门槛后写入 `discovery_screenings`（带 `material_revision` 与 `taste_revision`）。

### 4.2 跨源聚簇与五因子可解释排序

`BriefingService.build_due` 从 72 小时窗口内的入选候选构建信号簇，按五因子（质量、品味、智库、锚定、时效/来源信任）加睡梦校准与睡梦证据加分（命中同确认/软绑定方向主源核验引文固定 `+0.35`，总分封顶 `9.9`）打分。总分 ≥ 8.6 且命中探针或冲突为 T0，≥ 6.4 为 T1，≥ 4.8 为 T2，其余 T3。头条池用 MMR 贪心选 6 条（单来源默认上限 3），另按探索配额（0/10%/20%/30%）保留跨界探索位。

### 4.3 白盒认知画像

`TasteModelService`（`taste.py`，投影版本 `6`）将偏好保存为版本化 JSON 载荷（`taste_models`）：专题 `topics`（至多 32 个，方向基线 `0.55`）、概念权重 `concept_weights`（至多 80 个，30 天半衰期衰减）、信息形态权重、筛选条款 `editorial_rules`、睡梦软规则（30 天有效期，经反事实回放门禁检验）、追踪锚点、探索配额与来源域名信号。

日间评价、改评与撤销统一触发 **30 天公开账本全量重放**（不再在快照上逆向倒扣），显式撤销作为 tombstone 防止早先 `behavior:reading_kept` 复活。支持查看历史、行内编辑、锁定、遗忘与整版回滚。专题展开见 `mica_taste_sleep_design.md`。

### 4.4 每日睡梦巩固与睡梦调优

夜间演进拆分为职责 100% 正交的两层（专题展开见 `mica_taste_sleep_design.md`）：

- **睡梦巩固（`sleep_review.py`）专管“正向想看什么”**：按工作区时区默认 `00:30` 运行，使用左闭右开 `[start, end)` 半开窗口与 `< cutoff` 严格上界，支持 20 分钟租约、4 次运行尝试与单条 5 次指数退避。收集多条核验引文顺序无关装组，走 `SettingsStore.invoke_bounded_review`（`app="sleep"`），模型仅从候选规则中选至多 2 条软规则（零越权），严格校验 `(metric, value, qualifier, baseline)` 逐组定量口径绑定，同事务提交画像版本、游标与补搜计划，并将方向缺口与有效补搜线索通过 `source_focus` 接入 `recommend_due`。
- **睡梦调优（`sleep_tuning.py` + `query_codec.py`）专管“去噪与源头提纯”**：在 `sleep_review` 完成后以外层 `try/except` 独立运行（`sleep_review.py` 0 行改动），基于 7/14 天窗口证据产出 3 类最高 ROI 显式配置建议：
  1. **画像领域排除词增量**：经正式 L1 口径 0 误杀回放，写入 `exclude_keywords_add`/`remove` 不冻结全局继承；保护样本不足标「未验证」。
  2. **检索源 Query 重写**：`query_codec.py` 覆盖 Tavily / arXiv / OpenAlex / PubMed / 付费学术源的保参编解码、语法与锚点门禁；支持 `POST /api/v1/sleep/tuning/trial` 独立只读试采检测语义降级与跨方向损伤；画像派生源按 `direction_id` 精确同步，找不到方向时同事务回滚 `feed_sources.url`。
  3. **低价值源建议屏蔽**：本地硬指标识别，含独家好文时降级为只读 `reduce_frequency`（前后端双重拒绝作为停源执行），锁定源仅提醒不关停。
  - 严格遵守 `discovery.sleep.use_model` 开关，消费 `invoke_bounded_review` 真实 `reply`/`validated` 协议与 `app_configs.sleep` 上限，剥离所有本地 `reason` 备注，通过 `before_send` 原子预留独立 `sleep_tuning_budget`（默认 12 次/32,000 Token），持久化 `draft_generation` 防重启旧覆盖，单事务原子提交配置变更与 `sleep_tuning_batches` 差量撤销快照，并支持 14 天 `tune:*` 冷却。

### 4.5 证据链：从来源版本到可点击的行号

证据链分四层加发布门禁：
1. **来源版本**（`reading_sources.py`）：原文正文写 CAS 对象库（上限 2 MiB），记录 `coverage`（`full_text` | `excerpt`）。
2. **技术精读报告**（`reading_reports.py`）：流式 Markdown 路径保存前执行 `_verify_markdown_evidence`（每节独立抽取引文，校验 `[pN]` 段落存在性、`>` 引文逐字一致与规范化数值 `_norm_nums` 一致性，产出 `evidence_status: verified | unverified`；若旧报告已含已核验证据而重生成丢失，拒绝覆盖并回滚保留旧报告）。
3. **资料与锚定**（`items`、`item_revisions`）：定位摘录起止行号（`exact` | `fuzzy`）。
4. **知识页修订与证据门禁**（`releases.py`、`gate.py`）：显式确认、幂等回执、行号重算复核、基线乐观锁与七维门禁，每次读取重验对象摘要。

### 4.6 存储基座：SQLite 清单加内容寻址对象库

`WorkspaceStore` 将不可变正文按 SHA-256 存入 `objects/sha256/<两位>/<六十二位>`，SQLite（WAL、外键开启、`synchronous=FULL`）存清单与状态，固定「先对象后清单」。长任务采用 `lease_token` + `lease_until` 三步租约；垃圾回收基于可达性；备份为自校验 zip，恢复走命令行入口。

### 4.7 应用模型池路由与故障切换

`SettingsStore` 将模型调用分为 **5 个应用槽位**（`DEFAULT_APP_CONFIGS`）：`collection`（信息采集/寻源推荐）、`screening`（信息处理/筛选聚簇）、`reading`（精读伴读/问答）、`writing`（工坊写作/画像提炼）、`sleep`（睡梦复盘；睡梦调优复用 `sleep` 模型池与 `app_configs.sleep` 输入/输出 Token 参数，但每晚预算单独记账于 `sleep_tuning_budget`）。

`invoke_pool_model` 与 `invoke_bounded_review` 支持主备故障切换（HTTP 403/409/429 立即抛出不重试，其余换下一个候选；`before_send` 钩子在每次实际外发前重验授权与预留预算）。带有 `local_only` 上下文时仅允许 `is_private_boundary` 模型，否则返回 403。

### 4.8 预算、用量与成本

每日硬预算（`budgets.py`）：模型调用默认 50 次、搜索 20 次、抓取 200 次；睡梦调优另设每晚独立预算 `sleep_tuning_budget`（默认 12 次请求 / 32,000 Token）。Token 用量按细粒度应用标签记入 `model_token_usage_daily` 并折算费用。

### 4.9 配置化知识源目录（`catalog.d`）与授权数据库预设

目录只在冷启动引导与画像修订时作为「种子推荐」读取；用户确认后的订阅落在 SQLite，目录损坏或缺失不影响任何存量采集（因此采用 fail-soft 策略）。当前内置规模为 **8 大类、38 领域、214 源**（`rss` 111、`openalex` 87、`academic_arxiv` 6、`web` 5、`pubmed_eutils` 3、`git_releases` 2；按权威层级分布：`primary` 149、`authority` 37、`official` 25、`vendor` 3），门禁覆盖 `test_catalog_loader.py` 12 项测试。

1. **双层文件与热重载**：
   - **内置层**：`backend/mica/knowledge/catalog.d/*.toml`（随发行包分发、git 版本化、测试 fail-loud 强校验；含 8 个学科大类文件 + `research_venues.toml` 与 `zh_cn.toml` 两个稀疏增补文件，公开发行仓快照不携带）。
   - **用户层**：`.data/catalog.d/*.toml`（位于 `runtime.sqlite` 同级目录，支持增领域、补源、覆盖与停用；坏文件记 `WARNING` 跳过，不影响服务；**不随工作区备份**）。
   - **加载缓存**：基于 Python 3.12 标准库 `tomllib`，零新增依赖；以两层全部 `*.toml` 的 `(path, mtime_ns)` 与用户层目录为缓存键惰性重载，新增或修改配置**免重启生效**。
2. **TOML Schema 与校验契约**：
   - 每个文件须含 `[[domain]]` 与 `[[domain.sources]]`。领域必填 `id`（`^[a-z0-9_]+$`，全局合并键）、`name`、`aliases`（稀疏片段可省），可选 `parent`（8 大类之一，缺省归 `cs_ai`，兼容派生 `group`/`group_label`）、`keywords`、`exclude_keywords`、`enabled`。
   - 源必填 8 字段：`id`（`^[a-z0-9][a-z0-9_-]*$`）、`title`、`url`（`http://` 或 `https://`，内置层测试强制 `https://`）、`adapter`（须在 `sources.ADAPTERS` 注册表内且非三家授权数据库适配器）、`interval_hours`（1–720 整数，越界拒绝）、`kind`（`topic`/`journal_toc`/`preprint`/`proceedings`/`working_paper`/`standard`/`release`/`news`/`blog`/`search`）、`tier`（`primary`/`authority`/`official`/`vendor`/`search`）、`reason`。可选 `tags`（仅展示，绝不进入采集过滤词）、`filter_keywords`、`web_list`（公开网页列表 CSS 选择器规则，支持 `PATCH /api/v1/sources/{id}` 更新且变更后重置试采）、`key_provider`（仅存提供方名称，密钥值永不入目录）。
3. **跨层合并语义（`catalog.py:_merge`）**：
   - 固定先内置层、后用户层，同层按文件名排序，后加载者胜；同文件内重复 `domain.id` 或同领域重复 `source.id` 均跳过后者。
   - **稀疏片段**（`[[domain]]` 只写 `id`）：须命中已加载领域否则跳过；同层稀疏片段对列表字段取并集去重，跨层（用户层覆盖内置层）整体替换。
   - **完整条目与单源覆盖**：完整领域条目的非空列表字段整体替换；相同 `source.id` 整体替换（不做源级字段合并）；`enabled = false` 可在领域级或源级停用输出。
4. **授权数据库预设与下游改词边界**：
   - Scopus、Web of Science Starter、IEEE Xplore 三家授权数据库不入 `catalog.d`，而是在 `licensed_sources.py`（`PROVIDERS` / `RESEARCH_TOPICS` / `IEEE_XPLORE_DOMAINS`）随代码维护，凭证走本机密钥库，更换或清除凭据自动失效旧试采并停用来源。
   - 未知领域兜底优先给出 OpenAlex（生物医学叠加 PubMed、纯 ASCII 叠加 arXiv，Google 新闻默认不勾选并附出站披露）。
   - 与睡梦调优的衔接边界由 `query_codec.py` 统一：`tavily_search`、`academic_arxiv`、`openalex`、`pubmed_eutils` 与 `PROVIDERS` 付费源开放保参改词，`rss`、`web`、`git_releases` 固定流源不开放改词。

### 4.10–4.15 其余核心机制

- **提交后钩子（§4.10）**：`lifespan` 统一绑定发布、撤权、探针满足、影响检测、筛选收尾、调优应用与用量事件回调。
- **分级送达（§4.11）**：`DeliveryStore` 按 R1–R5 路由 T0/T1，支持安静时段、每日上限与幂等键；支持 Webhook、SMTP、私有 RSS、每日 Markdown。
- **图文封面抽取与非阻塞后台补抓（§4.11 扩展）**：`cover_extract.py` 负责从 HTML（`srcset` 最大宽、`<picture>`/`<figure>`、arXiv `/abs/` → `/html/`）与 PDF（前 4 页扫描 + 透明通道白底合成）提取高分辨率封面（`MAX_COVER_WIDTH=880`）；对 Tavily/RSS 等无原文 HTML 抓取的网页条目，`briefing.py` 通过 3 线程守护池 `schedule_web_cover_backfill`（6 小时冷却、非阻塞）自动补抓实图，缺失封面时前端以 `MetricCover.tsx` 指标卡兜底。
- **IM 通道插件架构（§4.12）**：`channels/` 平台无关契约 + 飞书长连接与个人微信 iLink 长轮询两内置插件 + `enable_builtin_llm` 0-Token 门控 + `ingest.py`（`im:mobile_submit` 三轨分流与 `mobile_inbox_items` 待办兜底）+ 飞书公开 PDF 直传 + 对话式远程运维（专题见 `mica_mobile_design.md`）。
- **独立审计与活文档守卫（§4.13）**：AI 审计（默认 8.0 及格）与本地结构阻断项隔离；定稿生成不可变 `studio_releases` 与 `output_claim_refs`；知识页变更或资料撤权触发 `detect_impact_from_delta`。
- **结构化运行日志（§4.14）**：`runlog` 记录任务名、事件、状态、模型别名与耗时。
- **交付与保护（§4.15）**：`build.sh` Cython 编译后端产出 NSIS/zip/deb，双轨许可。

## 5. 模块串联关系

### 5.1 核心组件地图

在原有 21 个核心服务基础上，发现域新增 **`SleepTuningService`**（依赖 `WorkspaceStore`、`SettingsStore`、`SourceStore`、画像读写回调、品味回调与 `on_applied` 局部重评回调）及纯函数编解码模块 **`query_codec.py`**，与 `SleepReview` 完全解耦。

### 5.2 链路 A：知识主动到来（含睡梦巩固 → 睡梦调优）

```mermaid
sequenceDiagram
    autonumber
    participant T as 调度器
    participant D as DiscoveryService
    participant S as SourceStore
    participant M as SettingsStore 模型池
    participant B as BriefingService
    participant U as 用户
    participant G as UsageStore
    participant P as TasteModelService
    participant Z as SleepReview
    participant TU as SleepTuningService

    T->>D: collect_due()
    D->>S: run_startups 与 run_due
    S-->>D: feed_candidates
    T->>D: screen_due()
    D->>D: L1 规则闸门（含领域增量排除词，0 Token）
    D->>M: invoke_pool_model，app=screening
    D->>B: 筛选钩子，build_due 强制重建
    B-->>U: 今日、发现、手机推送
    U->>G: 评价、收藏、引用
    G->>P: 30 天全量重放更新画像
    T->>D: sleep_due()，每日 00:30
    D->>Z: run() 睡梦巩固
    Z->>P: consolidate_from_sleep
    D->>TU: run_if_due()（外层 try/except 隔离）
    TU-->>U: 睡梦调优草案（两区显式勾选独立应用）
    U->>TU: 试采验证 + 确认应用（单事务原子提交）
    TU->>S: 更新检索源 Query / 暂停低价值源
    TU->>B: on_applied 局部刷新简报
```

### 5.3–5.6 链路 B/C、钩子与后台调度

链路 B（精读 → 入库锚定 → 知识页修订 → 问答/MCP/创作工坊 → 活文档守卫）、链路 C（送达队列与 IM 通道）、提交后钩子与九个常驻后台调度器保持不变；`discovery.sleep_due()` 末尾串联 `sleep_tuning.run_if_due()`（异常隔离）。

### 5.7 前端信息架构

前端为 React 19 + hash 路由单页应用，v0.1.9 完成以下工作区体验定型：
- **今日与发现（`TodayView` / `DiscoverView` / `SignalCard`）**：移除「优先未评价」与「只看未评估」开关，默认将未评价信号置顶显示；评价操作即时乐观高亮并跨页同步缓存；卡片封面统一放大（单栏 `220×138` / 双栏 `164×104`），无实图时展示 `MetricCover.tsx` 指标封面。
- **统一无边框阅读器与伴读（`TechnicalReading` / `ReadingOriginalPane`）**：阅读原文与 AI 技术伴读收敛为统一的沉浸式无边框布局，并支持右侧关联资料抽屉。
- **智库专栏（`ColumnWorkbench` / `LibraryView`）**：资产类型更名为 **「精选文章」**，并新增 **「手机投喂」** 独立分类（凡来自飞书/微信的网页、PDF、文档附件无论公私均优先归入「手机投喂」）。
- **创作工坊（`StudioView` / `StudioWorkbench`）**：升级为侧轨工作台默认布局，收拢常用工具条。
- **设置页收敛（`SettingsView` / `DiscoverySettings`）**：将界面文字缩放比例（`textScale.ts`）、输出语言与时区合并为单一 **「设置 → 通用与显示」** Tab（保留 `#settings/display` 兼容重定向）。
- **认知画像抽屉（`TasteModelDrawer`）与「昨夜学习」摘要（`SleepLearningSummary`）**：维持 **「睡梦巩固」｜「睡梦调优」** 双 Tab；切到「睡梦调优」自动加宽并隐藏顶部画像回滚/重提炼按钮，`SleepTuningPanel` 采用吸顶工具条与排除词/知识源分区独立应用布局。

### 5.8 API 面

共 15 个核心业务路由模块（`backend/mica/api/*.py`，含 `sleep_tuning.py` 6 个调优端点）外加 `channels/api.py` 与 `main.py` 入口路由。`GET /api/v1/library/unified` 现额外返回每条资料的 `from_mobile` 来源标记与 `cover_hash`/`cover_kind` 封面元信息。

## 6. 数据模型

当前数据库共 **111 张表**（SQLite WAL + CAS 对象库）。近期新增专用表：
- **睡梦调优（3 张）**：`sleep_tuning_batches`（差量撤销快照，与配置写操作同事务提交）、`sleep_tuning_budget`（每晚独立请求与 Token 预算账本）、`sleep_tuning_idempotency`（提交幂等保护）；夜间草案复用 `workspace_settings['sleep_tuning_draft']`，14 天冷却复用 `sleep_query_cooldowns`（`tune:*`）。
- **手机投喂待办（1 张）**：`mobile_inbox_items`（承载封闭域/抓失败手机链接 `kind='link'` 与关闭内置模型时的无前缀纯文本 `kind='text'`，统一聚合进 `InboxService` 并在智库中用于识别「手机投喂」来源）。

## 7. 安全与隐私

保持原有 10 条边界（回环监听、Host/Origin 守卫、P01 私有边界模型硬拦截、MCP 全 6 原语强制 `public_source` 过滤与单调继承、送达与 IM 去敏、公众号公开确认、密钥隔离、使用记录只存本地），并新增睡梦调优隐私约束：
- Stage 1 / Stage 2 出站报文仅含 `public_source` 公开标题/短摘，**零本地 `reason` 备注外发**；
- 无论定时或手动刷新，均强制校验 `discovery.sleep.use_model` 开关与 `before_send` 授权预留；
- 只读试采校验搜索授权，授权撤回立即拦截。

## 8. 实现现状与已知边界（2026-12-11 / v0.1.9 核对）

| 级别 | 事项 | 现状 | 目标 |
| --- | --- | --- | --- |
| 已收口 | 流式 Markdown 伴读核验与防降级覆写 | 已落地 `_verify_markdown_evidence`（校验 `[pN]`、引文与数值）与防降级回滚；v13 回归 77/77 通过 | 保持 |
| 已收口 | 睡梦调优闭环与 5 项审查缺陷 | `sleep_tuning.py` + `query_codec.py` + 6 个 API + 双 Tab 分区独立应用 UI 已落地，54/54 自动化回归通过，`npx tsc --noEmit` 0 报错 | 安装包双路径真模型抽检 |
| 已收口 | MCP 可见性边界与新用户启动策略 | 6 个 MCP 原语统一强制 `public_source`；首次激活默认不隐性扣费 | 保持 |
| 已收口 | IM v0.2 闭环与 v0.1.9 前端体验定型 | `enable_builtin_llm`、`im:mobile_submit`、`mobile_inbox_items`、飞书公开 PDF 直传、封面后台补抓、未评价默认置顶、设置「通用与显示」合并、智库「精选文章 / 手机投喂」分类均已落地 | 后续按需补 P2「电脑端一键发 PDF 到飞书」 |
| 高 | 提交后钩子没有异常隔离 | 发布、撤回、探针、影响四类钩子在提交后同步调用，T0 送达在请求线程内直接做网络请求 | 每个钩子独立捕获并记日志；送达只入队由调度器投递 |
| 高 | 送达与 IM 通道是两套管道 | `knowledge/delivery.py` 与 `channels/` 互不引用；知识发布与探针答复只进入前者；送达失败不重试 | 共用渠道抽象与持久重试队列 |
| 高 | 推荐净增益 10/18 门禁未闭环 | 简报单来源硬上限 3 将聚合入口（如 arXiv）等同单机构；未确认方向泛词 2.2x 放大易盖过睡梦规则 `+0.35` | 区分聚合入口上限、限制未确认方向泛词加分，并跑真模型 A/B/C 门禁 |
| 中 | 知识发布门禁部分维度待补齐 | 蕴含维度恒为不适用、归因维度恒通过，实际只有矛盾维度可能阻断 | 补齐门禁上下文，关键维度未知时不得显示已核验 |
| 中 | 信号快照锚定、问答覆盖面、免审定稿守卫、数据库迁移框架、读接口写副作用 | 同 v0.1.2 审计记录，尚待分阶段治理 | 逐步收口 |

## 9. 演进约束与验收

架构继续保持单机服务、SQLite 与内容寻址对象库；跨模块以稳定 ID、修订号与单事务差量快照解耦。近期优先级：
1. 合并睡梦调优完整补丁并在安装包上执行「全新安装 + 原地升级」真模型抽检；
2. 推进简报聚合入口上限与未确认方向泛词约束修复，跑通三画像 A/B/C 净增益门禁；
3. 收口提交后钩子异常隔离与送达/IM 双管道统一。

## 附录 A 术语表

在原有术语表基础上补充：
- **睡梦调优 `sleep_tuning`**：紧随睡梦巩固之后的显式去噪与源头提纯引擎（领域排除词增量、检索源 Query 重写、低价值源屏蔽），默认不自动勾选，支持分区独立应用与一键差量撤销。
- **检索词编解码 `query_codec`**：统一抽象各检索源适配器 URL 参数抽取、语法/锚点校验与保参回写的纯函数模块。
- **每晚调优预算 `sleep_tuning_budget`**：独立于 `sleep_review` 的按日请求与 Token 账本，发送前经 `before_send` 原子预留。
