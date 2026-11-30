import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { api, message } from "./api";
import { modelChoiceLabel } from "./modelPool";
import type { ModelPoolResponse, OutputLanguageSettingsRecord } from "./types";

export function OutputLanguageSettings({ onChanged, openModels }: {
  onChanged: () => void;
  openModels: () => void;
}) {
  const [saved, setSaved] = useState<OutputLanguageSettingsRecord | null>(null);
  const [language, setLanguage] = useState("");
  const [modelUid, setModelUid] = useState("");
  const [models, setModels] = useState<ModelPoolResponse["models"]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [reload, setReload] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setError("");
    void Promise.all([
      api<OutputLanguageSettingsRecord>("/settings/output-language", { signal: controller.signal }),
      api<ModelPoolResponse>("/models/pool", { signal: controller.signal }),
    ]).then(([config, pool]) => {
      if (controller.signal.aborted) return;
      setSaved(config);
      setLanguage(config.value.language);
      setModelUid(config.value.private_model_uid);
      setModels(pool.models.filter((model) => model.enabled && model.is_private_boundary));
    }).catch((e) => { if (!controller.signal.aborted) setError(message(e)); });
    return () => controller.abort();
  }, [reload]);

  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (!saved || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const next = await api<OutputLanguageSettingsRecord>("/settings/output-language", {
        method: "PUT",
        body: JSON.stringify({ language, private_model_uid: language === "source" ? "" : modelUid, revision_id: saved.revision_id }),
      });
      setSaved(next);
      setModelUid(next.value.private_model_uid);
      setNotice("输出语言已保存。");
      onChanged();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  if (!saved) {
    return error ? <p className="workspace-error" role="alert">{error} <button type="button" onClick={() => setReload((value) => value + 1)}>重试</button></p>
      : <p role="status">正在读取输出语言…</p>;
  }

  const dirty = saved.value.language !== language || saved.value.private_model_uid !== modelUid;
  return (
    <form className="settings-panel settings-language workspace-form" onSubmit={save}>
      <h2>生成内容的语言</h2>
      <p className="workspace-note">应用于新生成的标题、摘要、选题、问答与创作台内容。引文与资料正文保留其原有语言。</p>
      <div className="workspace-two">
        <label>输出语言
          <select value={language} onChange={(e) => setLanguage(e.target.value)}>
            {saved.options.map((option) => <option key={option.id} value={option.id}>{option.label}</option>)}
          </select>
        </label>
        {language !== "source" && <label>本地资料生成模型
          <select value={modelUid} onChange={(e) => setModelUid(e.target.value)}>
            <option value="">沿用原文提要</option>
            {modelUid && !models.some((model) => model.uid === modelUid) && <option value={modelUid} disabled>原配置模型不可用</option>}
            {models.map((model) => <option key={model.uid} value={model.uid}>{modelChoiceLabel(model, models)}</option>)}
          </select>
        </label>}
      </div>
      {language !== "source" && (
        <p className="workspace-note">
          原始资料可在详情中逐份生成。模型列表显示已启用的私有边界模型。公开线索进入「已整理」前会按所选语言处理标题和摘要。
        </p>
      )}
      {error && <p className="workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}
      <div className="workspace-actions">
        <button className="workspace-primary" disabled={busy || !dirty}>{busy ? "保存中…" : "保存输出语言"}</button>
        <button type="button" className="workspace-btn" onClick={openModels}>管理模型</button>
      </div>
    </form>
  );
}
