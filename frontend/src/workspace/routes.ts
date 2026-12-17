export const libraryTabs = [
  { id: "columns", label: "知识专栏" },
  { id: "topics", label: "专题研究" },
  { id: "knowledge", label: "全部文档" },
  { id: "materials", label: "导入与解析" },
  { id: "changes", label: "最近变化" },
  { id: "notes", label: "收藏与笔记" },
  { id: "qa", label: "有据问答" },
] as const;

export const settingsTabs = [
  { id: "models", label: "模型与费用", group: "日常设置" },
  { id: "discovery", label: "知识源与更新", group: "日常设置" },
  { id: "delivery", label: "推送与手机", group: "日常设置" },
  { id: "preferences", label: "偏好与创作", group: "日常设置" },
  { id: "data", label: "数据与关于", group: "日常设置" },
  { id: "routes", label: "选择模型", group: "高级" },
  { id: "mcp", label: "MCP", group: "高级" },
  { id: "autonomy", label: "自治模式", group: "高级" },
] as const;

export const discoverySettingsTabs = [
  { id: "sources", label: "订阅源" },
  { id: "packs", label: "配置包" },
  { id: "connections", label: "外部接入" },
  { id: "automation", label: "更新与睡梦" },
] as const;

export const modelSettingsTabs = [
  { id: "pool", label: "模型池" },
  { id: "budget", label: "每日预算" },
  { id: "usage", label: "用量统计" },
  { id: "search", label: "搜索服务" },
] as const;

export const preferenceSettingsTabs = [
  { id: "general", label: "输出与显示" },
  { id: "studio", label: "创作台" },
  { id: "prompts", label: "领域关注词" },
] as const;

export const dataSettingsTabs = [
  { id: "cleanup", label: "清理" },
  { id: "backups", label: "备份" },
  { id: "about", label: "关于与诊断" },
] as const;

export type LibraryTab = (typeof libraryTabs)[number]["id"];
export type SettingsTab = (typeof settingsTabs)[number]["id"];
export type DiscoverySettingsTab = (typeof discoverySettingsTabs)[number]["id"];
export type ModelSettingsTab = (typeof modelSettingsTabs)[number]["id"] | "add";
export type PreferenceSettingsTab = (typeof preferenceSettingsTabs)[number]["id"];
export type DataSettingsTab = (typeof dataSettingsTabs)[number]["id"];
export type SettingsSubtab = DiscoverySettingsTab | ModelSettingsTab | PreferenceSettingsTab | DataSettingsTab;

type OverviewPage = "today" | "inbox" | "search";
export type DiscoverRouteView = "collected" | "probes";
export type ReaderTargetType = "knowledge_page" | "item" | "candidate";
export type WorkspaceLocation =
  | { page: OverviewPage }
  | { page: "discover"; view?: DiscoverRouteView }
  | { page: "help"; section?: string }
  | { page: "library"; tab: LibraryTab; id?: string }
  | { page: "reader"; targetType: ReaderTargetType; targetId: string }
  | { page: "outputs"; id?: string }
  | {
      page: "settings";
      tab: SettingsTab;
      discoveryTab: DiscoverySettingsTab;
      modelTab: ModelSettingsTab;
      preferenceTab: PreferenceSettingsTab;
      dataTab: DataSettingsTab;
      modelApp?: string;
      sourceId?: string;
    };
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
      if (matched === "knowledge") {
        const pageId = resourceId(detail);
        if (pageId) return { page: "reader", targetType: "knowledge_page", targetId: pageId };
      }
      const id = matched === "materials" || matched === "topics" ? resourceId(detail) : undefined;
      const tab = !id && (matched === "materials" || matched === "knowledge") ? "columns" : matched;
      return { page, tab, id };
    }
    case "reader": {
      const targetType: ReaderTargetType | undefined =
        view === "knowledge_page" || view === "item" || view === "candidate" ? view : undefined;
      const targetId = resourceId(detail);
      return targetType && targetId ? { page, targetType, targetId } : { page: "library", tab: "columns" };
    }
    case "outputs":
      return { page, id: resourceId(view) };
    case "settings": {
      // 兼容旧 hash 深链映射到收敛后的 5 组 + 高级结构
      let mappedTab: SettingsTab = settingsTabs.find((entry) => entry.id === view)?.id ?? "models";
      let mappedPref: PreferenceSettingsTab = preferenceSettingsTabs.find((entry) => entry.id === detail)?.id ?? "general";
      let mappedData: DataSettingsTab = dataSettingsTabs.find((entry) => entry.id === detail)?.id ?? "about";
      let modelTab: ModelSettingsTab = detail === "add" ? detail : modelSettingsTabs.find((entry) => entry.id === detail)?.id ?? "pool";
      let modelApp: string | undefined = view === "routes" ? appKey(detail) : undefined;
      if (view === "models" && detail === "routes") {
        mappedTab = "routes";
        modelTab = "pool";
        modelApp = appKey(selection);
      } else if (view === "language" || view === "display") {
        mappedTab = "preferences";
        mappedPref = "general";
      } else if (view === "studio") {
        mappedTab = "preferences";
        mappedPref = "studio";
      } else if (view === "prompts") {
        mappedTab = "preferences";
        mappedPref = "prompts";
      } else if (view === "storage") {
        mappedTab = "data";
        mappedData = detail === "backups" ? "backups" : "cleanup";
      } else if (view === "about") {
        mappedTab = "data";
        mappedData = "about";
      }
      return {
        page,
        tab: mappedTab,
        discoveryTab: discoverySettingsTabs.find((entry) => entry.id === detail)?.id ?? "sources",
        modelTab,
        preferenceTab: mappedPref,
        dataTab: mappedData,
        modelApp,
        sourceId: view === "discovery" && detail === "sources" ? resourceId(selection) : undefined,
      };
    }
    case "discover": {
      const discoverView: DiscoverRouteView | undefined =
        view === "collected" || view === "probes" ? view : undefined;
      return { page, view: discoverView };
    }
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
  if (tab === "routes" && selection) {
    return `${path}/${encodeURIComponent(selection)}`;
  }
  if (tab === "models" && subtab) {
    return `${path}/${subtab}`;
  }
  if ((tab === "discovery" || tab === "preferences" || tab === "data") && subtab) {
    return `${path}/${subtab}${tab === "discovery" && subtab === "sources" && selection ? `/${encodeURIComponent(selection)}` : ""}`;
  }
  return path;
}

export function outputLocation(id: string): string {
  return `#outputs/${encodeURIComponent(id)}`;
}

export function readerLocation(targetType: ReaderTargetType, targetId: string): string {
  return `#reader/${targetType}/${encodeURIComponent(targetId)}`;
}
