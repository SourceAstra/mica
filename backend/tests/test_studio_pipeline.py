from datetime import datetime, timedelta, timezone

import pytest

from mica.knowledge.studio_pipeline import DEFAULT, due, report
from mica.knowledge.workspace import WorkspaceError, _now
from . import test_v010_secondary_routes as routes
from .test_topic_research import _publish_doc

app, client = routes.app, routes.client

PROFILE = {"domains": ["AI工程学"]}


@pytest.fixture
def setup(client):
    state = client.app.state
    assert client.get("/api/v1/studio/pipeline").json()["config"] == DEFAULT
    return state.studio, state


def publish(env, key):
    return _publish_doc(env, title="测试知识" + key, excerpt="测试公开来源正文与证据绑定。" + key,
                        domain="AI工程学", req_id=key)


def test_report(setup):
    studio, env = setup
    assert not report(studio, PROFILE, "generate")["batch"]
    first = publish(env, "first")
    publish(env, "second")
    report(studio, PROFILE, "tick")
    assert not report(studio, PROFILE)["batch"]
    assert not report(studio, {"domains": []}, "generate")["batch"]
    result = report(studio, PROFILE, "generate")
    assert len(result["items"]) == 2
    assert not studio.get_today_ideas()["batch"]
    assert report(studio, PROFILE, "generate")["batch"] == result["batch"]
    env.workspace.withdraw_item(first["source_item_id"], revision_id=first["source_revision_id"], reason="撤回")
    assert report(studio, PROFILE)["items"][1]["title"] == ""
    for item in result["items"]:
        body = dict(batch=result["batch"], appearance=item["appearance"])
        for _ in range(2):
            report(studio, PROFILE, "skip", body)
    assert not report(studio, PROFILE)["items"]
    assert report(studio, PROFILE, "generate")["batch"] == result["batch"]
    publish(env, "third")
    assert report(studio, PROFILE, "generate")["batch"] != result["batch"]
    with pytest.raises(WorkspaceError):
        report(studio, PROFILE, "skip", body)


def test_water_level_advances_only_on_candidates(client, setup):
    studio, env = setup
    url = "/api/v1/studio/pipeline"
    assert not client.post(url, json={"action": "generate"}).json()["batch"]
    _publish_doc(env, title="水位甲", excerpt="水位验证的公开原文甲。", domain="存储系统", req_id="w1")
    first = client.post(url, json={"action": "generate"}).json()
    assert len(first["items"]) == 1
    body = dict(batch=first["batch"], appearance=first["items"][0]["appearance"])
    assert client.post(url, json=dict(body, action="promote")).status_code == 200
    same = client.post(url, json={"action": "generate"}).json()
    assert same["batch"] == first["batch"] and "没有新增" in same["message"]
    _publish_doc(env, title="水位乙", excerpt="水位验证的公开原文乙。", domain="存储系统", req_id="w2")
    second = client.post(url, json={"action": "generate"}).json()
    assert second["batch"] != first["batch"] and len(second["items"]) == 1
    body = dict(batch=second["batch"], appearance=second["items"][0]["appearance"])
    assert client.post(url, json=dict(body, action="promote")).status_code == 200
    third = client.post(url, json={"action": "generate"}).json()
    assert third["batch"] == second["batch"] and "没有新增" in third["message"]


def test_wechat_queue_requires_config(client, setup):
    studio, env = setup
    url = "/api/v1/studio/pipeline"
    saved = client.post(url, json=dict(action="save", config=dict(DEFAULT, enabled=True, target="wechat"), revision="")).json()
    _publish_doc(env, title="公众号目标", excerpt="公众号目标的公开原文。", domain="存储系统", req_id="wx")
    batch = client.post(url, json={"action": "generate"}).json()
    body = dict(batch=batch["batch"], appearance=batch["items"][0]["appearance"],
                revision=saved["revision"], target="wechat", app_id="")
    response = client.post(url, json=dict(body, action="queue"))
    assert response.status_code == 409 and "公众号" in response.json()["error"], response.text
    with env.workspace.connection() as db:
        assert not db.execute("SELECT 1 FROM studio_pipeline_runs").fetchone()
        assert not db.execute("SELECT 1 FROM outputs").fetchone()


