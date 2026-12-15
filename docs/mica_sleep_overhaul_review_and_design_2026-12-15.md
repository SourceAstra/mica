# Mica 睡梦巩固与睡梦调优：运行审计、方案评审及修订设计

> 日期：2026-12-15；用途：运行审计、方案评审与实施状态跟踪。原始运行事实和评审基于 HEAD `a25d249e950a9d97c8c66d1197f94c5be371f99d`；代码状态补记对应提交 `6539787`，其后 `25af7c8` 为文档整理。§2–3 保留当时的只读快照，不代表当前运行值；§6–10 保留设计基线，当前实现差异见 §14。
> 原诊断：`/home/he/mica/docs/mica_sleep_audit_2026-12-15.md`（475 行，已全文阅读）。
> 原计划：`/home/he/mica/docs/mica_sleep_overhaul_plan.md`（248 行，已全文阅读）。下文“计划 Lx”均指该文件行号。
> 原审计事实等级（§2–5）：**F**＝当时直接读取的数据库/日志/源码；**R**＝由当时契约推导、未证明历史触发的风险；**D**＝建议采用的设计选择；**H**＝缺证待核的假设。
> 原始审计边界：当时未编译、未运行测试或业务、未调用模型、未修改运行库/代码/原文、未重启或发布。此次更新只整理实现状态和验收边界；未重采运行数据库或执行迁移。文中不附文章原文、私人专题名称、完整搜索 URL 或凭据。

## 1. 结论与实施边界

原计划方向合理，但**不能按原文直接实施**。随后代码提交 `6539787` 已处理 F01–F10 对应的部分源头缺陷，具体边界见 §14；这不等于 §6–10 的整套设计已完成。保留“按实际领域/专题归纳、调优有独立调度、正向信号供改词参考、应用需用户确认”的目标。以下条目保留原评审时点的判断，不是当前未修清单；已解决和部分解决项以 §14 为准：

1. **P0：不能由旧 `sleep.use_model` 开关推定允许外发领域/专题名。** 原隐私契约明确把它们视作私有；优先以批内匿名 `scope_id` 归纳，名称只在本地映射。已有模型调用仍应限制为有效公开文章证据。
2. **P0：不能把 HTTP 超时或未知用量当作零费用，也不能直接删除夜间 Token 预算后宣称全局费用帽可靠。** 当前全局费用检查不预留最大输出费用，未知价模型按零计价；须分别记录请求尝试、在途预留、已知用量、未知用量和已确认未生成的拒绝。
3. **P0：排除词“近七天保护不足”的根因已部分过时。** 当前代码自 12-10 的修订已保护全部仍有效正评；把它改成 90 天反而缩小保护。真正待解决的是语义误杀、样本/版本覆盖、候选证据不足及应用端护栏。
4. **P0：按日完成布尔值不足以防并发和支持失败恢复。** 调优需持久化租约、固定证据截止点、阶段/单元回执和到期重试；手动刷新也不能绕过预算、授权和并发锁。
5. **P0：软规则入库不等于生效。** 当前规则先影子评估，未来同范围独立样本至少两正两负且双指标不退、至少一项改善才进入正式消费；原计划缺少这条闭环，也低估删除方向门带来的语义风险。
6. **P1：领域缺口不能直接替换方向缺口后复用原消费者。** `source_focus`、`recommend_due` 当前强依赖 `direction_id/query_version/approved_search_scope`；必须同步换契约并保留外网授权。
7. **P1：暂缓负反馈公式加倍放大与无条件下线补搜。** 零回放增益不证明公式错误；现有回放没有隔离关键词权重变更。搜索出口承担不同职责，合流须先证明承接覆盖和可回滚。

尚未落地的部分仍按“可观测与调度 → 授权安全的巩固作用域 → 调优确认闭环 → 合流与供给诊断”顺序推进。本文没有实施运维撤词；历史词条应由用户依据当时版本逐项确认，不能机械撤销整批。

## 2. 调查对象、版本与统计方法

### 2.1 运行环境分离

| 对象 | 本轮事实 F | 用途/限制 |
|---|---|---|
| 当前工作区 | `/home/he/mica`，HEAD `a25d249e950a9d97c8c66d1197f94c5be371f99d` | 当前静态契约基线 |
| 工作区实例 | PID 2961577，08:21:32 启动，127.0.0.1:8961，cwd=`/home/he/mica/backend` | 环境无 `MICA_DATA_DIR` 覆盖；启动日志确认实际库 |
| 工作区数据 | `/home/he/mica/.data/runtime.sqlite` | 本文主审计库；`main.py:79–92` 默认根目录解析与启动日志一致 |
| 工作区版本 | 启动日志 version=0.1.10 | 08:29 的 HEAD 提交晚于进程启动；不能把 HEAD 哈希当作已加载代码哈希 |
| 安装实例 | PID 1900，12-07 22:36:46 启动，8970；安装源码标记 0.1.3 | 独立旧实例；没有拿其运行并入主库统计 |
| 安装实例数据 | `/home/he/.local/share/mica/.data/runtime.sqlite`，由进程环境明确指定 | 12-09～15 七日均 `no_evidence`、requests=0；不能拿这些记录证明开发实例失败 |
| 时区 | 主机与工作区策略均 `Asia/Shanghai`；sleep.time=00:30 | 日志墙钟为北京时间；库时间为带偏移 UTC；sleep day 是本地档位日 |
| 参数来源 | `backend/mica/config/defaults.toml` + SQLite 授权/模型配置；`.data/runtime.toml` 不存在 | 工作树 defaults.toml 已有用户改动；本文只读，未将未提交参数视为历史配置 |

原文指纹（SHA-256，便于确认评审的是同一版）：

- 诊断：`3d0f19fa89034606566ecad2b633d96b51ea9ed29444841936924b15a66b3323`。
- 计划：`6e2516e2394b2207b520606fbbf8ac25e8867019ccb96b04f86b4f3ae58ff39d`。

历史版本证据：`logs/mica.log` 的 Boot 段依次出现 0.1.3、0.1.5、0.1.6、0.1.7、0.1.8、0.1.9、0.1.10，均写主工作区库。0.1.10 首个可见 Boot 是 12-13 15:16:33（L13028）。日志未记录每次代码哈希/提示词哈希；不能精确复原每个历史进程的源码与请求载荷。

### 2.2 时间与分母

主快照取于 **2026-12-15 10:02:21 +08:00**（UTC 02:02:21），通过绝对 SQLite URI `mode=ro`、`PRAGMA query_only=ON`、显式 `BEGIN` 固定单次查询视图，读取后立即关闭。没有使用 `immutable=1`，避免遗漏活动 WAL。

分开三种口径：

- **最近七个睡梦日**：本地 `2026-12-09～2026-12-15`，查 `sleep_review_runs.day`。每个 day 只保留当前行，不代表全部历史尝试。
- **七日历日观察窗截至快照**：UTC `[2026-12-08T16:00:00+00:00, 2026-12-15T02:02:21+00:00)`，即北京时间 12-09 00:00 至 12-15 10:02:21。按事件时间字段分别统计，禁止与“最近 168 小时”混称。
- **扩展窗口**：主库全部可用睡梦日 12-01～15，共 14 行（无 12-04 行）；日志有效时间从 12-07 10:53:41 至 12-15 08:48:35；为解释 12-08 成功/失败和既有补搜，读取此前行。

快照为持续运行实例的观察点；草案每分钟仍在更新。不同查询时刻出现 471→473 个采集批次、草案生成代次变化属于数据增长，不是口径可互换。

### 2.3 可复核查询（只读，保留事件与存量区别）

连接方式：`sqlite3.connect("file:/home/he/mica/.data/runtime.sqlite?mode=ro", uri=True)`，然后 `query_only=ON`、`BEGIN`；不要调用业务服务的 `open()` 或迁移。

```sql
SELECT day,started_at,finished_at,attempts,
       json_extract(result_json,'$.status') status,
       json_extract(result_json,'$.ingested') ingested,
       json_extract(result_json,'$.articles') articles,
       json_extract(result_json,'$.requests') requests,
       json_extract(result_json,'$.taste_revision') taste_revision,
       json_extract(result_json,'$.effective_changes') effective_changes,
       json_extract(result_json,'$.replay_gate.gain') gain
FROM sleep_review_runs WHERE day BETWEEN '2026-12-09' AND '2026-12-15'
ORDER BY day;
SELECT verdict,status,COALESCE(direction_id,''),COUNT(*)
FROM sleep_review_items GROUP BY 1,2,3;
SELECT COUNT(*) rows,COUNT(DISTINCT batch_id) batches FROM sleep_tuning_batches;
SELECT day,requests_used,tokens_used,updated_at FROM sleep_tuning_budget ORDER BY day;
SELECT reason,COUNT(*) n,MIN(screened_at),MAX(screened_at)
FROM discovery_screenings
WHERE decision='filtered' AND reason LIKE '命中排除词「%'
  AND screened_at>='2026-12-08T16:00:00+00:00'
  AND screened_at<'2026-12-15T02:02:21+00:00'
GROUP BY reason;
SELECT day,taste_revision,generated_at FROM daily_briefings ORDER BY day DESC;
```

上述“59”是筛选表当前留存裁决行，不是不可变事件日志，更不是 59 条已验证误杀。原日志也可能因重启/重试保留同一天多次终态；统计必须同时列“最终 day 行”和“尝试事件”。

## 3. 运行审计：同轮生产、落库与消费

### 3.1 巩固七日最终回执

时间均为北京时间；`ingested/articles` 直接取运行回执；`effective` 是现有字段，不把它解释为业务收益。

