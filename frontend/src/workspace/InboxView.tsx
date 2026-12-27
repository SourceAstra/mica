import { useEffect, useMemo, useState } from "react";
import { ArrowRight, Check, Clock, Lock, X } from "lucide-react";
import { api, date, message } from "./api";
import type { InboxEntry } from "./types";
import { Empty, StatusPill, Tabs, WorkspacePageHeader } from "./ui";
import { KeepTopicsModal } from "./TopicTagsModal";

const CHANNEL_LABELS = { feishu: "飞书", weixin: "微信", wecom: "企业微信", dingtalk: "钉钉" } as const;
type ChannelTab = keyof typeof CHANNEL_LABELS;
type InboxTab = "all" | ChannelTab | "other";
const tabOf = (e: InboxEntry): Exclude<InboxTab, "all"> =>
  e.category === "mobile_clip" && e.channel_id && e.channel_id in CHANNEL_LABELS ? (e.channel_id as ChannelTab) : "other";

export function InboxView({
  navigate,
  onChanged,
  domains = [],
}: {
  navigate: (route: "today" | "library" | "discover" | "outputs", entry: InboxEntry) => void;
  onChanged?: () => void;
  domains?: string[];
}) {
  const [items, setItems] = useState<InboxEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [snoozedCount, setSnoozedCount] = useState(0);
  const [tab, setTab] = useState<InboxTab>("all");
  const [privateMap, setPrivateMap] = useState<Record<string, boolean>>({});
  const [loading, setLoading] = useState(true);
  const [busyRef, setBusyRef] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [topicEntry, setTopicEntry] = useState<InboxEntry | null>(null);

  const load = () => {
    setLoading(true);
    setError("");
    api<{ items: InboxEntry[]; total: number; snoozed_count: number }>("/inbox?all=1")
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
  }, []);

  const counts = useMemo(() => {
    const c: Record<InboxTab, number> = { all: items.length, feishu: 0, weixin: 0, wecom: 0, dingtalk: 0, other: 0 };
    for (const e of items) c[tabOf(e)] += 1;
    return c;
  }, [items]);
  const visibleItems = useMemo(() => (tab === "all" ? items : items.filter((e) => tabOf(e) === tab)), [items, tab]);

  const snooze = async (ref: string) => {
    try {
      await api(`/inbox/${encodeURIComponent(ref)}/snooze`, {
        method: "POST",
        body: JSON.stringify({ hours: 24 }),
      });
      load();
      onChanged?.();
    } catch (e) {
      setError(message(e));
    }
  };

  const decideProposal = async (entry: InboxEntry, downgrade: boolean) => {
    setBusyRef(entry.item_ref);
    setError("");
    try {
      await api(`/delivery/proposals/${encodeURIComponent(entry.target_id)}`, { method: "POST", body: JSON.stringify({ downgrade }) });
      setNotice(downgrade ? "该规则后续提醒将并入每日精选。" : "已保留即时提醒。");
      load();
      onChanged?.();
    } catch (e) { setError(message(e)); }
    finally { setBusyRef(""); }
  };

  const isPrivateOf = (entry: InboxEntry) =>
    entry.target_id in privateMap ? privateMap[entry.target_id] : Boolean(entry.is_private);

  const acceptMobile = async (entry: InboxEntry, topics?: string[], domain?: string) => {
    const isPrivate = isPrivateOf(entry);
    setBusyRef(entry.item_ref);
    setError("");
    setNotice("");
    try {
      const res = await api<{ destination?: string }>(
        `/inbox/mobile/${encodeURIComponent(entry.target_id)}/accept`,
        {
          method: "POST",
          body: JSON.stringify(topics ? { is_private: isPrivate, topics, domain } : { is_private: isPrivate }),
        },
      );
      setNotice(res.destination === "library" ? "已仅存本机智库（私密，不外发）。" : "已送入「发现」精选信号。");
      setTopicEntry(null);
      load();
      onChanged?.();
    } catch (e) {
      setError(message(e));
      if (topics) throw e;
    } finally {
      setBusyRef("");
    }
  };

  const dismissMobile = async (entry: InboxEntry) => {
    setBusyRef(entry.item_ref);
    setError("");
    setNotice("");
    try {
      await api(`/inbox/mobile/${encodeURIComponent(entry.target_id)}/dismiss`, { method: "POST" });
      setNotice("已丢弃该条手机待办。");
      load();
      onChanged?.();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusyRef("");
    }
  };

  return (
    <section className="workspace-inbox-page">
      <WorkspacePageHeader
        title="待办"
        context={`${total} 项`}
        navigation={
          <Tabs
            id="inbox"
            className="workspace-tabs-line"
            label="待办来源分类"
            active={tab}
            onChange={setTab}
            items={[
              { id: "all", label: "全部", count: counts.all },
              ...(Object.entries(CHANNEL_LABELS) as [ChannelTab, string][]).map(([id, label]) => ({ id, label, count: counts[id] })),
              { id: "other", label: "其他", count: counts.other },
            ]}
          />
        }
      />
      {error && (
        <div className="workspace-error" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <p className="workspace-note" role="status">
          {notice}
        </p>
      )}
      {loading && <p role="status">正在聚合待决策事项…</p>}

      {!loading && visibleItems.length === 0 && (
        <Empty>
          当前没有待处理事项。{snoozedCount ? ` · 另有 ${snoozedCount} 项已延后提醒` : ""}
        </Empty>
      )}

      <div className="workspace-stack">
        {visibleItems.map((entry) => {
          const isMobile = entry.category === "mobile_clip";
          const isCaptured = isMobile && entry.mobile_status === "captured";
          const isPrivate = isMobile && isPrivateOf(entry);
          const busy = busyRef === entry.item_ref;
          const chLabel = (entry.channel_id && entry.channel_id in CHANNEL_LABELS ? CHANNEL_LABELS[entry.channel_id as ChannelTab] : "") || "其他";
          return (
            <article key={entry.item_ref} className="workspace-noteitem">
              <div className="workspace-cardhead">
                <strong>{entry.title}</strong>
                <StatusPill
                  tone={
                    isPrivate ? "warn" : isCaptured ? "ok" : entry.risk === "high" ? "danger" : entry.risk === "medium" ? "warn" : "neutral"
                  }
                >
                  {isMobile
                    ? `${chLabel}${entry.mobile_kind === "file" ? " · 文件" : isCaptured ? " · 已预抓" : " · 待取回"}`
                    : `风险：${entry.risk}`}
                </StatusPill>
              </div>
              <dl className="workspace-inboxdl">
                {isMobile && entry.url && (
                  <div>
                    <dt>原始链接</dt>
                    <dd className="workspace-inbox-url">{entry.url}</dd>
                  </div>
                )}
                {isMobile && entry.file_name && (
                  <div>
                    <dt>文件附件</dt>
                    <dd>{entry.file_name}</dd>
                  </div>
                )}
                {isMobile && entry.note && (
                  <div>
                    <dt>手机附言</dt>
                    <dd>{entry.note}</dd>
                  </div>
                )}
                <div>
                  <dt>来源与说明</dt>
                  <dd>{entry.why_you}</dd>
                </div>
                {!isMobile && (
                  <>
                    <div>
                      <dt>要决定什么</dt>
                      <dd>{entry.what_to_decide}</dd>
                    </div>
                    <div>
                      <dt>不处理的后果</dt>
                      <dd>{entry.consequence_if_ignored}</dd>
                    </div>
                    <div>
                      <dt>默认动作与期限</dt>
                      <dd>{entry.default_action_and_deadline}</dd>
                    </div>
                  </>
                )}
              </dl>
              {isMobile && entry.content && (
                <div className="workspace-inbox-preview">
                  <p>正文预览（{entry.captured_char_count ?? entry.content.length} 字）</p>
                  <p>{entry.content}{(entry.captured_char_count ?? 0) > entry.content.length ? "…" : ""}</p>
                </div>
              )}
              <div className="workspace-actions" style={{ margin: "10px 0 0", alignItems: "center" }}>
                {entry.category === "delivery_proposal" ? <>
                  <button className="workspace-primary" disabled={!!busyRef} onClick={() => void decideProposal(entry, true)}>改为每日精选</button>
                  <button className="workspace-btn" disabled={!!busyRef} onClick={() => void decideProposal(entry, false)}>保留即时提醒</button>
                  <button className="workspace-btn" disabled={!!busyRef} onClick={() => void snooze(entry.item_ref)}>延后 24 小时</button>
                </> : isMobile ? (
                  <>
                    <label className="workspace-note" style={{ display: "inline-flex", alignItems: "center", gap: 6, cursor: "pointer", marginRight: 6 }}>
                      <input
                        type="checkbox"
                        checked={isPrivate}
                        disabled={busy}
                        onChange={(ev) => setPrivateMap((p) => ({ ...p, [entry.target_id]: ev.target.checked }))}
                      />
                      <Lock size={13} /> 私密（仅留本地）
                    </label>
                    <button className="workspace-primary" disabled={busy}
                      onClick={() => (isPrivate ? setTopicEntry(entry) : void acceptMobile(entry))}>
                      <Check size={15} /> {isPrivate ? "选专题后入本机智库" : "送入发现精选"}
                    </button>
                    <button className="workspace-btn" disabled={busy} onClick={() => dismissMobile(entry)}>
                      <X size={15} /> 丢弃
                    </button>
                  </>
                ) : (
                  <>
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
                    <button className="workspace-btn" onClick={() => snooze(entry.item_ref)}>
                      <Clock size={15} /> 延后 24 小时
                    </button>
                  </>
                )}
                <small className="workspace-note workspace-inbox-time">{date(entry.created_at)}</small>
              </div>
            </article>
          );
        })}
      </div>
      {topicEntry && (
        <KeepTopicsModal
          title={topicEntry.title || topicEntry.item_ref}
          domains={domains}
          onClose={() => setTopicEntry(null)}
          onConfirm={async (topics, domain) => {
            await acceptMobile(topicEntry, topics, domain);
          }}
        />
      )}
    </section>
  );
}
