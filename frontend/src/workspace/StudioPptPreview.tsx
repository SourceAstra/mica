import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ArrowUpRight, Download, Presentation } from "lucide-react";
import { Modal } from "./ui";

export type PresentationDeck = {
  name: string;
  format: "ppt" | "pptx" | "pdf";
  download_url: string;
  preview_url: string | null;
};

export type PptEngine = "notebooklm" | "native";
export const CUSTOM_PPT_SKILL = "custom";

export type PptSkillMeta = {
  slot: string;
  name: string;
  title: string;
  description: string;
  version?: string;
  source?: string;
  engines?: string[];
  has_template?: boolean;
};

export function sortPptSkills(skills: PptSkillMeta[]): PptSkillMeta[] {
  return [...skills].sort((a, b) => {
    if (a.name === "default_deck") return -1;
    if (b.name === "default_deck") return 1;
    return a.name.localeCompare(b.name);
  });
}

export function filterPptSkillsByEngine(skills: PptSkillMeta[], engine: PptEngine): PptSkillMeta[] {
  return skills.filter((s) => (s.engines && s.engines.length > 0 ? s.engines : ["notebooklm"]).includes(engine));
}

export type PresentationStatus = {
  decks: PresentationDeck[];
  generation_enabled: boolean;
  stale?: boolean;
  skill_name?: string;
  default_skill_name?: string;
  engine?: PptEngine;
  default_engine?: PptEngine;
};