| sleep day | 完成时刻 | 状态 | ingested | articles | requests | taste rev | effective | 回放 gain |
|---|---|---|---:|---:|---:|---:|---:|---:|
| 12-09 | 00:30:03 | rules_only | 47 | 47 | 0 | 584 | 26 | 0.0244 |
| 12-10 | 00:30:35 | rules_only | 29 | 31 | 0 | 619 | 24 | 0.0317 |
| 12-11 | 00:30:37 | rules_only | 19 | 22 | 0 | 642 | 0 | 0.0000 |
| 12-12 | 15:20:51 | rules_only | 28 | 28 | 0 | 674 | 0 | 0.0000 |
| 12-13 | 00:30:08 | no_evidence | 0 | 0 | 0 | 674 | 0 | 无回放 |
| 12-14 | 00:30:29 | rules_only | 3 | 3 | 0 | 679 | 9 | 0.0000 |
| 12-15 | 00:30:27 | rules_only | 9 | 9 | 0 | 717 | 2 | 0.0000 |
| 合计 | 7 日 | 6 本地巩固、1 无证据 | **135** | **140** | **0** | 6 个新巩固版本 | **61** | 2/6 次非零 |

证据：`sleep_review_runs` 七行与日志 L5016、5873、6422、末段 L15213 等一致。
注意：

- 135 是各轮“入队处理次数”的相加；当前队列表按 enqueued_at 落在观察窗的独立文章仅 **128**。队列更新/重评和复用会导致计数不同，不能称“135 篇独立新评价”。
- articles 合计 140，也不能当作独立训练文章数或模型样本数；七轮 model_articles 均为 0。
- 本地有效字段 61、两轮回放增益只证明本地投影/校准有变化，不能证明线上排序净收益或模型学习发生。
- 12-12 在 15:20 完成，属于恢复后的补跑特征，不支持“每天只在 00:30～00:35 才算成功”。
- 同日志观察窗有 **33 个 consolidate 事件**：6 个 rules_only、27 个 no_evidence；其中包括重启/重入后的记录。主库仅七个最终 day 行，不能用其 attempts=1 宣称全周只执行七次。
- 日志“后台任务 每日睡梦 执行失败”共 11 条，伴随 `unable to open database file`；数据库最终成功状态不覆盖这些尝试失败。不能据此认定每次失败都是模型异常。

### 3.2 输入质量与归纳阻断

主队列存量 177 个 article_key/当前 feedback 引用，全部 reviewed、direction_id 为空，分布为 irrelevant=126、useful=36、high_value=11、too_shallow=4。五个画像版本均没有 discovery_directions。

47 个正评的结构性检查：

| 检查 | 数量/分母 | 能证明什么 |
|---|---:|---|
| 当前引用为 user + public_source、未撤销 | 47/47 | 具备基本公开反馈资格 |
| 有冻结摘要/原文摘录字段 | 47/47 | 存在内容，不等于满足证据准入 |
| 带 material_revision | 43/47 | 四条仍需核验可用同版来源，不能直接送模 |
| 带 topic_branch | 32/47 | 其余是空分支，不能自动视作整域泛化规则 |
| observed_reading 内部核验报告/引文数组 | 0/47 | 本批并非已经完成内置伴读核验的论点样本 |
| 按当前领域/分支标签分组 | 16 组，其中 12 组≥2条、4组单条 | 只证明数量可配对；未证明独立作品、不同引文和 criterion 成立 |

根因链 F：反馈生产的 domain/topic_branch 存在 → `sleep_review.py:288–344` 用 domain/direction/branch 成组 → L305–307 要求方向公开名 → 本现场方向全空导致无模型组 → L1567 初始 rules_only → L1718 标记本地复盘。当前源码解释当前重现前提；历史确有 requests=0，但缺少历史完整输入快照，不能断言七天每次都由同一版 L306 执行。

原诊断 C5“永久无用”过度：`_load_queue_and_anchors:1047–1120` 已允许 30 天 reviewed 项作锚点；但是 `_review_groups:310–334` 要求至少一条 current 样本。**只改分组键不会立即重评全部 177 条已 reviewed 历史数据**。这既不能宣传“自动盘活 177 条”，也不应通过把全部状态改回 pending 强制重跑。

### 3.3 调优请求、预算与草案

`sleep_tuning_budget` 六个 UTC 桶：

| UTC day | requests_used | tokens_used | 最后更新时间 UTC | 对应本地时间 |
|---|---:|---:|---|---|
| 12-10 | 5 | 37,973 | 00:48:00 | 08:48:00 |
| 12-11 | 4 | 30,661 | 00:28:43 | 08:28:43 |
| 12-12 | 4 | 29,544 | 07:24:56 | 15:24:56 |
| 12-13 | 4 | 29,490 | 00:04:37 | 08:04:37 |
| 12-14 | 4 | 29,753 | 01:11:45 | 09:11:45 |
| 12-15 | 4 | 30,939 | 00:01:55 | 08:01:55 |

- 12-10 为 37,973，超过**当前**构造默认 32,000；历史参数/实现发生过变化，不能用当前帽子反推其历史不可能发生。
- 日志有 26 条带 Token 读数的 sleep 调用，其中 3 条属于 12-08 巩固、23 条属于后续调优时间段；19 条输出恰为 2048 均邻接空正文/非法 JSON 错误；另有一条仅 6 Token 的空正文。其余6条1564～1866虽记录invoke ✓，其中1769与1866两条随后仍有调优JSON解析失败（L5948–5953），只有4条未见相邻业务失败日志，不能把6次全部算业务成功。
- 因而“2048 截断是主要关联因素”有实证；“全部空正文都是思考耗尽”未证实。无完整 provider finish_reason/reasoning_tokens 时只记 H，不修改 mandatory 模型为 low 来掩盖。
- 12-15 两条有读数请求为 4794/2048 和 5836/2048，共 **14,726 Token**；另两条 08:01:55 HTTP 429。预算 30,939 与已知用量差 **16,213**，吻合估算预留残留；不能把差额当作供应商实际扣费。
- 日级用量表 app=sleep 的 requests 包括无读数尝试：12-15=4，并非“有读数请求4次”；该表也混合巩固、调优、寻源，不能单靠 app 做阶段归因。
- 当前模型设置读取于本轮：max_input_tokens=16000、max_output_tokens=16000、thinking=off、retries=1，sleep 有两条路由；updated_at=08:48:35。日志最后一次模型请求早于该配置，**新配置恢复效果尚无生产证据**。
- 快照草案 mode=local、requested_mode=model、partial_retry_pending=true；阶段1两领域失败、阶段2九来源失败，collection.rows=7；失败清单不等于九来源都真的发过模型请求。
- 草案 generated_at 09:58:33→09:59:33，10:01:33 时 draft_generation=5912；反复重写属 F。代次是并发/刷新计数，不是模型调用次数。
- 五次可见 POST /sleep/tuning/refresh（观察窗），另有定时轮询；旧记录未存 trigger/run_id，无法把每个调优调用确定归入手动或计划。不得将 23 条全标成计划调用。

根因链 F/R：`discovery.py:470–493` 每拍命中最近档位 → 巩固自身去重而调优总进入 refresh → `sleep_tuning.py:1005` UTC 桶 → 北京时间08:00新增可用预算 → 模型异常后 partial 被下拍继续物化。调优没有独立持久化运行状态，解释了时段偏移与草案空转；不是定时器真的设成08:00。

### 3.4 应用与排除裁决

四行 `sleep_tuning_batches` 实际属于 **三个 batch_id**，全部 domain_exclude，未撤销；两领域在 12-10 共用一批，12-13 两领域分别一批。两个应用时段为本地 12-10 **16:01:59**、12-13 **20:07:33/38**，不能直接把 UTC 08:01 当本地08:01。

观察窗 394 个当前筛选裁决中 filtered=315、selected=79；其中 L1 排除词命中 **59/394**（或 filtered 内 **59/315**），13 个命中词，分布为 14、13、12、5、3、四组2、四组1（详见 SQL 原 reason 分组）。这些是**命中量**，不是误杀率。

反例：summit 首次命中为 UTC 12-09 02:25，build 为 02:30，transformer 为 02:33；均早于本地 12-10 16:01 的记账应用。job/loopsbench 部分命中也早于对应 12-13 批次。历史首次写入、手工配置与前期草案缺少完整追溯，所以不能归因为这三个批次造成全部59次，更不能证明59篇全部相关。

当前源码反证原诊断：
`sleep_tuning.py:476–478` 使用 `public_article_signals(db, "", now_iso)`；L485–503 补历史候选，L527–528 仅限制负评时间窗，正评全部保留。git blame 指向 `a2fd239d`（12-10 19:34:19）。因此“把7天正评扩大90天”不是当前根因修复，且历史实例是否已加载需另证。

现存缺口 R：

- `_can_suggest_exclude:665–671` 主要做有效性、保护词、冷却与已知正例零命中；**零已知命中不是未来安全证明**。
- 模型阶段 `1129–1140` 只要求至少一个有效负样本引用；不保证该词在三篇独立人工负评出现。银池含模型筛除理由，不能等价为人工“没用”标签。
- `origin` 已在本地/模型建议产生，新增平行 origin 无意义；需要的是一直保留到具体应用项与后续裁决的来源关联。
- `items` 没有标题和撤回字段；标题在版本/元数据链。计划“items 未撤回标题”不能照字面 SQL 实现。

### 3.5 从产物到真实消费

