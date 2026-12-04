# 更新日志 / Changelog

## v0.1.1（2026-12-04）

自 v0.1 以来的全部改动。本版本号发布于独立分支 `release/v0.1.1`，附 win32 安装包（NSIS Setup.exe + zip 便携版 + sha256）。

### 认知内核：品位·睡梦闭环 P0/P1

- 反馈五态统一权重：喜欢/收藏/没兴趣/无价值等全部裁决走同一权重表（没兴趣 neg=1.0），品位模型由反馈账本重放出带版本号的偏好状态。
- contributions 归因收紧：一切贡献记录必须挂真实 feedback_ids，并按方向作用域生效，杜绝跨方向污染。
- 睡梦三开关：`enabled` / `use_model`（外发模型授权）/ `auto_search`（自动试采）独立可控，无模型时优雅降级为本地规则。
- 硬抑制需要同词 ≥2 篇独立负票方可生效，单篇负票不再直接封杀概念。
- 新增 `sleep_review_queries` 血缘归因：每条睡梦派生检索可追溯到触发它的反馈与来源。
- 正式检索词保护：换正式检索词必须先试采验证，否则返回 409。
- 二阶 ROI 冷却：近 7 天内某检索词拉回候选中 ≥2 篇被标「没兴趣/无价值」且无高价值，则该词冷却 7 天不再派生。
- 多通道画像同步：`sync_static_profile()` 支持 profile.activate 与 domain branches 增删联动。

### 发现与采集

- 内置信源目录配置化 v1：8 大类 / 24 领域 / 69 源全部实测可用，`catalog.d/*.toml` 分层目录 + `key_provider` 密钥引用，学术源逐域补齐。
- 专业数据库源：新增 Scopus / Web of Science Starter / IEEE Xplore API 预设（`licensed_sources`），含检索式模板与逐家载荷解析。
- 信源探测（`source_probe`）：协议自动嗅探、feed autodiscovery、顺藤摸瓜式推荐新源。
- 网页栏目源（`web_list`）：HTML 栏目配置校验与条目抽取。
- 发现页重构：AI 精选信号默认视图、漏斗四卡收成微缩条、信源首次试采折叠行、源健康上移页头；feed 列表静默刷新不再跳页。

### 阅读与研究

- AI 伴读提示词双层配置：内置 `reader_prompts.toml` + 工作区覆盖层，热重载，无需设置页。
- 技术精读共享按原文版本保存，三条收藏路径（伴读报告/版本报告/精读）全部接线；语言版本化复用。
- 阅读页原文对照（ReadingOriginalPane）与 Gemini 伴读引导。

### 创作工坊

- PPT 预览改画布内嵌页签（NotebookLM CLI 链路），不弹窗。
- 审计/定稿 v2：AI 审计与人工审计两选（人工只给结论+备注），AI 审计失败判 revise 不判 pass；定稿一按钮，出口按 doc_type 自动推导；同修订重审沿用审计 id。
- 配图 dock：分「本篇配图 / 公共图库」（figure_groups 表），组增删改名 + 图多选删除。
- 学习证据（LearningEvidence）展示反馈如何影响画像。

### 模型与预算

- 三应用模型池：screening / reading / writing 独立模型池 + 轮询故障切换；同名模型以别名区分。
- Token 用量按应用统计（`model_token_usage_daily` 带 app 维度），UI 紧凑显示（K/M/B，悬停看全量）。
- 内置模型计价表（`model_pricing`）精确计费；每日预算 + 熔断。

### 运维与打包

- win32 安装包：内嵌 Python 运行时 + NSIS Setup.exe（品牌图标、免 UAC、卸载保留 .data）+ zip 便携版，附 sha256 校验。
- Cython 编译保护骨架：`build.sh --protect` + `build_cython.py`（沙箱编译、fail-closed 校验）+ GitHub Actions windows-latest 自动构建工作流。
- 移除 pywebview 桌面壳依赖（backend 不再 import webview）。
- 设置页拆分：存储与备份（含清理中心：7 类三档 preview→execute→journal fail-closed）、模型与预算、领域策略四子 tab 等。

### 许可与仓库

- 开源许可证由 Apache-2.0 改为 **AGPL-3.0**（LICENSE、README 徽章与声明同步）。
- 内部设计/营销文档停止入库（保留本地，见 .gitignore）。
