# mica

**你的个人智库**

**让知识真正产生价值。**

让知识主动到来，让知识创造价值。

- 主动发现知识：持续获取值得关注的专业知识。
- 持续理解变化：识别有证据支持的关键知识增量。
- 辅助专业判断：结合个人工作与研究约束使用知识。
- 创造专业成果：将知识转化为工作产物与专业作品。

开源 · 自托管 · 证据支撑

独立内核 · 开放生态

[快速开始](#开始使用) · [浏览设计样板](docs/assets/03-today.png) · [English](README.md)

## 下次做判断，用得上这次做过的研究

假设你正在决定要不要升级团队的推理框架。上游刚发了新版本，相关论文称吞吐量有所提升。你需要弄清的是，上次评估以来改了什么，论文里的结果能不能和你的硬件、并发量放在一起比较，以及升级前还需要补做哪些测试。

在 mica 里，你可以持续关注上游发布和相关论文。有值得看的更新，先对照原文做技术精读，弄清机制、实验条件和局限，再决定要不要收藏。收进智库后，符合版本条件的报告可以继续用。把自己的压测记录也带进来，在工坊写成一份升级备忘录，分别说明公开资料支持什么、本机测到了什么、哪些问题还需要补测。下次版本更新时，你可以从这份记录接着做。

*以上为使用场景示例。[「今日」样板](docs/assets/03-today.png)为设计预览。*

## 你的智库怎样积累

### 主动发现｜持续看见变化

<a href="docs/launch-assets/discovery.jpg"><img src="docs/launch-assets/discovery.jpg" alt="主动发现｜持续看见变化" width="440"></a>

把关注的论文、订阅和软件版本集中到「发现」。打开工作区就能查看近期收到了哪些更新。

### 认知画像与睡梦｜让反馈改变下一次发现

<a href="docs/launch-assets/taste-sleep.jpg"><img src="docs/launch-assets/taste-sleep.jpg" alt="认知画像与睡梦｜让反馈改变下一次发现" width="440"></a>

阅读反馈会影响认知画像筛选下一批内容。睡梦复盘还可按计划回看公开资料的反馈，为值得深挖的问题安排补搜。

### AI 伴读｜先读懂，再收藏

<a href="docs/launch-assets/ai-reading.jpg"><img src="docs/launch-assets/ai-reading.jpg" alt="AI 伴读｜先读懂，再收藏" width="440"></a>

对照原文弄清核心论点、实验条件和局限，再决定要不要收入智库。原文、语言和处理版本匹配时，可以接着用已保存的精读报告。

### 创作工坊｜把研究写成可用的成果

<a href="docs/launch-assets/studio.jpg"><img src="docs/launch-assets/studio.jpg" alt="创作工坊｜把研究写成可用的成果" width="440"></a>

把原文依据和自己的测试记录放进同一份调研备忘录、方案对比或文章草稿。下次遇到同样的问题，可以沿着已有判断继续。

也可以在研究对话中查阅智库，或通过只读 MCP 接口把资料提供给兼容的 AI 工具。

[更多发布素材](docs/github-launch.md)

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
