# 睡梦巩固 / 睡梦调优 诊断定位文档

| 项 | 内容 |
|---|---|
| 日期 | 2026-12-15 |
| 用途 | 交给后续代码代理**定位与修复**。只记录现象、证据、根因、验证方法；修复方案标注验证状态 |
| 代码基线 | `master a25d249`；睡梦相关源码在工作区无改动，文中行号均按此基线 |
| 数据来源 | 生产库 `.data/runtime.sqlite`（只读连接）；服务日志 `logs/mica.log`（8961 实例）；`/tmp` 隔离副本实测 |
| 数据快照时间 | 2026-12-15 08:26–09:25（北京时间）。库内时间戳多为 **UTC**（比北京时间慢 8 小时） |
| 本文范围 | `sleep_review.py`（睡梦巩固）、`sleep_tuning.py`（睡梦调优）、`discovery.py` 的 `sleep_due` / `recommend_due` 及其下游 |

---

## 0. 结论速览

| 编号 | 问题 | 影响 | 根因位置 |
|---|---|---|---|
| C1 | 睡梦巩固的模型归纳**零调用** | 软规则归纳从未发生 | `sleep_review.py:306` |
| C2 | 规则生效链同样以「方向」为主键 | 即使归纳出规则也不会生效 | `taste_scoring.py:219,276`、`discovery_preferences.py:590-625`、`taste.py:2006` |
| C3 | 补搜线索休眠 | 自动补搜 12-03 后为 0 | `sleep_review.py:1515,1769` |
| C4 | 夜间 AI 寻源空转 | 每晚跑但不调模型、产出 0 | `discovery.py:759-784` |
| C5 | 评价被消费后不可恢复 | 历史评价对归纳永久无用 | `sleep_review.py:1718`、`:310` |
| C6 | 界面状态误导 | 零调用显示成"本地巩固完成" | `SleepLearningSummary.tsx:24` |
| T1 | 睡梦调优在**每天 08:00** 触发，不在巩固之后 | 00:30 那轮永远没预算 | `sleep_tuning.py:1005`、`discovery.py:470-487` |
| T2 | 调优模型段几乎全败（正文为空） | 草案一直只有本地建议 | `settings.py:1776`、`model_reasoning.py:116` |
| T3 | 失败请求不退预算 | 限流也扣满预算 | `settings.py:1893,1946` |
| T4 | 每晚预算写死 3.2 万 | 上限调大后阶段 2 排不上 | `sleep_tuning.py:175` |
| T5 | 睡梦路由单模型、重试 0（08:26 时） | 限流即失败 | `model_pool` 设置 `apps.sleep` |
| T6 | 已应用的排除词误杀正文 | L1 硬过滤掉对题文章 | `sleep_tuning.py:665-671,262-313` |
| T7 | 调优每分钟重算快照并重写草案 | 后台空转 | `discovery.py:483-487`、`sleep_tuning.py:1379` |

C1–C5 是同一个根：**整条睡梦学习链以「发现方向」为主键，而该字段默认为空**。T1–T5 是调优模型段的连环问题。

---

## 1. 机制速述（现行代码）

### 1.1 睡梦巩固 `SleepReview`（`backend/mica/knowledge/sleep_review.py`）

入口 `run()`（`:1531`），每晚由 `DiscoveryService.sleep_due()`（`discovery.py:470`）触发，档位时间默认 00:30。

1. **入队** `_ingest_queue`（`:930`）：把新产生的公开评价（高价值 / 有用 / 太浅 / 没用）写入 `sleep_review_items`。
2. **分组送模** `_review_groups`（`:288`）：同一「方向」下 ≥2 篇互相独立的正评、都带原文证据句，才成一个组送模型。模型只返回 `{"rules":[...]}`，每条规则须引用原文逐字引文，本地 `_decode`（`:1905`）再核验。
3. **落库**：通过的规则（每晚 ≤2 条、30 天过期）和本地统计一起经 `taste.consolidate_from_sleep`（`taste.py:2037`）写进品味模型；提交前用近 30 天 120 条已评样本做反事实回放。
4. **善后**：ROI 冷却（`_audit_recent_query_roi` `:583`）、来源体检（`:623`）、方向体检（`:675`）；`auto_search` 开启时按计划补搜（`_local_search_plans` `:1501` → `collect_due` `:1991`）。

实际生效参数（`backend/mica/config/defaults.toml`，无 `runtime.toml` 覆盖）：