def test_trigger(setup):
    studio, env = setup
    config = dict(DEFAULT, enabled=True, mode="threshold", threshold=3)
    body = dict(config=config, revision="")
    report(studio, PROFILE, "save", body)
    with pytest.raises(WorkspaceError):
        report(studio, PROFILE, "save", body)
    entry = publish(env, "anchor")
    for key in ("a", "b"):
        with env.workspace.connection(write=True) as db:
            db.execute("""INSERT INTO signal_clusters(id,cluster_key,day,domain,title,summary,signal_type,
                why_you,tier,kept_item_id,created_at,updated_at) VALUES(?,?,'day','AI工程学','x','','','','T0',?,?,?)""",
                (key, key, entry["source_item_id"], _now(), _now()))
    report(studio, PROFILE, "tick")
    assert not report(studio, PROFILE)["batch"]
    publish(env, "another")
    report(studio, PROFILE, "tick")
    assert len(report(studio, PROFILE)["items"]) == 2


def test_missed_monday():
    now = datetime(2026, 12, 29, 9, tzinfo=timezone(timedelta(hours=8)))
    old = now - timedelta(days=4)
    assert due(DEFAULT, now, old, 2)
    assert not due(DEFAULT, now, old, 1)
    assert not due(DEFAULT, now, now - timedelta(hours=1), 100)
    assert not due(dict(DEFAULT, mode="scheduled"), now, now - timedelta(days=1), 100)
    assert due(dict(DEFAULT, interval=2), now, old, 2)


def test_private_zero_and_conflict(setup):
    studio, env = setup
    entry = publish(env, "private")
    env.workspace.update_item_visibility(entry["source_item_id"], visibility="local_only")
    assert not report(studio, PROFILE, "generate")["batch"]
    publish(env, "visible")
    studio.update_creator_profile({"daily_ideas": {"max_items": 0}})
    assert not report(studio, PROFILE, "generate")["batch"]
    with pytest.raises(WorkspaceError):
        report(studio, PROFILE, "save", {"revision": "", "config": dict(DEFAULT, minimum=20)})
    with pytest.raises(WorkspaceError):
        studio.generate_idea_batch(trigger="pipeline")


def test_promote_once(client, setup):
    studio, env = setup
    _publish_doc(env, title="存储基线", excerpt="存储基线的可核验公开摘录。", domain="存储系统", req_id="storage")
    url = "/api/v1/studio/pipeline"
    result = client.post(url, json={"action": "generate"}).json()
    body = dict(batch=result["batch"], appearance=result["items"][0]["appearance"])
    for action in ("promote", "promote", "skip"):
        response = client.post(url, json=dict(body, action=action))
        assert response.status_code == 200, response.text
        assert not response.json()["items"]
    with env.workspace.connection() as db:
        assert db.execute("SELECT count(*) FROM outputs").fetchone()[0] == 1
        assert db.execute("SELECT skipped FROM studio_idea_appearances").fetchone()[0] == 0
        output_id = db.execute("SELECT project_ref FROM studio_ideas").fetchone()[0]
    assert env.workspace.get_output(output_id)["output"]["references"][0]["type"] == "knowledge_page"