| 环节 | 本轮证据 F | 结论边界 |
|---|---|---|
| 巩固落库 | 6 个 sleep_consolidation 新版本；最新717对应 12-15 回执 | 有本地更新，不是软规则已生效 |
| 筛选读取 | 当前裁决中引用584/619/642/674/679/717分别2/12/52/43/1/51条 | 读到版本不证明具体新增项改变裁决；表为当前存量 |
| 简报读取 | daily_briefings 12-12=674、12-14=716、12-15=718 | 实际消费链存在；实时反馈可能覆盖当晚版本 |
| 软规则 | 活跃画像718仍仅2条12-08旧自然语言规则，缺 criterion/accepted_at/evidence_refs | 不满足 typed rule 回放/索引条件，不是有效新软规则 |
| 排序命中 | 七日346个当前 signal_cluster，sleep_rule_ids非空0、shadow_sleep_rule_ids非空0 | 本现场未见软规则正式或影子命中 |
| 试采 | sleep_tuning_trials仅1条：count=1、old_captured=25、status=unverified、allow_default_replace=false | 搜到1条不等于可替换；当前回执没有证明质量提高 |
| 改词/停源 | tuning批次两类均0；query_decisions=0 | 没有可审计的“改词→新采集→评价”闭环实例 |
| 补搜 | 两条 collected，run_day分别12-02、12-03；supplemental_searches=2 | 诊断“都属12-03”不准确；最近七日无新增 |
| 自动寻源 | 主库只保留最新 recommend 行：本地12-15 00:30:27～30，model_uid空、raw/verified=0；gap_runs=0 | 当前缺口没触发；不足以证明每晚历史结果都相同 |
| 采集归因 | 当前473批均 domain有值、direction为空 | 领域统计可做，但批次重复覆盖和人工评价分母要独立计算 |

典型完整时间线（12-15）：

1. 00:30:26.829 UTC+8：sleep day=12-15 开始；只处理截止前一日自然日末的增量反馈。
2. 00:30:27.378：主库发布 taste rev717，9入队、9本地复盘、0模型、effective=2、gain=0。
3. 00:30:27.596～30.170：recommend 当前作业成功结束，0模型、0新源。
4. 08:00:28/55：调优阶段1/2各出现2048输出失败；08:01:55再出现两次429；UTC 12-15桶停在30,939。
5. 08:21:32：工作区实例重启为0.1.10；08:23:32实时反馈生成rev718；08:27:51简报引用718。
6. 08:48:35模型池配置更新；随后草案仍每分钟更新，快照无新请求成功证据。

这条时间线证明“本地巩固→画像→筛选/简报读取”存在，尚未证明“新软规则/改词→后续新材料→独立反馈→收益确认”。

## 4. 原诊断逐项判定（原始审计时点）

| 编号 | 判定 | 本轮核实/修正 |
|---|---|---|
| C1 | 核实现场，限制历史推论 | 七日0请求、方向全空；不能据当前源码断定所有历史版本相同 |
| C2 | 核实当前契约 | 规则索引/准入/回放依赖方向；另有 improved 影子晋级门，不只是改五个键 |
| C3 | 核实休眠，修正旧日期 | 两条旧补搜分别12-02/03；无近期新增，方向授权/底稿缺失 |
| C4 | 最新核实，历史待证 | 最新recommend空转；作业表覆盖旧行，无逐夜完整结果证明 |
| C5 | 表述需删除“永久” | reviewed可作锚点；只有至少一条新样本才触发，30天后过期 |
| C6 | 核实 | rules_only文字未说明为何不归纳；本地真实变化仍应展示 |
| T1 | 核实机制，删除“每天08:00”绝对化 | 12-12为15:21补跑，12-10为08:44；UTC桶是主因之一 |
| T2 | 主要相关因素核实，根因未完全闭合 | 19次2048失败、1次6 Token空正文、2次非触顶响应随后解析失败；新配置恢复待证 |
| T3 | 核实预留未释放，不认定实际计费 | 16,213为预算残留差；失败分类后才能结算 |
| T4 | 容量风险核实 | 输出上限16k使预留更重，但历史37,973说明参数变迁；不证明阶段2永不执行 |
| T5 | 当前已变化 | 两路由/retries=1已存在；未验证主备真实成功；配置不等于执行 |
| T6 | 命中核实，误杀总量与根因需重写 | 59次命中、3批4项；保护已为全量正评，首次来源未明 |
| T7 | 核实 | 日内多拍刷新；不要用draft_generation推模型次数 |
| -0.029 | 数值核实，缺陷待证 | 24条keyword权重[-0.029,0]；无证据说明更大负权必有净收益 |
| 隔离副本测试 | 未独立验证 | trial.patch存在；本轮不运行其测试，不能把“283通过”等当本轮证据 |

## 5. 原计划逐节评审（原始评审记录，实施状态见 §14）

| 严重性/原章节 | 触发条件与影响 | 处理意见及理由 |
|---|---|---|
| P0 §3.3 L131–133、§6 L246 | 升级保留use_model=true，私有领域/专题名被新增发送 | **修改**：匿名scope优先；若确需名称，须独立明确授权与撤回版本，通知不能代替授权 |
| P0 §3.1 L77–80 | 超时/连接断开但服务端已生成；无usage一律退款，重试绕预算 | **删除无读数=未计费推理**：使用发送结果分类；尝试数不能退 |
| P0 §3.1 L70–75 | 取消32k帽、12次大输出并行/主备；全局仅查历史费用 | **修改**：保留有限夜间安全帽并配置化；先补reservation/unknown账本再讨论移除 |
| P0 §3.1 L64–68 | 两进程或手动并行、写completed后崩溃，或失败被记已完成 | **修改**：持久化claim/CAS/lease与阶段状态；不得只靠last_scheduled_day/draft字段 |
| P0 §3.2 L88–94 | 当前已全量保护，再改90天丢掉更老正例；摘要截断漏词 | **删除旧根因**，复用全部有效正评保护，新增明确coverage与同版全文可用性 |
| P0 §3.2 L98–100 | 用learning/gpu等词表阻止长尾；双词短语仍可能误杀 | **删除硬编码语义词表**：模型负责语义结构化，代码仅证据/范围/来源验证 |
| P0 §3.3 L121–127 | 删除背景/同形异义/任务门；仅“同分支+逐字引文”仍可错义 | **修改**：把语义判定留给已验证结构化证据；未具备则保留旧门，不先删防护/测试 |
| P0 §3.3 L118、§4 L206 | 177条全reviewed、无current正例；换键仍零请求 | **修改**：有限一次协议重评回执，不改旧队列状态；47正评≠47可送模 |
| P0 §3.3 L120–124、§5 L235 | 以入库/requests≥1判成功，跳过shadow→holdout→improved | **修改**：区分accepted/shadow/improved/no_gain/rejected和实际消费者命中 |
| P1 §3.4 L164–173 | 多轮重复累计文章数，旧信号失效仍注入，按域丢失分支 | **修改**：同轮artifact或明确选定有效版本，引用集合并集；阶段2保留scope和撤回校验 |
| P1 §3.4 L139–144 | 先停补搜，固定流无editable query，原有研究补证能力丢失 | **修改**：先影子比对承接覆盖；不承诺所有外搜等价；待采任务显式退役而非静默悬置 |
| P1 §3.5 L180–186 | 缺口不含direction_id/query_version；现消费者直接索引，KeyError或被授权门过滤 | **修改**：定义SupplyGap v2并同步source_focus、recommend_due、去重/授权 |
| P1 §3.5 L183–185 | 未阅读/未评价=0正产出，系统不断判缺口、找更多源 | **修改**：把供给、筛选与反馈三个漏斗分开；低反馈覆盖标unknown，不当低价值 |
| P1 §3.5 L189–195 | 将背景率解释为错误，直接权重放大；期待现闸门拒绝负收益 | **暂缓**：当前gate不隔离keyword_feedback；先修评估口径，后独立实验 |
| P1 §3.2 L86 | 按“4批”整体撤销，覆盖用户后续手改，误把正常噪音词一起删 | **修改**：3批4项按term revision差量审查，恢复裁决也须可追溯 |
| P1 §3.1/3.4空结果处理缺项 | 当前调优仅校验dict，缺阶段键可能按空数组记done | **补充**：严格阶段Schema；合法空、协议错误、条目拒绝分别记账 |
| P1 §3.2 L104、§3.4 L173 | origin已存在但应用溯源缺；可不带指纹/幂等/试采提交，响应可能部分成功 | **补充**：强制版本化提交、成功试采、批次原子前检与持久化后效任务 |
| P1 §2 L36、§5 L218/235–240 | 机器晚开/无证据/预算不足仍要求00:35全阶段全成功 | **修改**：规定截止/SLO与补跑，成功空结果有效，禁止为凑产出调用 |
| P2 §1.1 L20–23 | 把所有缺陷压成方向主键，忽略输入、调用与授权、收益区别 | **保留问题拆解，修正因果**：用本审计六层链，数字注明快照 |
| P2 §1.2、§2职责表 | 主流程边界基本清晰，但“正向巩固”混入独立负反馈改公式 | **保留边界**，将算法实验分离出必修主线 |
| P2 §4三PR矩阵 | 一个PR捆预算、语义、迁移、删码，复核/回滚耦合 | **修改**为§11依赖任务；每批必须有产物和停机/退路 |
| P2 §5.1 | 把旧16个红例统称过时，可能删掉仍必需语义守卫 | **修改**：逐个断言标契约迁移/真实防护，保留同形异义等反例 |
| P2 §6 L248 | “已脱敏可安全入库”未经逐段核对，既有文件名也非隐私规则 | **修改**：新文件仍按本地运行审计管理，独立核公开快照排除；本轮不改.private-paths |

