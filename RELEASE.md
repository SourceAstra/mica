# Mica 发版流程

> 仓库拓扑：`origin` = SourceAstra/mica-dev（私有全源码仓）｜`public` = SourceAstra/mica（公开发行快照仓）｜`gitee` = chris_huo/mica（国内镜像）
> 一键脚本：`build.sh`（构建+版本钩子）、`release_bump.sh`（版本信息统一升级）、`publish.sh`（快照+双仓+双 Release）



## 标准发版顺序（以 v0.1.3 为例）

```bash
# 1. 你手动点构建（版本号一带，版本信息+说明草稿全自动）
./build.sh v0.1.3

# 2. 叫我润色发布说明并发布（一句话）
#    我只改一个文件：docs/releases/v0.1.3.md（草稿已按提交历史自动生成）
./release_sync.sh v0.1.3   # 我来跑：CHANGELOG 和关于页更新卡自动派生

# 3. 我提交+push+打 tag，然后
./publish.sh v0.1.3

```

### 第 1 步 · 发版准备（内容）

```bash
./build.sh v0.1.3            # 首参是版本号 → 自动升级版本信息再构建（也可跳过构建）
# 只想改版本号不构建：./release_bump.sh v0.1.3
```

脚本自动完成 6 处：`__init__.py __version__`（唯一事实源）、`pyproject.toml`、
`package.json`、`settings.py RELEASE_NOTES` version/date、CHANGELOG 脚手架节、
`docs/releases/v0.1.3.md` 发布说明草稿（**自动从上个 tag 以来的 git 提交生成初稿**）。

随后只需润色一份文件：`docs/releases/v0.1.3.md`（亮点行 + 调整措辞），然后：

```bash
./release_sync.sh v0.1.3    # 由发布说明派生 CHANGELOG 节与关于页 RELEASE_NOTES（幂等）
```

CHANGELOG 与关于页更新卡不再手写——发布说明是唯一事实源，一处润色三处生效。

### 第 2 步 · 提交并打 tag（触发 CI 受保护构建）

```bash
git add -A && git commit -m "release: v0.1.3 <一句话亮点>"
git push origin master
git tag v0.1.3 && git push origin v0.1.3     # tag push 自动触发 build-win32.yml 受保护构建
```

### 第 3 步 · 一键发布

```bash
./publish.sh v0.1.3     # 就这一条。等 CI → 取产物 → 快照 → 推 GitHub+Gitee → 双仓 Release+附件
./publish.sh            # 甚至版本号都可以不写（自动读当前版本）
```

可选项（几乎用不到）：`--dry-run` 只验不发；`--repush-only` 只重推双仓；
`--win32-zip <包>` 跳过 CI 手动给包；`--skip-release` 不发 Release。

## 硬约束与铁律

- **win32 的 .pyd 只能 CI/Windows 编译**；Linux 本机 `./build.sh linux` 只出 .deb
- **publish.sh 绝不推送本地共享 tag**（本地 tag 与私有仓共享、指向源码历史，推上去=泄露源码）；远端 tag 由快照 HEAD（Gitee）与 `gh release --target master`（GitHub）生成
- Gitee API 令牌必须走 query 参数 `?access_token=`（JSON 体报误导性 40001）；令牌在 `~/.config/gitee/token`（600，跨项目共享）
- 内嵌 Python 版本见 build.sh `PY_EMBED_VERSION`；改 package.json 依赖须同步 lock
- 快照 master 由 publish.sh 独家 force 管理，属预期；勿在公开仓手动提交
