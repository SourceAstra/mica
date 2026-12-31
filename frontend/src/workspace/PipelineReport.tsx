import { useEffect, useLayoutEffect, useReducer, useRef, useState } from "react";
import { api, message, streamSse } from "./api";
import type { Output } from "./types";
import { useAsyncAction } from "./useAsyncAction";
import { confirmDialog, Empty, Modal, StatusPill, useElapsedSeconds } from "./ui";

type Run = { id: string; revision_id: string; current_revision_id: string; output_id: string; status: string; stage: string; rounds: number; error: string; updated_at: string; delivery: 0 | 1; local_deck: string | null; manual: 0 | 1; from_saved: 0 | 1; title: string; candidate_chars: number | null;
  pending_account: string | null; pending_title: string | null; confirmed_by_user_at: string | null; can_retry?: boolean; changed_brief_hash?: string;
};
export type PipelineData = {
  runs: Run[];
  app_id: string;
  layouts: Record<string, string>;
  config: { target: string; layout: string; style: string; skill: string; pdf: boolean; images: number; cover: string; target_length: string; rounds: number; enabled: boolean; mode: string; at: string; minimum: number; threshold: number; cooldown: number; interval: number; weekday: number };
  items: { appearance: string; title: string; angle: string; sources: string[]; reason: string; idea: string; updated_at: string }[];
  batch: string; revision: string; zone: string; message: string; summary: string;
};

const STATUS: Record<string, { label: string; tone: "ok" | "warn" | "neutral" }> = {
  queued: { label: "排队中", tone: "neutral" }, running: { label: "运行中", tone: "ok" },
  completed: { label: "已完成", tone: "neutral" }, cancelled: { label: "已取消", tone: "neutral" },
  needs_attention: { label: "需处理", tone: "warn" },
};
const STAGE_LABEL: Record<string, string> = { drafting: "起草", polishing: "打磨", auditing: "审计",
  first_finalize: "定稿", ppt_generating: "PPT", ppt_illustrating: "配图", final_audit: "图文审计",
  finalizing: "图文定稿", wechat_pushing: "公众号草稿" };
const TRACKS = { local: ["drafting", "auditing", "first_finalize"],
  wechat: ["drafting", "auditing", "first_finalize", "ppt_generating", "ppt_illustrating", "final_audit", "finalizing", "wechat_pushing"] };
const trackOf = (run: Run) => {
  const stages = TRACKS[run.delivery ? "wechat" : "local"];
  if (run.manual) return run.delivery ? stages.filter(s => ["ppt_generating", "ppt_illustrating", "finalizing", "wechat_pushing"].includes(s)) : ["first_finalize"];
  return run.from_saved ? stages.slice(1) : stages;
};
// polishing 归位起草：打磨是回到上一阶段重写，不是新阶段
const stageIndex = (run: Run) => {
  if (run.status === "completed") return trackOf(run).length;
  const stage = run.manual && run.stage === "final_audit" ? "finalizing" : run.stage === "polishing" ? "drafting" : run.stage;
  return Math.max(0, trackOf(run).indexOf(stage));
};

type WritingApproval = Pick<PipelineData, "config" | "app_id" | "revision" | "layouts"> & {
  manual?: boolean; cover?: string; images?: number;
  prior_deck?: { name: string; version: string } | null;
  decks?: { name: string; version: string; modified: number }[];
};

