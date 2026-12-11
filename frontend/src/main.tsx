import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import { WorkspaceApp } from "./workspace/App";
import { applyTextScalePct, loadTextScalePct } from "./workspace/textScale";

applyTextScalePct(loadTextScalePct());
import { WorkspaceEntry } from "./workspace/Onboarding";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <WorkspaceEntry>
      {(entry) => (
        <WorkspaceApp key={entry.configuration.revision_id} {...entry} />
      )}
    </WorkspaceEntry>
  </StrictMode>,
);