def test_source_changes_before_binding(client, setup, monkeypatch):
    studio, env = setup
    entry = _publish_doc(env, title="立项竞态", excerpt="立项期间来源权限变化。", domain="存储系统", req_id="race")
    url = "/api/v1/studio/pipeline"
    result = client.post(url, json={"action": "generate"}).json()
    original = studio.promote_idea

    def change_visibility(*args, **kwargs):
        env.workspace.update_item_visibility(entry["source_item_id"], visibility="local_only")
        return original(*args, **kwargs)

    monkeypatch.setattr(studio, "promote_idea", change_visibility)
    response = client.post(url, json=dict(action="promote", batch=result["batch"],
                                          appearance=result["items"][0]["appearance"]))
    assert response.status_code == 409
    assert not client.get(url).json()["items"][0]["title"]
    with env.workspace.connection() as db:
        assert not db.execute("SELECT 1 FROM outputs").fetchone()
        assert not db.execute("SELECT 1 FROM studio_ideas WHERE project_ref IS NOT NULL").fetchone()


@pytest.fixture
def queued(client, setup, monkeypatch, request):
    from mica.knowledge.studio_worker import run_one

    studio, state = setup
    url = "/api/v1/studio/pipeline"
    def post(action, **kw):
        r = client.post(url, json=dict(action=action, **kw))
        assert r.status_code == 200, r.text
        return r.json()
    config = dict(DEFAULT, enabled=True, target_length="short")
    if getattr(request, "param", "") == "wechat":
        config["target"] = "wechat"
        monkeypatch.setattr(state.settings, "get_wechat_mp", lambda: {"app_id": "test"})
        monkeypatch.setattr(state.settings, "resolve_wechat_credentials",
                            lambda: ("test", "placeholder", {"default_thumb_media_id": "wrong"}))
        monkeypatch.setattr(state.settings, "get_studio_channels", lambda: {"ppt": {"enabled": True}, "revision_id": "p"})
    saved = post("save", config=config, revision="")
    _publish_doc(state, title="分布式存储", excerpt="测试存储性能的公开原文。", domain="存储系统", req_id="run")
    batch = post("generate")
    body = dict(batch=batch["batch"], appearance=batch["items"][0]["appearance"], revision=saved["revision"],
                target=config["target"], app_id=saved["app_id"])
    for _ in range(2):
        assert len(post("queue", **body)["runs"]) == 1
    monkeypatch.setattr(state.settings, "get_model_pool", lambda: {
        "models": [{"enabled": True, "uid": "test", "api_key_configured": True}]})
    monkeypatch.setattr(state.settings, "stream_pool_model", lambda **kw: iter([
        {"type": "done", "reply": "# 存储\n\n" + "测试存储性能的公开原文。" * 75}]))
    def audit(**kw):
        return {"reply": "{}", "validated": {"verdict": "pass", "four_dim_scores":
                dict(accuracy=10, depth=10, rigor=10, clarity=10)}, "model_uid": "test"}
    monkeypatch.setattr(state.settings, "invoke_pool_model", audit)
    def tick():
        run_one(state)
        return client.get(url).json()["runs"][0]
    return post, tick, state, saved


def test_local_release(queued):
    post, tick, state, _ = queued
    run = tick()
    assert run["status"] == "completed", run
    assert len(state.studio.list_releases(run["output_id"])) == 1
    assert tick() == run


def test_no_audit(queued, monkeypatch):
    post, tick, state, _ = queued
    monkeypatch.setattr(state.settings, "get_model_pool", lambda: {"models": []})
    run = tick()
    assert run["status"] == "needs_attention" and run["stage"] == "auditing", run
    assert not state.studio.list_releases(run["output_id"])
    post("cancel", run=run["id"], updated_at=run["updated_at"])
    assert tick()["status"] == "cancelled"


def test_disable_and_edit(queued):
    post, tick, state, saved = queued
    off = post("save", config=DEFAULT, revision=saved["revision"])
    run = tick()
    assert run["status"] == "queued"
    doc = state.workspace.get_output(run["output_id"])["output"]
    state.workspace.update_output(doc["id"], revision_id=doc["revision_id"], title="人工修改", body="保留人工稿")
    post("save", config=saved["config"], revision=off["revision"])
    assert tick()["status"] == "needs_attention"
    assert state.workspace.get_output(doc["id"])["body"] == "保留人工稿"