| 参数 | 值 | 位置 |
|---|---|---|
| `sleep.max_calls_per_night` | 4 | `defaults.toml:43` |
| `sleep.max_item_attempts` | 5 | |
| `sleep.tuning_window_days` / `tuning_cooldown_days` | 7 / 14 | |
| `schedule.slot_max_age_hours` | 24 | `defaults.toml:5` |
| `workers.scheduler_interval_seconds` | 60 | `defaults.toml:50` |

策略开关（库内 `workspace_settings.key='discovery'`）：`enabled=true, time=00:30, use_model=true, auto_search=true, tuning_enabled=true`，时区 `Asia/Shanghai`。默认值见 `discovery.py:92`。

### 1.2 睡梦调优 `SleepTuningService`（`backend/mica/knowledge/sleep_tuning.py`）

由 `sleep_due()` 在巩固之后调用 `run_if_due()`（`:1480`）→ `refresh()`（`:1379`）。

- 扫近 7 天的筛选记录和评价，对三类动作出建议：领域排除词（前移到 L1 零 Token 硬拦）、检索源 Query 重写、低价值源屏蔽/降频。
- 本地规则先出一份；模型可用时再跑阶段 1（排除词 `_run_model_stage1_excludes` `:1057`）、阶段 2（改词 `:1147`），草案存 `workspace_settings.key='sleep_tuning_draft'`。
- 应用要用户在界面手动操作（`/api/v1/sleep/tuning/apply`），单事务，可按批次差量撤销。
- 每晚预算：`nightly_max_requests=12`、`nightly_max_tokens=32000`（`sleep_tuning.py:174-175`，`main.py:316` 构造时未覆盖），记在 `sleep_tuning_budget` 表。

### 1.3 调度

`main.py:425` 注册「每日睡梦」调度器，每 60 秒进一次 `sleep_due()`。`_daily_slot()`（`discovery.py:150`）返回最近一个未过期的档位，有效期 24 小时，所以**同一档位全天每拍都命中**。

---

## 2. 睡梦巩固

### C1 模型归纳零调用

**现象**：近 7 夜（12-09 至 12-15）共 135 条评价入队，模型调用 0 次，状态全是 `rules_only`。

| 夜 | 状态 | 入队 | 模型调用 |
|---|---|---|---|
| 12-09 | rules_only | 47 | 0 |
| 12-10 | rules_only | 29 | 0 |
| 12-11 | rules_only | 19 | 0 |
| 12-12 | rules_only | 28 | 0 |
| 12-13 | no_evidence | 0 | 0 |
| 12-14 | rules_only | 3 | 0 |
| 12-15 | rules_only | 9 | 0 |

日志：`2026-12-15 00:30:27 [Sleep Review] consolidate rules_only | day=2026-12-15 ingested=9 reviewed=9 pending=0 effective=2 requests=0`。
唯一一次调用在 12-08（协议重写前的旧代码，`attempts=3, requests=1`）。

**证据**：
- `sleep_review_items` 共 177 条，`direction_id` 全空；状态全部 `reviewed`。
- 评价分布：没用 126、有用 36、高价值 11、太浅 4。
- 画像 5 个历史版本的 `discovery_directions` 全为空（`profile_configs` 表）。当前画像只有领域 `交换芯片技术`、`AI工程学`。
- 评价证据本身带信息：47 条正评全部带领域，其中 32 条带 `topic_branch`（专题分支）。

**根因**：`_review_groups` 的门槛是方向，不看领域。

```python
# sleep_review.py:304-307
for scope, current in pending.items():
    direction = directions.get(scope[1]) or {}
    if direction.get("domain") != scope[0] or not direction.get("sleep_public_name"):
        continue
```

`scope` 是（领域, 方向 id, 专题分支）三元组；方向为空时 `directions.get("")` 为空，直接 `continue`。组数恒为 0，`run()` 不进送模循环（`:1629`），`terminal_status` 保持初值 `rules_only`（`:1567`）。

**方向的来源**：画像里一个可选列表，入口在引导页"身份"步的"高级偏好（选填）"（`OnboardingIdentity.tsx:161` → `DiscoveryProfileEditor.tsx`），每个方向另需手填"睡梦可公开的方向名"（`:201`）。预设角色自动带出的方向不带这个字段（`discovery_preferences.py:71`，推断方向恒为空）。引导结束后前端没有第二个编辑入口（`discovery_directions` 只出现在 3 个引导相关文件）。