async function approveWriting(data: WritingApproval, count: number, title?: string) {
  if (!data.config.enabled) throw new Error("请先在设置 → 创作台 → 自动流水线中启用流水线");
  if (data.config.target === "wechat" && !data.app_id) throw new Error("请先在创作台设置中配置目标公众号");
  const decks = data.decks ?? [];
  const prior = data.prior_deck;
  const missing = prior && !decks.some(d => d.name === prior.name && d.version === prior.version);
  const chooseDeck = !!(decks.length || prior);
  let local_deck = prior;
  const artwork = data.cover ? "复用已完成的配图"
    : `${data.images ? `保留现有 ${data.images} 张图片，` : ""}${chooseDeck ? "从 PPT 选取封面和正文配图" : "生成 PPT 并配图"}`;
  const target = data.config.target === "wechat"
    ? `${artwork}，采用「${data.layouts[data.config.layout]}」送入公众号 ${data.app_id} 的草稿箱` : "定稿到本地";
  const ok = await confirmDialog(data.manual !== undefined ? {
    title: "从当前稿继续", confirmLabel: "确认推进",
    field: chooseDeck && <label>配图来源
      <select style={{ width: "100%", minWidth: 0 }} defaultValue={missing ? "/" : prior?.name ?? ""} onChange={event => {
        const file = decks.find(d => d.name === event.currentTarget.value);
        local_deck = file && { name: file.name, version: file.version };
      }}>
        {missing && <option disabled value="/">上次的文件已变化，请重新选择</option>}
        <option value="">自动匹配，未匹配时生成 PPT</option>
        {decks.map(d => <option key={d.name} value={d.name}>仅用本地 · {new Date(d.modified * 1000).toLocaleString()} · {d.name}</option>)}
      </select>
    </label>,
    message: `《${title}》保留原文，不改写、不限制字数。${data.manual ? "检查" : "独立审计"}通过后${target}。`,
    hint: data.config.target === "local" ? "未通过检查时暂停，保留当前版本。"
      : chooseDeck ? "指定本地文件后不会重新生成 PPT。选图模型会读取页面文字，请确认版本和内容可外发。缺图时暂停，不直接发布。"
      : `${data.cover ? "" : "生成 PPT 和选图会调用模型。指定图位缺图时暂停。"}保留原稿版本，不直接发布。`,
  } : { title: "自动开写", confirmLabel: "开始写稿",
    message: `对 ${count} 篇调用模型起草、独立审计并在通过后自动${target}，将消耗模型预算。` });
  if (ok && missing && local_deck === prior) throw new Error("上次的演示文件已变化，请重新选择配图来源");
  return ok ? { target: data.config.target, app_id: data.app_id, revision: data.revision, local_deck } : null;
}

function pipelineRequest<T = PipelineData>(action: string, extra: object = {}, signal?: AbortSignal) {
  return api<T>("/studio/pipeline", action === "view" ? {} : {
    method: "POST", signal, timeoutMs: action === "generate" ? 600000 : undefined, body: JSON.stringify({ ...extra, action }),
  });
}

export async function queueWriting(payload: object, title?: string) {
  const plan = await pipelineRequest<WritingApproval & { binding: string }>("prepare", payload);
  const approval = await approveWriting(plan, 1, title);
  if (!approval) return false;
  await pipelineRequest("write", { ...payload, ...approval, binding: plan.binding });
  return true;
}

export function MergeIdeas({ ideas, batch, merged }: {
  ideas: { id: string; updated_at: string }[]; batch?: string; merged: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [error, setError] = useState("");
  const { busy, run } = useAsyncAction(setError);
  if (ideas.length < 2) return null;
  return <>
    <button className="workspace-btn" onClick={() => setOpen(true)}>合并为一篇</button>
    {open && <Modal title={`合并 ${ideas.length} 个选题`} close={() => !busy && setOpen(false)}>
      <form className="workspace-form" onSubmit={e => {
        e.preventDefault();
        const fields = new FormData(e.currentTarget);
        void run(async () => {
          await pipelineRequest("merge", { batch, title: fields.get("title"), angle: fields.get("angle"),
            ideas: Object.fromEntries(ideas.map(i => [i.id, i.updated_at])) });
          setOpen(false);
          merged();
        });
      }}>
        <label>合并后的标题<input name="title" required maxLength={300} /></label>
        <label>共同问题与论证思路<textarea name="angle" maxLength={1000} /></label>
        <small>合并证据并保存到备选区，原选题与已有文稿保留。</small>
        {error && <p role="alert">{error}</p>}
        <button className="workspace-primary" disabled={busy}>保存合并选题</button>
      </form>
    </Modal>}
  </>;
}

export const inFlight = (task?: Run) => task?.status === "queued" || task?.status === "running";
export const finishedRun = (task: Run) => task.status === "completed" || task.status === "cancelled";
export const deliveryLabel = (task: Run, label = task.delivery ? "已推送至公众号草稿箱" : "自动推进完成 · 已本地定稿") =>
  task.confirmed_by_user_at ? "已人工确认送达" : label;

export function usePipelineRuns(enabled: boolean, refreshKey: number) {
  const [data, setData] = useState<Pick<PipelineData, "runs" | "config">>();
  const [error, setError] = useState("");
  const { busy, run } = useAsyncAction(setError);
  const [pollError, setPollError] = useState("");
  const [version, refresh] = useReducer((n: number) => n + 1, 0);
  useEffect(() => {
    if (!enabled || busy) return;
    const controller = new AbortController();
    let timer: number;
    const load = async () => {
      try {
        const next = await pipelineRequest<Pick<PipelineData, "runs" | "config">>("runs", {}, controller.signal);
        if (controller.signal.aborted) return;
        setData(next);
        setPollError("");
        if (!next.runs.some(inFlight)) return;
      } catch (e) {
        if (controller.signal.aborted) return;
        setPollError(message(e));
      }
      timer = window.setTimeout(load, 5000);
    };
    void load();
    const resume = () => refresh();
    window.addEventListener("focus", resume);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      window.removeEventListener("focus", resume);
    };
  }, [enabled, refreshKey, busy, version]);
  const request = (action: string, extra: object) => run(async () => {
    setData(await pipelineRequest(action, extra));
  });
  return { runs: data?.runs ?? [], enabled: data?.config.enabled, target: data?.config.target,
    busy, error: error || pollError, refresh, request, run };
}