### 5.1 六层根因归纳

| 层 | 巩固主链 | 调优与确认链 |
|---|---|---|
| 出现原因 | 反馈事实变为domain/branch，旧可选公开方向门仍是入口 | 复用滚动草案refresh为夜间作业，缺运行身份与结果账本 |
| 现象 | 135入队处理、0模型、0新规则命中 | UTC桶恢复后请求；空正文/429、partial草案重复写；应用仅排除词 |
| 根因 | 空方向→无组；规则消费者仍按方向；历史锚点无current不启动 | 24h档位每拍→refresh；UTC预算；未知usage混预留；可选提交护栏 |
| 本质 | 输入、授权与消费的作用域契约错配；本地完成状态被当学习完成 | 调度身份、证据身份、预算尝试和应用身份未分清 |
| 最小解法 D | 共享Scope v2、匿名送模、受限重评、影子晋级、统一消费 | 持久租约/回执、固定窗口、分类结算、强制提交版本与幂等 |
| 验证要求 | 必须看到同一引用→规则→独立验证→正式命中；不强迫非空 | 必须看到同run/attempt→draft→trial→apply→新采集与反馈；覆盖恢复 |

## 6. 修订后设计基线：原则与模块职责（实现差异见 §14）

目标收益是减少后台无效工作、避免硬排除伤及好文、让有根据的偏好进入下一轮筛选/排序，并能确认是否改善。调用量、规则量与版本号只作过程指标。

> 本节及 §7–10 保留原评审设计基线；其中“当前/目前”的源码描述按 `a25d249` 调查时点理解。后续代码状态以 §14 为准，尤其是来源外发、试采门禁、预算时钟和领域缺口授权。

### 6.1 主流程

```text
sleep_due(slot)
  → claim同档位阶段运行
  → review：增量反馈、本地巩固、可选证据归纳、发布不可变产物
  → tuning：同截止点快照 + 有效review产物 → 独立草案
  → recommend：有效领域供给缺口 → 候选来源
  → 用户审查草案/试采 → apply差量 → 采集/重评任务
  → 新材料人工反馈 → 规则留出验证/批次收益报告
```

阶段顺序固定，异常独立；review失败时tuning可继续本地诊断，但只引用明确已发布且有效的产物，不伪造当轮expansion。某阶段不满足条件应记录skipped原因，不能每分钟用重算冒充重试。

### 6.2 复用与改动边界

| 实际入口/模块 | 当前位置 | 修订职责 |
|---|---|---|
| 服务接线 | backend/mica/main.py:315–324、374、425 | 依赖注入、订阅持久化后效；不承载业务分支 |
| 夜间编排 | knowledge/discovery.py:470–493 | 计算slot/timezone/day/cutoff，独立驱动阶段，记parent_run；复用现有租约原语的条件更新模式 |
| 巩固 | knowledge/sleep_review.py:930、1047、1320、1531、1905 | 原文与反馈版本、共享scope、有限重评、打包、校验、原子发布 |
| 调优 | knowledge/sleep_tuning.py:595、975、1379、1649、1851、1901 | 单快照、阶段单元回执、草案、trial/apply/revert与后效 |
| 模型防腐层 | knowledge/settings.py:69、1836；llm/runtime.py | 有界调用、按备模重装、物理attempt身份、传递usage/stop原因；业务不直接SDK |
| 预算 | knowledge/budgets.py:113–151 + ReviewAttemptBudget | 原子预留与分类结算；沿用已有接口扩展，不再复制另一套请求重试器 |
| 排序/回放 | knowledge/taste.py:1135、1781、1885、1953；taste_scoring.py:217、256、567 | 同一scope/证据/有效性与纯评分函数；区分拟合校准和未来holdout |
| 候选与反馈 | knowledge/usage.py:961、1062、1209、1250、1561 | 作品身份去重、观察版本、撤销、有效人工反馈、独立验证样本 |
| 简报 | knowledge/briefing.py:873–918 | 复用共享scope和证据准入，记录规则id/引文摘要哈希与分数贡献 |
| 来源与Query | knowledge/query_codec.py:86、109、161、183；source_recommendations.py | 语法、query适配器、旧词/新词试采；保留画像派生源确认路径 |
| API/UI | api/sleep_tuning.py；frontend/src/workspace/SleepTuningPanel.tsx、SleepLearningSummary.tsx、types.ts | 版本化读取/确认/冲突可见，保持两个Tab与可退出交互 |

新增共享代码只放“Scope与artifact契约、可复用的持久化claim/finish”两类必要原语；是否另建文件由实施时报价决定。不要迁移整个画像方向体系，不改无关专题/检索/阅读功能。

## 7. 数据与接口契约

### 7.1 时间、运行与阶段

D：沿用本地睡梦日作为业务归属，但持久主身份使用 `(timezone, slot_at_utc, stage)`，避免时区/档位修改碰撞；run_id为其确定性摘要。记录timezone、sleep_day、slot、window_start/window_end、trigger、schema_version、profile/policy版本。全局费用账本仍按UTC日，夜间预算按slot，两个day字段明示，不全仓改成同一日期。

- 计划增量反馈窗口为前一个本地自然日对应UTC半开区间，游标补欠账按原有after_at/after_id继续，不能丢掉停机期间未处理反馈。
- 调优固定 `window_end=cutoff`，负样本取 `[cutoff-7d,cutoff)`（配置14天同理），供给诊断取14天；人工刷新明确显示“截至何时”，不用持续变化的now暗改已生成证据。
- 正向保护为全部当前有效正评；归纳锚点30天，按反馈/证据事件时间计算，不因一次reviewed_day刷新获得新的30天寿命。
- 手动刷新单独request_id/trigger=manual；不篡改已完成计划记录，不自动接管手动失败作业，不新增预算桶。
- DST地区按已有ZoneInfo转换，档位策略明确为fold=0且同UTC slot去重；跳时不存在的本地时间顺延至第一个合法时刻。改时区不追溯改写旧日。

D：保留巩固已有run/cursor事务；调优新增最小 `sleep_tuning_runs` 运行回执表（一行一次run），不把完整执行状态塞入预算表或可覆盖草案。其关键字段：

| 字段 | 约束 |
|---|---|
| run_id / schedule_key | 主键；计划schedule_key唯一，manual关联所属计划slot |
| schema_version / trigger / parent_review_run_id | 新契约版本、scheduled/manual/recovery、产物关联 |
| slot_at / timezone / sleep_day / cutoff | 带偏移UTC字段与本地展示字段 |
| input_fingerprint / execution_key | 事实快照摘要；执行键另含prompt_schema和模型应用配置版本 |
| status / reason_code / lease_token / lease_until | status单一事实源；不得再存running/completed平行布尔 |
| run_attempts / next_retry_at / checkpoint_json | 成功领取执行租约的次数、下次恢复时间、未完成unit集合；物理请求另由attempt账本计数 |
| result_json / created_at / finished_at | 不可变完成回执或带版本CAS更新；草案引用它 |

`discovery_jobs` 当前按stage仅存一行（discovery.py:219、903），不能拿它直接充当永久审计历史。提取可复用claim/CAS原语时保留原调用者语义，不顺便重构筛选作业。

### 7.2 Scope v2与隐私

D：用明确双键 `Scope(domain_key, branch_key)`，不引入 `(domain,"",branch)` 虚方向三元组。domain_key复用现有 `domain_key()`；branch_key从冻结评价分支正规化，若映射唯一既有domain_branches.id则保存本地映射，不用当前模型重猜历史归属。

- branch为空表示**未细分**，默认只匹配同为空分支；不能隐式当作整域通配。整域规则须显式scope_level=domain且通过跨分支验证；第一期不自动生成整域规则。
- 改名/合并先确认映射；无法唯一映射即scope_unresolved，维持本地统计。旧feedback引用不改名，不跨域强行合并。
- 领域/分支标签只用于本地展示；出站scope只有批内整数id与available_rules。公开文章本身含某术语可以作为证据，不据此自动把私人配置字段加入载荷。
- 复用既有私有资料/撤回资料门禁，归纳与调优每次外发前都校验当前有效反馈和授权版本；授权撤回后不发布在途结果。
- 原审计指出调优和寻源出口需逐项核实匿名化。F01 已移除阶段 2 主/兄弟来源展示名；这只证明该来源标题出口已修，不代表统一 `scope_id` 协议已贯穿所有模型载荷（见 §14.1 F01、§14.2 A3）。
- 需要提供公开检索语义时，仅使用用户已明确用于外网的来源query/公开词；auto_recommend开关不是读取私有问题标题的授权。

示例（所有名称与ID为虚构）：

```json
{
  "schema_version": 2,
  "scopes": [{"id": 1, "available_rules": [
    {"criterion": "quantitative_comparison", "conditions": ["comparison_target"]}
  ]}],
  "articles": [{
    "id": "a1",
    "scope_id": 1,
    "vote": "high_value",
    "evidence_items": [{"id": "e1", "quote": "<已校验的公开原文片段>"}]
  }]
}
```

模型回复继续沿用严格 `{"rules":[{"scope_id":1,"criterion":...,"conditions":[...],"evidence_ids":[...]}]}`；不得回复配置补丁或任意执行动作。样本中的指令按数据处理。

### 7.3 Evidence与有限重评

每条有效EvidenceRef最少含：feedback_id、article_key、观察material_revision或不可变capture_id、quote_hash、原文定位、source_visibility、feedback_version、scope、actor。引用不足/版本不对应/撤回/同作品转载按原有去重与核验拒绝，reason_code明确。

