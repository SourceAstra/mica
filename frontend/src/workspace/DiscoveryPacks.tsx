import { useCallback, useEffect, useRef, useState } from "react";
import { CheckCircle2, Copy, Download, Link2, Package, Plus, RefreshCw, Trash2, Upload, X } from "lucide-react";
import { api, message } from "./api";
import { Card } from "./ui";

type Props = {
  domains: string[];
  onChanged: () => void;
};

type ExportFormat = "toml" | "json" | "opml";
type AddMode = "file" | "url" | "paste";

type PackSourceCandidate = {
  title: string;
  domain: string;
  url: string;
  adapter: string;
  interval_hours: number;
  probe?: { ok?: boolean; item_count?: number; latest_published_at?: string | null; error?: string };
};

type PackPreview = {
  pack_id: string;
  name: string;
  version: string;
  source_format: string;
  is_builtin?: boolean;
  can_install_catalog: boolean;
  existing_installed?: { filename: string; version: string } | null;
  roles: { id: string; occupation: string }[];
  domains: { id?: string; name: string; branches?: string[] }[];
  add_sources: PackSourceCandidate[];
  locked_conflicts: { url: string; reason: string }[];
  skipped_sources: { url: string; reason: string }[];
  note: string;
  resolved_pack?: Record<string, unknown>;
  resolved_raw_toml?: string;
};

type InstalledPack = {
  filename: string;
  pack_id: string;
  name: string;
  version: string;
  author: string;
  description: string;
  source?: "user" | "builtin";
  removable?: boolean;
  ok: boolean;
  domain_count: number;
  role_count: number;
  source_count: number;
  domain_names: string[];
  role_names: string[];
  errors: string[];
  warnings: string[];
};

const FORMAT_LABELS: Record<ExportFormat, string> = {
  toml: "Mica 扩展包（.toml，推荐）",
  json: "完整工作区包（.json）",
  opml: "通用 RSS 订阅表（.opml）",
};

