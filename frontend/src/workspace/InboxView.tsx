import { useEffect, useState } from "react";
import { ArrowRight, Clock } from "lucide-react";
import { api, date, message } from "./api";
import type { InboxEntry } from "./types";
import { Empty, StatusPill, WorkspacePageHeader } from "./ui";

export function InboxView({
  navigate,
}: {
  navigate: (route: "today" | "library" | "discover" | "outputs", entry: InboxEntry) => void;
}) {
  const [items, setItems] = useState<InboxEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [snoozedCount, setSnoozedCount] = useState(0);
  const [showAll, setShowAll] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = () => {
    setLoading(true);
    setError("");
    api<{
      items: InboxEntry[];
      total: number;
      snoozed_count: number;
    }>(`/inbox?all=${showAll ? "1" : "0"}`)
      .then((d) => {
        setItems(d.items);
        setTotal(d.total);
        setSnoozedCount(d.snoozed_count);
      })
      .catch((e) => setError(message(e)))
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    load();
  }, [showAll]);

  const snooze = async (ref: string) => {
    try {
      await api(`/inbox/${encodeURIComponent(ref)}/snooze`, {
        method: "POST",
        body: JSON.stringify({ hours: 24 }),
      });
      load();
    } catch (e) {
      setError(message(e));
    }
  };

  return (
    <section className="workspace-inbox-page">
      <WorkspacePageHeader title="待办" context={`${total} 项`} />
      {error && (
        <div className="workspace-error" role="alert">
          {error}
        </div>
      )}
      {loading && <p role="status">正在聚合待决策事项…</p>}

      {!loading && items.length === 0 && (
        <Empty>
          当前没有待处理事项。{snoozedCount ? ` · 另有 ${snoozedCount} 项已延后提醒` : ""}
        </Empty>
      )}

      <div className="workspace-stack">
        {items.map((entry) => (
          <article key={entry.item_ref} className="workspace-noteitem">
            <div className="workspace-cardhead">
              <strong>{entry.title}</strong>
              <StatusPill
                tone={
                  entry.risk === "high"
                    ? "danger"
                    : entry.risk === "medium"
                      ? "warn"
                      : "neutral"
                }
              >
                风险：{entry.risk}
              </StatusPill>
            </div>
            <dl className="workspace-inboxdl">
              <div>
                <dt>要决定什么</dt>
                <dd>{entry.what_to_decide}</dd>
              </div>
              <div>
                <dt>为什么需要你</dt>
                <dd>{entry.why_you}</dd>
              </div>
              <div>
                <dt>不处理的后果</dt>
                <dd>{entry.consequence_if_ignored}</dd>
              </div>
              <div>
                <dt>默认动作与期限</dt>
                <dd>{entry.default_action_and_deadline}</dd>
              </div>
            </dl>
            <div className="workspace-actions" style={{ margin: "10px 0 0" }}>
              <button
                className="workspace-primary"
                onClick={() => {
                  const route =
                    entry.route_hint === "library" ||
                    entry.route_hint === "discover" ||
                    entry.route_hint === "outputs"
                      ? entry.route_hint
                      : "today";
                  navigate(route, entry);
                }}
              >
                前往处理 <ArrowRight size={15} />
              </button>
              <button
                className="workspace-btn"
                onClick={() => snooze(entry.item_ref)}
              >
                <Clock size={15} /> 延后 24 小时
              </button>
              <small className="workspace-note">{date(entry.created_at)}</small>
            </div>
          </article>
        ))}
      </div>

      {total > 5 && (
        <div className="workspace-actions">
          <button
            className="workspace-btn"
            onClick={() => setShowAll((v) => !v)}
          >
            {showAll ? "仅看前 5 项" : `展开全部 ${total} 项`}
          </button>
        </div>
      )}
    </section>
  );
}