**影响**：模型归纳这条链对没手填过该字段的用户默认是关的。

**修复方向**：
- 【已在隔离副本验证】归纳范围改为取自阅读反馈自身：`（领域, "", 专题分支）`，发给模型的范围名用分支名或领域名。详见第 4 节。
- 【需产品决策】补搜和寻源同样依赖方向（见 C3、C4），不在上述改动范围内。

### C2 规则生效链同样以「方向」为主键

C1 只修分组不够。即使产出规则，下面五处仍按方向挂键，没有方向的规则或候选拿不到加分：

| 环节 | 位置 | 现行逻辑 |
|---|---|---|
| 规则入库 | `sleep_review.py:1795`、`:1971` | 终检要求方向的 `sleep_public_name`；规则作用域取自样本的方向 |
| 规则索引 | `taste_scoring.py:276` | `if (direction and ...)`：没有 `direction_id` 的睡梦规则不进索引 |
| 候选匹配 | `taste_scoring.py:219-226` | `if not direction: return []`：没有方向的候选直接不匹配 |
| 加分准入 | `discovery_preferences.py:586-625` | 方向门：须命中方向词并找到方向依据句，否则返回"未命中规则方向" |
| 回放验证 | `taste.py:2006` | 留出样本按 `(domain, confirmed_direction_id)` 精确匹配 |

加分本身是 `taste_scoring.py:434` 的 `0.35 * sleep_scale`。调用侧在 `briefing.py:873`（简报排序）和 `taste.py:1992`（回放）。

**验证**：在无方向的画像上，任取一条 `editorial_rules` 里 `origin=sleep` 且带 `criterion` 的规则，调用 `taste_scoring.prepare_taste_lookup(state)["sleep_criteria"]`，键不含 `(领域, "")`。

**修复方向**：【已在隔离副本验证】五处统一改键为 `（领域, 专题分支）`；准入只保留"显式校准反例不放行"。代价见第 4 节：三道建立在方向词上的防护会消失（同形异义、背景提及、子任务对齐），由专题分支隔离加原文引文核验替代。

### C3 补搜线索休眠

**现象**：`sleep_review_queries` 只有 2 行（`run_day=2026-12-03`，已采集），`supplemental_searches` 2 行；12-03 之后为 0。

**根因**：补搜以"方向的公开检索词"为底稿。

```python
# sleep_review.py:1515
if len(items) < min_votes or not baseline or not direction.get("public_search"):
    continue
```

`baseline` 是方向的 `query`，且要求方向开过"允许用以上词公开检索"；`run()` 里再校验一次（`:1769`）并要求 `approved_search_scope`（`:1772`）。

**相关事实**：库内 13 个 `tavily_search` 来源全部未绑定方向（`config_json` 无 `profile_query` / `direction_id`）；471 个采集批次的方向归因字段全空。即使去掉 C1 的方向门槛，补搜仍然没有底稿可用。

**修复方向**：【需设计决策】改成按实际来源触发，例如以采集到高价值文章的检索源现有检索词为底稿拼共现术语。

### C4 夜间 AI 寻源空转

**现象**：`discovery_jobs` 的 `recommend` 任务每晚 00:30 正常完成，但结果 `raw_count=0, verified_count=0, model_uid=''`，产出 0 条；`discovery_source_gap_runs` 0 行。

**根因**：夜间寻源只在没有"新鲜缺口"时不调模型，而缺口来自方向体检。

```python
# discovery.py:759-784（节选）
focus = self._review_focus(config["value"])        # = sleep_review.source_focus()
fresh = {... for gap in focus if gap.get("suggestion") ...}
if fresh:
    result = recommend_sources_for_profile(...)    # 调模型
else:
    result = {"sources": feedback_sources, "model_uid": "", "raw_count": 0, ...}
```

`source_focus()`（`sleep_review.py:2032`）的缺口来自 `_direction_diagnostics`（`:675`）的 `shortfall` 项，后者按方向的采集批次统计两周产出；无方向时直接返回空列表。昨夜结果里 `direction_diagnostics.items = []`。

**对照**：手动"AI 寻源"走 `DiscoveryService.recommend()`（`discovery.py:651`），无条件调模型，可用。库内 `discovery_source_decisions`：adopted 1 / registered 9 / revoked 9。

**修复方向**：【需设计决策】触发条件改成按阅读反馈的产出，例如按领域统计各来源两周精选率与"没用"票。