export type PipelineState = ReturnType<typeof usePipelineRuns>;

type Preview = { id: string; version: string; text: string; reasoning: string; error?: string };

export function usePipelinePreview(task: Run | undefined, refresh: () => void) {
  const [preview, setPreview] = useState<Preview>();
  const id = task?.status === "running" && ["drafting", "polishing"].includes(task.stage) ? task.id : "";
  const version = id ? task?.updated_at : undefined;
  useEffect(() => {
    if (!id || !version) { setPreview(undefined); return; }
    const controller = new AbortController();
    const { signal } = controller;
    let retry: number | undefined;
    const connect = async () => {
      let done = false;
      try {
        await streamSse("/studio/pipeline", { action: "preview", run: id, updated_at: version }, {
          signal, onEvent(event, data) {
            if (signal.aborted) return;
            if (event === "done") { done = true; return; }
            const delta = String(data.text || "");
            const reasoning = String(data.reasoning || "");
            setPreview(prev => {
              const current = prev?.id === id && prev.version === version ? prev : undefined;
              if (!delta && !reasoning && current && !current.error) return current;
              return { id, version, text: (current?.text || "") + delta, reasoning: (current?.reasoning || "") + reasoning };
            });
          },
        });
        if (!done) throw new Error("预览连接中断");
        if (!signal.aborted) { setPreview(undefined); refresh(); }
      } catch (e) {
        if (signal.aborted) return;
        setPreview({ id, version, text: "", reasoning: "", error: message(e) });
        retry = window.setTimeout(connect, 3000);
      }
    };
    void connect();
    return () => { controller.abort(); window.clearTimeout(retry); };
  }, [id, version, refresh]);
  return preview?.id === id && preview.version === version ? preview : undefined;
}

function StageProgress({ task, preview }: { task: Run; preview?: Preview }) {
  const [offset] = useState(() => Math.max(0, Math.floor((Date.now() - Date.parse(task.updated_at)) / 1000)));
  const elapsed = offset + useElapsedSeconds(true);
  const detail = preview?.error ? `${preview.error}，正在重连` : preview?.text
    ? `正文已生成 ${Array.from(preview.text).length} 字符`
    : preview?.reasoning ? `推理中 · ${Array.from(preview.reasoning).length} 字符` : preview ? "等待正文" : "";
  return <span className="pipeline-rounds">
    {detail && `${detail} · `}{Math.floor(elapsed / 60)} 分 {String(elapsed % 60).padStart(2, "0")} 秒
  </span>;
}

