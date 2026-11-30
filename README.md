# mica

**你的个人智库 · Your Personal AI Think Tank**

**Make Knowledge Matter. · 让知识真正产生价值。**

让知识主动到来，让知识创造价值。 / Let knowledge find you. Turn knowledge into value.

- **主动发现知识**：配置多协议公开来源（RSS / 网页 / arXiv / Git Releases）、WatchTarget 与显式待解问题探针。
- **持续理解变化**：以七维 Verification Gate 核验原始证据，生成结构化 Knowledge Diff，识别 `NEW / UPDATE / STRENGTHEN / CONTRADICT / SUPERSEDE`。
- **辅助专业判断**：导入本机资料（`local_only`），结合私有工程/研究约束进行本地有据问答、对比矩阵与方案决策。
- **创造专业成果**：在 Mica Studio 完成调研备忘、方案对比、决策依据、专题讲义及专业创作，通过独立审计与双锚点活文档追踪持续保持有效。

`Open Source · Self-Hosted · Evidence-Backed` · `Independent Core · Open Ecosystem`

---

## 本地启动与入口

后端依赖列在 [backend/pyproject.toml](backend/pyproject.toml)。

```bash
./deploy.sh
```

访问 `http://127.0.0.1:8961`（仅监听本机回环）。首次进入须完成任务画像引导。

- 状态检查：`./deploy.sh status`
- 停止服务：`./deploy.sh stop`

### 开发模式

```bash
python3 -m uvicorn mica.main:app --app-dir backend --host 127.0.0.1 --port 8961 --no-proxy-headers --no-access-log
```

前端开发服务器：

```bash
cd frontend && npm run dev
```

---

## 核心命令行工具（MCP / 备份 / 安全 GC）

1. **只读 MCP 服务（6 个标准原语，stdio 模式）**：
   ```bash
   python3 -m mica.mcp_server
   ```
   （工作目录设为 `backend/`；同时支持 `POST /api/v1/mcp` JSON-RPC 2.0）。

2. **工作区一致性协调备份与恢复**：
   ```bash
   python3 -m mica.backup create backups/workspace-manual.zip
   python3 -m mica.backup verify backups/workspace-manual.zip
   python3 -m mica.backup restore backups/workspace-manual.zip /path/to/new-data-dir
   ```

3. **独占维护窗口安全 GC（只读预览 / 独占锁执行）**：
   ```bash
   python3 -m mica.gc preview
   python3 -m mica.gc run
   ```

---

## 隐私与安全边界

- 所有本机资料、私有约束（`local_only`）、笔记及使用谱系（`UsageEvent`）严格保存在 `workspace-data/`（SQLite WAL + SHA-256 CAS）。
- 未授权外部云模型或公网搜索禁止接收私有上下文；受限内容的第三方通知自动去敏为通用提醒。
- 公开分享卡与证据附录基于可公开出处独立生成并经过分发门禁检查。
