<p align="center">
  <img src="docs/assets/mica-banner-zh-CN.png" alt="Mica — 你的个人 AI 智库：让知识主动到来，让知识创造价值" width="100%" />
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-2d6a4f?style=flat-square" alt="MIT" /></a>&nbsp;<img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square" alt="Python 3.12+" />&nbsp;<img src="https://img.shields.io/badge/React-19-20232A?style=flat-square" alt="React 19" />&nbsp;<img src="https://img.shields.io/badge/Storage-SQLite%20WAL-003B57?style=flat-square" alt="SQLite WAL" />&nbsp;<img src="https://img.shields.io/badge/MCP-6%20Primitives-2d6a4f?style=flat-square" alt="MCP Native" />
</p>

<p align="center">
  <a href="README.EN.md">English</a> · <b>简体中文</b>
  &nbsp;&nbsp;|&nbsp;&nbsp;
  <a href="#为什么不用-rss--obsidian--chatgpt">痛点对比</a> ·
  <a href="#四大核心能力把输入变成你的核心资产">四大能力</a> ·
  <a href="#3-步本地跑起来">3 步跑起来</a> ·
  <a href="#接入-cursor--claudemcp">MCP 接入</a> ·
  <a href="#演示视频">演示视频</a>
</p>

<h3 align="center">脉格（Mica）—— 装在你电脑上的个人 AI 智库</h3>

<p align="center"><b>让知识主动到来，让知识创造价值。</b></p>

脉格运行在你的本地电脑上，替你持续追踪高价值变化并主动送达手边；你读过的每一条知识，都会带着原文行号进入问答、写作与 IDE。数据物理不出本机，把零散信息沉淀为可复核的判断与产出。

> **关于名字**：取“理知识之**脉**，格证据之**格**”之意，亦如云母（Mica）层理分明、通透可鉴。  
> **三条底线**：「已知 ≠ 不感兴趣」·「没有原文行号的 AI 总结只是新垃圾」·「私有文档不该为云端模型打工」  
> **极简部署**：0 Docker、单机 SQLite、日均模型成本 **< ¥0.05**。

**主要对象：研发工程师 · 架构师 · 独立研究者 · 知识创作者**——持续跟踪技术领域、需要为每个判断留下可回查证据的人。

`RSS 订阅降噪` · `AI 资讯筛选` · `论文阅读` · `技术文档伴读精读` · `个人知识库` · `知识管理` · `本地优先` · `自托管` · `MCP 接入` · `手机推送` · `一键创作输出`

<p align="center">
  <img src="docs/screenshots/mica-hero-15s.gif" alt="Mica 15 秒无声实机演示：今日简报 → 认知画像 → 伴读 → 创作工坊" width="100%" />
  <br />
  <sub>▲ <b>15 秒无声实机速览</b> · 完整 60 秒有声演示见下方「<a href="#演示视频">演示视频</a>」</sub>
</p>

---

## 演示视频

<p align="center">
  <a href="https://cdn.jsdelivr.net/gh/SourceAstra/mica@master/docs/screenshots/mica-promo-zh-web.mp4">
    <img src="docs/screenshots/promo-zh-poster.jpg" alt="▶ 播放：Mica 实机演示" width="880" />
  </a>
  <br />
  <sub>▶ <b>点击海报播放</b> · 实机演示（有声） · <a href="https://cdn.jsdelivr.net/gh/SourceAstra/mica@master/docs/screenshots/mica-promo-zh-web.mp4">下载 mp4</a></sub>
</p>

---

## 为什么不用 RSS + Obsidian + ChatGPT？

如果你是研发工程师、架构师、独立研究者或知识创作者，大概每天都在经历这四重内耗：