def test_polish_limit(queued, monkeypatch):
    post, tick, state, _ = queued
    monkeypatch.setattr(state.settings, "stream_pool_model", lambda **kw: iter([
        {"type": "done", "reply": "测试存储性能的公开原文。"}]))
    run = tick()
    assert run["status"] == "needs_attention" and run["rounds"] == 2, run
    assert not state.studio.list_releases(run["output_id"])
    post("retry", run=run["id"], updated_at=run["updated_at"])
    assert tick()["rounds"] == 2


def test_polish_then_pass(queued, monkeypatch):
    post, tick, state, _ = queued
    drafts = iter(["测试存储性能的公开原文。", "# 存储\n\n" + "测试存储性能的公开原文。" * 75])
    monkeypatch.setattr(state.settings, "stream_pool_model", lambda **kw: iter([
        {"type": "done", "reply": next(drafts)}]))
    run = tick()
    assert run["status"] == "completed" and run["rounds"] == 1, run
    assert len(state.studio.list_releases(run["output_id"])) == 1


def test_queue_fifo_and_cancel(client, setup, monkeypatch):
    from mica.knowledge.studio_worker import run_one

    studio, state = setup
    url = "/api/v1/studio/pipeline"
    saved = client.post(url, json=dict(action="save",
                                       config=dict(DEFAULT, enabled=True, target_length="short"), revision="")).json()
    for key, name in (("qa", "甲"), ("qb", "乙")):
        _publish_doc(state, title="排队" + name, excerpt="排队验证用的公开原文。" + name, domain="存储系统", req_id=key)
    batch = client.post(url, json={"action": "generate"}).json()
    assert len(batch["items"]) == 2
    for item in batch["items"]:
        body = dict(batch=batch["batch"], appearance=item["appearance"],
                    revision=saved["revision"], target="local", app_id="")
        assert client.post(url, json=dict(body, action="queue")).status_code == 200
    runs = client.get(url).json()["runs"]
    assert len(runs) == 2 and all(r["status"] == "queued" for r in runs)
    client.post(url, json=dict(action="cancel", run=runs[0]["id"], updated_at=runs[0]["updated_at"]))
    monkeypatch.setattr(state.settings, "get_model_pool", lambda: {
        "models": [{"enabled": True, "uid": "test", "api_key_configured": True}]})
    monkeypatch.setattr(state.settings, "stream_pool_model", lambda **kw: iter([
        {"type": "done", "reply": "# 存储\n\n" + "测试存储性能的公开原文。" * 75}]))
    monkeypatch.setattr(state.settings, "invoke_pool_model", lambda **kw: {
        "reply": "{}", "validated": {"verdict": "pass", "four_dim_scores":
                                     dict(accuracy=10, depth=10, rigor=10, clarity=10)}, "model_uid": "test"})
    run_one(state)
    after = client.get(url).json()["runs"]
    assert [(r["status"], r["id"]) for r in after] == [("completed", runs[1]["id"]), ("cancelled", runs[0]["id"])], after
    assert len(state.studio.list_releases(after[-1]["output_id"])) == 0
    assert len(state.studio.list_releases(after[0]["output_id"])) == 1


def test_interrupted(queued):
    post, tick, state, _ = queued
    with state.workspace.connection(write=True) as db:
        db.execute("UPDATE studio_pipeline_runs SET status='running'")
    run = tick()
    assert run["status"] == "needs_attention" and "中断" in run["error"]
    assert not state.studio.list_releases(run["output_id"])


