import { PanelRightClose, PanelRightOpen } from "lucide-react";
import { TechnicalReadingAction } from "./TechnicalReading";
import type { ReadingEvaluation } from "./types";
import "./pages.css";

export type DocumentSidePanel = "related" | "details";

export function DocumentReadingToolbar({
  targetType,
  targetId,
  panelId,
  panel,
  detailsLabel,
  hasRelated,
  collapsed,
  onPanelChange,
  onToggleSidebar,
  onSavedNote,
  onEvaluated,
}: {
  targetType: "item" | "knowledge_page";
  targetId: string;
  panelId: string;
  panel: DocumentSidePanel;
  detailsLabel: string;
  hasRelated: boolean;
  collapsed: boolean;
  onPanelChange: (panel: DocumentSidePanel) => void;
  onToggleSidebar: () => void;
  onSavedNote: () => void;
  onEvaluated: (evaluation: ReadingEvaluation) => void;
}) {
  const choosePanel = (next: DocumentSidePanel) => {
    onPanelChange(next);
    requestAnimationFrame(() => document.getElementById(panelId)?.scrollIntoView({ block: "nearest" }));
  };

  return (
    <div className="workspace-document-controls">
      <TechnicalReadingAction
        key={targetId}
        className="workspace-primary workspace-document-ai"
        targetType={targetType}
        targetId={targetId}
        onSavedNote={onSavedNote}
        onEvaluated={({ evaluation }) => {
          if (evaluation) onEvaluated(evaluation);
        }}
      />
      {!collapsed && (
        <div className="workspace-document-views" role="group" aria-label="资料辅助视图">
          {hasRelated && (
            <button type="button" className="workspace-btn" aria-controls={panelId}
              aria-pressed={panel === "related"} onClick={() => choosePanel("related")}>
              关联文章
            </button>
          )}
          <button type="button" className="workspace-btn" aria-controls={panelId}
            aria-pressed={panel === "details"} onClick={() => choosePanel("details")}>
            {detailsLabel}
          </button>
        </div>
      )}
      <button
        type="button"
        className="workspace-sidecollapse"
        aria-label={collapsed ? "展开辅助栏" : "收起辅助栏"}
        title={collapsed ? "展开辅助栏" : "收起辅助栏"}
        aria-controls={panelId}
        aria-expanded={!collapsed}
        onClick={onToggleSidebar}
      >
        {collapsed ? <PanelRightOpen size={16} aria-hidden="true" /> : <PanelRightClose size={16} aria-hidden="true" />}
      </button>
    </div>
  );
}
