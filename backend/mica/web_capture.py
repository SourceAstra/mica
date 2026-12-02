"""短生命周期内置浏览器窗口：供用户手动完成验证/登录后提取渲染正文并回传 Mica。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_EXTRACT_JS = """(() => {
  const sel = (window.getSelection ? window.getSelection().toString() : "").trim();
  const root = document.querySelector("article,main,[role='article'],.prose,.markdown-body");
  const raw = sel || (root && root.innerText && root.innerText.trim().length >= 200
    ? root.innerText
    : (document.body ? document.body.innerText : "")) || "";
  return JSON.stringify({
    url: location.href,
    title: document.title || "",
    text: raw.trim(),
    html: document.documentElement ? document.documentElement.outerHTML : ""
  });
})()"""

_INJECT_BTN_JS = f"""(() => {{
  if (document.getElementById("__mica_cap_btn")) return;
  const btn = document.createElement("button");
  btn.id = "__mica_cap_btn";
  btn.type = "button";
  btn.textContent = "导入正文到 Mica";
  Object.assign(btn.style, {{
    position: "fixed", top: "14px", right: "16px", zIndex: "2147483647",
    padding: "9px 16px", borderRadius: "10px", border: "1px solid #1b5e3d",
    background: "#2d6a4f", color: "#fff", fontSize: "13px", fontWeight: "600",
    cursor: "pointer", boxShadow: "0 6px 18px rgba(0,0,0,0.28)"
  }});
  btn.addEventListener("click", () => {{
    btn.disabled = true;
    btn.textContent = "正在导入…";
    window.pywebview.api.capture({_EXTRACT_JS});
  }});
  document.documentElement.appendChild(btn);
}})();"""


def _run_gtk_webkit(url: str, title: str, profile_dir: str) -> str | None:
    import gi

    gi.require_version("Gtk", "3.0")
    for ver in ("4.1", "4.0"):
        try:
            gi.require_version("WebKit2", ver)
            break
        except ValueError:
            continue
    from gi.repository import Gtk, WebKit2  # type: ignore[import-not-found]

    manager = WebKit2.WebsiteDataManager(
        base_data_directory=profile_dir,
        base_cache_directory=profile_dir,
    )
    context = WebKit2.WebContext.new_with_website_data_manager(manager)
    view = WebKit2.WebView.new_with_context(context)
    view.load_uri(url)

    win = Gtk.Window()
    win.set_default_size(1120, 820)
    header = Gtk.HeaderBar(
        title=title or "Mica 内置浏览器",
        subtitle="完成浏览或验证后，点击右侧按钮导入伴读",
        show_close_button=True,
    )
    btn = Gtk.Button(label="导入正文到 Mica")
    btn.get_style_context().add_class("suggested-action")
    header.pack_end(btn)
    win.set_titlebar(header)
    win.add(view)

    captured: list[str] = []

    def on_js_done(source_view, result) -> None:
        try:
            js_res = source_view.run_javascript_finish(result)
            val = js_res.get_js_value().to_string() if js_res else ""
            if val:
                captured.append(val)
        finally:
            Gtk.main_quit()

    def on_capture(_button) -> None:
        btn.set_sensitive(False)
        btn.set_label("正在提取…")
        view.run_javascript(_EXTRACT_JS, None, on_js_done)

    btn.connect("clicked", on_capture)
    win.connect("destroy", lambda *_: Gtk.main_quit())
    win.show_all()
    Gtk.main()
    return captured[0] if captured else None


def _run_pywebview(url: str, title: str, profile_dir: str) -> str | None:
    import webview  # type: ignore[import-not-found]

    captured: list[str] = []

    class Api:
        def capture(self, payload: str) -> None:
            if payload:
                captured.append(payload)
            win.destroy()

    win = webview.create_window(title or "Mica 内置浏览器", url, width=1120, height=820, js_api=Api())
    win.events.loaded += lambda: win.evaluate_js(_INJECT_BTN_JS)
    webview.start(private_mode=False, storage_path=profile_dir)
    return captured[0] if captured else None


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) < 3:
        sys.stderr.write("参数不足：需要 url title profile_dir\n")
        return 3
    url, title, profile_dir = args[0], args[1], args[2]
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        sys.stderr.write("当前服务环境无图形桌面（无 DISPLAY/WAYLAND），请使用 Chrome Gemini 伴读\n")
        return 3

    Path(profile_dir).mkdir(parents=True, exist_ok=True)
    runners = (_run_gtk_webkit, _run_pywebview) if sys.platform.startswith("linux") else (_run_pywebview,)
    available = False
    for runner in runners:
        try:
            payload = runner(url, title, profile_dir)
            available = True
            if payload is None:
                return 2
            sys.stdout.write(payload)
            sys.stdout.flush()
            return 0
        except (ImportError, ValueError):
            continue
    if not available:
        sys.stderr.write("缺少内置浏览器依赖（请执行 pip install pywebview）\n")
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