| 你现在的日常 | 用 Mica 之后 |
| :--- | :--- |
| 订了几十个 RSS / arXiv / Releases，每天几百条未读红点，95% 是水文与小补丁 | 后台自动滤除 **95%+** 噪音，**每天只看 3–5 条真正改写认知的一手变化** |
| 跳过几篇入门科普，黑盒算法以为你不感兴趣，把整个硬核领域一并降权 | 点「已知 / 太浅」**绝不降热度**，只抬高深度门槛（L1 → L4）——**你越懂，它推得越深** |
| 好文章丢进笔记软件就再也没打开过，写方案、做选型时满世界重搜出处 | 一键入库自动抓全文并**锚定起止行号**，全库问答与写作每句都能点回原文第几行 |
| 通用 AI 记不住你的研究语境，也不敢把本机私有文档与压测数据喂给云端 | **单机 SQLite 本地闭环，私有资料物理不出本机**，原生 MCP 直连 Cursor / Claude |

<p align="center">
  <img src="docs/screenshots/01-today.png" alt="Mica 今日简报：跨源态势综述、五因子评分拆解、智库冲突预警与问题探针" width="100%" />
  <br />
  <sub>昨晚 148 条订阅更新 → 今早只留 3 条硬核变化：第 2 条直接标红提醒「新论文推翻了你智库里 rev.02 的旧假设」，并同步预警受影响的工坊文稿。</sub>
</p>

---

## 一个真正会自我进化的知识飞轮

```mermaid
flowchart LR
    A["1. 你的真实行为<br/>伴读打分 · 已知/太浅 · 入库 · 引用 · IDE 检索"] --> B["2. 夜间「每日睡梦」巩固<br/>复盘得失 · 提纯概念 · 派生补充检索"]
    B --> C["3. 白盒认知画像<br/>热度 ⊥ 深度底线 · 可锁定 · 可回滚"]
    C --> D["4. 知识主动到来 & 创造价值<br/>降噪 95% 简报 · 冲突预警 · 创作工坊 · MCP"]
    D --> A
```

**你读得越深 → 睡梦越懂你 → 推送越精准 → 产出越硬核。**

---

## 四大核心能力：把“输入”变成你的核心资产

### 1. 越睡越懂你深浅的「白盒认知画像 + 每日睡梦」
- **把“我已经懂了”和“我不感兴趣”彻底分开**：点「已知」或「太浅」**绝不降低**你对这个领域的关注度，而是悄悄把该方向的**深度底线从 L1 抬高到 L4**——你越懂，下次推给你的就越直奔实测数据、论文边界与源码变更。
- **白天随手评，夜里「每日睡梦」自动巩固**：你在伴读后给出「🔥 高价值 / 👌 一般价值 / ✕ 无价值」，或在工坊引用、在 IDE 里查资料；深夜睡梦自动复盘全天行为，提纯技术概念权重、更新筛选条款，并顺手派生补充检索。
- **彻底白盒，拒绝黑盒玄学**：睡梦昨晚改了哪几条、依据哪篇文章，第二天打开一眼看清；任何规则与概念权重都可以**行内编辑、🔒 锁死铁律、单点遗忘，或一键回滚到任意历史版本**。

<p align="center">
  <img src="docs/screenshots/02-taste-sleep.png" alt="Mica 白盒认知画像与昨夜睡梦巩固明细" width="100%" />
</p>

### 2. 砍掉 95% 噪音：高价值变化与“认知冲突”主动上门
- **跨源聚簇，直给增量**：同时监听 RSS、网页、arXiv 与 GitHub Releases，先经本地 0-Token 规则闸门砍掉常规补丁和营销噪音，再把多篇报道同一突破的来源聚成一条卡片，并写明**五因子打分依据与“为什么推给你”**。
- **问题探针 + 智库冲突预警**：遇到智库答不出的难题，一键挂成**问题探针**持续后台盯防；当外部新实证推翻你库中已有的旧结论时，Mica 直接标红预警，**把旧结论与新条件边界并列摆在眼前**。

### 3. 双模 AI 技术伴读 + 原文行号锚定，终结“收藏吃灰”
- **硬核长文不再看一半放弃**：遇到复杂英文论文或长篇工程复盘，可开启内置流式 **AI 技术伴读**对照原文段落随时追问；也完全兼容你在 **Chrome 侧栏用 Gemini 伴读完一键贴回 Mica**，统一沉淀与打分。
- **一键入库，精确到行**：点一下「收入智库」，后台自动抓取全文并精确锚定核心论点的**起止行号**。从此全库有据问答，AI 输出的每一句判断都挂着可点击的原件行号，拒绝幻觉编造。

