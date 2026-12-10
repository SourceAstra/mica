import { useEffect, useMemo, useState } from "react";
import { ArrowRight, Clock, Download, ExternalLink, RefreshCw, X } from "lucide-react";
import { api, date, message } from "./api";
import type { InboxEntry } from "./types";
import { Empty, StatusPill, Tabs, WorkspacePageHeader } from "./ui";

type InboxTab = "all" | "feishu" | "weixin" | "other";
const EVAL_BTNS = [
  ["high_value", "高价值"], ["useful", "有用"], ["too_shallow", "太浅"], ["known", "已知"], ["irrelevant", "没兴趣"],
] as const;
const tabOf = (e: InboxEntry): Exclude<InboxTab, "all"> =>
  e.category === "mobile_clip" && (e.channel_id === "feishu" || e.channel_id === "weixin") ? e.channel_id : "other";

export function InboxView({
  navigate,
}: {
  navigate: (route: "today" | "library" | "discover" | "outputs", entry: InboxEntry) => void;
}) {
  const [items, setItems] = useState<InboxEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [snoozedCount, setSnoozedCount] = useState(0);
  const [tab, setTab] = useState<InboxTab>("all");
  const [openedIds, setOpenedIds] = useState<Record<string, boolean>>({});
  const [loading, setLoading] = useState(true);
  const [busyRef, setBusyRef] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const load = () => {
    setLoading(true);
    setError("");
    api<{
      items: InboxEntry[];
      total: number;
      snoozed_count: number;
    }>("/inbox?all=1")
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
    const c = { all: items.length, feishu: 0, weixin: 0, other: 0 };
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
    } catch (e) {
      setError(message(e));
    }
  };

  const runMobileAction = async (
    entry: InboxEntry,
    action: "open" | "capture" | "retry" | "dismiss",
  ) => {
    setBusyRef(entry.item_ref);
    setError("");
    setNotice("");
    try {
      const res = await api<{ ok?: boolean; char_count?: number; track?: string }>(
        `/inbox/mobile/${encodeURIComponent(entry.target_id)}/${action}`,
        { method: "POST" },
      );
      if (action === "open") {
        setOpenedIds((p) => ({ ...p, [entry.target_id]: true }));
        setNotice("已在本机浏览器打开原文，完成验证后点击「取回正文」。");
      } else if (action === "capture") {
        setNotice(`已取回正文（${res.char_count ?? 0} 字），请直接评价跳过筛选入精选信号。`);
        load();
      } else if (action === "retry") {
        setNotice(
          res.ok
            ? "重试抓取成功，已送入发现采集队列。"
            : "该链接仍无法自动抓取，建议点击「浏览器打开取回」。",
        );
        if (res.ok) load();
      } else {
        setNotice("已忽略该条手机待办。");
        load();
      }
    } catch (e) {
      setError(message(e));
    } finally {
      setBusyRef("");
    }
  };

  const evaluateMobile = async (entry: InboxEntry, verdict: string) => {
    setBusyRef(entry.item_ref);
    setError("");
    setNotice("");
    try {
      const res = await api<{ promoted?: boolean }>(`/inbox/mobile/${encodeURIComponent(entry.target_id)}/evaluate`, {
        method: "POST",
        body: JSON.stringify({ verdict }),
      });
      setNotice(res.promoted ? "已评价并跳过筛选，直接进入「发现」精选信号。" : "已标记没兴趣并清理。");
      load();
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
              { id: "feishu", label: "飞书", count: counts.feishu },
              { id: "weixin", label: "微信", count: counts.weixin },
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
          const isOpened = Boolean(openedIds[entry.target_id]);
          const busy = busyRef === entry.item_ref;
          return (
            <article key={entry.item_ref} className="workspace-noteitem">
              <div className="workspace-cardhead">
                <strong>{entry.title}</strong>
                <StatusPill
                  tone={
                    isCaptured ? "ok" : entry.risk === "high"
                      ? "danger"
                      : entry.risk === "medium"
                        ? "warn"
                        : "neutral"
                  }
                >
                  {isMobile
                    ? `${entry.channel_id === "weixin" ? "微信" : "飞书"}${isCaptured ? " · 已取回" : "投喂"}`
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
                {isMobile && !isCaptured && entry.content && (
                  <div>
                    <dt>手机附言</dt>
                    <dd>{entry.content}</dd>
                  </div>
                )}
                <div>
                  <dt>要决定什么</dt>
                  <dd>{entry.what_to_decide}</dd>
                </div>
                <div>
                  <dt>为什么需要你</dt>
                  <dd>{entry.why_you}</dd>
                </div>
                {!isMobile && (
                  <>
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
              {isCaptured && entry.content && (
                <div className="workspace-inbox-preview">
                  <p>正文已取回（{entry.captured_char_count ?? entry.content.length} 字）· 评价后跳过筛选直入「发现」精选信号</p>
                  <p>{entry.content}{(entry.captured_char_count ?? 0) > entry.content.length ? "…" : ""}</p>
                </div>
              )}
              <div className="workspace-actions" style={{ margin: "10px 0 0" }}>
                {isMobile ? (
                  <>
                    {isCaptured ? (
                      <>
                        {EVAL_BTNS.map(([verdict, label], i) => (
                          <button
                            key={verdict}
                            className={i === 0 ? "workspace-primary" : "workspace-btn"}
                            disabled={busy}
                            onClick={() => evaluateMobile(entry, verdict)}
                          >
                            {label}
                          </button>
                        ))}
                        <button className="workspace-btn" disabled={busy} onClick={() => runMobileAction(entry, "capture")}>
                          <Download size={15} /> 重新取回
                        </button>
                      </>
                    ) : (
                      <>
                        <button className={isOpened ? "workspace-btn" : "workspace-primary"} disabled={busy} onClick={() => runMobileAction(entry, "open")}>
                          <ExternalLink size={15} /> 浏览器打开
                        </button>
                        <button className={isOpened ? "workspace-primary" : "workspace-btn"} disabled={busy} onClick={() => runMobileAction(entry, "capture")}>
                          <Download size={15} /> 取回正文
                        </button>
                        {entry.fail_reason !== "wechat_mp_restricted" && (
                          <button className="workspace-btn" disabled={busy} onClick={() => runMobileAction(entry, "retry")}>
                            <RefreshCw size={15} /> 重试抓取
                          </button>
                        )}
                      </>
                    )}
                    {!isCaptured && (
                      <button className="workspace-btn" disabled={busy} onClick={() => runMobileAction(entry, "dismiss")}>
                        <X size={15} /> 忽略
                      </button>
                    )}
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
                    <button
                      className="workspace-btn"
                      onClick={() => snooze(entry.item_ref)}
                    >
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

    </section>
  );
}
