import { useState } from "react";
import { ArrowRight, CheckCircle2 } from "lucide-react";
import { ChannelsSettings } from "../channels/ChannelsSettings";
import "./settings.css";

export function OnboardingChannels({
  onBack,
  onEnterWorkspace,
}: {
  onBack?: () => void;
  onEnterWorkspace: () => void;
}) {
  const [connectedCount, setConnectedCount] = useState(0);

  return (
    <div className="onb-channels">
      {connectedCount > 0 && (
        <div className="onb-model-connected" role="status">
          <CheckCircle2 size={18} aria-hidden="true" />
          <strong>
            已连接 {connectedCount} 个手机通道！可点击上方「发送测试消息」验证互通，或直接进入工作台。
          </strong>
        </div>
      )}

      <div className="workspace-app workspace-settings-page settings-content onb-channels-host">
        <ChannelsSettings compact onConfiguredCountChange={setConnectedCount} />
      </div>

      <div className="onb-actions onb-channels-actions">
        <span className="onb-muted">推荐优先选飞书、企业微信或钉钉（支持卡片与文件收发）；推送偏好稍后可在「设置 → 手机」微调。</span>
        <div className="onb-channels-btns">
          {onBack && (
            <button type="button" onClick={onBack}>
              上一步
            </button>
          )}
          <button
            type="button"
            className={connectedCount > 0 ? "onb-primary" : undefined}
            onClick={onEnterWorkspace}
          >
            {connectedCount > 0 ? "确认互通，进入工作台" : "暂不连接，进入工作台"}
            <ArrowRight size={16} aria-hidden="true" />
          </button>
        </div>
      </div>
    </div>
  );
}