function ReasoningPreview({ preview }: { preview: Preview }) {
  const panel = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const scroll = () => {
    const el = panel.current;
    if (el && follow.current) el.scrollTop = el.scrollHeight;
  };
  useLayoutEffect(scroll, [preview.reasoning]);
  return <details className="pipeline-reasoning" open={!preview.text} onToggle={scroll}>
    <summary>模型推理</summary>
    <div ref={panel} tabIndex={0} onScroll={({ currentTarget: el }) => {
      follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
    }}>{preview.reasoning}</div>
  </details>;
}

export function PipelineControls({ pipeline, task, output, save, disabled, loadCandidate }: {
  pipeline: PipelineState; task?: Run; output?: Output; save?: () => Promise<Output | null>; disabled?: boolean;
  loadCandidate?: (body: string) => void;
}) {
  const [candidate, setCandidate] = useState<{ run: string; version: string; body: string }>();
  const { busy, request, run, refresh } = pipeline;
  const revision = output?.revision_id ?? task?.current_revision_id;
  const paused = task?.status === "needs_attention";
  const cancelled = task?.status === "cancelled";
  const resumable = paused || cancelled;
  const cancellable = Boolean(task && (paused || task.status === "queued" || (task.status === "running" && task.stage !== "wechat_pushing")));
  const changed = Boolean(save) || (task && task.revision_id !== revision);
  const retryable = task?.can_retry && !save && task.current_revision_id === revision;
  const completed = task?.status === "completed" && !changed && (task.delivery || pipeline.target !== "wechat");
  if (task?.pending_account && resumable) {
    const resolve = async (received: boolean) => {
      const message = `请核对公众号 ${task.pending_account} 草稿箱中的《${task.pending_title}》（版本 ${task.revision_id.slice(0, 8)}）。`;
      if (await confirmDialog({
        title: received ? "确认已在草稿箱找到本次稿件？" : "确认草稿箱没有本次稿件？",
        message: message + (received ? "将记录为人工确认送达，不再提交。" : "将解除此次推送的重试限制，不会立即重发。"),
        hint: "无法确定时请取消，避免重复提交或遗漏新版。",
        confirmLabel: received ? "已收到，结束任务" : "未收到，允许重试",
      })) await request("resolve_wechat", { run: task.id, updated_at: task.updated_at, received, confirmed: true });
    };
    return <>
      <button type="button" className="workspace-btn" disabled={busy} onClick={() => void resolve(true)}>已收到草稿</button>
      <button type="button" className="workspace-btn" disabled={busy} onClick={() => void resolve(false)}>未收到草稿</button>
    </>;
  }
  const retry = async (current: Run) => {
    if (current.changed_brief_hash && !await confirmDialog({
      title: "写作要求已更新",
      message: `《${current.title}》将按最新保存的写作要求重新起稿，沿用原任务的交付目标。`,
      confirmLabel: "确认恢复",
    })) return;
    await request("retry", { run: current.id, updated_at: current.updated_at, brief_hash: current.changed_brief_hash });
  };
  const resume = () => run(async () => {
    if (task?.candidate_chars && !save && !await confirmDialog({
      title: "从当前稿重新开始？", confirmLabel: "从当前稿开始",
      message: "重新启动会清除本次候选稿。如需沿用，请先在文章工作台查看候选稿并载入编辑器。",
    })) return;
    const doc = save ? await save() : output;
    if (save && !doc) return;
    if (await queueWriting({ output_id: doc?.id ?? task?.output_id, revision_id: doc?.revision_id ?? revision },
      doc?.title ?? task?.title)) refresh();
  });
  return <>
    {task && loadCandidate && resumable && !!task.candidate_chars && task.revision_id === revision && <>
      <button type="button" className="workspace-btn" disabled={busy} onClick={() => void run(async () => {
        const result = await pipelineRequest<{ body: string }>("candidate", { run: task.id, updated_at: task.updated_at });
        setCandidate({ run: task.id, version: task.updated_at, body: result.body });
      })}>查看候选稿</button>
      {candidate?.run === task.id && candidate.version === task.updated_at &&
        <Modal wide title={`候选稿 · ${task.candidate_chars} 字符`} close={() => setCandidate(undefined)}>
          <div className="workspace-form">
            <small>篇幅未达标，尚未独立复审。载入后可继续编辑，保存时才会生成新版本。</small>
            <textarea aria-label="候选稿正文" readOnly value={candidate.body} style={{ height: "50dvh" }} />
            {changed ? <small>编辑器有未保存的修改，可从上方复制需要的段落。</small> :
              <button type="button" className="workspace-primary" disabled={busy || disabled} onClick={() => {
                loadCandidate(candidate.body);
                setCandidate(undefined);
              }}>载入编辑器</button>}
          </div>
        </Modal>}
    </>}
    {cancellable && <button type="button" className="workspace-btn" disabled={busy}
      onClick={() => void request("cancel", { run: task!.id, updated_at: task!.updated_at })}>取消</button>}
    {task && retryable &&
        <button type="button" className="workspace-primary" disabled={busy || disabled || !pipeline.enabled}
          onClick={() => void retry(task)}>
          {task.candidate_chars ? "继续修订候选稿" : "恢复自动推进"}</button>}
    {(!retryable || task?.candidate_chars) && (output || resumable) && !completed && !inFlight(task) &&
        <button type="button" className={retryable ? "workspace-btn" : "workspace-primary"} disabled={busy || disabled}
          onClick={() => void resume()}>{save ? "保存并自动推进" : resumable ? "从当前稿恢复" : "自动推进后续流程"}</button>}
  </>;
}

