import { useEffect, useState } from "react";
import { RefreshCw, ShieldAlert, ShieldCheck, Sparkles } from "lucide-react";
import { api, message } from "./api";
import type { ModelPricing } from "./types";

type TokenCounts = {
  requests: number;
  input_tokens: number;
  uncached_input_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  output_tokens: number;
  input_reports: number;
  output_reports: number;
  cache_reports: number;
  cost_cny: number;
  cache_saved_cny: number;
  cost_reports: number;
  cache_hit_rate: number;
  estimated_history?: boolean;
};

type DailyUsage = TokenCounts & { day: string };

type TokenUsage = TokenCounts & {
  start_day: string;
  end_day: string;
  currency: string;
  today_cost_cny: number;
  today_saved_cny: number;
  daily_cost_cap_cny: number;
  unpriced_models: { model_id: string; protocol: string }[];
  models: (TokenCounts & { model_id: string; protocol: string; pricing: ModelPricing })[];
  apps: (TokenCounts & { app: string; label?: string })[];
  daily: DailyUsage[];
};

const periods = [[1, "今天"], [7, "近 7 天"], [30, "近 30 天"]] as const;
const number = new Intl.NumberFormat("zh-CN");
const protocolLabels: Record<string, string> = {
  openai: "OpenAI 兼容",
  anthropic: "Anthropic 兼容",
  ollama: "Ollama",
};
const pricingSourceLabels: Record<NonNullable<ModelPricing["source"]>, string> = {
  custom: "自定义单价",
  builtin: "参考单价",
  local_free: "本机免费",
  unpriced: "未配置单价",
};

const trimZeros = (text: string) =>
  text.includes(".") ? text.replace(/0+$/, "").replace(/\.$/, "") : text;

export const compactTokenCount = (value: number) => {
  if (value < 10_000) return number.format(value);
  const units = [[1e3, "K"], [1e6, "M"], [1e9, "B"]] as const;
  const digitsFor = (scale: number) => {
    const scaled = value / scale;
    return scaled >= 100 ? 0 : scaled >= 10 ? 1 : 2;
  };
  let index = 0;
  for (let i = 0; i < units.length; i++) if (value >= units[i][0]) index = i;
  let [scale, suffix] = units[index];
  if (Number((value / scale).toFixed(digitsFor(scale))) >= 1000 && index + 1 < units.length) {
    [scale, suffix] = units[index + 1];
  }
  return `${trimZeros((value / scale).toFixed(digitsFor(scale)))}${suffix}`;
};

const tokenValue = (value: number, reports: number) => (reports ? compactTokenCount(value) : "—");
const tokenExact = (value: number, reports: number) => (reports ? number.format(value) : undefined);

export const formatCny = (value: number, exact = false) => {
  const safe = Number.isFinite(value) ? Math.max(0, value) : 0;
  if (exact) return `¥${safe.toFixed(4)}`;
  if (safe > 0 && safe < 0.01) return `¥${safe.toFixed(4)}`;
  return `¥${safe.toFixed(2)}`;
};

