"""六批固定公开样本 L1 聚合门禁（冻结数据离线回放，原 docs 验收包门禁的仓库化）。"""
from tests._l1_fixed_panel import DATA, l1_feedback_results


_BASELINE_SELECTED = {
    "https://www.usenix.org/conference/nsdi24/presentation/zhang-yiran",
    "https://www.usenix.org/conference/nsdi25/presentation/prasopoulos",
    "https://www.usenix.org/conference/nsdi24/presentation/addanki-credence",
    "https://www.usenix.org/conference/nsdi25/presentation/ji",
    "https://www.usenix.org/conference/nsdi24/presentation/atre",
    "https://www.usenix.org/conference/nsdi24/presentation/agarwal-saksham",
    "https://www.usenix.org/conference/nsdi25/presentation/zhao-chenxingyu",
    "https://www.usenix.org/conference/nsdi25/presentation/chen-zhikang",
    "https://www.usenix.org/conference/nsdi24/presentation/dhamija",
    "https://www.usenix.org/conference/nsdi25/presentation/liu-kexin",
    "https://www.usenix.org/conference/nsdi24/presentation/yassini",
    "https://www.usenix.org/conference/nsdi24/presentation/chen-shawn",
    "https://www.usenix.org/conference/nsdi24/presentation/addanki-reverie",
}


def test_l1_fixed_panel_gate():
    assert [len(panel) for panel in DATA["batches"][0]] == [8] * 6
    per_panel = [l1_feedback_results(panel) for panel in range(1, 7)]
    retained = {url for urls, _, _ in per_panel for url in urls}
    assert [total for _, _, total in per_panel] == [4] * 6
    assert len(retained) >= 20, per_panel
    assert sum(false_pos for _, false_pos, _ in per_panel) <= 2, per_panel
    assert _BASELINE_SELECTED <= retained, sorted(_BASELINE_SELECTED - retained)
