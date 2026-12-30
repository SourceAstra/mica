"""已授权私聊中的工坊报告和操作。"""
import hashlib
import re

from mica.knowledge.studio_pipeline import _settings, report
from mica.knowledge.workspace import WorkspaceError


def _token(data, item):
    binding = "|".join((data["batch"], item["appearance"], data["revision"], data["app_id"]))
    return hashlib.sha256(binding.encode()).hexdigest()[:16]


def _summary(data):
    target = "公众号草稿箱 " + data["app_id"] if data["config"]["target"] == "wechat" else "本地定稿"
    lines = [f"公开选题 · {data['summary']} · 开写将消耗模型预算并自动交付至{target}，不群发。"]
    for item in data["items"]:
        if item["title"]:
            lines.append(f"{_token(data, item)}  {' '.join(item['title'].split())[:100]}（{len(item['sources'])} 份证据）")
    if len(lines) == 1:
        return "暂无有效公开选题，请在工坊检查待处理项。"
    return "\n".join([*lines, "私聊回复「工坊 开写 编号」「工坊 立项 编号」或「工坊 跳过 编号」。"])


def _current(state):
    task = state.profiles.current()
    if not task:
        raise WorkspaceError("请先启用画像", 409)
    data = report(state.studio, task["profile"])
    if not data["config"]["enabled"]:
        raise WorkspaceError("工坊自动化已关闭", 409)
    return task, data


def _card(data, item):
    from .cards import CardButton, CardDoc
    token = _token(data, item)
    buttons = tuple(CardButton(label, action={"action": "studio", "op": label, "token": token})
                    for label in ("开写", "立项", "跳过"))
    return CardDoc(title="工坊公开选题", markdown=_summary({**data, "items": [item]}), button_rows=(buttons,))


def notifications(state, interactive=False):
    with state.workspace.connection() as db:
        if not _settings(db)[0]["enabled"]:
            return
    _, data = _current(state)
    if interactive:
        for item in data["items"]:
            if item["title"]:
                yield _token(data, item), _card(data, item)
    elif any(item["title"] for item in data["items"]):
        yield f'{data["batch"]}:{data["revision"]}', _summary(data)
    for run in data["runs"]:
        if run["status"] in ("completed", "needs_attention"):
            label = "已完成" if run["status"] == "completed" else "需处理"
            yield f'{run["id"]}:{run["updated_at"]}', f'工坊文章 {run["output_id"][:8]} {label}，请到工坊创作区查看。'


def command(state, text):
    task, data = _current(state)
    if text == "工坊 选题":
        return _summary(data)
    match = re.fullmatch(r"工坊\s+(开写|立项|跳过)\s+([0-9a-f]{16})", text)
    if not match:
        return "回复「工坊 选题」查看当前报告和操作编号。"
    item = next((i for i in data["items"] if i["title"] and _token(data, i) == match[2]), None)
    if not item:
        return "编号已失效或已处理，请回复「工坊 选题」刷新。"
    action = {"开写": "queue", "立项": "promote", "跳过": "skip"}[match[1]]
    body = dict(action=action, batch=data["batch"], revision=data["revision"], appearance=item["appearance"],
                target=data["config"]["target"], app_id=data["app_id"])
    result = report(state.studio, task["profile"], action, body, task)
    return result["message"] or "已处理。"