@pytest.mark.parametrize("queued", ["wechat"], indirect=True)
@pytest.mark.parametrize("outcome", ["ok", "unknown", "bad_selection", "account_changed"])
def test_illustrated_delivery(queued, outcome, monkeypatch, tmp_path):
    import fitz
    from PIL import Image
    from mica.knowledge import studio_illustration as illustration
    from mica.knowledge.wechat_mp import WeChatMPClient

    post, tick, state, _ = queued
    pdf = tmp_path / "slides.pdf"
    with fitz.open() as deck:
        for title in ("Cover", "Chapter"):
            page = deck.new_page(width=640, height=360)
            page.insert_text((80, 100), title, fontsize=32)
        deck.save(pdf)
    monkeypatch.setattr(illustration, "generate_ppt_for_output", lambda *a, **kw: {"path": str(pdf), "stale": False})
    monkeypatch.setattr(state.settings, "stream_pool_model", lambda **kw: iter([
        {"type": "done", "reply": "# 存储\n\n## 性能\n\n" + "测试存储性能的公开原文。" * 75}]))
    audit = state.settings.invoke_pool_model
    calls = []

    def invoke(**kw):
        if kw.get("usage_app") == "audit":
            calls.append("audit")
            return audit(**kw)
        calls.append("select")
        if outcome == "account_changed":
            monkeypatch.setattr(state.settings, "resolve_wechat_credentials", lambda: ("other", "placeholder", {}))
        return {"reply": '{"cover":1,"images":[{"section":1,"page":2}]}' if outcome != "bad_selection"
                else '{"cover":1,"images":[{"section":0,"page":2},{"section":1,"page":1}]}'}

    def submit(**kw):
        calls.append("submit")
        assert kw["app_id"] == "test" and not kw["thumb_media_id"]
        with Image.open(kw["cover_image_path"]) as cover:
            assert abs(cover.width / cover.height - 2.35) < 0.01
        assert "![性能]" in kw["content_md"]
        kw["before_submit"]()
        if outcome == "unknown":
            raise WorkspaceError("提交超时", 502)
        return {"media_id": "mock-media", "pushed_at": _now(), "title": kw["title"]}

    monkeypatch.setattr(state.settings, "invoke_pool_model", invoke)
    monkeypatch.setattr(WeChatMPClient, "push_draft", submit)
    run = tick()
    if outcome == "ok":
        assert run["status"] == "completed", (run, calls)
        assert calls == ["audit", "select", "audit", "submit"]
        assert state.studio.get_brief(run["output_id"])["wechat_draft"]["media_id"] == "mock-media"
        with state.workspace.connection(write=True) as db:
            db.execute("UPDATE studio_pipeline_runs SET status='running'")
        assert tick()["status"] == "completed"
        assert calls.count("submit") == 1
    else:
        assert run["status"] == "needs_attention", run
        if outcome == "unknown":
            post("retry", run=run["id"], updated_at=run["updated_at"])
            assert tick()["status"] == "needs_attention"
            assert calls.count("submit") == 1
        else:
            assert "submit" not in calls


def test_mobile(client, setup, monkeypatch):
    import re
    from mica.channels.protocol import InboundMessage, InboundAction
    from mica.channels import push

    studio, state = setup
    hub = state.channel_hub
    plugin = hub.get_plugin("feishu")
    messages, cards = [], []

    def send_card(peer, card):
        cards.append(card)
        messages.append((peer, card.markdown))

    monkeypatch.setattr(plugin, "send_card", send_card)
    monkeypatch.setattr(plugin, "send_text", lambda peer, text, **kw: messages.append((peer, text)))
    monkeypatch.setattr(hub, "submit", lambda f, *args, **kw: f(*args, **kw))
    cfg = {"allowed_peers": ["peer"], "enabled": True, "push_studio": True}
    monkeypatch.setattr(hub.store, "get_public_config", lambda m: cfg if m.id == "feishu" else {})
    monkeypatch.setattr(push, "is_quiet_now", lambda *args: True)
    url = "/api/v1/studio/pipeline"
    saved = client.post(url, json=dict(action="save", config=dict(DEFAULT, enabled=True), revision="")).json()
    _publish_doc(state, title="手机选题", excerpt="手机端的公开知识材料。", domain="存储系统", req_id="phone")
    data = client.post(url, json={"action": "generate"}).json()
    assert hub.push.run_tick()["sent"] == 0
    monkeypatch.setattr(push, "is_quiet_now", lambda *args: False)
    assert hub.push.run_tick()["sent"] == 1
    assert hub.push.run_tick()["sent"] == 0

    def respond(peer):
        token = re.search("[0-9a-f]{16}", messages[-1][1])[0]
        hub.engine.handle_message(InboundMessage("feishu", "", peer, "dm", "msg", text="工坊 开写 " + token))

    respond("stranger")
    assert len(messages) == 1
    client.post(url, json=dict(action="save", config=dict(DEFAULT, enabled=True), revision=saved["revision"]))
    respond("peer")
    assert "失效" in messages[-1][1]
    assert hub.push.run_tick()["sent"] == 1
    action = cards[-1].button_rows[0][0].action
    hub.engine.handle_action(InboundAction("feishu", "peer", "studio", action))
    assert len(client.get(url).json()["runs"]) == 1
    client.post(url, json=dict(action="skip", batch=data["batch"], appearance=data["items"][0]["appearance"]))
    assert len(client.get(url).json()["runs"]) == 1
    cfg["enabled"] = False