export function PipelineRuns({ pipeline, openOutput, task, preview }: {
  pipeline: PipelineState; openOutput?: (o: Output) => void; task?: Run; preview?: Preview;
}) {
  const { runs, busy, run, error, refresh } = pipeline;
  const renderRun = (task: Run) => {
    const track = trackOf(task);
    const current = stageIndex(task);
    const state = STATUS[task.status] ?? { label: task.status, tone: "neutral" as const };
    return <div key={task.id} className="pipeline-run">
      <div className="pipeline-run-main">
        {openOutput ? <button className="workspace-btn pipeline-title" disabled={busy} onClick={() => void run(async () =>
          openOutput?.((await api<{ output: Output }>(`/outputs/${task.output_id}`)).output))}>{task.title || "未命名稿件"}</button> : <strong>自动流水线</strong>}
        <StatusPill tone={state.tone}>{deliveryLabel(task, state.label)}</StatusPill>
        {task.status === "running" && <StageProgress key={task.updated_at} task={task} preview={preview} />}
        {task.status !== "cancelled" && (openOutput || !finishedRun(task)) && <ol className="pipeline-track" aria-label="阶段进度">
          {track.map((stage, i) => <li key={stage} aria-current={i === current && task.status !== "completed" ? "step" : undefined}
            data-reached={i <= current ? "true" : "false"} data-current={i === current && task.status !== "completed" ? "true" : "false"}
            data-live={i === current && task.status === "running" ? "true" : "false"}>
            <i className="pipeline-dot" aria-hidden="true" />{stage === "ppt_generating" && task.local_deck
              ? <span title={task.local_deck}>本地 PPT</span> : i === current && task.stage === "polishing" ? "打磨" : STAGE_LABEL[stage]}
          </li>)}
        </ol>}
        {!task.manual && task.rounds > 0 && <span className="pipeline-rounds">第 {task.rounds} 轮打磨</span>}
        <span className="pipeline-run-actions">
          <PipelineControls pipeline={pipeline} task={task} />
        </span>
      </div>
      {preview?.reasoning && <ReasoningPreview key={preview.version} preview={preview} />}
      {task.error && <p role="alert">{task.error}</p>}
    </div>;
  };
  const finished = runs.filter(finishedRun);
  const active = runs.filter(t => !finishedRun(t));
  const doneCount = finished.filter(task => task.status === "completed").length;
  if (!task && !error && (!openOutput || !runs.length)) return null;
  return <div className="pipeline-progress" aria-label="自动写作流水线">
    {error && <p role="alert">{error}</p>}
    {task && !pipeline.enabled && !finishedRun(task) && <p role="alert">自动流水线已关闭</p>}
    {task ? renderRun(task) : openOutput && <>
      <div className="pipeline-head">
        <strong>自动流水线 · {active.filter(inFlight).length} 篇进行中 · {active.filter(t => !inFlight(t)).length} 篇需处理</strong>
        <button className="workspace-btn" disabled={busy} onClick={() => void run(async () => refresh())}>刷新进度</button>
      </div>
      {!pipeline.enabled && active.length > 0 && <p role="alert">自动流水线已关闭，启用后继续处理</p>}
      {active.map(renderRun)}
      {finished.length > 0 && <details className="pipeline-history">
        <summary>历史记录（已完成 {doneCount} · 已取消 {finished.length - doneCount}）</summary>
        {finished.map(renderRun)}
      </details>}
    </>}
  </div>;
}

