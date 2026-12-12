import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowRight } from "lucide-react";
import crystalUrl from "../assets/mica-welcome-crystal.webp";
import { MicaLogoMark } from "./ui";

const EXIT_MS = 280;

export type WelcomeMode = "setup" | "upgrade" | "preview";

const WELCOME_COPY: Record<WelcomeMode, { cta: string; eta: string; skip: string }> = {
  setup: {
    cta: "开始初始化",
    eta: "约 2 分钟完成 · 全程本机运行，随时可改",
    skip: "直接配置",
  },
  upgrade: {
    cta: "进入工作台",
    eta: "已有配置已保留 · 欢迎回到升级后的脉格",
    skip: "跳过",
  },
  preview: {
    cta: "返回工作台",
    eta: "随时可在「设置 → 关于」重温此页面",
    skip: "关闭",
  },
};

export function OnboardingWelcome({
  onStart,
  mode = "setup",
}: {
  onStart: () => void;
  mode?: WelcomeMode;
}) {
  const copy = WELCOME_COPY[mode];
  const [leaving, setLeaving] = useState(false);
  const doneRef = useRef(false);
  const timerRef = useRef<number | null>(null);

  const handleStart = useCallback(() => {
    if (doneRef.current) return;
    doneRef.current = true;
    const reduced =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (reduced) {
      onStart();
      return;
    }
    setLeaving(true);
    timerRef.current = window.setTimeout(onStart, EXIT_MS);
  }, [onStart]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (event.key === "Escape") {
        event.preventDefault();
        handleStart();
        return;
      }
      if (event.key === "Enter") {
        const target = event.target instanceof HTMLElement ? event.target : null;
        if (target?.closest("a[href]")) return;
        event.preventDefault();
        handleStart();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    };
  }, [handleStart]);

  return (
    <div
      className={`onb-welcome${leaving ? " is-leaving" : ""}`}
      role="region"
      aria-label="欢迎使用脉格 Mica"
    >
      <header className="onb-welcome-bar">
        <a className="onb-welcome-brand" href="/" aria-label="Mica 首页">
          <MicaLogoMark size={24} />
          <span>mica</span>
        </a>
        <div className="onb-welcome-bar-tools">
          <a className="onb-welcome-guide" href="/#help">
            使用指南
          </a>
          <button type="button" className="onb-welcome-skip" onClick={handleStart}>
            {copy.skip}
          </button>
        </div>
      </header>

      <main className="onb-welcome-stage">
        <div className="onb-welcome-copy">
          <div className="onb-welcome-eyebrow onb-welcome-anim" style={{ "--d": "60ms" } as React.CSSProperties}>
            <span className="onb-welcome-dot" aria-hidden="true" />
            MICA · OPEN SOURCE
          </div>

          <h1 className="onb-welcome-title onb-welcome-anim" style={{ "--d": "140ms" } as React.CSSProperties}>
            脉格 <span>(Mica)</span>
          </h1>

          <p className="onb-welcome-sub onb-welcome-anim" style={{ "--d": "200ms" } as React.CSSProperties}>
            装在你电脑上的个人 AI 智库
          </p>

          <p className="onb-welcome-mission onb-welcome-anim" style={{ "--d": "260ms" } as React.CSSProperties}>
            让知识主动到来，让知识创造价值。
          </p>

          <div className="onb-welcome-loop onb-welcome-anim" style={{ "--d": "330ms" } as React.CSSProperties}>
            <span>阅读即反馈</span>
            <i aria-hidden="true" />
            <span>睡梦有增益</span>
            <i aria-hidden="true" />
            <span>越用越好用</span>
          </div>

          <div className="onb-welcome-cta onb-welcome-anim" style={{ "--d": "400ms" } as React.CSSProperties}>
            <button type="button" className="onb-welcome-start" onClick={handleStart} autoFocus>
              {copy.cta}
              <ArrowRight size={17} aria-hidden="true" />
            </button>
            <span className="onb-welcome-eta">{copy.eta}</span>
          </div>

          <ul className="onb-welcome-trust onb-welcome-anim" style={{ "--d": "480ms" } as React.CSSProperties} aria-label="核心特性">
            <li>0 Docker</li>
            <li>单机 SQLite</li>
            <li>私有文档不出本机</li>
            <li>日均 &lt; ¥0.05</li>
          </ul>
        </div>

        <div className="onb-welcome-visual" aria-hidden="true">
          <div className="onb-welcome-glow" />
          <div className="onb-welcome-crystal-wrap">
            <img
              className="onb-welcome-crystal"
              src={crystalUrl}
              alt=""
              width={568}
              height={540}
              decoding="async"
            />
            <svg className="onb-welcome-orbit" viewBox="0 0 600 540" fill="none">
              <path
                className="onb-welcome-arc onb-welcome-arc-green"
                d="M72 340 C 190 250, 310 400, 448 255 C 510 190, 560 175, 592 155"
                stroke="url(#micaArcGreen)"
                strokeWidth="1.4"
                strokeLinecap="round"
              />
              <path
                className="onb-welcome-arc onb-welcome-arc-gold"
                d="M115 268 C 235 205, 315 390, 468 338 C 525 318, 565 260, 596 220"
                stroke="url(#micaArcGold)"
                strokeWidth="1.2"
                strokeLinecap="round"
              />
              <defs>
                <linearGradient id="micaArcGreen" x1="72" y1="340" x2="592" y2="155" gradientUnits="userSpaceOnUse">
                  <stop offset="0%" stopColor="#6ee7b7" stopOpacity="0" />
                  <stop offset="50%" stopColor="#6ee7b7" stopOpacity="0.65" />
                  <stop offset="100%" stopColor="#6ee7b7" stopOpacity="0" />
                </linearGradient>
                <linearGradient id="micaArcGold" x1="115" y1="268" x2="596" y2="220" gradientUnits="userSpaceOnUse">
                  <stop offset="0%" stopColor="#f6d899" stopOpacity="0" />
                  <stop offset="50%" stopColor="#f6d899" stopOpacity="0.58" />
                  <stop offset="100%" stopColor="#f6d899" stopOpacity="0" />
                </linearGradient>
              </defs>
            </svg>
          </div>
        </div>
      </main>
    </div>
  );
}
