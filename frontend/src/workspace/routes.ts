export const libraryTabs = [
  { id: "columns", label: "专题专栏" },
  { id: "knowledge", label: "全部文档" },
  { id: "materials", label: "导入与解析" },
  { id: "changes", label: "最近变化" },
  { id: "notes", label: "收藏与笔记" },
  { id: "qa", label: "有据问答" },
] as const;

export const settingsTabs = [
  { id: "models", label: "模型与预算" },
  { id: "studio", label: "创作台" },
  { id: "language", label: "输出语言" },
  { id: "discovery", label: "发现" },
  { id: "prompts", label: "领域策略" },
  { id: "delivery", label: "送达" },
  { id: "autonomy", label: "自治" },
  { id: "workers", label: "后台任务" },
  { id: "mcp", label: "MCP" },
  { id: "storage", label: "存储与备份" },
] as const;

export const discoverySettingsTabs = [
  { id: "automation", label: "采集与预处理" },
  { id: "sources", label: "知识源" },
  { id: "connections", label: "外部接入" },
  { id: "packs", label: "配置包" },
] as const;

export type LibraryTab = (typeof libraryTabs)[number]["id"];
export type SettingsTab = (typeof settingsTabs)[number]["id"];
export type DiscoverySettingsTab = (typeof discoverySettingsTabs)[number]["id"];

type OverviewPage = "today" | "discover" | "inbox" | "search";
export type WorkspaceLocation =
  | { page: OverviewPage }
  | { page: "library"; tab: LibraryTab; id?: string }
  | { page: "outputs"; id?: string }
  | { page: "settings"; tab: SettingsTab; discoveryTab: DiscoverySettingsTab };
export type WorkspaceRoute = WorkspaceLocation["page"];

const resourceId = (value?: string) => value && /^[a-zA-Z0-9_-]{1,128}$/.test(value) ? value : undefined;

export function readWorkspaceLocation(): WorkspaceLocation {
  const [page, view, detail] = window.location.hash.slice(1).split("/");
  switch (page) {
    case "library": {
      const matched = libraryTabs.find((entry) => entry.id === view)?.id ?? "columns";
      const id = matched === "materials" || matched === "knowledge" ? resourceId(detail) : undefined;
      const tab = !id && (matched === "materials" || matched === "knowledge") ? "columns" : matched;
      return { page, tab, id };
    }
    case "outputs":
      return { page, id: resourceId(view) };
    case "settings":
      return {
        page,
        tab: settingsTabs.find((entry) => entry.id === view)?.id ?? "models",
        discoveryTab: discoverySettingsTabs.find((entry) => entry.id === detail)?.id ?? "automation",
      };
    case "discover":
    case "inbox":
    case "search":
      return { page };
    default:
      return { page: "today" };
  }
}

export function libraryLocation(tab: LibraryTab, id?: string): string {
  return `#library/${tab}${id ? `/${encodeURIComponent(id)}` : ""}`;
}

export function settingsLocation(tab: SettingsTab, discoveryTab?: DiscoverySettingsTab): string {
  return `#settings/${tab}${tab === "discovery" && discoveryTab ? `/${discoveryTab}` : ""}`;
}

export function outputLocation(id: string): string {
  return `#outputs/${encodeURIComponent(id)}`;
}