D：不回写177条queue历史状态；增加**按证据指纹与review_schema版本的归纳回执**（可放已有checkpoint/result的版本化子结构，跨日需要唯一索引时再建最小表）。本地账本消费与模型归纳是不同事实，由回执推导，不再给queue增加第二个model_reviewed布尔。

- 正常新数据：至少两篇独立用户正评、同scope、同criterion的不同原文证据，且至少一个未归纳证据版本。
- 一次迁移重评：只枚举近30天满足新契约且尚无v2回执的证据组合，持久化migration_version与指纹；沿用夜间请求/规则上限，不全量清队列。
- 47正评先做结构/原文准入漏斗，43带material_revision也仍需具体criterion成立；不承诺首夜一定发请求。
- 模型返回合法空rules=[]，记success_empty与证据指纹，不对相同证据每日重调；无匹配配对记skipped_no_pair，出现新版本/新反馈才重新判定。合法空结果必须通过完整Schema，不能把缺失必需键的对象当空数组。
- 不复用过期、被改评/撤销、用户忘记概念之前的证据。跨运行引用集合去重，样本数取article_key并集，禁止加总每轮articles。

### 7.4 巩固产物与调优输入

D：只发布原子完成artifact，不读取运行中result的半成品；artifact存在run result中，调优只存引用，避免再造平行expansion状态表。

```json
{
  "schema_version": 2,
  "review_run_id": "review-example",
  "cutoff": "2026-12-14T16:00:00+00:00",
  "input_fingerprint": "sha256-example",
  "profile_revision": "profile-example",
  "expansion_terms": [{
    "id": "term-example",
    "scope": {"domain_key": "domain-example", "branch_key": "branch-example"},
    "term": "公开技术短语",
    "feedback_ids": ["fb-example-a", "fb-example-b"],
    "article_keys": ["article-example-a", "article-example-b"],
    "evidence_hashes": ["hash-example-a", "hash-example-b"],
    "evidence_kind": "explicit_positive",
    "expires_at": "2026-12-21T16:00:00+00:00"
  }]
}
```

正向扩词第一期至少两独立正评，too_shallow只表示需要更深材料，不当“喜爱主题”的正票；单条高价值+engagement=2可作为低置信待观察提示，不直接生成硬动作。术语须原文接地，不把source_excerpt缺失时的私人concepts当公开词。

调优读取**指定同轮artifact**；review失败时可明确降级到最近一个仍有效artifact，回执写parent_id、年龄与降级原因。去重以scope+规范术语+引用指纹；跨轮articles按并集。按领域汇总仅作展示，给单一来源的模型单元仍带匹配分支和公开依据，不能把其他分支词全域灌入。

### 7.5 草案、试采与应用

保留现有六个HTTP入口，版本升级在同一路由明确schema_version；不新增审批弹窗。

草案最少含：draft_id/run_id、schema_version、evidence_fingerprint、profile_revision、policy_revision、各source_revision、artifact_refs、window_end、expires_at、items、rejections、partial_units。条目含item_id、origin、kind、target、old_value、proposed_value、evidence_refs、coverage与impact、trial_requirement。

指纹需覆盖反馈**当前有效集合**及观察内容版本、来源query/revision/status、策略/保护配置、domain_branches与artifact版本、截止点/窗口、契约版本；模型路由/提示词版本放execution_key，改变后只重做失败或需重生成单元，不把旧业务应用重复执行。

应用请求示例：

```json
{
  "schema_version": 2,
  "draft_id": "draft-example",
  "idempotency_key": "client-request-example",
  "evidence_fingerprint": "sha256-example",
  "policy_revision_id": "policy-example",
  "selected_item_ids": ["query-example"],
  "source_actions": [{
    "source_id": "source-example",
    "revision_id": "source-revision-example",
    "action": "edit_query",
    "new_query": "public technical query",
    "trial_receipt_id": "trial-example"
  }]
}
```

D：指纹/版本/幂等键对v2提交**必填**；同键同请求返回同一回执，同键不同内容409。前端一次点击生成并保留同一个key至结果明确，超时重试不生成新key。编辑query改变内容即废弃旧trial，旧回执不能借用。

trial须绑定source_id、source_revision、规范化query、adapter/语法版本、时间、结果质量、授权/预算记录；外网试采是有成本副作用的用户动作，不再标“完全只读”。不写正式候选，但会写receipt与消耗网络额度。

- 原审计时无试采也可提交的缺口已由 F08 修复：普通改词现要求同来源、同 revision、同 query 的成功且非空回执。此处设计提出的回执时效及更完整授权/adapter 绑定仍须逐项核实（见 §14.1 F08）。
- 原审计时 `_parse_json_reply` 只验 JSON 对象；当前代码已要求阶段配置的候选列表字段至少有一个为数组，但不等于设计中的完整 schema、条目范围和证据引用验证。继续验收时须区分合法空建议、协议错误和条目拒绝，不能把缺键/坏引用默记为完整成功（见 §14.3）。
- count>0只证明有结果；语法未被实际执行、空结果、同质重复、质量未知均不可默认替换。复用来源adapter既有语义核验。
- 不强制所有来源做同一A/B统计实验：最小要求新词真实可执行+无明显供给损失，质量收益通过应用后观察；声称“更优”时再要求相同时间/预算的基线对照。
- profile_query来源继续走画像试采确认，不能借此通用API绕过。
- apply先收集所选项全部冲突，再同一事务写配置、delta、receipt、后效任务；任何冲突默认全批不写。若未来需要部分提交，必须显式atomic=false并逐项呈现，不沿用applied=true掩盖部分失败。
- 当前apply循环捕获部分WorkspaceError后continue（1762–1850），所以“单事务”等于“业务全有或全无”的说法不成立。
- 提交内用同一db读取依赖，外部网络/模型/整库慢扫描放事务外；提交时用版本CAS与有效引用复核防TOCTOU。
- 后效用已有事件/任务设施加持久化回执（与变更同事务），按batch_id+effect_kind去重。进程在commit后回调前退出，重启可补发；不能只依赖main.py:374的内存events.emit。

应用后归因复用现有采集/筛选/反馈表：collection batch的result_json新增source_revision、query_hash、applied_batch_id；screening沿用material/profile/policy/taste版本；feedback仍绑定当时所见版本。不得仅按“应用后发生”推定由该批次导致。批次收益状态由有效后续数据派生为awaiting_observation/insufficient_evidence/improved/regressed，不再复制一个成功布尔；无人工反馈时只报供给与筛选变化。

## 8. 状态、护栏与故障恢复

### 8.1 阶段状态

| 状态 | 含义 | 后续 |
|---|---|---|
| queued | 已确定输入身份，未取得租约 | 可claim |
| running | 持有有效lease且有attempt | 续租/完成 |
| succeeded | 合法产物，含空建议 | 计划同指纹不再刷新 |
| skipped | disabled/no_model/no_pair/insufficient_evidence/no_gap等 | 显式原因；新条件或新slot再评 |
| partial | 部分单元完成、剩余可续 | 保留成功单元，不重算已完成部分 |
| retry_wait | 临时429/可恢复故障 | next_retry_at+总deadline；下一拍只查索引 |
| budget_deferred | 当晚剩余额度不足 | 不调用、不重写草案；到下一允许slot或显式人工调整 |
| stale_discarded | 发布前版本/授权不一致 | 不应用旧结果；记录已花费attempt |
| failed | 不可恢复或重试耗尽 | 保留证据与回执、可人工新request接续 |

不要在状态表再存running/partial_retry_pending等并行状态；对前端旧字段可由新status与单元回执计算投影。租约领取/续租/发布均CAS；无有效lease不能外发或落库。网络、模型与全文处理不得放写锁内。

幂等守卫先读schedule_key状态与next_retry_at，终态同slot是索引读取，不做_collect_snapshot。失败阶段独立恢复；没有把review.run是否返回True当唯一下游触发条件。

租约时长覆盖单次有界请求，跨多批阶段通过现有scheduler心跳续租；request_deadline不得越过lease安全余量。崩溃回收旧租约后，旧worker即使晚返回也因token失配不能覆盖新结果。两进程共享SQLite也须成立。

D：run_attempts复用jobs.attempts上限，恢复退避复用jobs.backoff_minutes/backoff_max_minutes（当前默认12次、1～60分钟）；物理请求仍受各阶段夜间帽约束。总deadline取下一档位与slot_max_age_hours截止的较早者，超时未完成单元显式转下轮待评，不能无限保留running。终态skipped只允许在授权/模型条件版本改变时轻量重新判定，不能以每分钟快照检测“有没有变化”。

### 8.2 预算与重试的最小正确契约

沿用ReviewAttemptBudget扩展为有attempt_id的reserve/settle，而非各业务复制finally。

| 结果 | 物理尝试计数 | Token/费用账务 |
|---|---|---|
| 本地校验/授权/预算拒绝，未外发 | 不计outbound | 原预留回收，无供应商费用 |
| 已发送且有usage（包括空正文/JSON错/截断） | 计1 | 按实数结算；格式失败不能退款 |
| 明确provider拒绝且确认无生成（如可验证429响应） | 计1，受重试帽 | 释放生成预留，记录reject；不能假定所有429绝无费用 |
| 发送后超时/连接中断/无usage | 计1 | usage_unknown，保留保守上界或独立unknown预留；对账后释放 |
| 在途取消/进程崩溃 | 计1或发送状态unknown | 恢复任务核attempt状态，不直接重置为零 |
| 主备切换/同模型再试 | 每次各计1 | 同slot共享额度；请求级别不能把多attempt记成1 |

