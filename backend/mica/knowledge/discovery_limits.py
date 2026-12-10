"""发现阶段运行参数；安全抓取及解析硬限制不属于业务配额。"""
import json
import sqlite3
from datetime import timedelta

from .workspace import WorkspaceError

JOB_LEASE = timedelta(minutes=20)

# 用户可调（部署承载）: (默认值, 最小值, 最大值, 中文名称)
LIMITS = {
    "collection": {
        "round_limit": (2, 1, 100, "每轮采集来源数"),  # 限单轮耗时在作业租约内，保证进度可见、可续跑
        "concurrency": (2, 1, 8, "来源采集并发上限"),  # 对外礼貌，防被封与占满本机连接
        "entries_per_source_run": (100, 1, 100, "单源每次最多保存候选数"),  # 防首抓洪水稀释筛选
        "http_timeout_seconds": (20, 1, 40, "公开 HTTP 单次超时（秒）"),  # 取决于用户网络与代理
        "arxiv_results": (15, 1, 100, "arXiv 默认返回条数"),
    },
    "screening": {
        "round_limit": (80, 1, 1000, "每轮预处理条数"),  # 工作单元：单轮可完成、可中断续跑
        "excerpt_limit": (4, 0, 40, "每轮补摘条数"),  # 补抓为外网请求，限单轮耗时
    },
}
# 内部常量：重试、退避、去重、保留等算法参数，与部署无关，不对外配置
_JOB = {"job_attempts": 12, "job_backoff_minutes": 1, "job_backoff_max_minutes": 60, "continuation_minutes": 1}
INTERNAL = {
    "collection": {
        "candidate_retention_limit": 2000,  # 单源候选保留
        "http_total_timeout_seconds": 55,  # 含重定向与网页回退的总时限
        "source_backoff_hours": 1, "source_backoff_max_hours": 720,  # 来源失败指数退避
        **_JOB,
    },
    "screening": {
        "dedup_days": 14, "dedup_reference_limit": 160,  # 标题去重回看范围
        "excerpt_attempts": 6, "excerpt_timeout_seconds": 25,  # 补摘重试与超时
        "excerpt_backoff_minutes": 5, "excerpt_backoff_max_minutes": 1440,  # 补摘指数退避
        **_JOB,
    },
}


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
    value.pop("model_batch_size", None)  # 已下线：装箱由输入预算动态完成（intelligence._SCREEN_SHARD_QUALITY_CAP）
    for key, (_, low, high, label) in LIMITS[name].items():
        if type(value[key]) is not int or not low <= value[key] <= high:
            raise WorkspaceError(f"{label}须为{low}至{high}的整数", 422)
    return value | INTERNAL[name]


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
