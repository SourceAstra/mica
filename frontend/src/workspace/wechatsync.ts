export type WechatsyncAccount = {
  type: string;
  title: string;
  displayName?: string;
};

export type WechatsyncAccountStatus = WechatsyncAccount & {
  status: "pending" | "uploading" | "done" | "failed";
  msg?: string;
  error?: string;
  editResp?: { draftLink?: string } | null;
};

type SyncerApi = {
  getAccounts: (cb: (res: unknown) => void) => void;
  addTask: (
    task: { post: { title: string; markdown: string; thumb?: string }; accounts: WechatsyncAccount[] },
    onUpdate: (task: { accounts?: WechatsyncAccountStatus[] }) => void,
    cb: (res: unknown) => void,
  ) => void;
};

declare global {
  interface Window {
    $syncer?: SyncerApi;
    $poster?: SyncerApi;
  }
}

const MAX_INLINE_BYTES = 50 * 1024 * 1024;
const COMPRESS_THRESHOLD_BYTES = 1.5 * 1024 * 1024;
const LOCAL_MD_IMG_RE = /!\[([^\]]*)\]\((\/api\/v1\/(?:outputs\/[^/]+\/figures\/[^)\s]+|figures\/shared\/[^/]+\/[^)\s]+))\)/g;
// api.ts 用模块级单例追踪同步任务且不发 SYNC_COMPLETE，前端强制串行防止串台。
let syncInFlight = false;

const getSyncer = () => (typeof window !== "undefined" ? window.$syncer || window.$poster : undefined);
export const isWechatsyncReady = () => typeof getSyncer()?.addTask === "function";

export function getSyncAccounts(timeoutMs = 60000): Promise<WechatsyncAccount[]> {
  const syncer = getSyncer();
  if (typeof syncer?.getAccounts !== "function") return Promise.reject(new Error("未检测到 Wechatsync 浏览器扩展"));
  return new Promise((resolve, reject) => {
    const timer = window.setTimeout(() => reject(new Error("获取平台账号超时，请检查扩展授权弹窗或刷新页面重试")), timeoutMs);
    syncer.getAccounts((res) => {
      window.clearTimeout(timer);
      if (Array.isArray(res)) resolve(res as WechatsyncAccount[]);
      else reject(new Error((res as { error?: string } | null)?.error || "扩展未授权本站或返回异常"));
    });
  });
}

function readAsDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(reader.error || new Error("读取图片失败"));
    reader.readAsDataURL(blob);
  });
}

async function blobToDataUri(blob: Blob, src: string): Promise<string> {
  const isSvg = blob.type.includes("svg") || /\.svg(?:[?#]|$)/i.test(src);
  if (!isSvg && (blob.size <= COMPRESS_THRESHOLD_BYTES || blob.type === "image/gif")) return readAsDataUrl(blob);
  const objUrl = URL.createObjectURL(blob);
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = () => reject(new Error("图片解码失败"));
      el.src = objUrl;
    });
    const natW = img.naturalWidth || 800;
    const natH = img.naturalHeight || 600;
    const scale = isSvg ? 2 : Math.min(1, 1920 / natW);
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(natW * scale));
    canvas.height = Math.max(1, Math.round(natH * scale));
    const ctx = canvas.getContext("2d");
    if (!ctx) return readAsDataUrl(blob);
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    return isSvg ? canvas.toDataURL("image/png") : canvas.toDataURL("image/jpeg", 0.85);
  } finally {
    URL.revokeObjectURL(objUrl);
  }
}

export async function inlineMarkdownLocalImages(markdown: string, coverUrl?: string | null) {
  const paths = new Set<string>();
  for (const m of markdown.matchAll(LOCAL_MD_IMG_RE)) paths.add(m[2]);
  if (coverUrl?.startsWith("/api/v1/")) paths.add(coverUrl);
  const dataUris = new Map<string, string>();
  const failedPaths: string[] = [];
  await Promise.all([...paths].map(async (path) => {
    try {
      const res = await fetch(path, { credentials: "same-origin" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      dataUris.set(path, await blobToDataUri(await res.blob(), path));
    } catch {
      failedPaths.push(path);
    }
  }));
  let totalBytes = 0;
  const nextMarkdown = markdown.replace(LOCAL_MD_IMG_RE, (full, alt, src) => {
    const uri = dataUris.get(src);
    if (!uri) return full;
    totalBytes += uri.length;
    return `![${alt}](${uri})`;
  });
  const thumb = coverUrl
    ? (dataUris.get(coverUrl) ?? (coverUrl.startsWith("/api/v1/") ? undefined : coverUrl))
    : undefined;
  if (coverUrl && dataUris.has(coverUrl)) totalBytes += thumb!.length;
  if (totalBytes > MAX_INLINE_BYTES) {
    throw new Error(`内联图片总体积超过 50 MiB（当前 ${(totalBytes / 1048576).toFixed(1)} MiB），请精简插图后重试`);
  }
  return { markdown: nextMarkdown, thumb, failedPaths };
}

export function runMultiPlatformSync(
  post: { title: string; markdown: string; thumb?: string },
  accounts: WechatsyncAccount[],
  onProgress: (statuses: WechatsyncAccountStatus[]) => void,
  timeoutMs = 180000,
): Promise<WechatsyncAccountStatus[]> {
  const syncer = getSyncer();
  if (typeof syncer?.addTask !== "function") return Promise.reject(new Error("未检测到 Wechatsync 浏览器扩展"));
  if (syncInFlight) return Promise.reject(new Error("已有同步任务正在执行，请等待当前任务完成"));
  syncInFlight = true;
  const targetIds = new Set(accounts.map((a) => a.type));
  let latest: WechatsyncAccountStatus[] = accounts.map((a) => ({ ...a, status: "pending" }));
  onProgress(latest);

  return new Promise((resolve, reject) => {
    let settled = false;
    const finish = (err?: Error) => {
      if (settled) return;
      settled = true;
      syncInFlight = false;
      window.clearTimeout(timer);
      if (err) reject(err);
      else resolve(latest);
    };
    const timer = window.setTimeout(() => {
      latest = latest.map((a) => (a.status === "done" || a.status === "failed" ? a : { ...a, status: "failed", error: "同步超时（180s）" }));
      onProgress(latest);
      finish();
    }, timeoutMs);

    try {
      syncer.addTask(
        { post, accounts },
        (task) => {
          if (!Array.isArray(task?.accounts)) return;
          const filtered = task.accounts.filter((a) => targetIds.has(a.type));
          if (!filtered.length) return;
          latest = filtered;
          onProgress(latest);
          if (targetIds.size === filtered.length && filtered.every((a) => a.status === "done" || a.status === "failed")) finish();
        },
        // addTask 正常路径不会触发此回调，仅用于捕获未授权等即时错误。
        (resp) => {
          const err = (resp as { error?: string } | null)?.error;
          if (err) finish(new Error(err));
        },
      );
    } catch (err) {
      finish(err instanceof Error ? err : new Error(String(err)));
    }
  });
}
