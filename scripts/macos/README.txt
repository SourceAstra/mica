Mica for macOS
==============

项目主页：https://github.com/SourceAstra/mica
许可证：MIT（随包附上，见 Mica.app/Contents/Resources/LICENSE）。

安装与启动
----------
1. 把 Mica 拖进「应用程序」文件夹。
2. 双击 Mica。它是菜单栏应用：启动后会自动在浏览器打开界面；
   屏幕右上角菜单栏的「Mica」可以再次打开界面、打开数据目录或退出。

首次打开（重要）
----------------
这个应用没有经过 Apple 公证，macOS 第一次会拦截它。任选一种方式放行：
  · 在「应用程序」里右键点 Mica，选「打开」，在弹窗里再点一次「打开」。
    如果没有出现这个选项，请到「系统设置」→「隐私与安全性」底部点「仍要打开」。
  · 或者在终端执行：  xattr -cr /Applications/Mica.app
只需放行一次，之后可以正常双击。

数据与日志
----------
数据：~/Library/Application Support/Mica/.data
日志：~/Library/Application Support/Mica/logs/mica.log
替换或删除 Mica.app 不会影响数据目录。

已知限制
--------
· 镜像只适用于与构建机相同架构的 Mac（文件名里的 arm64 或 x86_64）。
· 本机没有 Chromium 系浏览器（Chrome / Edge）时，网页采集退回直连。
· 「演讲 PPT」功能依赖 NotebookLM 命令行工具，需要本机另外安装 Python 3.10+，
  或者已经安装好 notebooklm 命令。
· 应用没有 Apple 开发者签名，以后升级需要手动替换 Mica.app。
