"""后台业务参数；旧工作区缺省沿用原值，保存使用修订号并发检查。"""
from __future__ import annotations

import json
import sqlite3
from typing import Any


def _field(key: str, group: str, label: str, default: int, minimum: int, maximum: int, unit: str, description: str = "") -> dict[str, Any]:
    return dict(key=key, group=group, label=label, default=default, min=minimum, max=maximum, unit=unit, description=description)


FIELDS = [
    _field("scheduler_interval_seconds", "后台任务", "轮询间隔", 60, 1, 86400, "秒", "适用于全部后台任务；保存后重新计算当前等待时间。"),
    _field("material_batch_size", "后台任务", "本机资料每批整理", 256, 1, 4096, "份"),
    _field("question_batch_size", "后台任务", "问题探针每批刷新", 4, 1, 20, "个", "同时用于定时刷新与知识发布后的刷新。"),
    _field("delivery_background_batch_size", "送达队列", "后台与即时送达每批处理", 5, 1, 1000, "条"),
    _field("delivery_manual_batch_size", "送达队列", "手动送达每批处理", 10, 1, 1000, "条"),
    _field("webhook_timeout_seconds", "送达队列", "Webhook 请求超时", 8, 1, 300, "秒"),
    _field("smtp_timeout_seconds", "送达队列", "邮件连接超时", 10, 1, 300, "秒"),
    _field("briefing_window_hours", "知识摘要筛选", "优先筛选窗口", 72, 1, 8760, "小时"),
    _field("briefing_fallback_days", "知识摘要筛选", "无精选时回溯窗口", 14, 1, 365, "天"),
    _field("briefing_feedback_days", "知识摘要筛选", "信源反馈统计窗口", 60, 1, 3650, "天"),
    _field("briefing_candidate_limit", "知识摘要筛选", "优先窗口候选上限", 200, 1, 5000, "条"),
    _field("briefing_fallback_candidate_limit", "知识摘要筛选", "回溯窗口候选上限", 120, 1, 5000, "条"),
    _field("briefing_knowledge_page_limit", "知识摘要筛选", "冲突比对知识页上限", 80, 1, 2000, "页"),
    _field("briefing_head_candidate_limit", "知识摘要产出", "头条重排候选上限", 48, 1, 1000, "条"),
    _field("briefing_head_limit", "知识摘要产出", "常规头条上限", 6, 1, 200, "条", "另保留原有的一个跨界探索槽。"),
    _field("briefing_min_head_count", "知识摘要产出", "放宽同源限制的头条数量", 4, 1, 200, "条", "不足此数量时允许继续补入同源候选。"),
    _field("briefing_synthesis_candidate_limit", "知识摘要产出", "模型合成输入上限", 5, 1, 200, "条"),
    _field("briefing_idea_limit", "知识摘要产出", "跨信号研判切入点上限", 2, 0, 20, "个"),
]
DEFAULT = {"version": 1, **{field["key"]: field["default"] for field in FIELDS}}


def _validate(value: Any) -> dict[str, int]:
    from .workspace import WorkspaceError

    if not isinstance(value, dict) or type(value.get("version", 1)) is not int or value.get("version", 1) != 1:
        raise WorkspaceError("后台运行设置版本不受支持", 422)
    if value.keys() - DEFAULT.keys():
        raise WorkspaceError("后台运行设置含未知字段", 422)
    merged = DEFAULT | value
    for field in FIELDS:
        number = merged[field["key"]]
        if type(number) is not int or not field["min"] <= number <= field["max"]:
            raise WorkspaceError(f"{field['label']}须为{field['min']}至{field['max']}的整数", 422)
    if merged["briefing_fallback_days"] * 24 < merged["briefing_window_hours"]:
        raise WorkspaceError("回溯窗口不能短于优先筛选窗口", 422)
    return merged


def _read(db: Any) -> dict[str, Any]:
    try:
        row = db.execute("SELECT revision_id,value FROM workspace_settings WHERE key='worker_settings'").fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        row = None
    return {"revision_id": row[0] if row else "", "value": _validate(json.loads(row[1])) if row else dict(DEFAULT)}


def get_settings(workspace: Any) -> dict[str, Any]:
    with workspace.connection() as db:
        return {**_read(db), "fields": FIELDS}


def update_settings(workspace: Any, body: dict[str, Any]) -> dict[str, Any]:
    from .workspace import WorkspaceError, _id, _json, _now

    value = _validate(body.get("value"))
    with workspace.connection(write=True) as db:
        current = _read(db)
        if current["revision_id"] != body.get("revision_id"):
            raise WorkspaceError("后台运行设置已变化，请重新读取后保存", 409)
        revision = _id()
        db.execute("INSERT OR REPLACE INTO workspace_settings VALUES ('worker_settings',?,?,?)", (_json(value), revision, _now()))
    return {"revision_id": revision, "value": value, "fields": FIELDS}
