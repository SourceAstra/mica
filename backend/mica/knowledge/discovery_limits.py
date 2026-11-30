"""发现阶段运行参数；安全抓取及解析硬限制不属于业务配额。"""
import json
import sqlite3
from datetime import timedelta

from .workspace import WorkspaceError

JOB_LEASE = timedelta(minutes=20)

# 字段: (默认值, 最小值, 最大值, 中文名称)
LIMITS = {
    "collection": {
        "round_limit": (2, 1, 100, "每轮采集来源数"),
        "concurrency": (2, 1, 8, "来源采集并发上限"),
        "max_sources": (100, 1, 1000, "工作区知识源数量上限"),
        "entries_per_source_run": (100, 1, 100, "单源每次最多保存候选数"),
        "candidate_retention_limit": (2000, 1, 20000, "单源候选保留上限"),
        "http_timeout_seconds": (20, 1, 40, "公开 HTTP 单次超时（秒）"),
        "http_total_timeout_seconds": (55, 1, 300, "含重定向和网页回退的采集时限（秒）"),
        "arxiv_results": (15, 1, 100, "arXiv 默认返回条数"),
        "source_backoff_hours": (1, 1, 720, "来源失败退避基数（小时）"),
        "source_backoff_max_hours": (720, 1, 720, "来源失败退避上限（小时）"),
    },
    "screening": {
        "round_limit": (80, 1, 1000, "每轮预处理条数"),
        "dedup_days": (14, 1, 365, "标题去重回看天数"),
        "dedup_reference_limit": (160, 1, 2000, "标题去重参考条数"),
        "model_batch_size": (8, 1, 100, "每次模型处理条数"),
        "excerpt_limit": (4, 0, 40, "每轮补摘条数"),
        "excerpt_attempts": (6, 1, 30, "单条补摘最大尝试次数"),
        "excerpt_timeout_seconds": (25, 1, 120, "单条补摘超时秒数"),
        "excerpt_backoff_minutes": (5, 1, 1440, "补摘退避起始分钟数"),
        "excerpt_backoff_max_minutes": (1440, 1, 10080, "补摘退避最大分钟数"),
    },
}
JOB_LIMITS = {
    "job_attempts": (12, 1, 100, "每日作业连续失败上限"),
    "job_backoff_minutes": (1, 1, 1440, "作业退避起始分钟数"),
    "job_backoff_max_minutes": (60, 1, 10080, "作业退避最大分钟数"),
    "continuation_minutes": (1, 1, 60, "待处理与预算等待重查分钟数"),
}
for fields in LIMITS.values():
    fields.update(JOB_LIMITS)


def limit_fields():
    return {
        stage: [{"key": key, "label": label, "default": default, "min": low, "max": high}
                for key, (default, low, high, label) in specs.items()]
        for stage, specs in LIMITS.items()
    }


def stage_limits(name, current=None, patch=None):
    value = {key: spec[0] for key, spec in LIMITS[name].items()}
    value.update(current or {})
    value.update(patch or {})
    for key, (_, low, high, label) in LIMITS[name].items():
        if type(value[key]) is not int or not low <= value[key] <= high:
            raise WorkspaceError(f"{label}须为{low}至{high}的整数", 422)
    for prefix in ("job", "excerpt"):
        start, end = f"{prefix}_backoff_minutes", f"{prefix}_backoff_max_minutes"
        if start in value and value[start] > value[end]:
            raise WorkspaceError("退避最大等待时间不能小于起始等待时间", 422)
    if name == "collection" and value["source_backoff_hours"] > value["source_backoff_max_hours"]:
        raise WorkspaceError("来源退避上限不能小于退避基数", 422)
    return value


def backoff_minutes(stage, prefix, failures):
    return min(stage[f"{prefix}_backoff_max_minutes"], stage[f"{prefix}_backoff_minutes"] * 2 ** min(failures, 20))


def read_stage_limits(db, name):
    try:
        row = db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()
    except sqlite3.OperationalError as exc:
        if str(exc) != "no such table: workspace_settings":
            raise
        row = None
    return stage_limits(name, json.loads(row[0]).get(name) if row else None)