### C5 评价被消费后不可恢复

**根因**：未进模型组的评价，当夜也会被标成已复盘。

```python
# sleep_review.py:1717-1726（节选）
UPDATE sleep_review_items SET status='reviewed', reviewed_day=?, attempts=attempts+1 ...
```

`all_samples` 由本地样本和模型样本合并而成（`:1691`），分组为空时全部按本地样本落库。已复盘项 30 天内可作"第二篇"旧证据，但配对按三元组精确匹配（`:310`），存量项方向为空，将来带方向的新正评配不上。

**影响**：现有 177 条评价在现行代码下对模型归纳永久无用。若按 C1 修复方向改成按领域/分支分组，它们重新可用。

### C6 界面状态误导

`SleepLearningSummary.tsx:24` 把 `rules_only` 显示为"本地巩固完成 · 0 模型 Token"，`:101` 同时显示"复盘完成 N"。读起来像成功，没有任何"未启用模型归纳"的提示。

### 其他观察（非阻断）

- **回放闸门**：每晚评估 120 条样本，12-11、12-12、12-14、12-15 增益均为 0.0（12-09 为 0.0244，12-10 为 0.0317）。
- **关键词负反馈**：24 条，按文章数最多的 10 条权重在 −0.029 到 0 之间，对排序基本无影响。
- **遗留规则**：品味模型里有 2 条 12-08 旧协议留下的自然语言规则（作用域 `AI工程学`，2027-01-07 过期），缺 `accepted_at` 与 `evidence_refs`，不满足 `taste.py:1957` 的候选条件，回放从不评估。
- **12-12 报错**：日志有 11 条"后台任务 每日睡梦 执行失败"，查看的最后一条堆栈是 `sqlite3.OperationalError: unable to open database file`，全部位于 12-12 15:20 之前的日志段（服务反复重启期间），之后未再出现。
- **来源体检**：每晚产出 3 条高筛除率来源的提示，仅存结果，无后续动作。

---

## 3. 睡梦调优

### T1 调优在每天 08:00 触发，不在巩固之后

**现象**：所有睡梦模型的调用日志都落在北京时间 08:00–09:11，00:30 那一轮没有模型调用。预算表每行的更新时间都在 UTC 零点后。

| 预算日（UTC） | 请求数 | Token | 最后更新（UTC） |
|---|---|---|---|
| 2026-12-15 | 4 | 30939 | 00:01:55 |
| 2026-12-14 | 4 | 29753 | 01:11:45 |
| 2026-12-13 | 4 | 29490 | 00:04:37 |
| 2026-12-12 | 4 | 29544 | 07:24:56（当天 15:20 才重启） |
| 2026-12-11 | 4 | 30661 | 00:28:43 |

**根因**：两处缺陷叠加。

1. 预算按 UTC 日期分桶，北京时间 08:00 换桶清零：

```python
# sleep_tuning.py:1005
day = _now()[:10]
```

2. 调优没有排在巩固之后，全天每拍重入：

```python
# discovery.py:470-487（节选）
slot = _daily_slot(stage["time"], zone)
if slot:
    self.sleep_review.run(...)
    ...
    if self.sleep_tuning is not None and stage.get("tuning_enabled", True):
        self.sleep_tuning.run_if_due(use_model=stage["use_model"])
```

`SleepReview.run()` 自身有租约去重（`_claim` `:827`，已完成的夜直接返回），补搜按到期计划逐个处理；只有调优的 `refresh()` 没有"本轮是否已跑"的判断。

**机制**：00:30 巩固后那一拍，UTC 日桶已被前一天 08:00 的重入花光，调优在 `_reserve_nightly_budget`（`:959`）处被挡；08:00 桶一换，下一拍重入时预算恢复，模型段触发并再次花光预算，循环。

**修复方向**：【已在隔离副本验证，相关用例零回归】
- `SleepReview.run()` 返回"本次是否真的执行"，`sleep_due()` 只在其为真时调用调优。
- 预算桶改为跟随睡梦档位的本地日期（`DiscoveryService._sleep_day` / `sleep_day`），`run_if_due(day=...)` 一路传到 `_invoke_tuning_batches`；手动刷新接口同样取该日期。

### T2 模型段几乎全败（正文为空）

**现象**：日志中阶段 1 / 2 反复出现"模型返回正文为空"，偶见"JSON 无效"。当前草案 `mode=local`、`requested_mode=model`、`partial_retry_pending=true`，阶段 1 两个领域全失败，阶段 2 九个检索源全失败。

