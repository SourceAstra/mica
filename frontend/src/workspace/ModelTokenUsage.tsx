import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { api, message } from "./api";

type TokenCounts = {
  requests: number;
  input_tokens: number;
  output_tokens: number;
  input_reports: number;
  output_reports: number;
};

type TokenUsage = TokenCounts & {
  start_day: string;
  end_day: string;
  models: (TokenCounts & { model_id: string; protocol: string })[];
  apps: (TokenCounts & { app: string })[];
};

const periods = [[1, "今天"], [7, "近 7 天"], [30, "近 30 天"]] as const;
const number = new Intl.NumberFormat("zh-CN");
const protocolLabels: Record<string, string> = { openai: "OpenAI 兼容", anthropic: "Anthropic 兼容", ollama: "Ollama" };
// 应用维度：睡梦复盘走 screening 模型池但单独记到 sleep；'' 为历史未标注数据。
const appLabels: Record<string, string> = {
  sleep: "睡梦巩固",
  screening: "AI筛选与提炼",
  reading: "精读伴读",
  writing: "工坊写作",
  collection: "信息采集",
  default: "全局默认",
  "": "未标注",
};

// Token 消耗数用 K/M/B 紧凑显示（1 万以内保持精确），避免长数字难以一眼比较。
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
  // 999,999 这类四舍五入后满千的值进位到更大单位（1M），并按新单位重算小数位。
  if (Number((value / scale).toFixed(digitsFor(scale))) >= 1000 && index + 1 < units.length) {
    [scale, suffix] = units[index + 1];
  }
  return `${trimZeros((value / scale).toFixed(digitsFor(scale)))}${suffix}`;
};
const tokenValue = (value: number, reports: number) => (reports ? compactTokenCount(value) : "—");
const tokenExact = (value: number, reports: number) => (reports ? number.format(value) : undefined);

export function ModelTokenUsage({ refreshKey }: { refreshKey: number }) {  const [days, setDays] = useState<(typeof periods)[number][0]>(1);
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

  return (
    <section className="settings-panel model-token-usage" aria-labelledby="model-token-usage-title" aria-busy={!current}>
      <div className="model-token-toolbar">
        <div>
          <h2 id="model-token-usage-title">模型 Token 用量</h2>
          {usage && <p className="workspace-note model-token-period">
            {days === 1 ? usage.end_day : `${usage.start_day} 至 ${usage.end_day}`} · UTC
          </p>}
        </div>
        <div className="model-token-controls">
          <div className="model-token-ranges" role="group" aria-label="Token 统计时段">
            {periods.map(([value, label]) => (
              <button key={value} type="button" aria-pressed={value === days} onClick={() => setDays(value)}>{label}</button>
            ))}
          </div>
          <button type="button" className="workspace-btn" disabled={!current} onClick={() => setReload((value) => value + 1)}>
            <RefreshCw size={14} aria-hidden="true" /> 刷新用量
          </button>
        </div>
      </div>

      {!current && <p className="workspace-note" role="status">正在读取模型用量…</p>}
      {current?.error && <p className="workspace-error" role="alert">{current.error}</p>}
      {usage && <>
        <dl className="settings-budget model-token-totals">
          <div><dt>输入 Token</dt><dd title={tokenExact(usage.input_tokens, usage.input_reports)}>{tokenValue(usage.input_tokens, usage.input_reports)}</dd></div>
          <div><dt>输出 Token</dt><dd title={tokenExact(usage.output_tokens, usage.output_reports)}>{tokenValue(usage.output_tokens, usage.output_reports)}</dd></div>
          <div><dt>已记录合计</dt><dd title={tokenExact(usage.input_tokens + usage.output_tokens, usage.input_reports + usage.output_reports)}>{tokenValue(usage.input_tokens + usage.output_tokens, usage.input_reports + usage.output_reports)}</dd></div>
        </dl>
        <p className="workspace-note" role="status">
          {usage.requests === 0 ? "该时段暂无记录。模型请求结束后会更新统计。" : (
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
              <table className="v5-table model-token-table" aria-label="各应用的 Token 用量">
                <thead><tr><th scope="col">应用</th><th scope="col">输入 Token</th><th scope="col">输出 Token</th><th scope="col">请求数</th></tr></thead>
                <tbody>
                  {usage.apps.map((app) => (
                    <tr key={app.app || "unlabeled"}>
                      <th scope="row">{appLabels[app.app] || app.app}</th>
                      <td title={tokenExact(app.input_tokens, app.input_reports)}>{tokenValue(app.input_tokens, app.input_reports)}</td>
                      <td title={tokenExact(app.output_tokens, app.output_reports)}>{tokenValue(app.output_tokens, app.output_reports)}</td>
                      <td>{number.format(app.requests)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        )}
        {usage.models.length > 0 && (
          <details className="model-token-breakdown">
            <summary>按模型查看</summary>
            <div className="v5-table-wrap">
              <table className="v5-table model-token-table" aria-label="各模型报告的 Token 用量">
                <thead><tr><th scope="col">模型</th><th scope="col">输入 Token</th><th scope="col">输出 Token</th><th scope="col">请求数</th></tr></thead>
                <tbody>
                  {usage.models.map((model) => (
                    <tr key={`${model.protocol}:${model.model_id}`}>
                      <th scope="row">{model.model_id}<small>{protocolLabels[model.protocol] || model.protocol}</small></th>
                      <td title={tokenExact(model.input_tokens, model.input_reports)}>{tokenValue(model.input_tokens, model.input_reports)}</td>
                      <td title={tokenExact(model.output_tokens, model.output_reports)}>{tokenValue(model.output_tokens, model.output_reports)}</td>
                      <td>{number.format(model.requests)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        )}
      </>}
    </section>
  );
}
