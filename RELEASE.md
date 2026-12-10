# Mica 发版流程

> 仓库拓扑（2026-12-10 起「本地全量 + 发布过滤」）：**本地 master = 代码 + 私有 docs（`/.private-paths` 清单）**；`origin` = SourceAstra/mica（GitHub 公共主仓，publish.sh 推送前滤除私有路径构造公共快照，tag 重指公共提交）｜`gitee` = chris_huo/mica（国内镜像：不含后端源码与私有文档，仅 win32 安装包下载）｜`mica-dev` = 私有备份仓（历史存档）
> 工具：`build.sh`（构建+版本钩子）、`release_bump.sh`（版本信息统一升级）、`release_sync.sh`（发布说明派生）、`publish.sh`（一键发布=唯一公开推送通道；手动 `git push origin/gitee` 被 pre-push hook 拦截）
> ⚠️ 远端 master/tag 是过滤后的公共提交，SHA 与本地 master 不同属正常；本地 `git ls-remote` 对位校验只比 tag 位置。

## 标准发版顺序（以 v0.1.3 为例）

### 第 1 步 · 发版准备与构建（全部本机，无云端）

```bash
./build.sh v0.1.3           # 首参=版本号 → 自动升级版本信息（6 处）+ 生成 docs/releases/v0.1.3.md 草稿 + 本机出全平台安装包
```

发版前回归（81 项验收缺口：路径/发现/采集/筛选/智库/伴读/端到端，离线约 6 秒）：

```bash
./run.sh release
```

打包冒烟（deb 安装后建议跑一次；包内运行时直起 ASGI 应用验 health+4 端点，脚本自建临时数据目录、不占端口不碰真实数据）：

```bash
PYTHONPATH=/opt/mica/app/backend /opt/mica/runtime/python/bin/python3.12 scripts/verify-packaged-api.py
```

随后润色一份文件：`docs/releases/v0.1.3.md`（GitHub Release 正文），并跑 `./release_sync.sh v0.1.3` 派生 CHANGELOG 节与关于页更新卡。
自 v0.1.7 起发布说明须含「## 历史版本」节（每版一行、只留最重点，历史只上 Release 正文）；release_sync.sh 只派生该节之前的当前版内容，CHANGELOG 与关于页不含历史。

### 第 2 步 · 提交

```bash
git add -A && git commit -m "release: v0.1.3 <一句话亮点>"
```

### 第 3 步 · 一键发布

```bash
./publish.sh v0.1.3
```

自动完成：推全源码到 GitHub 主仓（tag 一并）→ GitHub Release（资产 clobber）→
Gitee 镜像快照（**不含后端源码**，README 带镜像提示）→ Gitee Release（仅 win32，删旧重建）→
latest.json（关于页更新检查 Gitee 优先直连）。

只验不发：`./publish.sh --dry-run`；只重推：`--repush-only`。
> ⚠️ 发布守卫（2026-12-05）：publish.sh 在任何网络动作前校验——①工作区必须干净；②`refs/heads/master` 上的 `backend/mica/__init__.py` 必须就是要发布的版本；③发行说明 `docs/releases/<tag>.md` 必须在 master 上。任一不满足直接拒发。
> 原因：publish 一律从 `refs/heads/master` 派生。**2026-12-06 起单线工作流**：日常开发直接在 master 上（私有设计文档已 .gitignore，不入库），不存在双线同步问题；守卫保留作兜底。

## 注意

- 构建**全部在本机**完成（win32 明文 + makensis、linux .deb），不再使用 GitHub Actions 云端编译
- Mica 100% 开源：**明文源码包就是发行形态**，无任何保护/过滤机器
- Gitee 仓库**不含后端源码**：镜像快照由 publish.sh 的 gitee-dist 分支自动组装
- Gitee API 令牌优先读 `GITEE_TOKEN` 环境变量（未设置时 publish.sh 自动读本机令牌文件）；GitHub 访问走本机代理