**根因**：睡梦应用的输出上限 2048 低于该模型的常态输出体量。

- `settings.py:1776`：请求输出上限取应用配置，08:26 时为 2048（模型本身支持 32768）。
- `model_reasoning.py:116`：`sensenova-6.8-flash` 登记为强制思考（`Control("effort", LEVELS, True)`），思考 Token 计入输出上限，且无法关闭（`_translate_effort`，`:304-305`）。
- 截断后正文为空，`settings.py:1551` 抛"模型返回正文为空"。

**证据**（`model_token_usage_daily` 的 `app='sleep'` 与日志）：
- 睡梦应用 26 次有读数的调用里，输出恰好 2048 的 19 次全部失败（正文为空或 JSON 无效）。未触顶的 7 次中，输出 1564 至 1866 的 6 次成功；另有 1 次例外（12-10 08:46:13，输出仅 6 Token、3.2 秒即返回空正文），属另一种失败，不是截断。
- 同一输入的自然对照：12-08 00:30 同一份 7099 Token 输入连发三次，结果为 2048 失败、2048 失败、1850 成功。
- 同模型在筛选应用（上限 16000）的 149 次调用：输出中位 1700、九成分位 3290、最大 6826，约 38% 超过 2048。
- 失败的"空正文"调用耗时 23 到 33 秒，说明确实生成了 Token 后被截断。

**状态**：本次排查期间用户已修改睡梦应用配置。截至 09:25：`max_output_tokens=16000`、`thinking=off`、`retries=1`。新配置下模型段是否恢复**尚未在生产观察到**：当天预算桶已用到 30939/32000，下一次机会在下一个预算桶。注意 `thinking=off` 对强制思考的 sensenova 不生效（`:304` 返回空参数），它仍会思考；对备模才生效。

### T3 失败请求不退预算

**根因**：发送前按"输入估算 + 输出上限"全额预扣，失败时若没有用量读数则不退。

```python
# settings.py:1893
attempt_budget.reserve(db, est_in + max_tokens)
# settings.py:1943-1946
used_in = result["input_tokens"] if result["input_tokens"] is not None else est_in
used_out = result["output_tokens"] if result["output_tokens"] is not None else max_tokens
attempt_budget.settle(used_in + used_out - est_in - max_tokens)
```

**证据**：12-15 预算记 30939 Token，用量表只有 2 次有读数共 14726（输入 10630 + 输出 4096），差 16213 是两次 HTTP 429 白扣的。

**修复方向**：【未验证】无用量读数的失败请求应全额退还预留。

### T4 每晚预算写死 3.2 万，与输出上限不匹配

`nightly_max_tokens=32000`（`sleep_tuning.py:175`）是按 2048 上限校准的。上限调到 16000 后，每次请求预扣约 2.1 至 2.3 万，每晚只够跑完阶段 1 的两个领域，阶段 2 排不上。

**性质**：【推算，未实测】按预扣公式计算。由于证据指纹每天随新评价变化，失败状态不会顺延，阶段 2 实际上一直排不上。

### T5 睡梦路由无兜底与限流

08:26 时 `apps.sleep` 只挂 `sensenova-6.8-flash`、`retries=0`。日志里该模型多次返回 `HTTP 429 resource pool tpm exhausted`（睡梦 12-15 08:01 两次；筛选 12-12 15:33、12-14 14:22 / 14:31 / 22:42）。这是供应商限流，与输出上限无关。

**状态**：09:25 时路由已加备模 `nvidia/nemotron-3-ultra-550b:free`，`retries=1`。备模切换是否生效未验证。

### T6 已应用的排除词误杀正文

**现象**：`sleep_tuning_batches` 共 4 条，全是领域排除词，0 撤销、0 改词、0 停源、0 冷却。

| 应用时间（UTC） | 领域 | 新增排除词 |
|---|---|---|
| 12-10 08:01 | AI工程学 | Token, Build, Learning, Transformer, Autonomous, GPU |
| 12-10 08:01 | 交换芯片技术 | Lumentum, MaxLinear, Place, Summit, Investing.com |
| 12-13 12:07 | AI工程学 | LoopsBench |
| 12-13 12:07 | 交换芯片技术 | manufacturing, NASDAQ, Job, SpaceX |

