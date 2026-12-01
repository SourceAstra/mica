<p align="center">
  <img src="frontend/public/icon.svg" alt="Mica 标志" width="72">
</p>

<h1 align="center">Mica</h1>

<p align="center"><strong>你的个人 AI 智库。</strong><br>
让知识主动到来，让知识创造价值。</p>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="#开始使用">开始使用</a> ·
  <a href="#mica-能做什么">产品能力</a> ·
  <a href="#项目状态">项目状态</a>
</p>

Mica 是一个可自托管的个人知识工作空间，面向需要持续关注专业领域的人。它把知识发现、AI 技术伴读、个人智库、研究对话与创作工坊放在同一处。

关注信源，在收藏前深入阅读论文和文章，把值得保留的内容与自己的资料汇集起来，再将积累转化为调研、判断和作品。

> **早期开发版本（v0.1）。** 项目仍在持续完善。重要结论请回到原文核对；使用敏感资料前，请先了解下方的数据、模型和备份边界。

## Mica 能做什么

### 持续发现

配置 RSS/Atom、网页、arXiv 和 GitHub Releases 等来源，按计划采集并查看运行状态。系统可结合你的关注领域和反馈筛选值得阅读的内容。

推荐来源只是建议；来源需要实际登记、试采和启用后才会参与采集。

### 收藏前深入阅读

在伴读工作台对照可获取的原文与 AI 技术精读，先了解核心观点、技术机制和适用边界，再决定是否收藏。Mica 支持下载 arXiv PDF、提取部分网页正文；如果只能获得摘录，伴读也只能基于该范围。

同一原文版本、输出语言和处理版本的已保存报告，在条件满足时可于收藏后复用。模型生成的解释和引文仍需人工核对。

### 建设自己的智库

收藏资料、导入本机文档、整理专题和笔记。认知画像与周期性复盘使用反馈调整后续发现的偏好，画像可以查看和调整。

### 研究与创作

围绕智库内容检索和对话，在工坊形成调研备忘、方案对比、决策记录、专题讲义和文章草稿。知识页面可以关联资料修订和原文摘录；工坊提供版本、审阅和影响提醒。

Mica 还提供只读 MCP 接口，并可配置 OpenAI 兼容、Anthropic 和 Ollama 等协议的模型。

## 开始使用

### 环境要求

- Linux，需具备 Bash、`curl`、`flock`、`pgrep`、`readlink`；当前部署脚本面向本机 Linux 进程。
- Python 3.12 或更新版本，包含 `venv` 与 `pip`。
- Node.js 20 和 npm，用于前端。
- 可选：安装 Poppler 的 `pdftotext`，以提取 PDF 正文。
- 使用 AI 和在线搜索功能前，在应用中配置所需的模型或搜索服务；费用取决于你选择的服务商。

其他操作系统和全新环境安装尚未在本次文档更新中验证。

### 安装与启动

```bash
git clone https://github.com/SourceAstra/mica.git
cd mica

python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ./backend

./deploy.sh
```

脚本会在需要时安装前端依赖、构建前端并启动后端。访问 **http://127.0.0.1:8961**，完成画像引导，再配置模型和希望关注的来源。

```bash
./deploy.sh status   # 检查本机健康接口
./deploy.sh stop     # 停止本机进程
```

当前服务限制为本机访问。界面适配手机屏幕不代表服务已经向局域网中的其他设备开放。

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
