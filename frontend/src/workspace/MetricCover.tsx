import { useEffect, useMemo, useState } from "react";

export type MetricSpec = {
  value: string;
  label: string;
  kicker: string;
  tone: "dark" | "light" | "warm";
};

const METRIC_PATTERNS: Array<{
  re: RegExp;
  format: (m: RegExpMatchArray) => { value: string; label: string; tone: MetricSpec["tone"] };
}> = [
  {
    re: /(?:降低|缩短|压降|下降|减少|节省|降耗|reduction|reduce[ds]?|cut|drop(?:ped)?|down)\D{0,10}(\d+(?:\.\d+)?%)/i,
    format: (m) => ({ value: `−${m[1]}`, label: "关键指标降幅", tone: "dark" }),
  },
  {
    re: /(?:提升|提高|加速|增长|增益|翻倍|gain|faster|boost|up|increase[ds]?)\D{0,10}(\d+(?:\.\d+)?(?:%|×|x|倍))/i,
    format: (m) => ({ value: `+${m[1]}`, label: "实测效率提升", tone: "dark" }),
  },
  {
    re: /(\d+(?:\.\d+)?\s*(?:Gbps|Tbps|GT\/s|GHz|TB\/s|GB\/s|TOPS|W\/T|pJ\/bit))/i,
    format: (m) => ({ value: m[1].replace(/\s+/g, ""), label: "核心规格参数", tone: "light" }),
  },
  {
    re: /\b(448G|224G|112G|102\.4T|51\.2T|25\.6T|12\.8T|6\.4T|3\.2T|1\.6T|800G)\b/i,
    format: (m) => ({ value: m[1].toUpperCase(), label: "前沿代际规格", tone: "light" }),
  },
  {
    re: /(\d+(?:\.\d+)?(?:×|x|倍))/i,
    format: (m) => ({ value: m[1], label: "实测倍率对照", tone: "warm" }),
  },
  {
    re: /(\d+(?:\.\d+)?%)/,
    format: (m) => ({ value: m[1], label: "量化数据锚点", tone: "dark" }),
  },
];

export function extractMetricSpec(title: string, text?: string, domain?: string): MetricSpec | null {
  const cleanTitle = (title || "").trim();
  const cleanText = (text || "")
    .replace(/(?:贴合你的偏好概念|命中关注词)[：:][^\n。；]*/g, "")
    .trim();
  const hay = `${cleanTitle} ${cleanText}`.trim();
  if (!hay) return null;
  const kicker = (domain || "KEY METRIC").trim().slice(0, 16);

  const matchIn = (src: string) => {
    for (const { re, format } of METRIC_PATTERNS) {
      const match = src.match(re);
      if (match) {
        const parsed = format(match);
        let label = parsed.label;
        if (/MTTR/i.test(hay)) label = "MTTR 故障恢复";
        else if (/功耗|power|pJ\/bit/i.test(hay)) label = "互连功耗指标";
        else if (/延迟|latency/i.test(hay)) label = "端到端延迟";
        else if (/良率|yield|KGD/i.test(hay)) label = "封装良率指标";
        else if (/Retimer|SerDes|开关|交换机|互连/i.test(cleanTitle) && parsed.tone === "light") label = "高速互连规格";
        else if (/吞吐|throughput|带宽|bandwidth/i.test(hay)) label = "带宽吞吐规格";
        else if (/CPO|光引擎|硅光/i.test(hay) && parsed.tone === "light") label = "光电互连规格";
        return { ...parsed, label, kicker };
      }
    }
    return null;
  };
  return (cleanTitle && matchIn(cleanTitle)) || (cleanText ? matchIn(cleanText) : null);
}

export function MetricCover({
  title,
  text,
  domain,
}: {
  title: string;
  text?: string;
  domain?: string;
}) {
  const spec = useMemo(() => extractMetricSpec(title, text, domain), [title, text, domain]);
  if (!spec) return null;
  return (
    <div className={`v5-metric-cover is-${spec.tone}`} aria-hidden="true">
      <div className="v5-mc-kicker">{spec.kicker}</div>
      <div className="v5-mc-value v5-tabular">{spec.value}</div>
      <div className="v5-mc-label">{spec.label}</div>
    </div>
  );
}

export function hasCardVisualCover(
  coverHash?: string | null,
  title?: string,
  text?: string,
  domain?: string,
): boolean {
  return Boolean(coverHash) || Boolean(extractMetricSpec(title || "", text, domain));
}

export function CardVisualCover({
  coverHash,
  coverKind,
  title,
  text,
  domain,
}: {
  coverHash?: string | null;
  coverKind?: string | null;
  title: string;
  text?: string;
  domain?: string;
}) {
  const [imgFailed, setImgFailed] = useState(false);
  useEffect(() => setImgFailed(false), [coverHash]);
  const activeHash = imgFailed ? "" : (coverHash || "");
  if (activeHash) {
    return (
      <img
        className={`v5-signal-cover${coverKind === "pdf_figure" ? " is-figure" : ""}`}
        src={`/api/v1/discovery/covers/${encodeURIComponent(activeHash)}`}
        alt=""
        loading="lazy"
        onError={() => setImgFailed(true)}
      />
    );
  }
  return <MetricCover title={title} text={text} domain={domain} />;
}
