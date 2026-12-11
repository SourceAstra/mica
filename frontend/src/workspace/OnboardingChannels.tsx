import { useState } from "react";
import { ArrowRight, CheckCircle2, MessageSquare, Smartphone } from "lucide-react";
import { ChannelsSettings } from "../channels/ChannelsSettings";

export function OnboardingChannels({
  onEnterWorkspace,
}: {
  onEnterWorkspace: () => void;
}) {
  const [connectedCount, setConnectedCount] = useState(0);

  return (
    <div className="onb-channels">
      <div className="onb-channels-intro">
        <div className="onb-channels-uses">
          <article>
            <strong>定时收早报</strong>
            <p>每天把精选信号推到手机，通勤路上顺手标「高价值 / 过滤 / 入库」。</p>
          </article>
          <article>
            <strong>随手投喂回电脑</strong>
            <p>看到文章、论文或文档直接发给机器人，0 Token 进电脑收件箱（文件默认仅留本地）。</p>
          </article>
          <article>
            <strong>手机轻量交互</strong>
            <p>支持发「今日 / 体检」等零 Token 指令；若开启内置模型，还可直接提问或追问伴读报告。</p>
          </article>
        </div>

        <div className="onb-channels-compare">
          <article className="onb-channel-card is-recommended">
            <header>
              <Smartphone size={17} aria-hidden="true" />
              <strong>飞书</strong>
              <span className="onb-channel-badge">推荐 · 体验最完整</span>
            </header>
            <ul>
              <li>支持交互卡片一键操作，直接传文档 / PDF 附件回电脑收件箱</li>
              <li>支持把公开 PDF 发到手机，承接外部文章链接分享更顺滑</li>
              <li>需填入飞书自建应用的 App ID / App Secret（约 2 分钟）</li>
            </ul>
          </article>

          <article className="onb-channel-card">
            <header>
              <MessageSquare size={17} aria-hidden="true" />
              <strong>个人微信</strong>
              <span className="onb-channel-badge is-muted">扫码即用 · 轻量收早报</span>
            </header>
            <ul>
              <li>手机扫码即可绑定，免创建应用，适合每天在微信里收早报</li>
              <li>受微信限制，不支持直接转发公众号卡片（需复制链接粘贴发送）</li>
              <li>仅支持纯文本与编号指令，暂不支持传文件附件与交互按钮</li>
            </ul>
          </article>
        </div>
      </div>

      {connectedCount > 0 && (
        <div className="onb-model-connected" role="status">
          <CheckCircle2 size={18} aria-hidden="true" />
          <strong>已配置 {connectedCount} 个手机通道，随时可点击下方进入工作台。</strong>
        </div>
      )}

      <details className="onb-optional" open={connectedCount > 0 ? undefined : false}>
        <summary>{connectedCount > 0 ? "调整飞书 / 微信配置" : "现在配置飞书或微信（也可直接跳过）"}</summary>
        <div className="onb-optional-content">
          <ChannelsSettings onConfiguredCountChange={setConnectedCount} />
        </div>
      </details>

      <div className="onb-actions onb-channels-actions">
        <span className="onb-muted">随时可在左下角「设置 → 手机连接」中开启或修改。</span>
        <button type="button" className="onb-primary" onClick={onEnterWorkspace}>
          {connectedCount > 0 ? "完成并进入工作台" : "跳过，直接进入工作台"}
          <ArrowRight size={16} aria-hidden="true" />
        </button>
      </div>
    </div>
  );
}
