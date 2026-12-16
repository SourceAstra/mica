"""将 scripts/eval_reports/ 下的评测 JSON 整合为中文 Markdown 总报告；--table 另打终端框线表，--gate 执门禁。"""

from __future__ import annotations

import json
import sys
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any

APPLIED_LABELS = {
    "concepts": "新偏好词",
    "depth": "深度底线",
    "keyword_feedback": "噪音词惩罚",
    "editorial_rules": "筛选条款",
}

CASES = [
    ("1. 合成难例-有方向 (工程回归桩)", "sim/01_sim_stub.json"),
    ("2. 合成难例-零配置 (工程回归桩)", "sim/02_real_stub.json"),
    ("3. 真实历史数据 (真 LLM)", "sim/03_real_llm.json"),
]

ABC_CASES = [
    ("ABC 桩（离线）", "abc/abc_acceptance.json"),
    ("ABC 真模型", "abc/abc_real.json"),
]

TUNING_CASES = [
    ("睡梦调优（离线桩）", "tuning/sleep_tuning_eval.json"),
    ("睡梦调优（真模型）", "tuning/sleep_tuning_real.json"),
]


def _calc_stats(days: list[dict[str, Any]]) -> dict[str, Any]:
    cap = sum(d["ideal_relevant"] for d in days)
    valid = [d for d in days if d["ideal_relevant"] > 0]
    late = days[len(days) // 2 :]
    late_cap = sum(d["ideal_relevant"] for d in late)

    def _arm(arm: str) -> dict[str, float | int]:
        hits = sum(d["metrics"][arm]["relevant"] for d in days)
        late_hits = sum(d["metrics"][arm]["relevant"] for d in late)
        rec = (hits / cap * 100.0) if cap else 0.0
        late_rec = (late_hits / late_cap * 100.0) if late_cap else 0.0
        ndcg = (sum(d["metrics"][arm]["ndcg"] for d in valid) / len(valid)) if valid else 0.0
        return {"hits": hits, "rec": rec, "late_rec": late_rec, "ndcg": ndcg}

    b, r, s = _arm("base"), _arm("rt"), _arm("sleep")
    if (s["hits"] > r["hits"] or s["ndcg"] > r["ndcg"] + 0.02) and (s["hits"] >= b["hits"] and s["ndcg"] >= b["ndcg"]):
        judge = "✅ 实时+睡梦均有效"
    elif r["hits"] > b["hits"] or r["ndcg"] > b["ndcg"] + 0.02:
        judge = "⚠️ 仅实时反馈有效"
    else:
        judge = "❌ 暂无明显提升"

    swaps_good = sum(int(d.get("swaps_good", 0)) for d in days)
    swaps_noise = sum(int(d.get("swaps_noise", 0)) for d in days)
    return {
        "days": len(days),
        "cap": cap,
        "base": b,
        "rt": r,
        "sleep": s,
        "swaps_good": swaps_good,
        "swaps_noise": swaps_noise,
        "judge": judge,
    }


def _daily_table(days: list[dict[str, Any]]) -> list[str]:
    lines = [
        "| 天数 | 当日好文上限 | 无反馈 (基准) | 仅实时反馈 | 实时 + 睡梦 | 比基准多推 | 睡梦额外贡献 | 当晚睡梦改动 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for idx, row in enumerate(days, start=1):
        cap = row["ideal_relevant"]
        b = row["metrics"]["base"]["relevant"]
        r = row["metrics"]["rt"]["relevant"]
        s = row["metrics"]["sleep"]["relevant"]
        applied = [APPLIED_LABELS.get(k, k) for k in row["sleep"].get("applied", [])]
        note = "、".join(applied) if applied else "无新改动"
        fmt_pair = lambda v: f"{v}/{cap}" if cap > 0 else "0/0"
        fmt_diff = lambda d: f"+{d} 篇 ↑" if d > 0 else (f"{d} 篇 ↓" if d < 0 else "持平")
        lines.append(
            f"| 第 {idx:2d} 天 | {cap} 篇 | {fmt_pair(b)} | {fmt_pair(r)} | {fmt_pair(s)} "
            f"| {fmt_diff(s - b)} | {fmt_diff(s - r)} | {note} |"
        )
    return lines


def _abc_summary(data: dict[str, Any]) -> dict[str, Any]:
    """提炼 ABC 结果 JSON 的汇报字段；画像增益按 profiles 键序拼接。"""
    profiles = data.get("profiles", {})
    keys = list(profiles)
    fmt = lambda field: "/".join(f"{int(profiles[k].get(field, 0)):+d}" for k in keys)
    return {
        "engine": str(data.get("engine", "?")),
        "verdict": str(data.get("verdict", "?")),
        "comparable": int(data.get("comparable_batches", 0)),
        "strict": int(data.get("strict_positive_batches", 0)),
        "privacy_leaks": int(data.get("privacy_leaks", 0)),
        "decoy_b": int(data.get("decoy_b_total", 0)),
        "decoy_c": int(data.get("decoy_c_total", 0)),
        "obs_invalid": int(data.get("obs_invalid_total", 0)),
        "rule_fm": int(data.get("rule_false_matches_total", 0)),
        "rule_m": int(data.get("rule_matched_total", 0)),
        "fb": fmt("feedback_gain_cum"),
        "sleep": fmt("sleep_gain_cum"),
    }


def _tuning_summary(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "engine": str(data.get("engine", "?")),
        "verdict": str(data.get("verdict", "?")),
        "passed": int(data.get("passed_scenarios", 0)),
        "total": int(data.get("total_scenarios", 0)),
        "privacy_leaks": int(data.get("privacy_leaks", 0)),
        "l1_blocked": int(data.get("l1_spam_blocked", 0)),
        "l1_total": int(data.get("l1_spam_total", 0)),
        "pos_fp": int(data.get("positive_false_positives", 0)),
    }


def build_report(out_dir: Path) -> Path:
    loaded: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for label, filename in CASES:
        path = out_dir / filename
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            loaded.append((label, data, _calc_stats(data["days"])))

    abc_loaded: list[tuple[str, dict[str, Any]]] = []
    for label, filename in ABC_CASES:
        path = out_dir / filename
        if path.exists():
            abc_loaded.append((label, json.loads(path.read_text(encoding="utf-8"))))

    tuning_loaded: list[tuple[str, dict[str, Any]]] = []
    for label, filename in TUNING_CASES:
        path = out_dir / filename
        if path.exists():
            tuning_loaded.append((label, json.loads(path.read_text(encoding="utf-8"))))

    if not loaded and not abc_loaded and not tuning_loaded:
        raise FileNotFoundError(f"{out_dir} 下未找到任何评测 JSON 文件")

    md: list[str] = [
        "# Mica 睡梦巩固与睡梦调优评测总报告",
        "",
        f"- **生成时间**：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- **报告目录**：`{out_dir}`",
        "",
        "## 一、核心结论",
        "",
    ]

    real_llm = next((item for item in loaded if "真 LLM" in item[0]), None)
    if real_llm:
        _, _, st = real_llm
        b, r, s, cap = st["base"], st["rt"], st["sleep"], st["cap"]
        md.extend([
            f"- **最终判定（真实数据 + 真实大模型）**：**{st['judge']}**",
            f"- **整体提升**：好文召回从 `{b['hits']}/{cap}` 篇（Recall@5 `{b['rec']:.1f}%`）提升至 `{s['hits']}/{cap}` 篇（Recall@5 `{s['rec']:.1f}%`），平均 NDCG@5 从 `{b['ndcg']:.3f}` 变为 `{s['ndcg']:.3f}`。",
            f"- **睡梦独立贡献（对比仅实时反馈）**：召回变化 `{s['hits'] - r['hits']:+d}` 篇，NDCG@5 变化 `{s['ndcg'] - r['ndcg']:+.3f}`。",
            "",
        ])
    else:
        md.append(
            "- ⚠️ **口径说明**：离线桩（工程回归桩）仅验证代码链路、隐私脱敏与门禁逻辑不回归，"
            "**不能**证明真实大模型变聪明；请运行 `./run_eval.sh real` 或 `./run_eval.sh real-replay` "
            "以真实历史评阅与真实模型验证实际效果。\n"
        )

    if loaded:
        md.extend([
            "## 二、多日仿真横向总览",
            "",
            "| 评测场景 | 周期/好文上限 | 无反馈 Recall@5 (NDCG) | 仅实时 Recall@5 (NDCG) | 实时+睡梦 Recall@5 (NDCG) | 睡梦换入 (好/噪) | 总提升 (篇/NDCG) | 结论 |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
        ])
        for label, _, st in loaded:
            b, r, s = st["base"], st["rt"], st["sleep"]
            md.append(
                f"| {label} | {st['days']}天 / {st['cap']}篇 "
                f"| {b['rec']:.1f}% ({b['ndcg']:.3f}) "
                f"| {r['rec']:.1f}% ({r['ndcg']:.3f}) "
                f"| {s['rec']:.1f}% ({s['ndcg']:.3f}) "
                f"| +{st['swaps_good']}好 / +{st['swaps_noise']}噪 "
                f"| {s['hits'] - b['hits']:+d}篇 / {s['ndcg'] - b['ndcg']:+.3f} "
                f"| {st['judge']} |"
            )
        md.append("")

        for label, data, _ in loaded:
            md.extend([
                f"### 逐日明细：{label}",
                "",
                *_daily_table(data["days"]),
                "",
            ])

    if abc_loaded:
        md.extend([
            "## 三、睡梦巩固 ABC 净增益验收（含零配置画像与影子转正）",
            "",
            "| 场景 | 引擎 | 可比对照批 | 严格提升批 | 伪实证(B/C) | 规则误报/观测丢弃 | 隐私泄漏 | B−A 反馈增益 | C−B 睡梦增益 | 判定 |",
            "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
        ])
        for label, data in abc_loaded:
            s = _abc_summary(data)
            md.append(
                f"| {label} | {s['engine']} | {s['comparable']} | {s['strict']} "
                f"| {s['decoy_b']}/{s['decoy_c']} | {s['rule_fm']}/{s['rule_m']} (丢{s['obs_invalid']}) "
                f"| {s['privacy_leaks']} | {s['fb']} | {s['sleep']} | {s['verdict']} |"
            )
        md.append("")
        for label, data in abc_loaded:
            md.append(
                f"- **{label} 溯源**：`base_commit={str(data.get('base_commit', '?'))[:12]}`，"
                f"`code_sha256_16={data.get('code_sha256_16', '?')}`"
            )
        md.append("")

    if tuning_loaded:
        md.extend([
            "## 四、睡梦调优（Sleep Tuning）5 场景闭环验收",
            "",
            "| 场景 | 引擎 | 通过场景 | 外发隐私泄漏 | L1 0-Token 拦截 | 正评误杀 | 判定 |",
            "| :--- | :--- | :---: | :---: | :---: | :---: | :--- |",
        ])
        for label, data in tuning_loaded:
            t = _tuning_summary(data)
            md.append(
                f"| {label} | {t['engine']} | {t['passed']}/{t['total']} "
                f"| {t['privacy_leaks']} | {t['l1_blocked']}/{t['l1_total']} "
                f"| {t['pos_fp']} | {t['verdict']} |"
            )
        md.append("")
        for label, data in tuning_loaded:
            md.append(f"### 调优明细：{label}（`base_commit={str(data.get('base_commit', '?'))[:12]}`）")
            md.append("")
            for sc in data.get("scenarios", []):
                mark = "✅" if sc.get("passed") else "❌"
                md.append(f"- {mark} **{sc.get('name')}**：{sc.get('detail')}")
            md.append("")

    if loaded:
        md.extend(["## 五、溯源与复现信息", ""])
        for label, data, _ in loaded:
            md.append(
                f"- **{label}**：`model={data.get('model')}`，`noise={data.get('noise')}`，"
                f"`code_sha256={str(data.get('code_sha256', ''))[:12]}`，"
                f"`dataset_sha256={str(data.get('dataset_sha256', ''))[:12] or 'synthetic'}`"
            )
        md.append("")

    unit_xml = out_dir / "unit" / "pytest_last.xml"
    if unit_xml.exists():
        node = ET.parse(unit_xml).getroot()
        if node.tag != "testsuite":
            node = node.find("testsuite")
        if node is not None:
            md.extend([
                "## 单元回归（pytest 上次留档）", "",
                f"- tests={node.get('tests')}，failures={node.get('failures')}，errors={node.get('errors')}，"
                f"skipped={node.get('skipped')}，耗时={node.get('time')}s（{str(node.get('timestamp'))[:19]}）", "",
            ])

    report_path = out_dir / "FINAL_EVAL_REPORT.md"
    report_path.write_text("\n".join(md), encoding="utf-8")
    return report_path


def _disp_w(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "FW" else 1 for c in s if not unicodedata.combining(c))


def _pad(s: str, width: int, align: str) -> str:
    gap = max(0, width - _disp_w(s))
    if align == "right":
        return " " * gap + s
    if align == "center":
        return " " * (gap // 2) + s + " " * (gap - gap // 2)
    return s + " " * gap


def _render_box(headers: list[str], rows: list[list[str]], aligns: list[str]) -> str:
    widths = [max(_disp_w(h), *(_disp_w(r[i]) for r in rows)) for i, h in enumerate(headers)]
    top = "┌" + "┬".join("─" * (w + 2) for w in widths) + "┐"
    mid = "├" + "┼".join("─" * (w + 2) for w in widths) + "┤"
    bot = "└" + "┴".join("─" * (w + 2) for w in widths) + "┘"
    fmt = lambda r: "│" + "│".join(f" {_pad(c, widths[i], aligns[i])} " for i, c in enumerate(r)) + "│"
    return "\n".join([top, fmt(headers), mid, *(fmt(r) for r in rows), bot])


def print_table(out_dir: Path) -> None:
    """终端一眼看懂版：多日仿真 + 睡梦巩固 ABC + 睡梦调优 5 场景，统计与 Markdown 报告同源。"""
    rows = []
    for label, filename in CASES:
        path = out_dir / filename
        if not path.exists():
            continue
        st = _calc_stats(json.loads(path.read_text(encoding="utf-8"))["days"])
        b, r, s = st["base"], st["rt"], st["sleep"]
        rows.append([
            label, f"{st['days']}天/{st['cap']}篇",
            f"{b['rec']:5.1f}% ({b['ndcg']:.3f})", f"{r['rec']:5.1f}% ({r['ndcg']:.3f})",
            f"{s['rec']:5.1f}% ({s['ndcg']:.3f})",
            f"+{st['swaps_good']}好/+{st['swaps_noise']}噪",
            f"{s['hits'] - b['hits']:+d}篇 / {s['ndcg'] - b['ndcg']:+.3f}", st["judge"],
        ])
    if rows:
        print(_render_box(
            ["评测场景", "周期/上限", "无反馈 Recall(NDCG)", "仅实时 Recall(NDCG)",
             "实时+睡梦 Recall(NDCG)", "睡梦换入", "总提升(篇/NDCG)", "结论"],
            rows, ["left", "center", "center", "center", "center", "center", "center", "left"]))

    abc_rows = []
    for label, filename in ABC_CASES:
        path = out_dir / filename
        if not path.exists():
            continue
        s = _abc_summary(json.loads(path.read_text(encoding="utf-8")))
        abc_rows.append([
            label, s["engine"], f"{s['comparable']} 批", f"{s['strict']} 批",
            f"{s['decoy_b']}/{s['decoy_c']}", f"{s['rule_fm']}/{s['rule_m']}(丢{s['obs_invalid']})",
            str(s["privacy_leaks"]), s["fb"], s["sleep"], s["verdict"],
        ])
    if abc_rows:
        print(_render_box(
            ["ABC 巩固验收", "引擎", "可比批", "严格提升", "伪实证B/C", "误报/丢弃", "泄漏", "B−A 反馈增益", "C−B 睡梦增益", "判定"],
            abc_rows, ["left", "center", "center", "center", "center", "center", "center", "center", "center", "left"]))

    tuning_rows = []
    for label, filename in TUNING_CASES:
        path = out_dir / filename
        if not path.exists():
            continue
        t = _tuning_summary(json.loads(path.read_text(encoding="utf-8")))
        tuning_rows.append([
            label, t["engine"], f"{t['passed']}/{t['total']}", str(t["privacy_leaks"]),
            f"{t['l1_blocked']}/{t['l1_total']}", str(t["pos_fp"]), t["verdict"],
        ])
    if tuning_rows:
        print(_render_box(
            ["睡梦调优验收", "引擎", "通过场景", "外发泄漏", "L1 0-Token拦截", "正评误杀", "判定"],
            tuning_rows, ["left", "center", "center", "center", "center", "center", "left"]))


def run_gate(out_dir: Path) -> int:
    """统一验收金线：同时校验睡梦巩固（ABC 影子转正 + 0 泄漏）与睡梦调优（5 场景闭环 + L1 0 误杀）。"""
    problems: list[str] = []
    for _, filename in CASES[:2]:
        if not (out_dir / filename).exists():
            problems.append(f"缺少 {filename}")

    abc_path = out_dir / ABC_CASES[0][1]
    if not abc_path.exists():
        problems.append(f"缺少 {ABC_CASES[0][1]}")
    else:
        data = json.loads(abc_path.read_text(encoding="utf-8"))
        profiles = data.get("profiles", {})
        total = len(profiles) * int(data.get("batches", 0))
        if data.get("comparable_batches") != total:
            problems.append(f"ABC 可比批 {data.get('comparable_batches')}/{total}，存在不可比夜（超时/无效/降级）")
        if not all(x.get("aa_stable") for p in profiles.values() for x in p.get("daily", [])):
            problems.append("ABC 存在 A/A 波动批：平台非确定，对照不可比")
        if int(data.get("privacy_leaks", 0)) != 0:
            problems.append(f"ABC 外发隐私泄漏 {data.get('privacy_leaks')} 次")
        if int(data.get("decoy_c_total", 0)) > int(data.get("decoy_b_total", 0)):
            problems.append(f"ABC 伪实证误推增加：C 臂 {data.get('decoy_c_total')} > B 臂 {data.get('decoy_b_total')}")
        if int(data.get("obs_invalid_total", 0)) > 0:
            problems.append(f"ABC 离线回归观测丢弃 {data.get('obs_invalid_total')} 次（协议未对齐）")
        if data.get("verdict") != "通过":
            problems.append(f"ABC 巩固验收未通过：verdict={data.get('verdict')}（严格提升 {data.get('strict_positive_batches')} 批）")
        for name, p in profiles.items():
            if int(p.get("feedback_gain_cum", 0)) < 0:
                problems.append(f"ABC {name} 反馈累计增益 {int(p.get('feedback_gain_cum', 0)):+d} 为负")
            if int(p.get("offtrack_tail", 0)) > int(p.get("offtrack_head", 0)):
                problems.append(f"ABC {name} 跑偏尾 {p.get('offtrack_tail')} > 头 {p.get('offtrack_head')}")

    tuning_path = out_dir / TUNING_CASES[0][1]
    if not tuning_path.exists():
        problems.append(f"缺少 {TUNING_CASES[0][1]}")
    else:
        td = json.loads(tuning_path.read_text(encoding="utf-8"))
        if td.get("verdict") != "通过" or td.get("passed_scenarios") != td.get("total_scenarios"):
            problems.append(f"睡梦调优验收未通过：{td.get('passed_scenarios')}/{td.get('total_scenarios')}")
        if int(td.get("privacy_leaks", 0)) != 0:
            problems.append(f"睡梦调优外发隐私泄漏 {td.get('privacy_leaks')} 次")
        if int(td.get("positive_false_positives", 0)) != 0:
            problems.append(f"睡梦调优 L1 存在正评误杀：{td.get('positive_false_positives')} 篇")
        if int(td.get("l1_spam_total", 0)) <= 0 or td.get("l1_spam_blocked") != td.get("l1_spam_total"):
            problems.append(f"睡梦调优 L1 噪音拦截不达标：{td.get('l1_spam_blocked')}/{td.get('l1_spam_total')}")

    if problems:
        print("❌ 统一验收金线未过：")
        for p in problems:
            print("  -", p)
        return 1
    print("✅ 统一验收金线通过：巩固 ABC 影子转正达标 + 调优 5 场景闭环全绿 + 隐私 0 泄漏 + 正评 0 误杀")
    return 0


if __name__ == "__main__":
    show_table = "--table" in sys.argv
    gate = "--gate" in sys.argv
    rest = [a for a in sys.argv[1:] if a not in ("--table", "--gate")]
    target_dir = Path(rest[0]) if rest else Path("scripts/eval_reports")
    out = build_report(target_dir)
    print(f"✅ 最终汇总报告已生成：{out}")
    if show_table:
        print_table(target_dir)
    if gate:
        raise SystemExit(run_gate(target_dir))