这些词是 L1 硬过滤。12-09 起命中数：learning 14、build 13、summit 12、autonomous 5、gpu 3、token 2、nasdaq 2、manufacturing 2、job 2、transformer / maxlinear / loopsbench / investing.com 各 1，合计 59 篇。抽样有明显的对题文章，例如 `Welcome Qwen 4: Cutting-edge intelligence on-device`、`Harness design for long-running apps · Anthropic`、`SpecEngineeringBench: Evaluating Coding Agents as Autonomous Specification Engineers`、`OCP Global Summit 2026 | TE Connectivity | Co-Packaged Copper at 448G`。

**根因**：放行护栏薄。

```python
# sleep_tuning.py:665-671
def _can_suggest_exclude(...):
    if low in existing_low or low in snap["protected"] or _cooldown_key(...) in snap["cooldowns"]:
        return False
    return not self._replay_exclude_term(term, snap["pos_by_domain"].get(dk, []))
```

只要求"对窗口内正评样本零误杀"。受保护词（`_extract_profile_context` `:262-313`）有一层来自方向锚点，无方向画像这一层为空；通用英文词容易通过。界面上的"0 误杀通过"标签（`_materialize_plan` `:1255`）因此说服力有限。

**未追溯**：learning / build / summit / transformer / autonomous 在 12-09 就已命中，早于 12-10 的批次记录，首次写入路径未查明；批次记录里也没有区分本地建议和模型建议。

**修复方向**：【需设计决策】收紧放行条件，例如要求跨窗口正评零误杀、通用词禁入、记录建议来源。

### T7 调优每分钟重算快照并重写草案

`sleep_due()` 全天每拍调用调优（见 T1）。指纹未变且无失败状态时 `refresh()` 走"unchanged"返回，但每次仍执行一遍 `_collect_snapshot`（7 天窗口全部候选）；处于失败状态时每拍还会重新物化并重写草案。观测到草案更新时间 08:26:34 → 08:30:35 → 09:24:57，每分钟一次。

**当前开销**：7 天窗口 278 行候选，可忽略；数据量大后需要处理。T1 的修复顺带消除。

---

## 4. 隔离副本实测记录

**方法**：把 `backend/` 复制到 `/tmp`，在副本里改代码并跑测试，不碰仓库和生产库，不调真实模型。测试集为 21 个睡梦相关文件共 284 个用例（入口同 `./run.sh`：`cd backend && python3 -m pytest`）。

**结果**：

| 版本 | 通过 | 失败 |
|---|---|---|
| 未改动基线 | 283 | 1（环境性：用例要读前端文件，副本里没有） |
| 套上改动 | 262 | 22（新增 21） |

**21 个新红的归类**：

- 机械修改 5 个，测试仍在用旧的调用方式或字段：
  - `test_sleep_prompt_contract.py` 4 个，`:20` 以四参调用 `_review_groups`。
  - `test_v018_fixes.py::test_f01_model_caps_and_backup_output_repack`，夹具用 `g["public"]`。
- 语义变化 16 个，是方向门的专项断言，分布在 11 个函数共 804 行：
  - `test_l1_guards.py` `test_homonym_never_enters_sleep_gate` 6 个参数化用例（同形异义门）。
  - `test_l1_direction_matching.py` 2 个（`:266`、`:384`）。
  - `test_sleep_prompt_contract.py::test_typed_sleep_rule_changes_near_tie_only_for_verified_evidence_in_scope`（`:148`）。
  - `test_taste_sleep_acceptance.py` 5 个（`:475`、`:582`、`:683`、`:1259`、`:1450`）。
  - `test_v5_1_taste_sleep_loop.py` 2 个（`:1133` 断言规则带方向 id；`:2208` 依赖按方向分成多组）。

调优相关用例（T1 修复）零回归。

**端到端验证**（无方向、带领域和专题分支的两条正评）：
- 旧代码 `_review_groups` 返回空；新代码成组，范围 `('AI工程学', '', '代码地图与影响分析（一手实现）')`。
- 发给模型的范围对象只有 `id / name / domain / topic_branch / available_rules`。
- 规则入库后 `direction_id=''`；同分支、一手来源、原文引文命中的候选匹配成功；其他分支、无引文、二手来源均不匹配。
- 准入在无方向时通过，显式校准反例仍拦截。

**副本里的改动清单**（生产侧 +72/−90，8 个文件）：

