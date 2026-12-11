"""模型 token 预算层契约：双预算装箱、按候选窗口定预算、发送前复验，以及筛选与睡梦调优对它的使用。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from mica.knowledge.intelligence import _SCREEN_OUT_TOKENS_PER_ITEM, preprocess_batch, screening_wave_size
from mica.knowledge.output_language import instruction
from mica.knowledge.settings import estimate_payload_tokens, input_budget_for, pack_units
from mica.knowledge.sleep_tuning import SleepTuningService
from mica.knowledge.workspace import WorkspaceError
from mica.main import create_app
from tests._l1_fixed_panel import DATA, DOMAINS

# 固定面板中确认通过 L1 送模的三行，循环填充保证全部进入模型材料
_L1_PASS_PICKS = [(0, "MTP:"), (0, "Efficient Direct-Connect"), (1, "Training Software Engineering Agents")]


def _rows(n: int, *, cjk_chars: int = 0) -> list[dict[str, Any]]:
    rows = []
    for i in range(n):
        axis, prefix = _L1_PASS_PICKS[i % len(_L1_PASS_PICKS)]
        base = next(r for r in DATA["batches"][axis][1] if r["title"].startswith(prefix))
        row = {**base, "domain": DOMAINS[axis], "adapter": "web", "id": f"row-{i}", "material_revision": 0}
        if cjk_chars:  # 中文长摘：让输入预算真实参与装箱
            row["excerpt"] = "面向光互连的低功耗 SerDes 架构与带宽密度分析。" * -(-cjk_chars // 23)
        rows.append(row)
    return rows


class _Recorder:
    """记录每次池调用收到的分片与预算，模拟模型网关。"""

    def __init__(self, screening: dict[str, Any] | None = None) -> None:
        self.pool = {"apps": {"screening": ["fixture"]}, "app_configs": {"screening": screening or {}}}
        self.shards: list[int] = []  # 每片条数
        self.budgets: list[int] = []  # 每片送验时带的输入预算，0 表示不复验
        self.margins: list[int] = []  # 多条分片「复验预算 − 复验估算」，须恒为正

    def get_model_pool(self) -> dict[str, Any]:
        return self.pool

    def invoke_pool_model(self, *, system: str, messages: list, max_input_tokens: int = 0, **_: Any) -> dict[str, Any]:
        shard = json.loads(messages[0]["content"])
        self.shards.append(len(shard))
        self.budgets.append(max_input_tokens)
        if max_input_tokens:  # 池路径发送前会把输出语言指令接在系统提示词后面再复验
            whole = [{"content": system + "\n\n" + instruction("zh")}, {"content": messages[0]["content"]}]
            self.margins.append(max_input_tokens - estimate_payload_tokens({"messages": whole}))
        return {"reply": json.dumps([{"index": r["index"], "keep": False, "reason": "packing probe"} for r in shard])}


def _screen(rec: _Recorder, n: int, **kwargs: Any) -> _Recorder:
    preprocess_batch(rec, _rows(n, **kwargs), {}, "", "source")
    return rec


# ---------------------------------------------------------------- 共用装箱与预算

def test_pack_units_respects_input_output_and_count_limits():
    size = lambda unit, _batch: 100  # noqa: E731
    units = list(range(10))
    loose = dict(fixed_tokens=50, input_budget=10_000, output_budget=10_000, measure=size)
    assert pack_units(units, est_out=10, **loose) == [units]
    assert pack_units(units, est_out=1000, **{**loose, "output_budget": 2064}) == [[0, 1], [2, 3], [4, 5], [6, 7], [8, 9]]
    assert pack_units(units, est_out=1, **{**loose, "input_budget": 350}) == [[0, 1, 2], [3, 4, 5], [6, 7, 8], [9]]
    assert pack_units(units, est_out=1, max_units=4, **loose) == [[0, 1, 2, 3], [4, 5, 6, 7], [8, 9]]


def test_pack_units_remeasures_unit_against_the_fresh_batch_after_split():
    seen: list[int] = []

    def measure(_unit: int, batch: list[int]) -> int:
        seen.append(len(batch))
        return 100

    pack_units(list(range(4)), fixed_tokens=50, input_budget=350, output_budget=10_000, est_out=1, measure=measure)
    assert seen == [0, 1, 2, 3, 0]  # 末条先按旧批判超预算，换新批后按空批重测


def test_input_budget_follows_declared_window_only():
    assert input_budget_for({}, 16000, 2048) == 16000
    assert input_budget_for({"context_window": 4096}, 16000, 1024) == 3072
    assert input_budget_for({"context_window": 4096}, 16000, 9000) == 2048  # 输出余量封顶为窗口的一半


# ---------------------------------------------------------------- AI 筛选

def test_screening_shard_size_follows_output_budget_not_a_count_cap():
    small = _screen(_Recorder({"max_output_tokens": 16000}), 80)
    large = _screen(_Recorder({"max_output_tokens": 32000}), 80)
    assert small.shards == [10] * 8
    assert large.shards == [21, 21, 21, 17]  # 调高输出上限自动放宽，没有条数常量
    assert sum(large.shards) == 80


def test_screening_input_budget_is_measured_in_tokens_and_counts_prompt_overhead():
    loose = _screen(_Recorder({"max_output_tokens": 16000}), 19, cjk_chars=4000)
    tight = _screen(_Recorder({"max_output_tokens": 16000, "max_input_tokens": 4000}), 19, cjk_chars=4000)
    assert loose.shards == [10, 9]
    assert tight.shards == [1] * 19  # 4000 字符中文长摘连同提示词开销超过 4000 token，只能单片
    assert tight.budgets == [0] * 19  # 单条无从再拆：不复验，交给模型侧裁决


def test_screening_workers_only_thin_shards_and_multi_item_shards_are_verified():
    rec = _screen(_Recorder({"workers": 4, "max_output_tokens": 16000}), 19)
    assert rec.shards == [5, 5, 5, 4]  # 一波 4 片并发，每片远未到输出上限
    assert rec.budgets == [64000] * 4


def test_screening_wave_size_is_workers_times_shard_capacity():
    assert screening_wave_size(_Recorder({"workers": 4, "max_output_tokens": 16000})) == 40
    assert screening_wave_size(_Recorder()) == (8192 - 64) // _SCREEN_OUT_TOKENS_PER_ITEM


def test_packed_multi_item_shards_always_pass_pre_send_verification():
    """装箱估算与发送前复验须一致：装好的多条分片不会被自己的复验拒掉。"""
    tight = {"workers": 2, "max_output_tokens": 16000, "max_input_tokens": 4000}
    for cfg, cjk_chars in (({"workers": 4, "max_output_tokens": 16000}, 4000), (tight, 300), ({"max_output_tokens": 32000}, 0)):
        rec = _screen(_Recorder(cfg), 60, cjk_chars=cjk_chars)
        assert rec.margins and min(rec.margins) > 0


# ---------------------------------------------------------------- 发送前复验（睡梦与筛选共用）

def _candidate(**overrides: Any) -> dict[str, Any]:
    return {
        "uid": "m", "base_url": "https://api.example.com/v1", "protocol": "openai", "model_id": "m",
        "request_max_tokens": 1024, "reasoning_fields": None, **overrides,
    }


def test_fit_candidate_verifies_against_budget_and_declared_window(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    app = create_app()
    with TestClient(app):
        settings = app.state.settings
        messages = [{"role": "user", "content": "中文请求" * 200}]
        sent, ctx, est_in, effective = settings._fit_candidate(
            _candidate(), "k", system="系统", messages=messages, requested_input=100_000,
        )
        assert (sent, ctx, effective) == (messages, None, 100_000)
        assert est_in == estimate_payload_tokens({"messages": [{"content": "系统"}, *messages]})
        clamped = settings._fit_candidate(
            _candidate(context_window=4096), "k", system="系统", messages=messages, requested_input=100_000,
        )
        assert clamped[3] == 3072 and clamped[2] == est_in  # 窗口只收紧预算，不改动消息
        for chosen, requested in ((_candidate(), 300), (_candidate(context_window=2048), 100_000)):
            with pytest.raises(WorkspaceError) as caught:
                settings._fit_candidate(chosen, "k", system="系统", messages=messages, requested_input=requested)
            assert caught.value.status == 422


def test_fit_candidate_repacks_through_callback_or_rejects_empty_batch(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    app = create_app()
    with TestClient(app):
        settings = app.state.settings
        given: list[int] = []

        def prepare(effective: int) -> tuple[list[dict[str, str]], Any]:
            given.append(effective)
            return [{"role": "user", "content": "短"}], {"tag": effective}

        sent, ctx, _, effective = settings._fit_candidate(
            _candidate(context_window=4096), "k", system="系统", messages=[], requested_input=16_000,
            prepare_messages=prepare,
        )
        assert (given, ctx, effective) == ([3072], {"tag": 3072}, 3072) and sent[0]["content"] == "短"
        try:
            settings._fit_candidate(_candidate(context_window=4096), "k", system="系统", messages=[],
                                    requested_input=16_000, prepare_messages=lambda _budget: ([], None))
        except WorkspaceError as exc:
            assert exc.status == 422
        else:
            raise AssertionError("候选容量装不下最小批次时应拒绝")


# ---------------------------------------------------------------- 睡梦调优：切到小窗口备模时重装

def _tuning(tmp_path: Path) -> tuple[SleepTuningService, Any]:
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    app = create_app()
    client = TestClient(app)
    client.__enter__()
    return app.state.sleep_tuning, app.state.settings


def test_tuning_repacks_for_smaller_backup_and_requeues_spill(tmp_path: Path):
    tuning, settings = _tuning(tmp_path)
    units = [{"id": f"u{i}", "pad": "样本" * 400} for i in range(12)]  # 每单元约 1000 token
    sent: list[list[str]] = []

    def small_backup(**kwargs: Any) -> dict[str, Any]:
        _messages, head = kwargs["prepare_messages"](4000)
        sent.append([u["id"] for u in head])
        return {"reply": "{}", "batch_context": head}

    settings.invoke_bounded_review = small_backup
    results, failed = tuning._invoke_tuning_batches(
        units, system="系统提示", payload_key="domains", max_input_tokens=16_000,
        max_output_tokens=2048, est_out_per_unit=100, stage_label="测试",
    )
    assert sent == [["u0", "u1", "u2"], ["u3", "u4", "u5"], ["u6", "u7", "u8"], ["u9", "u10", "u11"]]
    assert [u["id"] for batch, _ in results for u in batch] == [u["id"] for u in units] and failed == []


def test_tuning_keeps_single_batch_when_backup_is_not_smaller(tmp_path: Path):
    tuning, settings = _tuning(tmp_path)
    units = [{"id": f"u{i}", "pad": "样本" * 400} for i in range(12)]
    sent: list[list[str]] = []

    def roomy_backup(**kwargs: Any) -> dict[str, Any]:
        _messages, head = kwargs["prepare_messages"](16_000)
        sent.append([u["id"] for u in head])
        return {"reply": "{}", "batch_context": head}

    settings.invoke_bounded_review = roomy_backup
    results, failed = tuning._invoke_tuning_batches(
        units, system="系统提示", payload_key="domains", max_input_tokens=16_000,
        max_output_tokens=2048, est_out_per_unit=100, stage_label="测试",
    )
    assert sent == [[u["id"] for u in units]] and failed == []


def test_estimate_payload_tokens_avoids_nested_json_double_escape_inflation():
    from mica.knowledge.settings import estimate_text_tokens

    nested = json.dumps([{"title": f"Item \"{i}\"", "desc": "a" * 20} for i in range(40)], ensure_ascii=False)
    est = estimate_payload_tokens({"messages": [{"content": "系统提示"}, {"role": "user", "content": nested}]})
    direct = 64 + estimate_text_tokens("系统提示") + 8 + estimate_text_tokens(nested) + 8
    assert est == direct


def test_screening_tightens_budgets_to_declared_model_window_and_output():
    rec = _Recorder({"max_output_tokens": 16000, "max_input_tokens": 64000})
    rec.pool["models"] = [{"uid": "fixture", "context_window": 12000, "max_output_tokens": 4096}]
    _screen(rec, 12, cjk_chars=300)
    # 4096 输出预算下每片最多 (4096-64)//1500 = 2 条，输入预算收紧为 12000 - 4096 = 7904
    assert max(rec.shards) <= 2
    assert all(b == 7904 for b in rec.budgets if b > 0)


def test_fit_candidate_passes_effective_output_to_two_arg_prepare(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    app = create_app()
    with TestClient(app):
        settings = app.state.settings
        seen: list[tuple[int, int]] = []

        def prepare_2(eff_in: int, eff_out: int) -> tuple[list[dict[str, str]], Any]:
            seen.append((eff_in, eff_out))
            return [{"role": "user", "content": "ok"}], {"in": eff_in, "out": eff_out}

        _, ctx, _, _ = settings._fit_candidate(
            _candidate(context_window=8192, request_max_tokens=2048),
            "k", system="系统", messages=[], requested_input=16_000, prepare_messages=prepare_2,
        )
        assert seen == [(6144, 2048)]
        assert ctx == {"in": 6144, "out": 2048}
