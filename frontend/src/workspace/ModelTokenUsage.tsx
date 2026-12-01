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
};

const periods = [[1, "今天"], [7, "近 7 天"], [30, "近 30 天"]] as const;
const number = new Intl.NumberFormat("zh-CN");
const protocolLabels: Record<string, string> = { openai: "OpenAI 兼容", anthropic: "Anthropic 兼容", ollama: "Ollama" };
const tokenValue = (value: number, reports: number) => reports ? number.format(value) : "—";

export function ModelTokenUsage({ refreshKey }: { refreshKey: number }) {
  const [days, setDays] = useState<(typeof periods)[number][0]>(1);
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
          <div><dt>输入 Token</dt><dd>{tokenValue(usage.input_tokens, usage.input_reports)}</dd></div>
          <div><dt>输出 Token</dt><dd>{tokenValue(usage.output_tokens, usage.output_reports)}</dd></div>
          <div><dt>已记录合计</dt><dd>{tokenValue(usage.input_tokens + usage.output_tokens, usage.input_reports + usage.output_reports)}</dd></div>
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
                      <td>{tokenValue(model.input_tokens, model.input_reports)}</td>
                      <td>{tokenValue(model.output_tokens, model.output_reports)}</td>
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