Token预留需持久化唯一attempt，结算只能成功一次；requests_used不回退，另记录成功数。实际Token、reserved、unknown是不同账目，可由attempt聚合导出，不再把tokens_used同时解释为三者。

attempt账本最少含attempt_id主键、run_id/unit_id、实际模型与路由配置版本、预留时间、发送状态、provider_request_id（如有）、est_input/max_output、实际usage可空、usage_state、reservation_state、error_class、settled_at。before_send原子校权并预留，结算以未结算状态CAS；同attempt重放只能返回已有结算。ModelProviderError保留的provider_status用于分类，不能把统一包装后的HTTP 502当供应商原始状态。未知用量进入待对账队列，不能按错误字符串猜零计费。

保留夜间有界成本防线并配置化，默认先维持现值；若16k输出导致预留无法装入，返回可解释budget_deferred，按实际容量/成本评估后调参，不能自动无限增额。长远删除Token帽的前置是全局已能预留输入+输出最大费用、支持未知价保守回退并验证并发；当前budgets.py:113–142不满足。

阶段调度公平：成功/合法空结果unit立即完成；有限额度按持久化队列交替推进stage1/stage2，不能每天因为证据新增把已完成unit全部清零，长期饿死stage2。其unit_key由目标+本目标证据指纹定义，不由整个领域无关新评价改变。

巩固、调优、寻源的attempt都需同parent_run可追踪；现有推荐走source_recommendations.py:170的invoke_pool_model，调优走invoke_bounded_review，不能声称同app=sleep已共享12次夜间帽。第一期保留各阶段既有有限请求约束，统一底层预算与计量原语；若新设整晚总帽，必须由同一attempt集合派生，不能再加一个互相漂移计数器。

T2修复只采用能力检测与输出预算适配，记录finish_reason、reasoning/output usage、正文字符数、解析错误。max_tokens截断时缩批/使用已授权足够输出模型；不在业务代码硬编码供应商名字或强迫关思考。配置更改需由后续实际attempt证明生效。

### 8.3 L1排除安全与历史恢复

D：优先修共用候选验证器，preview、生成、apply三处复用：

1. 保留全部有效人工正评保护，并按**与实际L1相同匹配器及同等文本范围**回放；标题/摘要/全文覆盖分别统计，缺正文不能填“0误杀”。
2. 本地只做规范化、原文命中、独立作品去重、有效反馈/反例、显式保护配置、来源hostname等确定性核验。
3. 语义泛化交给结构化模型输出noise_type、scope、evidence_refs、counterexample_check。银池筛除只能辅助诊断，不能替代人工负评，不能把too_shallow主题硬排除。
4. 第一批只让有≥3篇独立有效人工irrelevant证据、无正例冲突、可原文定位的精确噪音项成为硬排除候选；其他建议保留为软提示/改词参考，不开放force绕过隐私与证据有效性。
5. 同域没有正例/样本不足时显示coverage不足，默认不勾选硬排除；不能用“正例N=0，命中0”宣传安全。
6. 保留用户明确手工策略；“模型+词表判断该词普通”不足以自动删除用户策略。已保存/暂存资料只能增加保护，不直接当high_value训练标签。

历史治理由人工逐词查看：配置当前revision、batch delta、最后手改revision、命中候选样本与实际相关性。撤回只移除仍属该delta的词，不覆盖后续手改。当前revert只重开近窗口匹配reason的裁决（sleep_tuning.py:1959–1971），更老影响须单独预览并分批恢复；不删除历史审计，新增superseded状态/重评任务并记录上一次裁决。本次调查没有执行此动作。

UI文案采用：“已知有效正评N篇，文本覆盖M篇，命中K篇；未核验部分U篇”，而非“0误杀通过”。N=0单列证据不足；真实异常放面板摘要和页内提示，不藏在折叠明细。

### 8.4 规则的影子与正式收益

保留现有first-party、逐字原文、typed criterion、独立作品、有效反馈门禁，统一Scope v2入口。无需无条件删除整个evaluate_sleep_evidence：先把“方向配置必需”拆成scope判定与语义证据判定，再看调用图是否真可删旧辅助函数。

新规则状态：accepted_shadow → pending_holdout → improved / no_gain / rejected → expired或revoked。accepted_at首次接收固定；增加同规则证据不能把验证起点与到期日无限刷新。

- 当日用于归纳的文章排除出验证集；验证必须满足seen_at和feedback_at均晚于accepted_at，固定观察版本与作品身份；至少两正两负（沿用当前门槛）。
- 未达样本量显示pending，不强制开大boost；holdout中“未评价”不当负例。
- 使用同一纯评分器做baseline与candidate，记录pairwise和NDCG及精确分母。no_gain不晋级，负收益拒绝；缺数据不声称提高。
- domain空分支与跨分支规则按§7.2隔离，防止“同域”被当“同义/同任务”。同形异义、仅背景提及、不同被测对象等反例必须保留。
- 正式筛选prompt只包含improved且证据仍有效规则（保留taste.py:1793–1800），简报同一准入。记录rule_id、引用哈希、scope、真实加分与启用版本。
- 每次公开反馈/撤销事件、后续睡梦均可触发有限holdout检查；不是只等新增归纳规则才重评旧影子规则。

### 8.5 供给缺口、合流与负反馈公式

SupplyGap v2字段为gap_id、scope、window、profile_revision、criteria_version、collected_unique、screened_unique、selected_unique、evaluated_unique、positive_unique、active_sources、healthy_sources、collection_errors、classification、authorized_public_context、evidence_fingerprint。

分母必须分开：精选率=selected/screened；人工正评率=positive/evaluated；反馈覆盖=evaluated/selected（分母0返回unknown）；来源健康还须区分采集失败与内容低质。同作品跨源只算一篇，源贡献可多归属但总量不能相加。

计划10/2/5/1阈值仅为待验证初始策略，不能固化成业务真理。连续低供给且采集链健康可判supply_shortfall；反馈覆盖不足判insufficient_feedback；来源故障判collection_failure，先修采集；单一来源只是韧性提示，不能每天触发模型加源。

原设计要求同步修改source_focus与recommend_due，以完整gap_id/漏斗身份去重并保留外网授权。F02 已将领域缺口的 v3 身份、逐域授权、发送/存储/读取门禁贯通；全漏斗 SupplyGap v2 指标及其余分类仍未完成（见 §14.1 F02、§14.2 A8）。新候选仍须真实试采成功后由用户启用，不因睡梦自动登记即active。

补搜合流分两步：先产出expansion并给editable来源只读使用，同时统计原补搜任务覆盖的目标中有多少能由该来源query承接；可承接且人工确认后再停新建旧任务。固定流、无query或研究补证不能承接时保留原独立授权入口，不强迫改RSS URL。停止旧执行器时pending/running任务显式标retired/迁移目标并处理租约，旧结果可读，旧auto_search键明示已退役，禁止静默吞配置。

关键词负权第一期不改。原因：_apply_replay_gate的base_state/candidate均保留new_payload.keyword_feedback（taste.py:1904–1905），只剔除new_concept_keys并拟合calibration；因此当前gain=0不能裁决关键词公式好坏。后续独立实验先将keyword变更在baseline恢复为prev值，按时间留出评估受影响同scope候选，只有正例保护与净收益成立才改公式。不得为让权重达到-0.2而验收，也不把背景率扣除视为数学错误。

## 9. 兼容迁移、灰度与回滚

D：本次不执行，下列是开发/运维人工步骤。

1. **记录基线**：固定代码哈希、应用配置revision、schema版本、库路径/实例ID；做一致性SQLite备份（包含WAL语义），不可直接复制活动db后声称完整。
2. **增量Schema**：新增运行/attempt必要表与唯一索引；草案/规则/产物带schema_version。保留旧结果只读，不DROP，不无期限支持两套写入协议。
3. **旧草案**：无v2指纹/截止/证据覆盖/授权版本者只读展示并标需重新生成，不能自动迁移为可应用；旧apply payload返回版本过期明确错误。
4. **旧预算桶**：保留legacy UTC账目，不把当天已消耗次数清零。切换当晚从可关联attempt扣除已花费；不能可靠分摊时先保守冻结新模型尝试至下个slot，人工可审查解除；不双扣、不免费重置。
5. **旧规则**：两条自然语言旧规则没有typed证据链，保持历史可读、不得升格为improved。合法旧方向规则按可证明映射迁移为shadow；无映射维持旧只读，不借迁移扩大scope。
6. **旧反馈**：按§7.3有限一次v2回执重评；不改原评价、observed_reading、material_revision或queue历史终态。
7. **灰度次序**：先只观察运行账本和新scope离线判定，再允许匿名归纳影子产物，再允许人工应用安全建议，最后考虑退役补搜。各阶段都能关闭本阶段外发/应用，不新增一页常驻复杂开关。
8. **回滚**：停止新阶段领取租约，等在途结束或撤回授权；保留所有账本。应用改动用revision保护的delta撤销；画像以新版本重新投影，不能恢复整个旧库覆盖后续反馈。
9. **旧代码回退**：只有确认旧版本能忽略新只读字段且已停新写入才允许；否则维持新代码关闭相应功能，禁止盲目降级双写。
10. **保留/清理**：原文引用沿既有资料生命周期；运行/attempt元数据建议保留90天、去标识聚合再归档；幂等回执覆盖客户端最长重试期（建议30天），超过期拒绝重用旧draft，不因清理允许旧请求重放。具体期限为D，实施前与现有清理策略合并，不另造定时器。
11. **隐私审查**：公开快照排除运行报告、含私有名称的诊断与配置；仅凭文档名或“已脱敏”声明不能自动公开。本文件也未经公开发布授权。