def test_changed_pool_continues_pipeline(queued):
    _, tick, state, _ = queued
    with state.workspace.connection(write=True) as db:
        db.execute("UPDATE workspace_settings SET revision_id='different' WHERE key='model_pool'")
    run = tick()
    assert run["status"] == "completed", run
    assert len(state.studio.list_releases(run["output_id"])) == 1


def test_topic_domain_resolution(setup):
    # 生产形态：primary_topic 是专题名，领域经 library_topics 绑定派生
    studio, env = setup
    item = env.workspace.import_item(filename="td.txt", title="CPO 演进", domain="网络与互连",
        topics=["CPO 光互连"], media_type="text/plain", data="CPO 公开正文。".encode(), text="CPO 公开正文。",
        origin="user_provided", visibility="public_source")
    rev = env.workspace.review_item(item["id"], revision_id=item["revision_id"], excerpt="CPO 公开正文。")
    env.knowledge.publish(item_id=item["id"], item_revision_id=rev["revision_id"], conditions="测试条件",
                          title="CPO 演进", request_id="tdom", confirm=True)
    assert not report(studio, {"domains": ["交换芯片技术"]}, "generate")["batch"]
    result = report(studio, {"domains": ["网络与互连"]}, "generate")
    # 桩环境无模型，规划必走降级，summary 带状态后缀
    assert len(result["items"]) == 1 and result["summary"].startswith("公开材料 2 分 · ")