<p align="center">
  <img src="docs/screenshots/03-reading.png" alt="Mica 双模 AI 技术伴读工作台与三档价值评价" width="100%" />
</p>

### 4. 让知识直接变成产出：创作工坊 + 活文档 + 本地 MCP
- **从高分信号直接开写（Mica Studio）**：内置「选题 → 撰稿 → 独立审计 → 定稿 → 多平台发布」五阶段流水线，写作时一键插入带原文行号的引用，支持语义级版本对比、共享配图库及**一键排版直推微信公众号草稿箱**。
- **活文档守卫（Living Doc）**：文章定稿发布不是终点——如果外部出现推翻你文章前提的新论文或新实测，Mica 会主动预警**哪篇文章的哪一节受冲击**，并直接拉起修订草稿。
- **给 Cursor / Claude 装上外挂大脑**：内置只读 **MCP Server（6 个标准原语）**，你在 IDE 里查得越多、触发知识缺口（`mcp_miss`）越多，Mica 后台越知道该为你盯防什么方向。

<p align="center">
  <img src="docs/screenshots/04-studio.png" alt="Mica Studio 证据化创作台与活文档冲突守卫" width="100%" />
</p>

---

## 极简工程底座：不折腾、不泄密、成本透明

| 单机零重型依赖 | 私有资料物理隔离（P01） | 多模型池 · 日均成本 < ¥0.05 |
| :--- | :--- | :--- |
| 纯本地 **SQLite WAL + SHA-256 对象库**，**零 Docker、零 Redis、零外部向量库**；不配 LLM API 也能靠规则引擎降级运行。 | `local_only` 私有资料默认留在本机。向 NotebookLM 发送含私有资料的文稿须确认本次修订，开启全局绝对禁止后始终拦截。 | 经 0-Token 前置降噪后，20 源/日全流程模型成本控制在 **¥0.05 以内**；筛选、伴读与写作可分别绑定云端或本机 Ollama 模型，带每日预算上限。 |

> **谁适合用 Mica？** 如果你只想找一个云端笔记本或刷热点八卦，Mica 不适合你；如果你是每天被论文、技术演进、架构选型和深度写作折磨的**工程师、研究者或硬核创作者**，Mica 就是为你写的。

---

## 3 步本地跑起来

环境要求：**Python 3.12+**、**Node.js 20+**。

```bash
# 1. 克隆仓库
git clone https://github.com/sourceastra/mica.git
cd mica

# 2. 安装后端依赖（建议使用虚拟环境）
pip install -e backend

# 3. 一键构建前端并启动（默认监听 http://127.0.0.1:8961）
./deploy.sh
```

打开浏览器访问 **`http://127.0.0.1:8961`**（默认仅监听本机回环），用一句话描述你的身份、关注领域与深度偏好，60 秒完成初始化即可开始使用。

```bash
./deploy.sh status          # 查看运行状态
./deploy.sh stop            # 停止服务
./deploy.sh 9000            # 指定端口启动
./deploy.sh --skip-build    # 仅重启后端，跳过前端构建
```

---

## 接入 Cursor / Claude（MCP）

在你的 MCP 客户端配置中加入以下片段（同时支持 HTTP JSON-RPC `POST /api/v1/mcp`）：

```json
{
  "mcpServers": {
    "mica": {
      "command": "python3",
      "args": ["-m", "mica.mcp_server"],
      "cwd": "/path/to/mica/backend"
    }
  }
}
```

---

## 许可协议

Mica 100% 开源：后端源码（`backend/`）、前端源码（`frontend/`）、构建与打包脚本、文档全部基于 [MIT 许可证](LICENSE) 开放——可自由使用、修改、再分发与商用。

---

如果 Mica 帮你砍掉了信息噪音、让每天读过的知识真正变成你的专业判断力与作品，欢迎点一颗 **Star ⭐** 支持我们，也欢迎提 Issue / PR 一起打磨！