| 文件 | 改动 |
|---|---|
| `sleep_review.py` | 新增 `_feedback_scope`；`_review_groups(items, anchors, rules)` 按（领域, 分支）分组；组携带 `scope` 与 `name`；载荷范围对象带 `domain / topic_branch`；`_decode` 从载荷取作用域且方向置空；删除终检的公开名条件；`run()` 返回是否执行 |
| `taste_scoring.py` | 候选匹配与规则索引改键为 `(domain, "")`，去掉方向必填 |
| `discovery_preferences.py` | `evaluate_sleep_evidence` 只保留显式校准反例；方向规范化删除 `sleep_public_name` |
| `taste.py` | 留出样本按领域匹配 |
| `briefing.py` | 删除 `soft_direction`、`evidence_direction_id`、`ranking_scopes` |
| `discovery.py` | 新增 `_sleep_day` / `sleep_day`；`sleep_due()` 加执行判断并传预算日 |
| `sleep_tuning.py` | `budget_day` 贯穿 `run_if_due → refresh → 两个阶段 → _invoke_tuning_batches` |
| `api/sleep_tuning.py` | 手动刷新传预算日 |

**尚未做的收尾**：
- 删除变为死码的方向门函数：`discovery_preferences.py` 的 `_is_measured_metric_role`、`_links_to_direction_task`、`_find_direction_evidence_sentence`、`_example_phrases`、`prepare_ranking_scopes`、`evidence_ranking_direction`、`sleep_evidence_admission`（共 110 行）；`briefing.py` 的 `_resolve_ranking_examples`（13 行）及相关 import。
- 前端 `DiscoveryProfileEditor.tsx` 删除"睡梦可公开的方向名 / 目标"两个输入框与类型字段（约 9 行）。
- 新增回归用例、改写上述 11 个测试函数、跑全量对账。

试验补丁在 `/tmp/mica-b-edit/trial.patch`，属易失目录，需要请另存。

---

## 5. 定位速查表

| 位置 | 内容 |
|---|---|
| `discovery.py:92` | `DEFAULT_SLEEP` 默认开关 |
| `discovery.py:150` | `_daily_slot` 档位有效期 |
| `discovery.py:470-493` | `sleep_due` |
| `discovery.py:651` | 手动寻源 `recommend` |
| `discovery.py:739` | `_review_focus` |
| `discovery.py:745-798` | 夜间寻源 `recommend_due` |
| `sleep_review.py:288-344` | `_review_groups` |
| `sleep_review.py:583` | ROI 冷却审计 |
| `sleep_review.py:623` / `:675` | 来源体检 / 方向体检 |
| `sleep_review.py:827` | `_claim` 租约 |
| `sleep_review.py:930` | `_ingest_queue` |
| `sleep_review.py:1319` | `_pack_batch` |
| `sleep_review.py:1531-1879` | `run` |
| `sleep_review.py:1905` | `_decode` |
| `sleep_review.py:1991` / `:2032` | `collect_due` / `source_focus` |
| `taste_scoring.py:217-249` | `_matching_sleep_matches` |
| `taste_scoring.py:256` | `prepare_taste_lookup` |
| `discovery_preferences.py:71` | 方向规范化里的 `sleep_public_name` |
| `discovery_preferences.py:576-640` | `evaluate_sleep_evidence` 及包装 |
| `discovery_preferences.py:655` | `assess_candidate`（评价时写入方向归属） |
| `taste.py:1156` / `:1197` | 规则作用域生效条件 |
| `taste.py:1957` / `:2006` | 回放候选条件 / 留出样本范围 |
| `taste.py:2037` | `consolidate_from_sleep` |
| `briefing.py:426` / `:693` / `:732` / `:873` | 方向排序范围 / `soft_direction` / 准入调用 |
| `sleep_tuning.py:174-175` | 每晚预算默认值 |
| `sleep_tuning.py:262-313` | 受保护词集合 |
| `sleep_tuning.py:665-671` | 排除词放行条件 |
| `sleep_tuning.py:959` | `_reserve_nightly_budget` |
| `sleep_tuning.py:975-1055` | `_invoke_tuning_batches` |
| `sleep_tuning.py:1379-1478` | `refresh` |
| `sleep_tuning.py:1480` | `run_if_due` |
| `settings.py:1551` | "模型返回正文为空" |
| `settings.py:1776` | 应用输出上限生效处 |
| `settings.py:1836-1953` | `invoke_bounded_review`（预留 / 结算 / 故障切换） |
| `model_reasoning.py:116` | sensenova 强制思考登记 |
| `model_reasoning.py:301-308` | `_translate_effort` |
| `defaults.toml:5` / `:43` / `:50` | 档位有效期 / 每晚调用上限 / 调度粒度 |
| `main.py:315-324` / `:425` | 服务装配 / 调度器注册 |
| `frontend/.../SleepLearningSummary.tsx:24` / `:101` | 状态文案 |
| `frontend/.../DiscoveryProfileEditor.tsx:201-206` | 方向的"睡梦可公开"输入框 |
| `frontend/.../OnboardingIdentity.tsx:66` / `:161` | 预设角色带出方向 / 高级偏好入口 |