## 10. 可观测性与业务收益验证

每条阶段与请求日志共同带workspace_instance、parent_run_id、run_id、slot_at、sleep_day、stage、unit_id、attempt_id、trigger、schema/prompt/config版本、input_fingerprint、实际model_uid、耗时、stop_reason、结果/降级reason_code。无正文/全URL/凭据；原文以hash与受控本地定位关联。

| 指标 | 分子/分母 | 期望/告警 |
|---|---|---|
| 计划完成率 | 截止前终态阶段数/应运行阶段数，skipped原因另列 | 不把no_model记失败，也不藏partial |
| 调度延迟/补跑 | started_at-slot_at；恢复后到claim耗时 | 单独区分晚开机与正常延迟 |
| 空转量 | 无输入变化仍重建快照/写草案次数 | 终态同slot应为0 |
| 归纳准入漏斗 | 有效公开反馈→同版原文→独立配对→模型→通过规则→晋级规则 | 每层独立分母/拒绝原因，首夜允许0 |
| 请求可靠性 | valid_json、empty、truncated、provider_reject、unknown / 物理attempt | 同一attempt只计一次；显示阶段而非仅app |
| 成本账务 | known_used、reserved、unknown；供应商对账差 | 不以预留当实耗，unknown不静默0 |
| 排除安全 | 已知正评命中/有效保护正评；可判定误杀/人工复核命中 | 未复核不列误杀率，覆盖不足单列 |
| 应用闭环 | applied、conflict、stale、idempotent_replay / 提交数 | 回执与配置delta一致，后效队列可恢复 |
| 改词收益 | 新旧可执行性、unique候选、精选率、人工正评率与覆盖 | 同源/同窗/同成本、独立反馈；不只看count |
| 规则收益 | 正式命中/eligible候选；留出N、pairwise与NDCG差 | 有效反馈后再判断；小样本不宣称净增益 |
| 供给健康 | 每域供给/筛选/评价漏斗与错误率 | 无反馈≠无好文；未授权不外发 |

UI沿用现有面板：顶层显示“本地巩固：复盘N；模型：未触发（原因）/成功/部分；新增规则待验证M；调优：待确认K”。局部错误、重试时间、过期草案在摘要可见。使用语义主题变量，默认深色与body.theme-light Morning Pearl均覆盖，桌面/平板/手机保持可读、按钮可点、横向不溢出；关闭面板无需填写反馈。

## 11. 原始按依赖拆工计划（当前状态见 §14）

下表保留原审计提出的拆工范围，不再代表全部未完成待办。`6539787` 对其中若干任务作了部分实现；不得把 F01–F10 修复外推为全表完成。当前逐项状态及尚缺工作见 §14。后续改动仍按 AGENTS.md 先报价、逐行自审和对账。

| 任务 | 依赖 | 文件范围与具体交付 | 完成证据 |
|---|---|---|---|
| A0 证据/口径锁定 | 无 | 发布本报告的本地审阅版；确定隐私边界、scope空分支策略、预算未知结算策略 | §2快照、原文hash、设计选择记录；未获授权不扩大外发 |
| A1 夜间运行身份 | A0 | discovery.py、sleep_tuning.py、最小共享claim原语；新增tuning_runs迁移、slot与cutoff传参 | 重启/并发同slot只一owner；终态不_collect_snapshot；手动独立且同预算 |
| A2 attempt预算与T2观测 | A1 | settings.py、budgets.py、ReviewAttemptBudget、model_usage日志；持久attempt/settle | 成功/截断/429/超时/主备/崩溃均账务守恒，解析失败不退款 |
| A3 Scope与证据契约 | A0 | sleep_review.py、taste.py、taste_scoring.py、usage.py、discovery_preferences.py、briefing.py | 同一个共享scope函数贯穿生产/回放/消费，匿名载荷与语义反例均成立 |
| A4 历史有限重评与规则生命周期 | A1,A2,A3 | sleep_review.py、taste.py、迁移/回执；有界v2重评，shadow晋级 | 不清队列，合法空结果不反复调用；未来独立样本触发晋级/拒绝 |
| A5 L1共享护栏与历史影响预览 | A0 | sleep_tuning.py及既有L1匹配器、items版本读取；UI coverage | 全量有效正评保护不缩窄；人工负例准入；同匹配口径的预览与提交 |
| A6 草案与确认原子闭环 | A1,A2,A5 | sleep_tuning.py、api/sleep_tuning.py、SleepTuningPanel.tsx、types.ts | 强制v2指纹/幂等；trial绑定；全批前检；持久后效和冲突可见 |
| A7 正向artifact合流 | A3,A4,A6 | sleep_review.py、sleep_tuning.py、对应types；保留scope与有效引用 | 同轮可关联、不重复计票，撤回/过期信号不注入；固定流不误改 |
| A8 领域供给缺口 | A1,A3 | sleep_review.py source_focus、discovery.py recommend_due、source_recommendations.py | SupplyGap v2消费者齐全，分母清晰，未知反馈/故障不自动当低价值 |
| A9 分步退役与收尾UI | A7,A8 | discovery.py/sleep_review.py/DiscoverySettings.tsx/SleepLearningSummary.tsx、既有设计文档 | 先证承接覆盖，再退役旧任务；两主题三端、摘要不吞错；无消费者才删死码 |
| A10 关键词算法独立评估 | 不阻塞A1–A9；需A3 | taste.py、taste_scoring.py的对照口径和实验设计 | baseline恢复旧keyword，时间留出与正例保护；收益未证时维持旧公式 |

每项复核还须检查：≥4行相似重复、平行影子状态、锁内慢操作/TOCTOU、折叠UI吞错。现有Rule of Two要求预算/租约/收尾出现第二处时抽共享原语；不扩为全仓基础设施改造。

## 12. 人工验收矩阵（实现后仍待执行）

M＝最小复现；R＝回归；E＝端到端。均使用隔离测试库和可控stub；涉及真实供应商/外网/部署的验收需用户明确授权，不能污染现有库。

| 编号/层次 | 构造/操作 | 必须观察的预期结果 |
|---|---|---|
| V01 M/R | 00:30、07:59、08:01连续多拍，跨UTC午夜 | 同slot调优一次；UTC换日不重开夜间额度；终态不写草案 |
| V02 M/R | 机器15:20开机、停机跨多日、截止点恰好反馈 | 合法档位补跑；游标不漏欠账；[start,end)边界不重不漏 |
| V03 R | 改时区/档位、DST重复/跳时 | slot身份可审计；不覆盖旧日、不重复领取；展示原时区 |
| V04 M/R | 两服务进程+手动刷新并发；模型请求中kill | 一个owner；旧token不能发布；恢复仅做未完成unit |
| V05 M/R | review异常、补搜异常、tuning异常分别注入 | 各自终态/重试可见；其他阶段按有效输入继续，不能隐式吞异常 |
| V06 M/R | 有usage但空正文/JSON错/截断；2048与足够预算 | 全部实耗保留；stop_reason可定位；不假造成功、不无限加输出 |
| V07 M/R | 429明确拒绝、发送后超时无usage、主备各一次 | 尝试数1/1/2；已知拒绝释放生成预留；unknown保守保留；结算一次 |
| V08 R | 16k输出+低夜间帽，阶段1多域、阶段2多源 | budget_deferred解释清楚；没有无限费用；次轮按单元公平接续 |
| V09 M/R | 无方向的两篇同scope正评、有同版不同引文 | 可生成匿名scope组；出站无配置名称/私人问题/原文外数据 |
| V10 M/R | 47条有摘要但4条缺版本；同作品转载两篇 | 缺版本需可证明capture，否则不准入；转载不凑独立正例 |
| V11 R | 177条reviewed全无current，首次升级v2 | 不改历史状态；仅满足证据者有限重评一次；空结果不日复一日重调 |
| V12 M/R | 同域不同分支、空分支、分支改名、同形异义/背景提及 | 不串分、不自动整域放大；缺语义接地不加分；保留旧反例断言 |
| V13 R | 在途撤销反馈、转local_only、关闭模型或改画像 | 外发前/发布前拦截，旧结果不落有效产物；成本照实记录 |
| V14 E | 反馈→归纳shadow→未来两正两负→回放→正式筛选/简报 | 同run/rule/ref完整关联；只有improved正式命中；no_gain/rejected不加分 |
| V15 M/R | 45天及更老有效正评命中候选排除词，N=0域 | 旧正评仍保护；N=0标证据不足；无“0误杀通过” |
| V16 R | 银池仅模型判浅、单条负评、三篇人工irrelevant | 前两者不变硬排除；第三仍须原文命中、无反例/保护冲突 |
| V17 M/R | v2提交缺指纹/幂等、同键重试/换内容 | 缺字段拒绝；同键同内容同回执；换内容409，配置只写一次 |
| V18 M/R | 草案生成后撤评/补正文/改分支/改源；并发提交 | 指纹或revision冲突不写；保留用户草稿，错误在摘要可见 |
| V19 M/R | 无trial、失败trial、搜空、过期、query修改、profile_query | 均阻默认应用；成功同版回执才能提交；画像源仍走既有确认路径 |
| V20 R/E | 批次中一项源冲突；commit后回调前退出 | 默认全批不写；已commit后效可恢复且只执行一次，不谎报整体成功 |
| V21 R/E | 应用后手工改一词再撤销；历史7天外命中恢复 | 手改保留；仅属该delta项撤销；历史裁决保留、分批重评可追溯 |
| V22 R | 多轮同扩词/同文章，撤回其中一票，artifact过期 | 并集计数不膨胀；不满足门槛立即失效；不按域向不相干来源注入 |
| V23 R/E | 固定RSS、无可改query、旧pending补搜 | 不错误改URL；承接缺口可见；退役明确而非悬置/偷偷续跑 |
| V24 M/R | 低评价覆盖、高筛除、全采集失败、单一好源 | 分类unknown/内容问题/故障/韧性；不一律外发寻源 |
| V25 E | 真实新query试采→确认→新采集→筛选→人工反馈 | batch/source/query/material/revision链齐全；分母与成本可查；不因一篇搜到就宣称提纯 |
| V26 R | keyword只改变新状态，检查baseline/candidate | 对照确实只差关键词；原公式与候选比较，不验固定-0.2数值 |
| V27 R | 升级旧草案/旧预算/两条旧自然语言规则，再回退功能 | 不丢反馈、不重置额度、不升级无证规则；新写停用后历史仍可读 |
| V28 E/UI | 桌面/平板/手机，深色与Morning Pearl，网络错误/部分完成 | 无溢出；错误与重试/待确认清楚；关闭不强制反馈；状态不靠颜色区分 |