def test_references_ssot_and_drafting_retry(queued):
    from mica.knowledge.retrieval_evidence import assemble_references

    post, tick, state, _ = queued
    runs = state.workspace.connection()
    with runs as db:
        oid = db.execute("SELECT output_id FROM studio_pipeline_runs").fetchone()[0]
    extra = _publish_doc(state, title="长文参考", excerpt="表格核心参数说明。", domain="存储系统", req_id="ssot-long")
    long_text = "# 引言\n" + ("背景介绍。" * 600) + "\n| 方案 | 带宽 |\n| --- | --- |\n| 单模 | 200G/lane |\n# 结论\n单模胜出。"
    with state.workspace.connection(write=True) as db:
        row = db.execute("SELECT ir.metadata, ir.text_hash FROM items i JOIN item_revisions ir ON ir.revision_id=i.revision_id WHERE i.id=?", (extra["source_item_id"],)).fetchone()
    state.workspace.upgrade_item_text(extra["source_item_id"], text_hash=state.workspace.write_object(long_text.encode()),
                                      text=long_text, expected_revision=extra["source_revision_id"])
    assembled = assemble_references(state.workspace, state.knowledge, [{"type": "knowledge_page", "id": extra["id"]}],
                                    query="", budget=1800, strict=True)
    assert "[R1]" in assembled["index_text"] and "200G/lane" in assembled["corpus_text"] and "单模胜出" in assembled["corpus_text"]
    with state.workspace.connection(write=True) as db:
        db.execute("UPDATE studio_pipeline_runs SET status='needs_attention',stage='drafting',error='暂停'")
    doc = state.workspace.get_output(oid)
    pending = state.workspace.import_item(
        filename="pending.txt", title="待核对公开稿", domain="存储系统", media_type="text/plain",
        data="公开正文用于自动写作。".encode(), text="公开正文用于自动写作。",
        origin="external_readonly", visibility="public_source",
    )
    updated = state.workspace.update_output_references(oid, [*doc["bound_references"], {"type": "knowledge_page", "id": extra["id"]}, {"type": "item", "id": pending["id"]}])
    assert any(r["id"] == extra["id"] for r in updated["bound_references"])
    assert any(r["id"] == pending["id"] for r in updated["bound_references"])
    with state.workspace.connection() as db:
        run_row = db.execute("SELECT id,updated_at FROM studio_pipeline_runs WHERE output_id=?", (oid,)).fetchone()
    post("retry", run=run_row["id"], updated_at=run_row["updated_at"])
    finished = tick()
    assert finished["status"] == "completed", finished


def test_evidence_brief_multiref_grounding(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from mica.knowledge import studio_evidence
    from mica.knowledge.settings import SettingsStore
    from mica.knowledge.workspace import WorkspaceStore

    ws = WorkspaceStore(tmp_path)
    ws.open()
    settings = SettingsStore(ws)
    settings.open()
    out = ws.create_output(kind="research_memo", title="多源综合", source_id=None, request_id="eb-1",
                           task_profile={"revision_id": "p1", "profile": {"task_title": "", "goal": "", "occupation": "",
                                         "domains": ["存储系统"], "depth": "practical", "languages": ["zh"],
                                         "task_question": "", "private_constraints": ""}},
                           generated_body="")
    oid = out["output"]["id"]
    calls = []
    monkeypatch.setattr(settings, "get_model_pool", lambda: {"models": [{"uid": "m", "enabled": True, "api_key_configured": True}]})

    def fake_invoke_json(*a, **kw):
        calls.append(1)
        return ({
            "facts": [
                {"ref_id": "R1", "claim": "200G/lane", "conditions": "单模", "quote": "单模支持 200G/lane"},
                {"ref_id": "R2", "claim": "编造数据", "conditions": "", "quote": "不存在的幻觉引文"},
            ],
            "tensions": ["单模与多模适用边界"],
            "outline": [{"section": "选型边界", "refs": ["R1", "R2"], "focus": "参数对比表"}],
            "gaps": ["缺少实测功耗"],
        }, {})

    monkeypatch.setattr(studio_evidence, "invoke_json", fake_invoke_json)
    ctx = {
        "draft_title": "多源综合", "question": "边界分析", "has_local_only": False,
        "output_revision": ws.get_output(oid)["output"]["revision_id"],
        "joined_corpus": "### [R1] A\n单模支持 200G/lane\n### [R2] B\n多模短距",
        "ref_items": [
            {"ref_id": "R1", "type": "item", "id": "i1", "revision_id": "r1", "coverage": "full_text", "visibility": "public_source", "text_body": "单模支持 200G/lane"},
            {"ref_id": "R2", "type": "item", "id": "i2", "revision_id": "r2", "coverage": "full_text", "visibility": "public_source", "text_body": "多模短距"},
        ],
    }
    state = SimpleNamespace(workspace=ws, settings=settings)
    first = studio_evidence.ensure_evidence_brief(state, oid, ctx)
    second = studio_evidence.ensure_evidence_brief(state, oid, ctx)
    assert len(calls) == 1 and first == second
    assert len(first["facts"]) == 1 and first["facts"][0]["ref_id"] == "R1"