---

## 6. 复核方法（全部只读）

**数据库**：一律用只读连接，不要直接写生产库。

```bash
cd /home/he/mica && python3 -I - <<'PY'
import sqlite3, json
db = sqlite3.connect('file:.data/runtime.sqlite?mode=ro', uri=True); db.row_factory = sqlite3.Row
j = lambda s: json.loads(s or '{}')
# 1 夜间运行：状态 / 入队 / 模型调用
for r in db.execute("SELECT day, result_json FROM sleep_review_runs ORDER BY day DESC LIMIT 7"):
    x = j(r['result_json']); print(r['day'], x.get('status'), 'ing', x.get('ingested'), 'req', x.get('requests'))
# 2 队列方向归属
print(db.execute("SELECT direction_id='', COUNT(*) FROM sleep_review_items GROUP BY 1").fetchall())
# 3 画像历史版本中带方向的个数
print(db.execute("SELECT COUNT(*) FROM profile_configs WHERE COALESCE(json_array_length(payload,'$.profile.discovery_directions'),0) > 0").fetchone()[0])
# 4 调优预算（日桶为 UTC）
for r in db.execute("SELECT * FROM sleep_tuning_budget ORDER BY day DESC LIMIT 6"): print(dict(r))
# 5 L1 排除词命中
for r in db.execute("SELECT reason, COUNT(*) n FROM discovery_screenings WHERE decision='filtered' AND reason LIKE '命中排除词「%' AND screened_at>='2026-12-09' GROUP BY reason ORDER BY n DESC"): print(dict(r))
# 6 夜间寻源
r = db.execute("SELECT slot_at, result_json FROM discovery_jobs WHERE stage='recommend'").fetchone(); print(r['slot_at'], {k: j(r['result_json']).get(k) for k in ('raw_count', 'verified_count', 'model_uid')})
PY
```

**日志** `logs/mica.log`（时间为北京时间）：

```bash
grep -a -E '\[Sleep Review\] (consolidate|tokens|invoke)' logs/mica.log | tail -40   # 巩固状态、睡梦模型调用与失败
grep -a -E '睡梦调优.*(失败|无效|正文为空)' logs/mica.log | tail -20                 # 调优模型段失败
grep -a -E '^2026-12-1[0-5] (00|08):[0-9]{2}.*\[Sleep Review\] tokens' logs/mica.log  # 调用落在 00:30 还是 08:00
```

---

## 7. 交接注意事项

- **重启**：后端改动生效需要重启 8961，由用户操作；服务依赖用户终端环境变量里的模型密钥。
- **测试入口**：`./run.sh [pytest 参数]`。隔离副本的做法见第 4 节，不要在仓库工作区直接试改。
- **配置变更**：模型池等设置走应用接口（`PUT /api/v1/models/pool`），与界面保存同一条路；请求体需回传完整模型列表，改前先备份、改后比对差异。
- **并行改动**：`docs/mica_taste_sleep_design.md` 正被另一会话重写，其中仍把"发现方向"记作归纳依据；代码改动后需同步，注意避免冲突。
- **隐私口径**：现行设计只把手填的"睡梦可公开的方向名"发给模型（`test_sleep_prompt_contract.py:18` 把领域名当作私有）。改成按反馈分组后，发给模型的范围名会是领域名或专题分支名。
- **本文可见性**：含生产实例细节（画像、来源、用量）。文件名不在 `.private-paths` 现有模式内，入库前须加入该清单或改名匹配 `docs/mica_test_report_*.md`，否则会进公开快照。
- **本次会话对系统的改动**：只有一次对 `PUT /api/v1/models/pool` 的空保存（08:48，内容无变化，仅修订号前移；当时输出上限已是 16000）。改前的读取结果备份在 `/tmp/mica-model-pool-backup-2026-12-15.json`。其余全部为只读操作。