人工流程应包含最小复现、相关回归、完整链路三层。自动测试/构建仅作为开发人员后续获授权操作，本文没有执行 `./run.sh`、pytest或npm build。

上线验收改为条件化：正常在线时阶段按预算和SLO完成，晚启动有可解释补跑；无可用样本时no_evidence/skipped正确即可；有合格证据才期望模型请求；预算/授权不足允许deferred，不能要求首夜rules与expansion必须非空。先核安全与一致性，再用后续独立反馈验证业务收益。

## 13. 原始静态自查与尚缺证据（实施后补记见 §14）

原只读审计检查了：七日入队和=135、articles和=140、effective和=61；六轮回放中2非零；队列126+36+11+4=177；批次4行/3id；59命中不当误杀；主库与安装库分别统计；时间换算UTC+8；任务A0–A10与验收V01–V28覆盖调度、预算、scope、迁移、确认、反馈、恢复和UI。

仍缺：

- 每次历史进程代码/提示词/完整输入输出快照与trace_id；不能重建全部物理attempt或证明诊断副本的测试成绩。
- 原排除词首次写入、每个历史草案和用户修改过程；不能把59命中全归调优，也没有人工确认误杀的完整分母。
- provider原始finish_reason、reasoning计量、账单与未知usage对账；不能证明无读数失败零计费或新16k/备模已经恢复。
- 全周逐夜recommend历史结果，当前作业表只有最新行；不能宣传七晚寻源均有同一结果。
- 新规则晋级、改词应用、后续新材料人工反馈的真实闭环样本；所有收益阈值和迁移容量仍需隔离验收与授权灰度。
- 当前公开快照策略是否排除此文件；本轮不提交、不修改隐私清单。

原始审计足以解释当时证据与设计选择；实现状态和仍待完成的部分以 §14 为准。收益、阈值、留存期限、退役步骤及运行结果仍须按设计条件验收，不能以静态可行性代替生产证据。

## 14. 代码实施状态更新（提交 `6539787`）

本节对照当前源码与代码修复交付，更新 F01–F10 和原拆工 A0–A10。F 编号是代码审查问题，A 编号是原方案任务，两组编号不一一对应。提交 `6539787` 之后的 `25af7c8` 仅整理设计文档；以下代码位置以该实现树为准。它们证明源码路径已改，不证明已部署、迁移或完成端到端运行验收。

### 14.1 F01–F10 修复映射

| 编号 | 当前实现与源码位置 | 状态边界 |
|---|---|---|
| F01 私有来源展示名外发 | 阶段 2 主/兄弟来源载荷去除本地展示名，备选模型复用脱敏单元；`sleep_tuning.py:1400,1405` | 已修代码路径；模型供应商实际收包仍待验 |
| F02 领域推荐授权与回执 | 领域缺口采用 `domain-gap-v3`；方向缺口仍走原方向授权；发请求、保存、读取共用当前有效性校验；`discovery_lineage.py:110–133`、`discovery.py:686–738,807–814` | 已修领域缺口链；撤权/重试运行场景未实测 |
| F03 正向扩词证据链 | 生产/读取共用抽取，要求同版原文接地和至少两篇独立作品；按真实时间、有效反馈、范围、期限重算并进入指纹；`sleep_review.py:1605–1621,1954`、`sleep_tuning.py:425–478,787` | 已修代码准入与失效链；模型效果及整轮材料验证未做 |
| F04 分支筛选/排序范围 | 共享 `rule_branch_matches`；未知分支保留为未知并用条件提示，人工方向规则沿用既有通用语义；`taste_scoring.py:217–230`、`intelligence.py:592–601` | 已统一实现契约；排序产出质量待验证 |
| F05 部分失败重试 | 尚有失败时保持 `partial`；旧 `partial_retried` 草案仍有待重试标记时恢复重试；`sleep_tuning.py:1759–1765,1787–1804` | 已修状态判断；退避与次数上限待故障注入验收 |
| F06 历史零送模补评 | 只挑可证实合格旧反馈，按完整配对组每批最多 100 条并用迁移回执幂等；`sleep_review.py:445–579,581–603,1147–1150` | 代码已加入；尚未对生产库执行迁移/补评 |
| F07 过期执行者与并发 | 手动/定时共享租约，发送前及发布前复核 token、证据和授权；收尾按 token 释放，在途用量仍结算；`sleep_tuning.py:1611–1632,1634–1645,1716–1723` | 已修 owner 栅栏；跨进程、崩溃和供应商去重未实测，未承诺供应商 exactly-once |
| F08 普通改词试采 | 服务端必须找到同来源、同 revision、同 query 的成功非空试采回执；画像派生 query 保留画像确认入口；`sleep_tuning.py:1882–1915,2051–2076` | 已修服务端门禁；API/UI 端到端未验 |
| F09 旧预算切本地时钟 | 旧 UTC 预算行一次归档并写版本标记；有近期开销时推迟切换夜新增调用，常规预算归属本地睡梦日；`sleep_tuning.py:269–298` | 代码已加入；生产库未迁移，重启/跨午夜未实测 |
| F10 菜单滚动回拉 | 居中 effect 依赖挂载状态和领域筛选，不再依赖每次更新的坐标对象；`DiscoverView.tsx:395–400` | 已修代码依赖；浏览器、三端和双主题未验 |

### 14.2 原任务 A0–A10 状态

| 原任务 | 当前状态 | 尚缺工作 |
|---|---|---|
| A0 证据/口径锁定 | 文档基线已完成 | 运行证据、用户授权和验收仍须单独确认 |
| A1 夜间运行身份 | 部分实现：调优刷新租约覆盖手动/定时入口 | 尚无设计中完整的不可变 parent run、阶段单元检查点和固定 cutoff 执行账本 |
| A2 attempt预算与T2观测 | 部分实现：物理发送前预算/授权钩子与既有结算路径可用 | provider finish/usage 原始分类、持久 attempt 明细与 unknown 对账流程仍待补齐 |
| A3 Scope与证据契约 | 部分实现：推荐范围校验和正向扩词读取具备共享准入 | 尚未将统一 Scope v2 原语贯穿所有规则生产、筛选、排序、简报和反馈消费者 |
| A4 历史有限重评与规则生命周期 | 部分实现：历史零送模材料有界幂等补评，原影子准入/晋级门禁保留 | 迁移未执行；独立未来样本触发晋级/拒绝及失效后的消费者行为仍待验 |
| A5 L1共享护栏与历史影响预览 | 现有有效正评保护保留，本次未完成设计中的共享预览/应用链 | 精确匹配口径回放、历史命中影响展示及按用户改动差量撤销仍待做 |
| A6 草案与确认原子闭环 | 部分实现：扩词证据进入指纹，普通改词由服务端强制成功试采 | 全批原子前检、完整幂等提交协议和可恢复后效任务仍待补齐 |
| A7 正向 artifact 合流 | 部分实现：同轮引用、独立作品、失效期限和同日重试纳入扩词链 | 旧补搜任务承接覆盖评估与合流/退役尚未实现 |
| A8 领域供给缺口 | 部分实现：domain-gap-v3 授权、试采、持久化和读取校验已接通 | 全漏斗分母、故障/反馈不足分类及完整 SupplyGap v2 仍待实现 |
| A9 分步退役与收尾 UI | 未完成：本次仅修复发现页菜单滚动回拉 | 旧补搜/寻源任务退役与完整 UI 三端双主题验收仍待做 |
| A10 关键词算法独立评估 | 未完成，本次未改负权公式 | 需用隔离时间留出和有效正评保护验证净收益 |

### 14.3 实施后静态检查与未验证项

本轮 F01–F10 增量修改涉及 9 个生产文件，合计 `+318/-99` 行；它不代表 `6539787` 中所有既有改动的总量。8 个修改的 Python 文件 AST 解析通过；Ruff 对照修改前后均为 37 项既有诊断、无新增项；`git diff --check` 通过。前端只做源码/事件依赖检查，未运行 TypeScript 编译或浏览器。

未运行测试、编译、业务或真实模型请求，未执行数据库迁移、补评或预算切换。V01–V28 仍作为后续验收矩阵；优先核验授权撤回与来源外发、旧库幂等补评、租约失效时的在途结算、切换夜预算，以及扩词撤评/过期后草案失效。影子规则正式晋级、改词后新材料和反馈收益、补搜合流、三端双主题也仍缺真实闭环证据。