export function PipelineReport({ onGenerate, onQueued }: { onGenerate?: () => void; onQueued?: () => void }) {
  const [data, setData] = useState<PipelineData | null>(null);
  const [error, setError] = useState("");
  const { busy, run } = useAsyncAction(setError);
  const [selected, setSelected] = useState<string[]>([]);
  const request = (action = "view", extra = {}, ids = [""]) => run(async () => {
    if (action === "queue" && data) {
      const approval = await approveWriting(data, ids.length);
      if (!approval) return;
      extra = approval;
    }
    let refreshList = false;
    try {
      for (const appearance of ids) {
        const result = await pipelineRequest(action, { revision: data?.revision, batch: data?.batch, appearance, ...extra });
        setData(result);
        setSelected(old => old.filter(id => result.items.some(item => item.appearance === id && item.title)));
        refreshList = ["generate", "promote", "queue"].includes(action);
      }
    } finally {
      if (refreshList) onGenerate?.();
    }
    if (action === "queue") onQueued?.();
  });
  useEffect(() => { void request(); }, []);
  const cfg = data?.config;
  const queue = (ids: string[]) => void request("queue", {}, ids);
  return <section className="settings-panel workspace-stack" aria-label="公开选题报告">
    {onQueued && <div className="pipeline-head">
      <div className="pipeline-head-text">
        <strong>公开选题报告</strong>
        <small>AI 规划会消耗模型预算 · 写稿进度在创作区查看</small>
      </div>
      <div className="pipeline-head-actions">
        <button className="workspace-btn" disabled={busy} onClick={() => void request()}>刷新报告</button>
        <button className="workspace-btn" disabled={busy || !data || !!data.items.length} onClick={() => void request("generate")}>立即扫描</button>
      </div>
    </div>}
    {error && <p role="alert">{error} <button disabled={busy} onClick={() => void request()}>重新加载</button></p>}
    {data && cfg && <>
      <div role="status" className="pipeline-status">{data.message} {data.batch && `最近报告 · ${data.summary} · ${data.items.length} 条待处理`}</div>
      {onQueued && <>
      {!!selected.length && <div className="pipeline-head-actions">
        <MergeIdeas batch={data.batch} ideas={data.items.filter(i => selected.includes(i.appearance))
          .map(i => ({ id: i.idea, updated_at: i.updated_at }))} merged={() => { void request(); onGenerate?.(); }} />
        <button className="workspace-btn" disabled={busy} onClick={() => void request("promote", {}, selected)}>立项所选 {selected.length} 篇</button>
        {cfg.enabled && <button className="workspace-primary" disabled={busy} onClick={() => queue(selected)}>自动开写所选 {selected.length} 篇</button>}
      </div>}
      {data.items.length ? data.items.map(item => <div key={item.appearance} className="pipeline-item">
        {item.title && <input aria-label={`选择 ${item.title}`} type="checkbox" disabled={busy}
          checked={selected.includes(item.appearance)} onChange={event => setSelected(event.target.checked
            ? [...selected, item.appearance] : selected.filter(id => id !== item.appearance))} />}
        {item.title ? <strong>{item.title}</strong> : <span className="pipeline-rounds">证据已失效或不在当前范围</span>}
        {item.angle && <p>{item.angle}</p>}
        {item.reason && <p>{item.reason}</p>}
        {item.title && <details className="pipeline-sources"><summary>已核验 {item.sources.length} 份证据</summary>
          <ol>{item.sources.map((title, i) => <li key={i}>{title}</li>)}</ol>
        </details>}
        {item.title && <button className="workspace-btn" disabled={busy} onClick={() => void request("promote", { appearance: item.appearance })}>仅立项</button>}
        {item.title && cfg.enabled && <button className="workspace-btn" disabled={busy} onClick={() => queue([item.appearance])}>自动开写</button>}
        <button className="workspace-btn" disabled={busy} onClick={() => void request("skip", { appearance: item.appearance })}>跳过本次</button>
      </div>) : <Empty>当前报告已处理完毕，可立即扫描新材料</Empty>}
      </>}
      {!onQueued && <>
        <strong>自动流水线 · {cfg.enabled ? "已启用" : "已关闭"} · {data.zone}</strong>
        <p>扫描时使用写作模型融合公开材料，消耗模型预算。按公开知识页每篇 2 分、未重复的已锚定高分信号每条 1 分推荐。定时扫描只生成报告，确认开写后才会排队。手机提醒在即时通信通道单独开启。</p>
        <form key={data.revision} onSubmit={event => {
          event.preventDefault();
          const fields = new FormData(event.currentTarget);
          const config = Object.fromEntries(Object.entries(cfg).map(([k, v]) =>
            [k, typeof v === "boolean" ? fields.has(k) : typeof v === "number" ? Number(fields.get(k)) : fields.get(k)]));
          void request("save", { config });
        }}>
          <fieldset disabled={busy} className="workspace-stack">
            <label><input name="enabled" type="checkbox" defaultChecked={cfg.enabled} />启用自动流水线（定时扫描与后台写稿）</label>
            <label>交付目标 <select name="target" defaultValue={cfg.target}>
              <option value="local">本地过审稿</option><option value="wechat">PPT 配图及公众号草稿</option>
            </select></label>
            {cfg.target === "wechat" && <span>公众号 {data.app_id || "尚未配置"} · 继续当前稿时可选本地 PPT，自动生成需启用演讲 PPT</span>}
            <label>发布版式 <select name="layout" defaultValue={cfg.layout}>
              {Object.entries(data.layouts).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
            </select></label>
            <small>公众号交付时，在生成 PPT 前按版式整理长段。保留原稿，排版不调用 AI。</small>
            <label>PPT 风格 <select name="style" defaultValue={cfg.style}>
              <option value="">跟随全局</option><option value="detailed">详细</option><option value="presenter">演讲</option>
            </select></label>
            <label>演讲技能 <input name="skill" defaultValue={cfg.skill} placeholder="留空跟随全局" /></label>
            <label><input type="checkbox" name="pdf" defaultChecked={cfg.pdf} />优先 PDF</label>
            <label>最多正文图 <input name="images" type="number" min="0" max="6" required defaultValue={cfg.images} /></label>
            <label>封面 <select name="cover" defaultValue={cfg.cover}>
              <option value="wide">2.35:1 补边</option><option value="original">原比例</option>
            </select></label>
            <label>篇幅 <select name="target_length" defaultValue={cfg.target_length}>
              <option value="short">800–1500 字</option><option value="medium">2500–4000 字</option>
              <option value="long">5000–8000 字</option><option value="xlong">10000–16000 字</option>
            </select></label>
            <label>最多打磨轮数 <input type="number" name="rounds" min="0" max="2" required defaultValue={cfg.rounds} /></label>
            <label>触发方式 <select name="mode" defaultValue={cfg.mode}>
              <option value="hybrid">到期达最低分或达到高阈值</option>
              <option value="scheduled">到期达最低分</option><option value="threshold">达到高阈值</option>
            </select></label>
            <label>当地时间 <input name="at" type="time" required defaultValue={cfg.at} /></label>
            {([["interval", "每隔几天（0 为每周）", 0, 365], ["weekday", "每周星期几（周一为 1）", 1, 7],
              ["minimum", "最低分", 1, 10000], ["threshold", "高阈值", 1, 10000], ["cooldown", "冷却小时", 0, 8760]] as const)
              .map(([name, label, min, max]) => <label key={name}>{label} <input type="number" name={name}
                min={min} max={max} required defaultValue={cfg[name]} /></label>)}
            <button type="submit">保存触发设置</button>
          </fieldset>
        </form>
      </>}
    </>}
  </section>;
}