// 内嵌在创作台画布的「演讲 PPT」页签里，与智库读 PDF 原件同一做法：iframe 直接加载预览 PDF。
export function StudioPptPreview({
  decks,
  stale = false,
  busy = false,
  canRegenerate = false,
  skills,
  activeSkillName,
  activeEngine,
  customPrompt,
  onCustomPromptChange,
  onRegenerate,
}: {
  decks: PresentationDeck[];
  stale?: boolean;
  busy?: boolean;
  canRegenerate?: boolean;
  skills?: PptSkillMeta[];
  activeSkillName?: string;
  activeEngine?: PptEngine;
  customPrompt?: string;
  onCustomPromptChange?: (value: string) => void;
  onRegenerate?: (skillName?: string, engine?: PptEngine, customPrompt?: string) => void;
}) {
  const [selected, setSelected] = useState("");
  const [selectedEngine, setSelectedEngine] = useState<PptEngine>(activeEngine || "notebooklm");
  const [selectedSkill, setSelectedSkill] = useState(
    activeSkillName || skills?.[0]?.name || "default_deck",
  );
  const [localPrompt, setLocalPrompt] = useState("");
  const [checked, setChecked] = useState<{ url: string; ready: boolean } | null>(null);
  const deck = decks.find((candidate) => candidate.name === selected) ?? decks[0];
  const previewUrl = deck?.preview_url;

  const filteredSkills = skills ? filterPptSkillsByEngine(skills, selectedEngine) : [];
  const effectivePrompt = customPrompt !== undefined ? customPrompt : localPrompt;
  const setEffectivePrompt = onCustomPromptChange ?? setLocalPrompt;

  useEffect(() => {
    if (activeEngine) setSelectedEngine(activeEngine);
  }, [activeEngine]);

  useEffect(() => {
    if (activeSkillName) setSelectedSkill(activeSkillName);
  }, [activeSkillName]);

  useEffect(() => {
    if (
      selectedSkill !== CUSTOM_PPT_SKILL &&
      filteredSkills.length > 0 &&
      !filteredSkills.some((s) => s.name === selectedSkill)
    ) {
      setSelectedSkill(filteredSkills[0].name);
    }
  }, [filteredSkills, selectedSkill]);

  useEffect(() => {
    if (!previewUrl) return;
    const controller = new AbortController();
    void fetch(previewUrl, { method: "HEAD", signal: controller.signal })
      .then((response) => {
        if (!controller.signal.aborted) {
          setChecked({ url: previewUrl, ready: response.ok });
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setChecked({ url: previewUrl, ready: false });
      });
    return () => controller.abort();
  }, [previewUrl]);

  if (!deck) return null;
  const ready = Boolean(previewUrl && checked?.url === previewUrl && checked.ready);
  const loading = Boolean(previewUrl && checked?.url !== previewUrl);
  const skillChanged = Boolean(activeSkillName && selectedSkill && selectedSkill !== activeSkillName);
  const engineChanged = Boolean(activeEngine && selectedEngine !== activeEngine);
  const configChanged = skillChanged || engineChanged;
  return (
    <section className="studio-ppt" aria-label="演讲 PPT">
      <div className="studio-ppt-toolbar">
        {decks.length > 1 ? (
          <select aria-label="选择演示文件" value={deck.name} onChange={(event) => setSelected(event.target.value)}>
            {decks.map((file) => <option key={file.name} value={file.name}>{file.name}</option>)}
          </select>
        ) : (
          <strong className="studio-ppt-name">{deck.name}</strong>
        )}
        <div className="studio-ppt-actions">
          {canRegenerate && (
            <select
              className="studio-ppt-engine-select"
              aria-label="选择 PPT 生成引擎"
              value={selectedEngine}
              disabled={busy}
              onChange={(event) => {
                const nextEngine = event.target.value as PptEngine;
                setSelectedEngine(nextEngine);
                if (skills && selectedSkill !== CUSTOM_PPT_SKILL) {
                  const nextList = filterPptSkillsByEngine(skills, nextEngine);
                  if (nextList.length > 0 && !nextList.some((s) => s.name === selectedSkill)) {
                    setSelectedSkill(nextList[0].name);
                  }
                }
              }}
            >
              <option value="notebooklm">NotebookLM</option>
              <option value="native">内置原生 PPTX</option>
            </select>
          )}
          {canRegenerate && (
            <select
              className="studio-ppt-skill-select"
              aria-label="选择 PPT 视觉风格"
              title={
                selectedSkill === CUSTOM_PPT_SKILL
                  ? "使用手动编写的自定义提示词"
                  : filteredSkills.find((s) => s.name === selectedSkill)?.description || "选择 PPT 视觉风格"
              }
              value={selectedSkill}
              disabled={busy}
              onChange={(event) => setSelectedSkill(event.target.value)}
            >
              {filteredSkills.map((s) => (
                <option key={s.name} value={s.name}>{s.title}</option>
              ))}
              <option value={CUSTOM_PPT_SKILL}>自定义提示词（手动编写）</option>
            </select>
          )}
          {canRegenerate && onRegenerate && (
            <button
              type="button"
              className={stale || configChanged ? "workspace-primary" : "workspace-btn"}
              disabled={busy}
              onClick={() =>
                onRegenerate(
                  selectedSkill || undefined,
                  selectedEngine,
                  selectedSkill === CUSTOM_PPT_SKILL ? effectivePrompt : undefined,
                )
              }
            >
              {busy
                ? "正在生成…"
                : configChanged
                  ? "按所选配置生成"
                  : stale
                    ? "内容/配置已更新 · 重新生成"
                    : "重新生成"}
            </button>
          )}
          {ready && (
            <a className="workspace-btn" href={previewUrl ?? undefined} target="_blank" rel="noreferrer">
              <ArrowUpRight size={14} aria-hidden="true" /> 新窗口查看
            </a>
          )}
          <a className="workspace-btn" href={deck.download_url} download={deck.name}>
            <Download size={14} aria-hidden="true" /> 下载 {deck.format.toUpperCase()}
          </a>
        </div>
      </div>
      {canRegenerate && selectedSkill === CUSTOM_PPT_SKILL && (
        <div className="studio-ppt-custom-prompt">
          <textarea
            rows={2}
            value={effectivePrompt}
            disabled={busy}
            onChange={(event) => setEffectivePrompt(event.target.value)}
            placeholder="输入本次生成演讲 PPT 的自定义提示词（留空则沿用「设置 → 创作台」中的自定义提示词）"
          />
        </div>
      )}
      {ready ? (
        <iframe className="studio-ppt-frame" title={deck.name} src={previewUrl ?? undefined} />
      ) : (
        <div className="studio-ppt-preview-state" role="status">
          {loading ? "正在准备预览…" : "当前无法内嵌预览，可下载原件打开。"}
        </div>
      )}
    </section>
  );
}

export function PptGenerateModal({
  skills,
  initialEngine,
  initialSkill,
  initialCustomPrompt,
  isRegenerate = false,
  dirty = false,
  onClose,
  onConfirm,
}: {
  skills: PptSkillMeta[];
  initialEngine: PptEngine;
  initialSkill: string;
  initialCustomPrompt: string;
  isRegenerate?: boolean;
  dirty?: boolean;
  onClose: () => void;
  onConfirm: (engine: PptEngine, skillName: string, customPrompt: string) => void;
}) {
  const [engine, setEngine] = useState<PptEngine>(initialEngine);
  const [skill, setSkill] = useState<string>(initialSkill);
  const [customPrompt, setCustomPrompt] = useState<string>(initialCustomPrompt);

  const engineSkills = filterPptSkillsByEngine(skills, engine);
  const isCustom = skill === CUSTOM_PPT_SKILL;
  const selectedMeta = isCustom
    ? null
    : (engineSkills.find((s) => s.name === skill) ?? engineSkills[0]);
  const activeSkillVal = isCustom
    ? CUSTOM_PPT_SKILL
    : (selectedMeta?.name || skill || "default_deck");

  const handleEngineChange = (nextEngine: PptEngine) => {
    setEngine(nextEngine);
    if (skill !== CUSTOM_PPT_SKILL) {
      const nextList = filterPptSkillsByEngine(skills, nextEngine);
      if (nextList.length > 0 && !nextList.some((s) => s.name === skill)) {
        setSkill(nextList[0].name);
      }
    }
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (dirty) return;
    onConfirm(engine, activeSkillVal, customPrompt);
  };

  return (
    <Modal title={isRegenerate ? "重新生成演讲 PPT" : "生成演讲 PPT"} close={onClose}>
      <form className="workspace-form" onSubmit={submit}>
        <div className="workspace-two">
          <label>
            PPT 引擎
            <select value={engine} onChange={(e) => handleEngineChange(e.target.value as PptEngine)}>
              <option value="notebooklm">NotebookLM（视觉信息图版）</option>
              <option value="native">内置大模型（原生可编辑 PPTX）</option>
            </select>
          </label>
          <label>
            PPT 风格
            <select value={activeSkillVal} onChange={(e) => setSkill(e.target.value)}>
              {engineSkills.length > 0 ? (
                engineSkills.map((s) => (
                  <option key={s.name} value={s.name}>{s.title}</option>
                ))
              ) : (
                <option value="default_deck">默认演讲 PPT 提示词</option>
              )}
              <option value={CUSTOM_PPT_SKILL}>自定义提示词（手动编写）</option>
            </select>
          </label>
        </div>
        <p className="workspace-note" style={{ margin: 0 }}>
          {isCustom
            ? "独立自定义模式：完全按下方输入的提示词生成（不套用预设风格模板）。"
            : (selectedMeta?.description || "按所选风格模板自动提炼结构与视觉排版。")}
        </p>
        {isCustom && (
          <label>
            自定义提示词
            <textarea
              rows={3}
              value={customPrompt}
              onChange={(e) => setCustomPrompt(e.target.value)}
              placeholder="输入本次生成演讲 PPT 的自定义提示词（留空则沿用「设置 → 创作台」中的自定义提示词）"
            />
          </label>
        )}
        {dirty && (
          <p className="workspace-error" role="alert" style={{ margin: 0 }}>
            当前正文有未保存修改，请先保存正文后再生成演讲 PPT。
          </p>
        )}
        <div className="workspace-actions">
          <button type="button" className="workspace-btn" onClick={onClose}>取消</button>
          <button type="submit" className="workspace-primary" disabled={dirty}>
            <Presentation size={14} aria-hidden="true" /> {isRegenerate ? "重新生成 PPT" : "开始生成 PPT"}
          </button>
        </div>
      </form>
    </Modal>
  );
}