function triggerDownload(filename: string, content: string) {
  const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export function DiscoveryPacks({ domains, onChanged }: Props) {
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const previewRef = useRef<HTMLDivElement | null>(null);

  // 1. 分享导出
  const [packName, setPackName] = useState("my-mica-pack");
  const [exportFmt, setExportFmt] = useState<ExportFormat>("toml");
  const [selectedDomains, setSelectedDomains] = useState<string[]>(domains);
  const [exported, setExported] = useState<{ filename: string; content: string; count: number } | null>(null);

  // 2. 单一入口「添加知识包」
  const [addMode, setAddMode] = useState<AddMode>("file");
  const [rawText, setRawText] = useState("");
  const [filename, setFilename] = useState("");
  const [remoteUrl, setRemoteUrl] = useState("");
  const [syncSources, setSyncSources] = useState(true);
  const [busyPreview, setBusyPreview] = useState(false);
  const [busyProbe, setBusyProbe] = useState(false);
  const [busyApply, setBusyApply] = useState(false);
  const [busyUninstall, setBusyUninstall] = useState(false);
  const [preview, setPreview] = useState<PackPreview | null>(null);
  const previewReqIdRef = useRef(0);

  // 3. 已生效扩展包（用户安装 + 官方内置）
  const [installed, setInstalled] = useState<InstalledPack[]>([]);
  const [builtinPacks, setBuiltinPacks] = useState<InstalledPack[]>([]);

  useEffect(() => {
    setSelectedDomains((prev) => {
      const valid = prev.filter((d) => domains.includes(d));
      return valid.length ? valid : domains;
    });
  }, [domains]);

  const loadInstalled = useCallback(async () => {
    try {
      const res = await api<{ packs: InstalledPack[]; builtin_packs?: InstalledPack[] }>("/packs/installed");
      setInstalled(res.packs ?? []);
      setBuiltinPacks(res.builtin_packs ?? []);
    } catch (err) {
      setError(message(err));
    }
  }, []);

  useEffect(() => {
    void loadInstalled();
  }, [loadInstalled]);

  async function handleExport(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setNotice("");
    const targetDomains = selectedDomains.length ? selectedDomains : domains;
    if (!targetDomains.length) {
      setError("请至少选择一个领域后再导出知识包。");
      return;
    }
    try {
      const res = await api<{
        filename: string;
        content: string;
        privacy_report: { source_count: number };
      }>("/packs/export", {
        method: "POST",
        body: JSON.stringify({ name: packName, domains: targetDomains, format: exportFmt }),
      });
      setExported({
        filename: res.filename,
        content: res.content,
        count: res.privacy_report?.source_count ?? 0,
      });
      setNotice(`已生成脱敏知识包（${res.filename}，含 ${res.privacy_report?.source_count ?? 0} 个公开来源）。`);
    } catch (err) {
      setError(message(err));
    }
  }

  async function handlePreview(override?: { raw_text?: string; filename?: string; url?: string }) {
    setError("");
    setNotice("");
    const reqId = ++previewReqIdRef.current;
    setBusyPreview(true);
    try {
      const payload: Record<string, unknown> = {};
      const textVal = override?.raw_text ?? rawText;
      const urlVal = override?.url ?? remoteUrl;
      if (textVal.trim()) {
        payload.raw_text = textVal;
        payload.filename = override?.filename ?? filename;
      } else if (urlVal.trim()) {
        payload.url = urlVal.trim();
      } else {
        setError("请上传文件、粘贴知识包内容，或输入公开 HTTPS 链接。");
        return;
      }
      const res = await api<PackPreview>("/packs/import/preview", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (reqId !== previewReqIdRef.current) return; // 已被后发的预览请求取代
      setPreview(res);
      setSyncSources(true);
      requestAnimationFrame(() => previewRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" }));
    } catch (err) {
      if (reqId !== previewReqIdRef.current) return;
      setPreview(null);
      setError(message(err));
    } finally {
      if (reqId === previewReqIdRef.current) setBusyPreview(false);
    }
  }

  async function handleProbePreview() {
    if (!preview?.add_sources.length) return;
    setError("");
    setBusyProbe(true);
    try {
      // 探针会把 url 规范化（重定向/嗅探），结果须按下标回填而非按 url 匹配。
      const targets = preview.add_sources.slice(0, 20);
      const res = await api<{ results: PackSourceCandidate[] }>("/sources/probe", {
        method: "POST",
        body: JSON.stringify({ sources: targets }),
        timeoutMs: 90000,
      });
      const probeByUrl = new Map<string, PackSourceCandidate["probe"]>();
      targets.forEach((orig, idx) => {
        const item = res.results[idx];
        if (item) probeByUrl.set(orig.url, item.probe);
      });
      setPreview((cur) =>
        cur
          ? {
              ...cur,
              add_sources: cur.add_sources.map((src) => ({
                ...src,
                probe: probeByUrl.get(src.url) ?? src.probe,
              })),
            }
          : cur,
      );
      const okCount = res.results.filter((r) => r.probe?.ok).length;
      const capped = preview.add_sources.length > targets.length ? `（仅体检前 ${targets.length} 个，共 ${preview.add_sources.length} 个）` : "";
      setNotice(`试采体检完成：${okCount}/${res.results.length} 个来源当前可正常读取${capped}。`);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusyProbe(false);
    }
  }

  async function handleApply() {
    if (!preview?.resolved_pack) return;
    setError("");
    setBusyApply(true);
    try {
      const res = await api<{
        installed_catalog?: { filename: string; version: string } | null;
        added_branches: number;
        added_sources: number;
      }>("/packs/import/apply", {
        method: "POST",
        body: JSON.stringify({
          pack: preview.resolved_pack,
          raw_toml: preview.resolved_raw_toml,
          install_catalog: preview.can_install_catalog,
          sync_sources: preview.can_install_catalog ? syncSources : true,
          confirm: true,
        }),
      });
      const parts: string[] = [];
      if (res.installed_catalog) {
        parts.push(`已安装扩展包 ${res.installed_catalog.filename} (v${res.installed_catalog.version})`);
      }
      if (res.added_sources > 0) {
        parts.push(`新增 ${res.added_sources} 个待试采来源`);
      }
      if (res.added_branches > 0) {
        parts.push(`新增 ${res.added_branches} 个分支`);
      }
      setNotice(parts.length ? `${parts.join(" · ")}。` : "知识包已同步完成。");
      setPreview(null);
      setRawText("");
      setFilename("");
      setRemoteUrl("");
      await loadInstalled();
      onChanged();
    } catch (err) {
      setError(message(err));
      await loadInstalled(); // 半失败（包已落盘但来源同步出错）时列表不能失步
      onChanged();
    } finally {
      setBusyApply(false);
    }
  }

  async function loadPackAction(item: InstalledPack, mode: "preview" | "download") {
    setError("");
    try {
      const src = item.source === "builtin" ? "builtin" : "user";
      const res = await api<{ filename: string; content: string }>(
        `/packs/content/${src}/${encodeURIComponent(item.filename)}`,
      );
      if (mode === "download") {
        triggerDownload(res.filename, res.content);
        setNotice(`已下载 ${res.filename}。`);
      } else {
        await handlePreview({ raw_text: res.content, filename: res.filename });
      }
    } catch (err) {
      setError(message(err));
    }
  }

  async function handleUninstall(targetFilename: string) {
    if (!window.confirm(`确定卸载扩展包「${targetFilename}」吗？（已启用的本地订阅源不受影响）`)) return;
    setError("");
    setBusyUninstall(true);
    try {
      await api(`/packs/installed/${encodeURIComponent(targetFilename)}`, { method: "DELETE" });
      setNotice(`已卸载扩展包 ${targetFilename}（已启用的本地订阅源不受影响）。`);
      await loadInstalled();
      onChanged();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusyUninstall(false);
    }
  }

  const allPacks = [...installed, ...builtinPacks];

  return (
    <>
      {error && <p className="workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}

      <div className="packs-top-grid">
        <Card title="分享我的知识包" icon={Package}>
          <form className="workspace-form" onSubmit={handleExport}>
            <div className="workspace-two">
              <label>
                知识包名称
                <input required value={packName} onChange={(e) => setPackName(e.target.value)} />
              </label>
              <label>
                导出格式
                <select value={exportFmt} onChange={(e) => setExportFmt(e.target.value as ExportFormat)}>
                  {(Object.entries(FORMAT_LABELS) as [ExportFormat, string][]).map(([k, label]) => (
                    <option key={k} value={k}>{label}</option>
                  ))}
                </select>
              </label>
            </div>
            {domains.length > 0 && (
              <fieldset style={{ border: "none", padding: 0, margin: 0 }}>
                <legend className="workspace-note" style={{ marginBottom: 6 }}>选择要分享的领域</legend>
                <div className="packs-domain-chips">
                  {domains.map((dom) => {
                    const checked = selectedDomains.includes(dom);
                    return (
                      <label key={dom} className="packs-domain-chip">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) =>
                            setSelectedDomains((cur) =>
                              e.target.checked ? [...cur, dom] : cur.filter((item) => item !== dom),
                            )
                          }
                        />
                        {dom}
                      </label>
                    );
                  })}
                </div>
              </fieldset>
            )}
            <div className="workspace-actions" style={{ marginTop: "auto" }}>
              <button className="workspace-primary" type="submit">生成脱敏知识包</button>
              {exported && (
                <>
                  <button
                    className="workspace-btn"
                    type="button"
                    onClick={() => triggerDownload(exported.filename, exported.content)}
                  >
                    <Download size={14} aria-hidden="true" /> 下载
                  </button>
                  <button
                    className="workspace-btn"
                    type="button"
                    onClick={async () => {
                      try {
                        await navigator.clipboard.writeText(exported.content);
                        setNotice(`已复制 ${exported.filename} 内容到剪贴板。`);
                      } catch {
                        setError("复制失败，请在下方展开内容后手动选中复制。");
                      }
                    }}
                  >
                    <Copy size={14} aria-hidden="true" /> 复制
                  </button>
                </>
              )}
            </div>
            {exported && (
              <details>
                <summary className="workspace-note" style={{ cursor: "pointer" }}>
                  查看已生成的 {exported.filename}（含 {exported.count} 个公开来源）
                </summary>
                <textarea rows={5} readOnly value={exported.content} style={{ marginTop: 8, width: "100%" }} aria-label="导出的知识包内容" />
              </details>
            )}
          </form>
        </Card>

        <Card title="添加知识包" icon={Plus}>
          <div className="workspace-form">
            <div className="packs-mode-tabs" role="tablist" aria-label="添加知识包方式">
              {([
                ["file", "本地文件"],
                ["url", "HTTPS 链接"],
                ["paste", "粘贴文本"],
              ] as const).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  role="tab"
                  aria-selected={addMode === key}
                  className={addMode === key ? "packs-mode-tab active" : "packs-mode-tab"}
                  onClick={() => setAddMode(key)}
                >
                  {label}
                </button>
              ))}
            </div>

            {addMode === "file" && (
              <div className="packs-upload-box">
                <div>
                  <div style={{ fontSize: 13.5, fontWeight: 500 }}>
                    {filename ? `已选择：${filename}` : "选择 .toml / .json / .opml 知识包文件"}
                  </div>
                  <p className="workspace-note" style={{ margin: "3px 0 0" }}>
                    载入后自动在下方展示差异预览，确认后即插即用。
                  </p>
                </div>
                <label className="workspace-btn" style={{ cursor: "pointer", flexShrink: 0, flexDirection: "row", alignItems: "center" }}>
                  <Upload size={14} aria-hidden="true" /> 选择文件
                  <input
                    type="file"
                    accept=".toml,.json,.opml,.xml,text/plain"
                    style={{ display: "none" }}
                    onChange={async (e) => {
                      const file = e.target.files?.[0];
                      if (!file) return;
                      const text = await file.text();
                      setFilename(file.name);
                      await handlePreview({ raw_text: text, filename: file.name });
                      e.target.value = "";
                    }}
                  />
                </label>
              </div>
            )}

            {addMode === "url" && (
              <label>
                公开 HTTPS 分享链接（如 GitHub Raw）
                <span style={{ display: "flex", gap: 8, alignItems: "center" }}>
                  <input
                    style={{ flex: 1, minWidth: 0 }}
                    value={remoteUrl}
                    placeholder="https://raw.githubusercontent.com/.../pack.toml"
                    onChange={(e) => setRemoteUrl(e.target.value)}
                  />
                  <button
                    className="workspace-btn"
                    style={{ flexShrink: 0 }}
                    type="button"
                    disabled={!remoteUrl.trim() || busyPreview}
                    onClick={() => void handlePreview({ raw_text: "", url: remoteUrl })}
                  >
                    <Link2 size={14} aria-hidden="true" /> {busyPreview ? "拉取中…" : "拉取预览"}
                  </button>
                </span>
              </label>
            )}

            {addMode === "paste" && (
              <>
                <label>
                  粘贴知识包内容（TOML / JSON / OPML）
                  <textarea
                    rows={4}
                    value={rawText}
                    onChange={(e) => setRawText(e.target.value)}
                    placeholder="粘贴 .toml / .mica-pack.json / .opml 文本"
                  />
                </label>
                <div className="workspace-actions">
                  <button
                    className="workspace-btn"
                    type="button"
                    disabled={!rawText.trim() || busyPreview}
                    onClick={() => void handlePreview({ raw_text: rawText, filename: filename || "pasted.toml" })}
                  >
                    {busyPreview ? "解析中…" : "解析预览"}
                  </button>
                </div>
              </>
            )}

            <p className="workspace-note" style={{ margin: "auto 0 0" }}>
              支持社区扩展包（<code>.toml</code>）、工作区包（<code>.json</code>）与通用订阅表（<code>.opml</code>），导入永不覆盖已锁定来源。
            </p>
          </div>
        </Card>
      </div>

      {preview && (
        <div ref={previewRef} style={{ marginTop: 14 }}>
          <Card
            title={`预览：${preview.name}（v${preview.version} · ${preview.source_format.toUpperCase()}）`}
            icon={Package}
          >
            <div className="workspace-form" style={{ gap: 10 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
                <p className="workspace-note" style={{ margin: 0 }}>
                  {preview.is_builtin ? "官方内置包 · " : ""}
                  {preview.existing_installed ? `将从 v${preview.existing_installed.version} 升级 · ` : ""}
                  含 {preview.roles.length} 个身份模板 · {preview.domains.length} 个主题 · 新增 {preview.add_sources.length} 个待同步来源
                  {preview.locked_conflicts.length > 0 && ` · 保留本地锁定 ${preview.locked_conflicts.length} 个`}
                  {preview.skipped_sources.length > 0 && ` · 跳过无效链 ${preview.skipped_sources.length} 个`}
                </p>
                <div className="workspace-actions">
                  {preview.add_sources.length > 0 && (
                    <button className="workspace-btn" type="button" disabled={busyProbe} onClick={() => void handleProbePreview()}>
                      <RefreshCw size={14} aria-hidden="true" /> {busyProbe ? "体检中…" : "一键试采体检"}
                    </button>
                  )}
                  <button className="workspace-primary" type="button" disabled={busyApply} onClick={() => void handleApply()}>
                    {busyApply ? "处理中…" : preview.is_builtin ? "确认同步来源" : preview.existing_installed ? "确认升级知识包" : "确认添加知识包"}
                  </button>
                  <button className="workspace-btn" type="button" aria-label="关闭预览" onClick={() => setPreview(null)}>
                    <X size={14} aria-hidden="true" /> 关闭
                  </button>
                </div>
              </div>

              {preview.can_install_catalog && preview.add_sources.length > 0 && (
                <label className="packs-inline-check">
                  <input type="checkbox" checked={syncSources} onChange={(e) => setSyncSources(e.target.checked)} />
                  同时将这 {preview.add_sources.length} 个新来源加入我的待试采订阅
                </label>
              )}

              {preview.add_sources.length > 0 ? (
                <ul className="packs-preview-sources">
                  {preview.add_sources.map((src) => (
                    <li key={src.url}>
                      {src.title || src.url}
                      <span className="workspace-note">（{src.domain}）</span>
                      {src.probe && (
                        <span className="workspace-note">
                          {" "}— {src.probe.ok ? `✓ ${src.probe.item_count ?? 0} 条${src.probe.latest_published_at ? ` · ${src.probe.latest_published_at.slice(0, 10)}` : ""}` : `✗ ${src.probe.error || "不可达"}`}
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="workspace-note" style={{ margin: 0 }}>
                  该知识包中的所有公开来源均已在你的订阅列表中，无需重复添加。
                </p>
              )}
              <p className="workspace-note" style={{ margin: 0 }}>{preview.note}</p>
            </div>
          </Card>
        </div>
      )}

      <div style={{ marginTop: 14 }}>
        <Card title={`已生效的目录扩展包（${allPacks.length}）`} icon={CheckCircle2}>
          {allPacks.length === 0 ? (
            <p className="workspace-note">
              暂未安装扩展包。在上方上传或拉取 <code>.toml</code> / <code>.json</code> 知识包后即可生效。
            </p>
          ) : (
            <div className="packs-installed-grid">
              {allPacks.map((item) => {
                const isBuiltin = item.source === "builtin" || item.removable === false;
                return (
                  <div key={`${item.source ?? "user"}-${item.filename}`} className="packs-installed-item">
                    <div>
                      <div className="packs-installed-head">
                        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                          <strong>{item.name}</strong>
                          <span className="packs-badge">{isBuiltin ? "官方内置" : "用户安装"}</span>
                        </div>
                        <span className="workspace-note" style={{ fontSize: 12 }}>
                          v{item.version} · {item.source_count} 源
                        </span>
                      </div>
                      {(item.domain_names.length > 0 || item.role_names.length > 0) && (
                        <p className="workspace-note" style={{ margin: "6px 0 0", fontSize: 12.5 }}>
                          {item.domain_names.length > 0 ? `主题：${item.domain_names.join("、")}` : ""}
                          {item.domain_names.length > 0 && item.role_names.length > 0 ? " · " : ""}
                          {item.role_names.length > 0 ? `身份：${item.role_names.join("、")}` : ""}
                        </p>
                      )}
                      {item.description && (
                        <p className="workspace-note" style={{ margin: "4px 0 0", fontSize: 12.5 }}>{item.description}</p>
                      )}
                      {item.warnings.length > 0 && (
                        <p className="workspace-note" style={{ margin: "4px 0 0", fontSize: 12 }}>提示：{item.warnings.join("；")}</p>
                      )}
                      {item.errors.length > 0 && (
                        <p className="workspace-error" style={{ margin: "4px 0 0", fontSize: 12 }}>校验错误：{item.errors.join("；")}</p>
                      )}
                    </div>
                    <div className="packs-installed-foot">
                      <span className="workspace-note" style={{ fontSize: 12 }}>{item.filename}</span>
                      <div style={{ display: "flex", gap: 6 }}>
                        <button
                          className="workspace-btn"
                          type="button"
                          disabled={busyPreview}
                          onClick={() => void loadPackAction(item, "preview")}
                        >
                          预览同步
                        </button>
                        <button
                          className="workspace-btn"
                          type="button"
                          onClick={() => void loadPackAction(item, "download")}
                        >
                          <Download size={14} aria-hidden="true" /> 下载
                        </button>
                        {!isBuiltin && (
                          <button
                            className="workspace-btn"
                            type="button"
                            disabled={busyUninstall}
                            onClick={() => void handleUninstall(item.filename)}
                          >
                            <Trash2 size={14} aria-hidden="true" /> 卸载
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </Card>
      </div>
    </>
  );
}
