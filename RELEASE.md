# Mica 发版流程

> 仓库拓扑：`origin` = SourceAstra/mica-dev（私有全源码仓）｜`public` = SourceAstra/mica（公开发行快照仓）｜`gitee` = chris_huo/mica（国内镜像）
> 一键脚本：`build.sh`（构建+版本钩子）、`release_bump.sh`（版本信息统一升级）、`publish.sh`（快照+双仓+双 Release）

## 标准发版顺序（以 v0.1.3 为例）

### 第 1 步 · 发版准备（内容）

```bash
./build.sh v0.1.3            # 首参是版本号 → 自动升级版本信息再构建（也可跳过构建）
# 只想改版本号不构建：./release_bump.sh v0.1.3
```

脚本自动完成 6 处：`__init__.py __version__`（唯一事实源）、`pyproject.toml`、
`package.json`、`settings.py RELEASE_NOTES` version/date、CHANGELOG 脚手架节、
`docs/releases/v0.1.3.md` 发布说明模板。

随后人工补三处内容性文本（脚本只搭架子）：
- `CHANGELOG.md` v0.1.3 节正文
- `backend/mica/api/settings.py` 的 RELEASE_NOTES sections（与 CHANGELOG 双处同步——关于页更新说明卡读这里）
- `docs/releases/v0.1.3.md` 正文（GitHub/Gitee Release 共用，publish.sh 自动读取）

### 第 2 步 · 提交并打 tag（触发 CI 受保护构建）

```bash
git add -A && git commit -m "release: v0.1.3 <一句话亮点>"
git push origin master
git tag v0.1.3 && git push origin v0.1.3     # tag push 自动触发 build-win32.yml 受保护构建
```

### 第 3 步 · 一键发布

```bash
./publish.sh --tag v0.1.3 --ci --release
```

自动完成：等 CI 成功 → 下载产物 → 裸 Setup.exe 包装成发行 zip（+sha256）→
构建公开快照（backend 仅二进制，多重防呆）→ 推 GitHub + Gitee →
写 `latest.json`（关于页更新检查 Gitee 优先直连）→ 双仓 Release + 附件全自动。

只想验证不发：`./publish.sh --tag v0.1.3 --ci --dry-run`；只重推：`--repush-only`。

## 硬约束与铁律

- **win32 的 .pyd 只能 CI/Windows 编译**；Linux 本机 `./build.sh linux` 只出 .deb
- **publish.sh 绝不推送本地共享 tag**（本地 tag 与私有仓共享、指向源码历史，推上去=泄露源码）；远端 tag 由快照 HEAD（Gitee）与 `gh release --target master`（GitHub）生成
- Gitee API 令牌必须走 query 参数 `?access_token=`（JSON 体报误导性 40001）；令牌在 `~/.config/gitee/token`（600，跨项目共享）
- 内嵌 Python 版本见 build.sh `PY_EMBED_VERSION`；改 package.json 依赖须同步 lock
- 快照 master 由 publish.sh 独家 force 管理，属预期；勿在公开仓手动提交
