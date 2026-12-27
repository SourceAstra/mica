"""公开候选逐条补摘：与发现任务共用租约、采集预算和安全 HTTPS 边界。"""
from datetime import datetime, timedelta

from . import web_capture
from .discovery_limits import JOB_LEASE, backoff_minutes, stage_limits
from .intelligence import SCREENING_PENDING_SQL
from .intelligence_feed import candidate_visibility_sql
from .source_excerpt import clip_excerpt
from .usage import canonical_article_key
from .workspace import WorkspaceError, _id, _now


class CandidateExcerpts:
    def __init__(self, workspace):
        self.workspace = workspace

    def open(self):
        with self.workspace.connection(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS discovery_excerpt_attempts (
                candidate_id TEXT PRIMARY KEY REFERENCES feed_candidates(id) ON DELETE CASCADE,
                attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at TEXT,
                last_attempt_at TEXT, error TEXT, exhausted INTEGER NOT NULL DEFAULT 0)""")
            if db.execute(
                "INSERT OR IGNORE INTO workspace_settings VALUES ('repair_excerpt_page_capture','true',?,?)",
                (_id(), _now()),
            ).rowcount:
                db.execute("""UPDATE discovery_excerpt_attempts
                    SET attempts=MAX(0,attempts-1),next_attempt_at=NULL,error=NULL,exhausted=0
                    WHERE error='公开材料抽取失败：AttributeError'""")

    def supplement(self, token, limit=None, *, stage=None, cutoff=None, profile_revision=None, protected_candidates=None):
        stage = stage_limits("screening", stage)
        limit = stage["excerpt_limit"] if limit is None else limit
        counts = {"supplemented": 0, "failed": 0}
        for _ in range(limit):
            now = _now()
            with self.workspace.connection(write=True) as db:
                renewed = db.execute(
                    "UPDATE discovery_jobs SET lease_until=? WHERE stage='screening' AND token=? AND lease_until>?",
                    ((datetime.fromisoformat(now) + JOB_LEASE).isoformat(timespec='microseconds'), token, now),
                ).rowcount
                if not renewed:
                    break
                row = db.execute(f"""SELECT c.*,COALESCE(a.attempts,0) AS attempts
                    FROM feed_candidates c JOIN feed_sources s ON s.id=c.source_id
                    LEFT JOIN discovery_excerpt_attempts a ON a.candidate_id=c.id
                    LEFT JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                    WHERE {SCREENING_PENDING_SQL} AND c.excerpt='' AND s.status<>'paused' AND COALESCE(a.attempts,0)<:attempts
                      AND c.seen_at<=:cutoff AND (a.next_attempt_at IS NULL OR a.next_attempt_at<=:now)
                      {candidate_visibility_sql(db)}
                      AND EXISTS(SELECT 1 FROM discovery_jobs WHERE stage='screening' AND token=:token AND lease_until>:now)
                    ORDER BY COALESCE(a.attempts,0),c.seen_at,c.id LIMIT 1""",
                    {"profile_revision": profile_revision, "attempts": stage["excerpt_attempts"],
                     "cutoff": cutoff or now, "now": now, "token": token}).fetchone()
                if row is None:
                    break
                attempts = row['attempts'] + 1
                retry = (datetime.fromisoformat(now) + timedelta(minutes=backoff_minutes(stage, "excerpt", attempts - 1))).isoformat(timespec='microseconds')
                db.execute("""INSERT INTO discovery_excerpt_attempts VALUES(?,?,?,?,NULL,?)
                    ON CONFLICT(candidate_id) DO UPDATE SET attempts=excluded.attempts,
                    next_attempt_at=excluded.next_attempt_at,last_attempt_at=excluded.last_attempt_at,
                    error=NULL,exhausted=excluded.exhausted""", (row['id'], attempts, retry, now, int(attempts >= stage["excerpt_attempts"])))
            error, excerpt = None, ''
            try:
                page = web_capture.capture(row["url"], title=row["title"], budget=stage["excerpt_timeout_seconds"])
                excerpt = clip_excerpt(page.text)
                if not excerpt.strip():
                    raise WorkspaceError('公开页面没有可用于摘要的正文短摘', 422)
            except Exception as exc:
                error = str(exc)[:400] if isinstance(exc, WorkspaceError) else '公开材料抽取失败：' + type(exc).__name__
            finished = _now()
            with self.workspace.connection(write=True) as db:
                valid = db.execute("""SELECT 1 FROM feed_candidates c JOIN feed_sources s ON s.id=c.source_id
                    JOIN discovery_jobs j ON j.stage='screening' AND j.token=? AND j.lease_until>?
                    JOIN discovery_excerpt_attempts a ON a.candidate_id=c.id
                    WHERE c.id=? AND c.material_revision=? AND c.excerpt='' AND s.status<>'paused'
                      AND a.last_attempt_at=?""", (token, finished, row['id'], row['material_revision'], now)).fetchone()
                if not valid:
                    continue
                if error:
                    db.execute('UPDATE discovery_excerpt_attempts SET error=? WHERE candidate_id=?', (error, row['id']))
                    counts['failed'] += 1
                else:
                    db.execute("UPDATE feed_candidates SET excerpt=?,excerpt_kind='web',material_revision=material_revision+1 WHERE id=?", (excerpt, row['id']))
                    db.execute('DELETE FROM discovery_excerpt_attempts WHERE candidate_id=?', (row['id'],))
                    counts['supplemented'] += 1
        with self.workspace.connection(write=True) as db:
            now = _now()
            exhausted = db.execute(f"""SELECT c.id,c.url,c.material_revision,a.error
                FROM discovery_excerpt_attempts a JOIN feed_candidates c ON c.id=a.candidate_id
                JOIN feed_sources s ON s.id=c.source_id
                LEFT JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                WHERE c.excerpt='' AND s.status<>'paused' AND a.attempts>=:attempts AND c.seen_at<=:cutoff
                  AND f.candidate_id IS NULL {candidate_visibility_sql(db)}
                  AND EXISTS(SELECT 1 FROM discovery_jobs WHERE stage='screening' AND token=:token AND lease_until>:now)""",
                {"attempts": stage["excerpt_attempts"], "cutoff": cutoff or now, "token": token, "now": now}).fetchall()
            if exhausted:
                ids, urls = protected_candidates(db) if protected_candidates else (set(), set())
                db.executemany("""INSERT OR REPLACE INTO discovery_screenings
                    (candidate_id,decision,reason,model_uid,screened_at,material_revision)
                    VALUES (?,'filtered',?,'',?,?)""", (
                    (r["id"], "公开原文补摘已达上限，可打开原文或手动捞回：" + (r["error"] or "未取得正文"), now, r["material_revision"])
                    for r in exhausted if r["id"] not in ids and canonical_article_key(url=r["url"]) not in urls
                ))
        return counts
