import type { LicensedAdapter, SourceAdapter } from "./types";

export const topicEngines = [
  { id: "openalex", title: "OpenAlex · 跨学科" },
  { id: "pubmed_eutils", title: "PubMed · 生物医学" },
  { id: "academic_arxiv", title: "arXiv · 理工预印本" },
] as const;

export type TopicEngine = (typeof topicEngines)[number]["id"];

export function isLicensedAdapter(adapter: string): adapter is LicensedAdapter {
  return adapter === "scopus_api" || adapter === "wos_starter" || adapter === "ieee_xplore";
}

export function isHttpsSourceUrl(value: string): boolean {
  const address = value.trim();
  if (!address.startsWith("https://") || address.length > 2048 || /[\s\\]/.test(address)) return false;
  try {
    const url = new URL(address);
    return !url.username && !url.password && !url.hash && !url.port;
  } catch {
    return false;
  }
}

export function buildTopicStreamUrl(engine: TopicEngine, query: string): {
  url: string;
  title: string;
  adapter: SourceAdapter;
  reason: string;
} {
  const topic = query.trim();
  const encoded = encodeURIComponent(topic);
  if (engine === "pubmed_eutils") {
    return {
      url: `https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&term=${encoded}`,
      title: `PubMed 课题流 · ${topic}`,
      adapter: engine,
      reason: `PubMed 文献追踪「${topic}」。`,
    };
  }
  if (engine === "academic_arxiv") {
    return {
      url: `https://export.arxiv.org/api/query?search_query=all:%22${encoded}%22&sortBy=submittedDate&sortOrder=descending&max_results=20`,
      title: `arXiv 课题流 · ${topic}`,
      adapter: engine,
      reason: `arXiv 预印本追踪「${topic}」。`,
    };
  }
  return {
    url: `https://api.openalex.org/works?search=${encoded}&filter=is_paratext:false&sort=publication_date:desc&per-page=20`,
    title: `OpenAlex 课题流 · ${topic}`,
    adapter: engine,
    reason: `OpenAlex 跨学科文献追踪「${topic}」。`,
  };
}
