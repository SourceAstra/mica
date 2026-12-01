import { useCallback, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import { ArrowLeftRight, GitCompare, History, Trash2 } from "lucide-react";
import { api, date, message } from "./api";
import type {
  Output,
  StructuredDiff,
  StructuredDiffItem,
  StructuredDiffOp,
  StructuredDiffUnit,
} from "./types";
import { Empty, StatusPill } from "./ui";

type RevisionRow = Output & { body_sha256: string };
type ReleaseRow = { id: string; revision_id: string };

const CMP_LABEL: Record<StructuredDiffItem["status"], string> = {
  same: "未改",
  edited: "小改",
  rewritten: "改写",
  heavy: "重写",
  added: "新增",
  removed: "删除",
};

function segLines(
  segs: [string, string][],
  side: "del" | "ins",
  units: StructuredDiffUnit[],
  idxs: number[],
): Array<{ unit: StructuredDiffUnit; ranges: Array<[number, number, "del" | "ins"]> }> {
  let text = "";
  const ranges: Array<[number, number, "del" | "ins"]> = [];
  for (const [tag, tx] of segs) {
    if (tag !== "eq" && tag !== "ws" && tag !== side) continue;
    if (tag === side) ranges.push([text.length, text.length + tx.length, side]);
    text += tx;
  }
  const out: Array<{ unit: StructuredDiffUnit; ranges: Array<[number, number, "del" | "ins"]> }> = [];
  let start = 0;
  for (let i = 0; i <= text.length; i++) {
    if (i < text.length && text[i] !== "\n") continue;
    const from = start;
    const unit = units[idxs[Math.min(out.length, Math.max(0, idxs.length - 1))]] || {
      n: 0,
      k: "para" as const,
      lvl: 0,
      s: "",
    };
    out.push({
      unit: { ...unit, s: text.slice(from, i) },
      ranges: ranges
        .filter((r) => r[0] < i && r[1] > from)
        .map((r) => [Math.max(r[0], from) - from, Math.min(r[1], i) - from, r[2]]),
    });
    start = i + 1;
  }
  return out;
}

function DiffLine({
  unit,
  ranges,
  mark,
  cls,
}: {
  unit: StructuredDiffUnit;
  ranges?: Array<[number, number, "del" | "ins"]>;
  mark: string;
  cls?: string;
}) {
  const parts: ReactNode[] = [];
  let pos = 0;
  for (let i = 0; i < (ranges || []).length; i++) {
    const [s0, e0, tag] = ranges![i];
    if (s0 > pos) parts.push(unit.s.slice(pos, s0));
    parts.push(
      <span key={`${i}-${s0}`} className={`studio-hl ${tag}`}>
        {unit.s.slice(s0, e0)}
      </span>,
    );
    pos = e0;
  }
  if (pos < unit.s.length) parts.push(unit.s.slice(pos));

  return (
    <div className={`studio-cl ${unit.k} ${cls || ""}`}>
      <span className="studio-cl-ln">{unit.n || ""}</span>
      <span className="studio-cl-mk">{mark}</span>
      <span className="studio-cl-ct">{parts.length > 0 ? parts : unit.s}</span>
    </div>
  );
}

export function VersionCompareView({
  outputId,
  currentRevisionId,
  revisions,
  releases,
  fromRev,
  toRev,
  onChangeFromRev,
  onChangeToRev,
  onLoadRevision,
  onDeleteRevisions,
}: {
  outputId: string;
  currentRevisionId: string;
  revisions: RevisionRow[];
  releases: ReleaseRow[];
  fromRev: string;
  toRev: string;
  onChangeFromRev: (id: string) => void;
  onChangeToRev: (id: string) => void;
  onLoadRevision: (revId: string) => Promise<void>;
  onDeleteRevisions: (revIds: string[]) => Promise<void>;
}) {
  // 后端 list_revisions 按 rowid DESC 返回，这里转为时间正序（v1 最早，vN 最新）
  const orderedRevs = useMemo(() => revisions.slice().reverse(), [revisions]);
  const revIndexMap = useMemo(() => {
    const m = new Map<string, number>();
    orderedRevs.forEach((r, idx) => m.set(r.revision_id, idx));
    return m;
  }, [orderedRevs]);

  const idxA = revIndexMap.get(fromRev) ?? 0;
  const idxB = revIndexMap.get(toRev) ?? Math.max(0, orderedRevs.length - 1);
  const leftIsNew = idxA > idxB;
  const oldRev = leftIsNew ? toRev : fromRev;
  const newRev = leftIsNew ? fromRev : toRev;

  const [mode, setMode] = useState<"split" | "uni">("split");
  const [foldUnchanged, setFoldUnchanged] = useState(true);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [flashIdx, setFlashIdx] = useState<number | null>(null);
  const [diff, setDiff] = useState<StructuredDiff | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [historyOpen, setHistoryOpen] = useState(false);
  const [delRevIds, setDelRevIds] = useState<string[]>([]);

  const loadDiff = useCallback(async () => {
    if (!oldRev || !newRev) return;
    setBusy(true);
    setError("");
    try {
      const res = await api<{ diff: StructuredDiff }>(
        `/outputs/${encodeURIComponent(outputId)}/diff?from=${encodeURIComponent(oldRev)}&to=${encodeURIComponent(newRev)}`,
      );
      setDiff(res.diff || null);
      setExpanded({});
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }, [newRev, oldRev, outputId]);

  useEffect(() => {
    if (oldRev && newRev) {
      void loadDiff();
    }
  }, [loadDiff, newRev, oldRev]);

  useEffect(() => {
    setDelRevIds([]);
  }, [revisions.length]);

  const swapVersions = () => {
    onChangeFromRev(toRev);
    onChangeToRev(fromRev);
  };

  const toggleBlock = (k: number) => {
    setExpanded((prev) => ({ ...prev, [`b${k}`]: !prev[`b${k}`] }));
  };

  const toggleFold = (k: number, q: number) => {
    setExpanded((prev) => ({ ...prev, [`${k}:${q}`]: !prev[`${k}:${q}`] }));
  };

  const jumpToSection = (k: number, isSame: boolean) => {
    if (isSame) {
      setExpanded((prev) => ({ ...prev, [`b${k}`]: true }));
    }
    setFlashIdx(k);
    requestAnimationFrame(() => {
      document.getElementById(`studio-cmp-blk-${k}`)?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
    window.setTimeout(() => {
      setFlashIdx((cur) => (cur === k ? null : cur));
    }, 1600);
  };

  const renderOp = (
    k: number,
    q: number,
    op: StructuredDiffOp,
    unitsA: StructuredDiffUnit[],
    unitsB: StructuredDiffUnit[],
    allowFold: boolean,
  ) => {
    const isSplit = mode === "split";
    const plain = (units: StructuredDiffUnit[], idxs: number[]) =>
      idxs.map((ix, i) => <DiffLine key={`p-${i}-${ix}`} unit={units[ix]} mark=" " />);
    const whole = (units: StructuredDiffUnit[], idxs: number[], mark: string, cls: string) =>
      idxs.map((ix, i) => <DiffLine key={`w-${i}-${ix}`} unit={units[ix]} mark={mark} cls={cls} />);

    const place = (
      oldNode: ReactNode,
      newNode: ReactNode,
      oldCls: string,
      newCls: string,
    ) => {
      if (!isSplit) {
        return (
          <div key={`op-${k}-${q}`} className="studio-crow uni">
            {oldNode}
            {oldNode && newNode && <div className="studio-crow-sep" />}
            {newNode}
          </div>
        );
      }
      return (
        <div key={`op-${k}-${q}`} className="studio-crow">
          <div className={`studio-cc ${leftIsNew ? newCls : oldCls}`}>
            {leftIsNew ? newNode : oldNode}
          </div>
          <div className={`studio-cc ${leftIsNew ? oldCls : newCls}`}>
            {leftIsNew ? oldNode : newNode}
          </div>
        </div>
      );
    };

    if (op.t === "eq") {
      if (allowFold && foldUnchanged && op.a.length > 6 && !expanded[`${k}:${q}`]) {
        return (
          <div
            key={`op-${k}-${q}`}
            className="studio-crow fold"
            onClick={() => toggleFold(k, q)}
          >
            ⋯ {op.a.length} 行未改动，点击展开 ⋯
          </div>
        );
      }
      const a = plain(unitsA, op.a);
      const b = plain(unitsB, op.b);
      if (!isSplit) {
        return (
          <div key={`op-${k}-${q}`} className="studio-crow uni">
            {b}
          </div>
        );
      }
      return (
        <div key={`op-${k}-${q}`} className="studio-crow">
          <div className="studio-cc">{leftIsNew ? b : a}</div>
          <div className="studio-cc">{leftIsNew ? a : b}</div>
        </div>
      );
    }

    if (op.t === "del") {
      return place(whole(unitsA, op.a, "−", "del"), null, "del", "");
    }
    if (op.t === "ins") {
      return place(null, whole(unitsB, op.b, "＋", "ins"), "", "ins");
    }
    if (op.segs && op.segs.length > 0) {
      const oldLines = segLines(op.segs, "del", unitsA, op.a).map((l, idx) => (
        <DiffLine key={`mo-${idx}`} unit={l.unit} ranges={l.ranges} mark="−" cls="mod-old" />
      ));
      const newLines = segLines(op.segs, "ins", unitsB, op.b).map((l, idx) => (
        <DiffLine key={`mn-${idx}`} unit={l.unit} ranges={l.ranges} mark="＋" cls="mod-new" />
      ));
      return place(oldLines, newLines, "mod-old", "mod-new");
    }
    return place(
      whole(unitsA, op.a, "−", "del"),
      whole(unitsB, op.b, "＋", "ins"),
      "del",
      "ins",
    );
  };

  const realItems = diff ? diff.items.filter((it) => (it.b || it.a)?.kind !== "title") : [];
  const changedCount = realItems.filter((it) => it.status !== "same").length;

  return (
    <div className="studio-cmp">
      <div className="studio-diffcontrols">
        <label>
          左侧版本
          <select value={fromRev} onChange={(e) => onChangeFromRev(e.target.value)}>
            {orderedRevs.map((r, i) => (
              <option key={r.revision_id} value={r.revision_id}>
                v{i + 1} · {date(r.updated_at)}
                {r.revision_id === currentRevisionId ? " (当前)" : ""}
                {releases.some((rel) => rel.revision_id === r.revision_id) ? " (定稿)" : ""}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          className="workspace-btn"
          onClick={swapVersions}
          title="对调左右两个版本"
          aria-label="对调左右版本"
        >
          <ArrowLeftRight size={14} />
        </button>
        <label>
          右侧版本
          <select value={toRev} onChange={(e) => onChangeToRev(e.target.value)}>
            {orderedRevs.map((r, i) => (
              <option key={r.revision_id} value={r.revision_id}>
                v{i + 1} · {date(r.updated_at)}
                {r.revision_id === currentRevisionId ? " (当前)" : ""}
                {releases.some((rel) => rel.revision_id === r.revision_id) ? " (定稿)" : ""}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          className="workspace-btn"
          disabled={busy}
          onClick={() => void loadDiff()}
        >
          <GitCompare size={14} /> {busy ? "比对中..." : "刷新"}
        </button>

        <div className="studio-cmp-toggles">
          <button
            type="button"
            className={mode === "split" ? "studio-tgl on" : "studio-tgl"}
            onClick={() => setMode("split")}
          >
            并排
          </button>
          <button
            type="button"
            className={mode === "uni" ? "studio-tgl on" : "studio-tgl"}
            onClick={() => setMode("uni")}
          >
            上下
          </button>
          <button
            type="button"
            className={foldUnchanged ? "studio-tgl on" : "studio-tgl"}
            onClick={() => setFoldUnchanged((v) => !v)}
            title="把连续未改动的行折叠起来，点击可展开"
          >
            折叠未改动
          </button>
          <button
            type="button"
            className={historyOpen ? "studio-tgl on" : "studio-tgl"}
            onClick={() => setHistoryOpen((v) => !v)}
            title="查看、载入或清理历史草稿版本"
          >
            <History size={13} /> 版本管理 ({orderedRevs.length})
          </button>
        </div>
      </div>

      {historyOpen && (
        <div className="studio-revmanager">
          <div className="workspace-toolbar" style={{ marginBottom: 8 }}>
            <strong style={{ fontSize: 12.5 }}>历史草稿版本 ({orderedRevs.length})</strong>
            {delRevIds.length > 0 && (
              <button
                type="button"
                className="workspace-btn"
                onClick={() => void onDeleteRevisions(delRevIds)}
              >
                <Trash2 size={13} /> 删除选中 ({delRevIds.length})
              </button>
            )}
          </div>
          <div className="studio-revmanager-list">
            {orderedRevs
              .slice()
              .reverse()
              .map((rv, idx) => {
                const verNum = orderedRevs.length - idx;
                const isCurrent = rv.revision_id === currentRevisionId;
                const isReleased = releases.some((r) => r.revision_id === rv.revision_id);
                const checked = delRevIds.includes(rv.revision_id);
                return (
                  <div
                    key={rv.revision_id}
                    className={isCurrent ? "studio-revrow active" : "studio-revrow"}
                  >
                    <label className="workspace-inlinecheck">
                      <input
                        type="checkbox"
                        disabled={isCurrent || isReleased}
                        checked={checked}
                        onChange={(e) =>
                          setDelRevIds((prev) =>
                            e.target.checked
                              ? [...prev, rv.revision_id]
                              : prev.filter((x) => x !== rv.revision_id),
                          )
                        }
                      />
                      <strong>v{verNum}</strong>
                      {isCurrent && <StatusPill tone="ok">当前</StatusPill>}
                      {isReleased && <StatusPill tone="warn">定稿</StatusPill>}
                      <small style={{ color: "var(--v5-muted)" }}>{date(rv.updated_at)}</small>
                    </label>
                    <div className="workspace-actions" style={{ margin: 0 }}>
                      <button
                        type="button"
                        className="workspace-btn"
                        onClick={() => void onLoadRevision(rv.revision_id)}
                      >
                        载入编辑
                      </button>
                      <button
                        type="button"
                        className="workspace-btn"
                        onClick={() => onChangeFromRev(rv.revision_id)}
                      >
                        设为左版
                      </button>
                      <button
                        type="button"
                        className="workspace-btn"
                        onClick={() => onChangeToRev(rv.revision_id)}
                      >
                        设为右版
                      </button>
                    </div>
                  </div>
                );
              })}
          </div>
        </div>
      )}

      {error && (
        <div className="workspace-error" role="alert">
          {error}
        </div>
      )}

      {orderedRevs.length < 2 ? (
        <Empty>当前仅有 1 个版本，保存或使用 AI 改稿生成新版本后即可进行完整章节与字符级对比。</Empty>
      ) : !diff ? (
        <Empty>{busy ? "正在分析章节与段落差异…" : "请选择两个版本进行对比。"}</Empty>
      ) : (
        <>
          <div className="studio-cpbar">
            <span>
              旧 <b>{diff.a.version}</b> → 新 <b>{diff.b.version}</b>
            </span>
            <span className="studio-plus">+{diff.totals.added} 字</span>
            <span className="studio-minus">−{diff.totals.removed} 字</span>
            <span>
              {changedCount} 个章节有改动 · {realItems.length - changedCount} 个章节未改
            </span>
            <span className="studio-cmp-lg">
              <i className="sw del" /> 删除的行
            </span>
            <span className="studio-cmp-lg">
              <i className="sw ins" /> 新增的行
            </span>
            <span className="studio-cmp-lg">
              <b className="studio-hl del" style={{ padding: "0 4px" }}>字</b> 删掉的{" "}
              <b className="studio-hl ins" style={{ padding: "0 4px" }}>字</b> 加上的
            </span>
          </div>

          <div className="studio-cpnav" aria-label="章节差异导航">
            {diff.items.map((it, k) => {
              const titleText = ((it.b || it.a)?.title || "正文").replace(/^#+\s*/, "");
              return (
                <button
                  key={k}
                  type="button"
                  className={`studio-cn ${it.status}`}
                  onClick={() => jumpToSection(k, it.status === "same")}
                >
                  <i />
                  {titleText.slice(0, 14)}
                  {titleText.length > 14 ? "…" : ""}
                </button>
              );
            })}
          </div>

          <div className={mode === "split" ? "studio-cmp-body split" : "studio-cmp-body uni"}>
            {mode === "split" && (
              <div className="studio-crow cph">
                <div className="studio-cc">
                  ◀ {leftIsNew ? diff.b.version : diff.a.version}
                  {leftIsNew ? "（较新）" : "（较旧）"}
                </div>
                <div className="studio-cc">
                  {leftIsNew ? diff.a.version : diff.b.version}
                  {leftIsNew ? "（较旧）" : "（较新）"} ▶
                </div>
              </div>
            )}
            {diff.items.map((it, k) => {
              const oldT = it.a?.title || "";
              const newT = it.b?.title || "";
              const isTitle = (it.b || it.a)?.kind === "title";
              const isSame = it.status === "same";
              const open = !isSame || Boolean(expanded[`b${k}`]);
              return (
                <section
                  key={k}
                  id={`studio-cmp-blk-${k}`}
                  className={`studio-cblock ${it.status}${open ? " open" : ""}${flashIdx === k ? " flash" : ""}`}
                >
                  <header
                    className="studio-cbh"
                    onClick={isSame ? () => toggleBlock(k) : undefined}
                    title={isSame ? "点击展开或收起未改动章节" : undefined}
                  >
                    <span className="studio-cst">{isTitle ? "标题" : CMP_LABEL[it.status]}</span>
                    <span className="studio-cbt">{newT || oldT}</span>
                    {it.retitled && oldT && <span className="studio-cbo">原名：{oldT}</span>}
                    {it.merged_into && (
                      <span className="studio-cbo">内容并入「{it.merged_into}」</span>
                    )}
                    <span className="studio-cbn">
                      {isSame ? (
                        open ? "两版相同 · 点击收起" : "两版相同 · 点击展开"
                      ) : (
                        <>
                          <span className="studio-plus">+{it.added}</span>{" "}
                          <span className="studio-minus">−{it.removed}</span> 字
                        </>
                      )}
                    </span>
                  </header>
                  {open && (
                    <div className="studio-cbody">
                      {it.ops.map((op, q) =>
                        renderOp(k, q, op, diff.a_units, diff.b_units, !isSame),
                      )}
                    </div>
                  )}
                </section>
              );
            })}
          </div>
        </>
      )}
    </div>
  );
}
