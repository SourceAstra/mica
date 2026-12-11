export const libraryTabs = [
  { id: "columns", label: "专题专栏" },
  { id: "knowledge", label: "全部文档" },
  { id: "materials", label: "导入与解析" },
  { id: "changes", label: "最近变化" },
  { id: "notes", label: "收藏与笔记" },
  { id: "qa", label: "有据问答" },
] as const;

export const settingsTabs = [
  { id: "discovery", label: "发现", group: "日常设置" },
  { id: "models", label: "模型与预算", group: "日常设置" },
  { id: "studio", label: "创作台", group: "日常设置" },
  { id: "language", label: "通用与显示", group: "日常设置" },
  { id: "prompts", label: "领域策略", group: "规则与连接" },
  { id: "delivery", label: "手机", group: "规则与连接" },
  { id: "autonomy", label: "自治", group: "规则与连接" },
  { id: "workers", label: "后台任务", group: "系统管理" },
  { id: "mcp", label: "MCP", group: "系统管理" },
  { id: "storage", label: "存储与备份", group: "系统管理" },
  { id: "about", label: "关于", group: "系统管理" },
] as const;

export const discoverySettingsTabs = [
  { id: "automation", label: "采集与预处理" },
  { id: "sources", label: "知识源" },
  { id: "connections", label: "外部接入" },
  { id: "packs", label: "配置包" },
] as const;

export const modelSettingsTabs = [
  { id: "pool", label: "模型池" },
  { id: "routes", label: "选择模型" },
  { id: "budget", label: "每日预算" },
  { id: "usage", label: "用量统计" },
  { id: "search", label: "搜索服务" },
] as const;

export type LibraryTab = (typeof libraryTabs)[number]["id"];
export type SettingsTab = (typeof settingsTabs)[number]["id"];
export type DiscoverySettingsTab = (typeof discoverySettingsTabs)[number]["id"];
export type ModelSettingsTab = (typeof modelSettingsTabs)[number]["id"] | "add";
export type SettingsSubtab = DiscoverySettingsTab | ModelSettingsTab;

type OverviewPage = "today" | "inbox" | "search";
export type WorkspaceLocation =
  | { page: OverviewPage }
  | { page: "discover"; view?: "collected" }
  | { page: "help"; section?: string }
  | { page: "library"; tab: LibraryTab; id?: string }
  | { page: "outputs"; id?: string }
  | { page: "settings"; tab: SettingsTab; discoveryTab: DiscoverySettingsTab; modelTab: ModelSettingsTab; modelApp?: string; sourceId?: string };
export type WorkspaceRoute = WorkspaceLocation["page"];

const resourceId = (value?: string) => value && /^[a-zA-Z0-9_-]{1,128}$/.test(value) ? value : undefined;

function appKey(value?: string) {
  if (!value) return undefined;
  try {
    return decodeURIComponent(value);
  } catch {
    return undefined;
  }
}

export function readWorkspaceLocation(): WorkspaceLocation {
  const [page, view, detail, selection] = window.location.hash.slice(1).split("/");
  switch (page) {
    case "library": {
      const matched = libraryTabs.find((entry) => entry.id === view)?.id ?? "columns";
      const id = matched === "materials" || matched === "knowledge" ? resourceId(detail) : undefined;
      const tab = !id && (matched === "materials" || matched === "knowledge") ? "columns" : matched;
      return { page, tab, id };
    }
    case "outputs":
      return { page, id: resourceId(view) };
    case "settings": {
      const modelTab = detail === "add" ? detail : modelSettingsTabs.find((entry) => entry.id === detail)?.id ?? "pool";
      return {
        page,
        tab: view === "display" ? "language" : (settingsTabs.find((entry) => entry.id === view)?.id ?? "models"),
        discoveryTab: discoverySettingsTabs.find((entry) => entry.id === detail)?.id ?? "automation",
        modelTab,
        modelApp: view === "models" && modelTab === "routes" ? appKey(selection) : undefined,
        sourceId: view === "discovery" && detail === "sources" ? resourceId(selection) : undefined,
      };
    }
    case "discover":
      return { page, view: view === "collected" ? view : undefined };
    case "help":
      return { page, section: view || undefined };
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

export function libraryTopicLabel(topics?: string[]): string {
  return topics?.[0] || "已收入智库";
}

export function libraryTopicsTitle(topics?: string[]): string | undefined {
  return topics && topics.length > 1 ? topics.join("、") : undefined;
}

export function settingsLocation(tab: SettingsTab, subtab?: SettingsSubtab, selection?: string): string {
  const path = `#settings/${tab}`;
  if (tab === "models" && subtab) {
    return `${path}/${subtab}${subtab === "routes" && selection ? `/${encodeURIComponent(selection)}` : ""}`;
  }
  if (tab === "discovery" && subtab) {
    return `${path}/${subtab}${subtab === "sources" && selection ? `/${encodeURIComponent(selection)}` : ""}`;
  }
  return path;
}

export function outputLocation(id: string): string {
  return `#outputs/${encodeURIComponent(id)}`;
}
