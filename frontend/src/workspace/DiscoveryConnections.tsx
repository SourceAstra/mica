import { useAsyncAction } from "./useAsyncAction";
import { useEffect, useState } from "react";
import { FolderGit2 } from "lucide-react";
import { api, message } from "./api";
import type { Connector } from "./types";
import { Card, Empty, StatusPill } from "./ui";

type AccessProps = { domains: string[]; onChanged: () => void };

export function DiscoveryConnections({ domains, onChanged }: AccessProps) {
  const [connectors, setConnectors] = useState<Connector[]>([]);
  const [error, setError] = useState("");
  const actions = useAsyncAction(setError);
  const [notice, setNotice] = useState("");
  // 外部连接器
  const [connName, setConnName] = useState("");
  const [connAdapter, setConnAdapter] = useState<Connector["adapter"]>("markdown");
  const [connScope, setConnScope] = useState("");
  const [dryRunResult, setDryRunResult] = useState<{
    id: string;
    inventory_hash: string;
    summary: { count: number; domain: string };
  } | null>(null);

  const loadAll = () => {
    void api<{ connectors: Connector[] }>("/connectors")
      .then((r) => setConnectors(r.connectors))
      .catch((e) => setError(message(e)));
  };

  useEffect(loadAll, []);

  return (
    <>
      {error && <p className="workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}
      <div className="discovery-access-grid">
        <Card title="注册外部只读连接器" icon={FolderGit2}>
          <form
            className="workspace-form"
            onSubmit={async (e) => {
              e.preventDefault();
              setError("");
              try {
                await api("/connectors", {
                  method: "POST",
                  body: JSON.stringify({
                    name: connName,
                    adapter: connAdapter,
                    scope_ref: connScope,
                  }),
                });
                setConnName("");
                setConnScope("");
                loadAll();
              } catch (err) {
                setError(message(err));
              }
            }}
          >
            <label>
              连接名称
              <input
                required
                value={connName}
                onChange={(e) => setConnName(e.target.value)}
                placeholder="如：我的 Obsidian 笔记库"
              />
            </label>
            <label>
              类型
              <select
                value={connAdapter}
                onChange={(e) =>
                  setConnAdapter(e.target.value as Connector["adapter"])
                }
              >
                <option value="markdown">Markdown 目录（只读）</option>
                <option value="obsidian">Obsidian Vault（只读）</option>
                <option value="astrawiki">AstraWiki 实例（只读）</option>
              </select>
            </label>
            <label>
              本机绝对路径或只读 HTTP 地址
              <input
                required
                value={connScope}
                onChange={(e) => setConnScope(e.target.value)}
                placeholder="/path/to/vault 或 http://127.0.0.1:8090"
              />
            </label>
            <button className="workspace-primary">注册只读连接</button>
          </form>
          <div style={{ marginTop: 18 }}>
            <button
              className="workspace-btn"
              disabled={actions.busy}
              onClick={() => void actions.run(async () => {
                const res = await api<{ target_dir: string; page_count: number }>(
                  "/exports",
                  {
                    method: "POST",
                    body: JSON.stringify({ domain: "", target_dir: "" }),
                  },
                );
                setNotice(
                  `已单向导出 ${res.page_count} 篇知识至独立目录：${res.target_dir}`,
                );
              })}
            >
              单向导出知识库 Markdown 包（不覆盖旧文件）
            </button>
          </div>
        </Card>

        <Card title="已接入外部来源">
          {connectors.length ? (
            connectors.map((c) => (
              <article key={c.id} className="workspace-noteitem">
                <div className="workspace-cardhead">
                  <strong>
                    {c.name} ({c.adapter})
                  </strong>
                  <StatusPill
                    tone={
                      c.status === "available"
                        ? "ok"
                        : c.status === "revoked"
                          ? "danger"
                          : "warn"
                    }
                  >
                    {c.status}
                  </StatusPill>
                </div>
                <p className="workspace-note">{c.scope_ref}</p>
                {c.last_error && <p className="workspace-note">{c.last_error}</p>}
                <div className="workspace-actions" style={{ margin: "8px 0" }}>
                  <button
                    className="workspace-btn"
                    disabled={actions.busy}
                    onClick={() => void actions.run(async () => {
                      await api(`/connectors/${c.id}/probe`, { method: "POST" });
                      loadAll();
                    })}
                  >
                    探测
                  </button>
                  <button
                    className="workspace-btn"
                    onClick={async () => {
                      try {
                        const r = await api<{ scanned_count: number }>(
                          `/connectors/${c.id}/scan`,
                          { method: "POST" },
                        );
                        setNotice(`只读扫描完成：发现 ${r.scanned_count} 份外部文档`);
                        loadAll();
                      } catch (err) {
                        setError(message(err));
                      }
                    }}
                  >
                    只读扫描
                  </button>
                  <button
                    className="workspace-btn"
                    onClick={async () => {
                      try {
                        const r = await api<NonNullable<typeof dryRunResult>>(
                          "/imports",
                          {
                            method: "POST",
                            body: JSON.stringify({
                              connector_id: c.id,
                              domain: domains[0] || "未分类",
                            }),
                          },
                        );
                        setDryRunResult(r);
                      } catch (err) {
                        setError(message(err));
                      }
                    }}
                  >
                    试导入 (Dry-Run)
                  </button>
                  <button
                    className="workspace-btn"
                    disabled={actions.busy}
                    onClick={() => void actions.run(async () => {
                      await api(`/connectors/${c.id}/revoke`, { method: "POST" });
                      loadAll();
                    })}
                  >
                    撤销授权
                  </button>
                </div>
              </article>
            ))
          ) : (
            <Empty>尚未连接外部知识库。</Empty>
          )}
          {dryRunResult && (
            <div className="workspace-probecard">
              <p>
                试导入清点：{dryRunResult.summary.count} 份文档 → 领域「
                {dryRunResult.summary.domain}」
              </p>
              <button
                className="workspace-primary"
                disabled={actions.busy}
                onClick={() => void actions.run(async () => {
                  const res = await api<{ imported_count: number }>(
                    `/imports/${dryRunResult.id}/approve`,
                    {
                      method: "POST",
                      body: JSON.stringify({
                        inventory_hash: dryRunResult.inventory_hash,
                      }),
                    },
                  );
                  setNotice(`已导入 ${res.imported_count} 份外部参考资料`);
                  setDryRunResult(null);
                  onChanged();
                })}
              >
                确认导入为参考候选
              </button>
            </div>
          )}
        </Card>
      </div>
    </>
  );
}