export function ModelTokenUsage({
  refreshKey,
  onOpenBudget,
  onOpenPool,
  onEditModelPricing,
}: {
  refreshKey: number;
  onOpenBudget?: () => void;
  onOpenPool?: () => void;
  onEditModelPricing?: (modelId: string, protocol: string) => void;
}) {
  const [days, setDays] = useState<(typeof periods)[number][0]>(1);
  const [trendMode, setTrendMode] = useState<"cost" | "tokens">("cost");
  const [reload, setReload] = useState(0);
  const [read, setRead] = useState<{ key: string; result: TokenUsage | null; error: string } | null>(null);
  const key = `${days}:${refreshKey}:${reload}`;
  const current = read?.key === key ? read : null;
  const usage = current?.result;

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void api<TokenUsage>(`/settings/model-usage?days=${days}`, { signal })
      .then((result) => { if (!signal.aborted) setRead({ key, result, error: "" }); })
      .catch((error) => { if (!signal.aborted) setRead({ key, result: null, error: message(error) }); });
    return () => controller.abort();
  }, [days, key]);

  const cap = usage?.daily_cost_cap_cny ?? 0;
  const todayCost = usage?.today_cost_cny ?? 0;
  const costRatio = cap > 0 ? Math.min(1, todayCost / cap) : 0;
  const costTone: "ok" | "warn" | "danger" | "neutral" =
    cap <= 0 ? "neutral" : todayCost >= cap ? "danger" : costRatio >= 0.8 ? "warn" : "ok";
  const remaining = cap > 0 ? Math.max(0, cap - todayCost) : 0;

  const totalTokens = usage ? usage.input_tokens + usage.output_tokens : 0;
  const totalReports = usage ? usage.input_reports + usage.output_reports : 0;
  const cacheShare = usage && usage.input_tokens > 0
    ? Math.min(100, Math.round((usage.cache_read_tokens / usage.input_tokens) * 1000) / 10)
    : 0;
  const hasAnyCache = Boolean(usage && (usage.cache_reports > 0 || usage.cache_read_tokens > 0 || usage.cache_write_tokens > 0));

  const dailyList = usage?.daily ?? [];
  const showTrend = days > 1 && dailyList.length > 1;
  const maxTrendValue = showTrend
    ? Math.max(
        trendMode === "cost" ? 0.01 : 1,
        ...dailyList.map((d) => (trendMode === "cost" ? d.cost_cny : d.input_tokens + d.output_tokens)),
      )
    : 1;

  return (
    <section className="settings-panel model-token-usage" aria-labelledby="model-token-usage-title" aria-busy={!current}>
      <div className="model-token-toolbar">
        <div>
          <h2 id="model-token-usage-title">模型用量与计费看板</h2>
          {usage && (
            <p className="workspace-note model-token-period">
              {days === 1 ? usage.end_day : `${usage.start_day} 至 ${usage.end_day}`} · UTC 统计口径
            </p>
          )}
        </div>
        <div className="model-token-controls">
          <div className="model-token-ranges" role="group" aria-label="Token 统计时段">
            {periods.map(([value, label]) => (
              <button key={value} type="button" aria-pressed={value === days} onClick={() => setDays(value)}>{label}</button>
            ))}
          </div>
          <button type="button" className="workspace-btn" disabled={!current} onClick={() => setReload((value) => value + 1)}>
            <RefreshCw size={14} aria-hidden="true" /> 刷新
          </button>
        </div>
      </div>

      {!current && <p className="workspace-note" role="status">正在读取模型用量与费用…</p>}
      {current?.error && <p className="workspace-error" role="alert">{current.error}</p>}

      {usage && (
        <>
          <div className={`cost-guard-card tone-${costTone}`} role="region" aria-label="今日费用护栏">
            <div className="cost-guard-head">
              <div className="cost-guard-amount">
                <span className="cost-guard-label">今日消费（UTC {usage.end_day}）</span>
                <div className="cost-guard-figures">
                  <strong title={formatCny(todayCost, true)}>{formatCny(todayCost)}</strong>
                  <span className="cost-guard-cap">
                    {cap > 0 ? `/ 上限 ${formatCny(cap)}` : "· 未设每日限额"}
                  </span>
                </div>
              </div>
              <div className="cost-guard-status">
                <span className={`cost-guard-badge tone-${costTone}`}>
                  {costTone === "danger" ? <ShieldAlert size={13} aria-hidden="true" /> : <ShieldCheck size={13} aria-hidden="true" />}
                  {costTone === "neutral" && "未限制金额"}
                  {costTone === "ok" && `正常 · 剩余 ${formatCny(remaining)}`}
                  {costTone === "warn" && `接近上限 · 剩余 ${formatCny(remaining)}`}
                  {costTone === "danger" && "已达上限 · 新请求已暂停"}
                </span>
                {onOpenBudget && (
                  <button type="button" className="workspace-text" onClick={onOpenBudget}>
                    {cap > 0 ? "调整限额" : "设置每日限额"}
                  </button>
                )}
              </div>
            </div>
            {cap > 0 && (
              <div className="cost-progress-track" aria-label={`今日费用已用 ${Math.round(costRatio * 100)}%`}>
                <div className={`cost-progress-fill tone-${costTone}`} style={{ width: `${Math.max(todayCost > 0 ? 2 : 0, Math.round(costRatio * 100))}%` }} />
              </div>
            )}
            <div className="cost-guard-foot">
              <span>
                <Sparkles size={13} aria-hidden="true" /> 今日缓存已省 <strong title={formatCny(usage.today_saved_cny, true)}>{formatCny(usage.today_saved_cny)}</strong>
              </span>
              {cap <= 0 && <span className="workspace-note">可在「每日预算」设置如 ¥5.00/天，超限自动拦截。</span>}
            </div>
          </div>

          <dl className="token-kpi-grid" aria-label="时段用量总览">
            <div className="token-kpi-card">
              <dt>时段估算费用</dt>
              <dd title={formatCny(usage.cost_cny, true)}>{formatCny(usage.cost_cny)}</dd>
              <span className="token-kpi-sub">
                缓存已省 {formatCny(usage.cache_saved_cny)}
                {usage.estimated_history ? " · 含历史回溯" : ""}
              </span>
            </div>
            <div className="token-kpi-card">
              <dt>输入 Token</dt>
              <dd title={tokenExact(usage.input_tokens, usage.input_reports)}>{tokenValue(usage.input_tokens, usage.input_reports)}</dd>
              <div className="token-split-bar" aria-hidden="true">
                <span className="token-split-uncached" style={{ width: `${Math.max(0, 100 - cacheShare)}%` }} />
                <span className="token-split-cache" style={{ width: `${cacheShare}%` }} />
              </div>
              <span className="token-kpi-sub">
                常规 {compactTokenCount(usage.uncached_input_tokens)} · 缓存 {compactTokenCount(usage.cache_read_tokens)}
              </span>
            </div>
            <div className="token-kpi-card">
              <dt>缓存命中 Token</dt>
              <dd title={hasAnyCache ? number.format(usage.cache_read_tokens) : undefined}>
                {hasAnyCache ? compactTokenCount(usage.cache_read_tokens) : "—"}
              </dd>
              <span className="token-kpi-sub">
                命中率 {(usage.cache_hit_rate * 100).toFixed(1)}%
                {usage.cache_write_tokens > 0 ? ` · 写入 ${compactTokenCount(usage.cache_write_tokens)}` : ""}
              </span>
            </div>
            <div className="token-kpi-card">
              <dt>输出 Token</dt>
              <dd title={tokenExact(usage.output_tokens, usage.output_reports)}>{tokenValue(usage.output_tokens, usage.output_reports)}</dd>
              <span className="token-kpi-sub">
                合计 {tokenValue(totalTokens, totalReports)} · {number.format(usage.requests)} 次请求
              </span>
            </div>
          </dl>

          {showTrend && (
            <div className="usage-trend-box">
              <div className="usage-trend-head">
                <div>
                  <h3>每日趋势</h3>
                  <div className="usage-trend-legend">
                    {trendMode === "cost" ? (
                      <span><i className="dot-cost" /> 消费金额 (¥)</span>
                    ) : (
                      <>
                        <span><i className="dot-cache" /> 缓存命中</span>
                        <span><i className="dot-uncached" /> 常规输入</span>
                        <span><i className="dot-out" /> 输出</span>
                      </>
                    )}
                  </div>
                </div>
                <div className="model-token-ranges" role="group" aria-label="趋势图指标">
                  <button type="button" aria-pressed={trendMode === "cost"} onClick={() => setTrendMode("cost")}>费用</button>
                  <button type="button" aria-pressed={trendMode === "tokens"} onClick={() => setTrendMode("tokens")}>Token</button>
                </div>
              </div>
              <div className="usage-trend-chart" role="img" aria-label={`${days === 7 ? "近 7 天" : "近 30 天"}${trendMode === "cost" ? "每日消费" : "每日 Token"}趋势`}>
                {dailyList.map((item, idx) => {
                  const totalTok = item.input_tokens + item.output_tokens;
                  const tip = `${item.day}：${formatCny(item.cost_cny, true)}（省 ${formatCny(item.cache_saved_cny)}）· 输入 ${compactTokenCount(item.input_tokens)}（缓存 ${(item.cache_hit_rate * 100).toFixed(1)}%）· 输出 ${compactTokenCount(item.output_tokens)} · ${item.requests} 次`;
                  const showLabel = dailyList.length <= 7 || idx === 0 || idx === dailyList.length - 1 || idx % 5 === 0;
                  if (trendMode === "cost") {
                    const pct = item.cost_cny > 0 ? Math.max(4, Math.round((item.cost_cny / maxTrendValue) * 100)) : 0;
                    return (
                      <div key={item.day} className="usage-trend-col" title={tip}>
                        <div className="usage-trend-track">
                          <div className="usage-bar-cost" style={{ height: `${pct}%` }} />
                        </div>
                        <span className="usage-trend-tick">{showLabel ? item.day.slice(5) : ""}</span>
                      </div>
                    );
                  }
                  const barPct = totalTok > 0 ? Math.max(4, Math.round((totalTok / maxTrendValue) * 100)) : 0;
                  const cachePct = totalTok > 0 ? Math.round((item.cache_read_tokens / totalTok) * 100) : 0;
                  const uncachedPct = totalTok > 0 ? Math.round((item.uncached_input_tokens / totalTok) * 100) : 0;
                  const outPct = Math.max(0, 100 - cachePct - uncachedPct);
                  return (
                    <div key={item.day} className="usage-trend-col" title={tip}>
                      <div className="usage-trend-track">
                        <div className="usage-bar-stack" style={{ height: `${barPct}%` }}>
                          <span className="seg-cache" style={{ height: `${cachePct}%` }} />
                          <span className="seg-uncached" style={{ height: `${uncachedPct}%` }} />
                          <span className="seg-out" style={{ height: `${outPct}%` }} />
                        </div>
                      </div>
                      <span className="usage-trend-tick">{showLabel ? item.day.slice(5) : ""}</span>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          <p className="workspace-note" role="status">
            {usage.requests === 0 ? "该时段暂无记录。模型请求结束后会更新统计与费用。" : (
              <>已结束 {number.format(usage.requests)} 次模型请求
                {(usage.input_reports < usage.requests || usage.output_reports < usage.requests) && (
                  <> · 输入计数 {number.format(usage.input_reports)} 次 · 输出计数 {number.format(usage.output_reports)} 次</>
                )}
              </>
            )}
          </p>

          {usage.apps.length > 0 && (
            <details className="model-token-breakdown" open>
              <summary>按应用查看</summary>
              <div className="v5-table-wrap">
                <table className="v5-table model-token-table" aria-label="各应用的 Token 与费用明细">
                  <thead>
                    <tr>
                      <th scope="col">应用</th>
                      <th scope="col">常规输入</th>
                      <th scope="col">缓存命中</th>
                      <th scope="col">输出</th>
                      <th scope="col">费用</th>
                      <th scope="col">请求数</th>
                    </tr>
                  </thead>
                  <tbody>
                    {usage.apps.map((app) => (
                      <tr key={app.app || "unlabeled"}>
                        <th scope="row">{app.label || app.app || "历史未归因"}</th>
                        <td title={tokenExact(app.uncached_input_tokens, app.input_reports)}>
                          {tokenValue(app.uncached_input_tokens, app.input_reports)}
                        </td>
                        <td title={number.format(app.cache_read_tokens)}>
                          {app.cache_reports > 0 || app.cache_read_tokens > 0 ? (
                            <>
                              {compactTokenCount(app.cache_read_tokens)}
                              {app.cache_hit_rate > 0 && <small>{(app.cache_hit_rate * 100).toFixed(1)}%</small>}
                            </>
                          ) : "—"}
                        </td>
                        <td title={tokenExact(app.output_tokens, app.output_reports)}>
                          {tokenValue(app.output_tokens, app.output_reports)}
                        </td>
                        <td title={formatCny(app.cost_cny, true)}>
                          {formatCny(app.cost_cny)}
                          {app.cache_saved_cny > 0 && <small>省 {formatCny(app.cache_saved_cny)}</small>}
                        </td>
                        <td>{number.format(app.requests)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {usage.apps.some((app) => !app.app) && (
                <p className="workspace-note">历史未归因的请求计入用量合计。原记录缺少业务类别。</p>
              )}
            </details>
          )}

          {usage.models.length > 0 && (
            <details className="model-token-breakdown" open>
              <summary>按模型查看</summary>
              {usage.unpriced_models.length > 0 && (
                <div className="unpriced-banner" role="note">
                  <span>
                    有 {usage.unpriced_models.length} 个模型未匹配到内置参考单价，当前按 ¥0.00 计入。
                  </span>
                  {onOpenPool && (
                    <button type="button" className="workspace-text" onClick={onOpenPool}>
                      前往模型池补充单价
                    </button>
                  )}
                </div>
              )}
              <div className="v5-table-wrap">
                <table className="v5-table model-token-table" aria-label="各模型报告的 Token 与费用明细">
                  <thead>
                    <tr>
                      <th scope="col">模型</th>
                      <th scope="col">常规输入</th>
                      <th scope="col">缓存命中</th>
                      <th scope="col">输出</th>
                      <th scope="col">费用</th>
                      <th scope="col">请求数</th>
                    </tr>
                  </thead>
                  <tbody>
                    {usage.models.map((model) => {
                      const src = model.pricing?.source ?? "unpriced";
                      const shortUnitPrice =
                        src === "builtin" || src === "custom"
                          ? ` ¥${Number(model.pricing.input_per_1m.toFixed(2))}/¥${Number(model.pricing.output_per_1m.toFixed(2))}`
                          : "";
                      return (
                        <tr key={`${model.protocol}:${model.model_id}`}>
                          <th scope="row">
                            {model.model_id}
                            <small>
                              {protocolLabels[model.protocol] || model.protocol} · {pricingSourceLabels[src]}
                              {shortUnitPrice}
                              {onEditModelPricing && src !== "local_free" && (
                                <>
                                  {" · "}
                                  <button
                                    type="button"
                                    className="workspace-text model-table-edit-price"
                                    onClick={() => onEditModelPricing(model.model_id, model.protocol)}
                                  >
                                    改单价
                                  </button>
                                </>
                              )}
                            </small>
                          </th>
                          <td title={tokenExact(model.uncached_input_tokens, model.input_reports)}>
                            {tokenValue(model.uncached_input_tokens, model.input_reports)}
                          </td>
                          <td title={number.format(model.cache_read_tokens)}>
                            {model.cache_reports > 0 || model.cache_read_tokens > 0 ? (
                              <>
                                {compactTokenCount(model.cache_read_tokens)}
                                {model.cache_hit_rate > 0 && <small>{(model.cache_hit_rate * 100).toFixed(1)}%</small>}
                              </>
                            ) : "—"}
                          </td>
                          <td title={tokenExact(model.output_tokens, model.output_reports)}>
                            {tokenValue(model.output_tokens, model.output_reports)}
                          </td>
                          <td title={src === "unpriced" ? "未配置单价" : formatCny(model.cost_cny, true)}>
                            {src === "unpriced" ? (
                              <span className="workspace-note">未定价</span>
                            ) : (
                              <>
                                {formatCny(model.cost_cny)}
                                {model.cache_saved_cny > 0 && <small>省 {formatCny(model.cache_saved_cny)}</small>}
                              </>
                            )}
                          </td>
                          <td>{number.format(model.requests)}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </details>
          )}
        </>
      )}
    </section>
  );
}
