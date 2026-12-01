# mica

**你的个人智库**

**让知识真正产生价值。**

让知识主动到来，让知识创造价值。

| [主动发现知识](#主动发现知识) | [对照原文精读](#对照原文精读) | [积累可复用的智库](#积累可复用的智库) | [把研究做成成果](#把研究做成成果) |
| :--- | :--- | :--- | :--- |
| 追踪你关心的论文和版本 | 看清论点、实验条件和局限 | 收藏后接着用原文与报告 | 写成调研备忘录、方案对比或文章 |

[**认知画像与睡梦复盘**](#认知画像与睡梦复盘)让读过的内容影响下一轮发现。阅读反馈会调整筛选偏好，启用睡梦复盘后还可为值得深挖的问题安排补搜。

开源 · 自托管 · 证据支撑

独立内核 · 开放生态

[快速开始](#开始使用) · [浏览设计样板](docs/assets/03-today.png) · [English](README.md)

## 下次做判断，用得上这次做过的研究

假设你正在决定要不要升级团队的推理框架。上游刚发了新版本，相关论文称吞吐量有所提升。你需要弄清的是，上次评估以来改了什么，论文里的结果能不能和你的硬件、并发量放在一起比较，以及升级前还需要补做哪些测试。

在 mica 里，你可以持续关注上游发布和相关论文。有值得看的更新，先对照原文做技术精读，弄清机制、实验条件和局限，再决定要不要收藏。收进智库后，符合版本条件的报告可以继续用。把自己的压测记录也带进来，在工坊写成一份升级备忘录，分别说明公开资料支持什么、本机测到了什么、哪些问题还需要补测。下次版本更新时，你可以从这份记录接着做。

*以上为使用场景示例。[「今日」样板](docs/assets/03-today.png)为设计预览。*

## 从源码看 mica 怎样工作

从一个实际关注的信源开始，读懂一条更新，收进智库，再把依据带到工坊。下图对应仓库公开源码中的调用关系。

```mermaid
flowchart LR
    A["已配置的信源"] --> B["发现"]
    B --> C["技术精读"]
    C --> D["智库资料与精读报告"]
    D -->|用于撰稿| E["工坊草稿与版本"]
    C --> F["阅读反馈"]
    F --> G["认知画像"]
    F --> H["定时睡梦复盘"]
    G --> B
    H --> I["补搜任务"]
    I --> B
```

### 主动发现知识

在**发现**里启动采集、查看候选与运行状态。后端从已配置的来源采集，将候选和来源运行状态写入数据库。[发现页面](frontend/src/workspace/DiscoverView.tsx#L40) · [采集接口](backend/mica/api/sources.py#L128) · [来源与候选存储](backend/mica/knowledge/sources.py#L732)

### 认知画像与睡梦复盘

**认知画像**会根据反馈调整候选筛选。开启**睡梦复盘**后，调度器会定时回看公开资料的反馈，形成并保存后续补搜任务。两条路径在公开代码里分别接线。[画像页面](frontend/src/workspace/TasteModelDrawer.tsx#L97) · [反馈更新画像](backend/mica/knowledge/taste.py#L807) · [调度入口](backend/mica/main.py#L334) · [复盘与补搜存储](backend/mica/knowledge/sleep_review.py#L297)

### 对照原文精读

在**AI 伴读**里对照可用原文与精读报告，读清作者主张了什么、数据在哪些条件下成立、哪些问题还没回答。原文截取范围取决于来源可用性。 [伴读工作台](frontend/src/workspace/TechnicalReading.tsx#L470) · [流式生成](backend/mica/api/reading_reports.py#L462)

### 积累可复用的智库

值得留的资料收进**智库**，和本地文档、笔记放在一起。收藏会将资料与已捕获的原文版本关联。在同一来源版本、输出语言和处理器版本下，可以重新打开已保存的精读报告。后续研究也可通过对话检索智库并回看出处。 [智库页面](frontend/src/workspace/LibraryView.tsx#L45) · [收藏与关联](backend/mica/api/sources.py#L367) · [报告复用](backend/mica/knowledge/reading_reports.py#L317) · [对话引用](backend/mica/knowledge/chat.py#L430)

### 把研究做成成果

在**工坊**把原文依据和自己的测试记录写进升级备忘录。草稿修订会入库，可以回看和比较；工坊也提供审计与定稿入口。[工坊界面](frontend/src/workspace/StudioWorkbench.tsx#L154) · [工坊接口](backend/mica/api/studio.py#L1754) · [草稿版本存储](backend/mica/knowledge/workspace.py) · [定稿实现](backend/mica/knowledge/studio.py#L643)

## 开始使用

### 环境要求

- Linux，需具备 Bash、`curl`、`flock`、`pgrep`、`readlink`；当前部署脚本面向本机 Linux 进程。
- Python 3.12 或更新版本，包含 `venv` 与 `pip`。
- Node.js 20 和 npm，用于前端。
- 可选：安装 Poppler 的 `pdftotext`，以提取 PDF 正文。
- 使用 AI 和在线搜索功能前，在应用中配置所需的模型或搜索服务；费用取决于你选择的服务商。

快速开始适用于 Linux。

### 安装与启动

```bash
git clone https://github.com/SourceAstra/mica.git
cd mica

python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ./backend

./deploy.sh
```

脚本会在需要时安装前端依赖、构建前端并启动后端。访问 **http://127.0.0.1:8961**，完成画像引导。

第一次使用时，选一个你正在研究的问题。添加一个相关的 RSS 源，试采后启用，在「发现」里打开一条资料。配置模型后可生成技术精读，读完把一条下次可能引用的资料收进智库。

```bash
./deploy.sh status   # 检查本机健康接口
./deploy.sh stop     # 停止本机进程
```

服务监听本机回环地址。

### 开发模式

激活 Python 虚拟环境后，在项目根目录启动后端：

```bash
python -m uvicorn mica.main:app --app-dir backend --host 127.0.0.1 --port 8961 --no-proxy-headers --no-access-log
```

另开终端启动前端：

```bash
cd frontend
npm ci
npm run dev
```

## 数据、模型与隐私

- 工作区数据库和内容对象保存在 `workspace-data/`；其中可能包含私有资料，不要提交或直接分享。
- AI 和搜索功能可能把查询或输入资料发送给你配置的服务商。使用前请确认服务商、输入内容及其运行边界；模型被标记为私有边界不等于隔离性已被独立验证。
- 来源摘录、AI 精读、对话引用和创作草稿是研究辅助，不保证内容正确，也不自动授予再次发布的权利。
- 内置备份覆盖 SQLite 快照和 CAS 对象，**不包含**独立配图、导出文件或 `.secrets.json` 等全部工作区文件。需要保留的其他资料应另行备份，并验证恢复结果。

## MCP 与维护

安装后端后，可启动本机 MCP 服务：

```bash
python -m mica.mcp_server
```

服务通过 stdio 提供六个只读知识工具；本机 HTTP API 还提供 `POST /api/v1/mcp` JSON-RPC 入口。请根据实际客户端验证兼容性。

备份与 GC 的具体行为见 [设计文档中的存储章节](docs/Mica_V4.5_Final_Design.md#31-存储生命周期容量治理与安全-gc)、[backup.py](backend/mica/backup.py) 和 [gc.py](backend/mica/gc.py)。

## 项目状态

Mica 同时包含已经编写的应用代码和长期设计。[V4.5 设计文档](docs/Mica_V4.5_Final_Design.md)描述产品目标和规划中的契约，不代表所有功能、外部集成或质量门禁均已完成。

当前重点包括来源和引用可靠性、私有上下文处理、用户资产恢复，以及更清晰的送达与错误状态。

## 参与贡献

欢迎提交 Issue 和 Pull Request。报告问题时，请提供操作系统、Python 和 Node 版本、预期结果、实际现象及最小复现步骤。

分享 Issue 或截图前，请移除 API Key、私人文档、个人信息和敏感日志。入口：[GitHub Issues](https://github.com/SourceAstra/mica/issues)。

## 许可证

Mica 源码采用 [Apache License 2.0](LICENSE)。第三方依赖和媒体素材可能有各自的许可证或署名要求。
