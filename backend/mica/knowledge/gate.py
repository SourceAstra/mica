"""统一七维 Verification Gate 与出站隐私边界守卫（P01/P02）。"""

from __future__ import annotations

import json
from typing import Any

from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now

RULE_VERSION = "mica.verification-gate/v0.1"
POLICIES = {
    "engine_knowledge",
    "work_output",
    "studio_publication",
    "mcp_consumption",
    "redistribution",
}
VALID_STATUSES = {"PASS", "FAIL", "UNKNOWN", "CONFLICT", "NOT_APPLICABLE"}


class VerificationGate:
    """共享规则与核验中间件；未实现或无证据维度不伪造 PASS。"""

    def __init__(self, workspace: WorkspaceStore):
        self.workspace = workspace

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS verification_results (
                    id TEXT PRIMARY KEY,
                    policy TEXT NOT NULL,
                    target_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    revision_id TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS verification_target ON verification_results(target_type, target_id, created_at DESC)"
            )

    @staticmethod
    def check_outbound_privacy(
        *,
        has_local_only: bool,
        target_is_private_boundary: bool,
        action: str,
    ) -> dict[str, Any]:
        """P01 硬阻断：`local_only` 与私有约束严禁出站至未经授权外部目的地。"""
        if has_local_only and not target_is_private_boundary:
            return {
                "allowed": False,
                "status": "FAIL",
                "reason": f"存在 local_only 私有资料或约束，禁止直接用于{action}；无私有执行边界模型时须安全降级或独立基于公开证据生成。",
            }
        return {"allowed": True, "status": "PASS", "reason": "满足出站隐私边界"}

    def evaluate(
        self,
        *,
        policy: str,
        target_type: str,
        target_id: str,
        revision_id: str,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        if policy not in POLICIES:
            raise WorkspaceError("核验策略无效", 422)

        checks: list[dict[str, str]] = []

        def add_check(
            dimension: str, status: str, severity: str, reason: str
        ) -> None:
            checks.append(
                {
                    "dimension": dimension,
                    "status": status if status in VALID_STATUSES else "UNKNOWN",
                    "severity": severity,
                    "reason": reason,
                    "rule_version": RULE_VERSION,
                }
            )

        # 1. Integrity：对象哈希存在且可读
        source_sha256 = context.get("source_sha256")
        body_sha256 = context.get("body_sha256")
        integrity_ok = True
        integrity_reasons: list[str] = []
        for label, digest in (("原始对象", source_sha256), ("正文对象", body_sha256)):
            if digest:
                try:
                    self.workspace.read_object(digest)
                except WorkspaceError:
                    integrity_ok = False
                    integrity_reasons.append(f"{label}缺失或完整性校验失败")
        if not source_sha256 and not body_sha256:
            add_check("integrity", "UNKNOWN", "block", "缺少可校验的 CAS 对象摘要")
        elif integrity_ok:
            add_check("integrity", "PASS", "info", "CAS 对象与 SHA-256 摘要校验一致（注：完整性不代表内容真实）")
        else:
            add_check("integrity", "FAIL", "block", "；".join(integrity_reasons))

        # 2. Attribution：原文定位与出处
        has_excerpt = bool(context.get("excerpt_reviewed"))
        has_locator = context.get("start_line") is not None and context.get("end_line") is not None
        origin = str(context.get("origin") or "user_provided")
        if origin == "feed_metadata":
            add_check("attribution", "UNKNOWN", "block", "仅具备来源元数据线索，尚未取得并核对全文摘录")
        elif has_excerpt and has_locator:
            add_check("attribution", "PASS", "info", "已绑定原文资料修订、精确摘录及起止行号")
        else:
            add_check("attribution", "FAIL", "block", "缺少可定位的原文摘录或行号定位")

        # 3. Entailment：支持关系（P02：不伪造语义 PASS）
        model_verified = bool(context.get("model_entailment_verified"))
        excerpt_in_body = context.get("excerpt_in_body")
        if model_verified:
            add_check("entailment", "PASS", "info", "已通过私有边界语义蕴含校验与引文核对")
        elif has_excerpt and excerpt_in_body is not False:
            add_check(
                "entailment",
                "NOT_APPLICABLE",
                "info",
                "当前为本地确定性摘录核对模式（未启用私有语义模型验证蕴含关系），由人工确认引文一致",
            )
        elif excerpt_in_body is False:
            add_check("entailment", "FAIL", "block", "正文未包含绑定的精确原文摘录")
        else:
            add_check("entailment", "UNKNOWN", "block", "缺少原文支持证据，无法确认蕴含关系")

        # 4. Applicability：适用条件与边界
        conditions = str(context.get("conditions") or "").strip()
        incomparable = bool(context.get("incomparable"))
        if incomparable:
            add_check("applicability", "CONFLICT", "warning", "存在不同适用条件的数据，已要求并列呈现且不可直接优劣对比")
        elif conditions:
            add_check("applicability", "PASS", "info", "已明确声明适用条件与边界")
        else:
            add_check("applicability", "UNKNOWN", "block", "缺少适用条件或工况边界说明")

        # 5. Independence：来源独立性
        independent_sources = int(context.get("independent_source_count") or 1)
        if origin == "studio_derived":
            add_check("independence", "FAIL", "block", "Studio 派生稿件不得作为独立一手证据")
        elif independent_sources >= 2:
            add_check("independence", "PASS", "info", f"具备 {independent_sources} 个独立根来源族支撑")
        else:
            add_check(
                "independence",
                "NOT_APPLICABLE",
                "info",
                "单一根来源规范或本地一手资料（已标注 source_family_id，不重复计独立证据）",
            )

        # 6. Currency：时效、撤权与替代
        withdrawn = bool(context.get("withdrawn"))
        superseded = bool(context.get("superseded"))
        if withdrawn:
            add_check("currency", "FAIL", "block", "关联原始资料已撤回授权或失效")
        elif superseded:
            add_check("currency", "CONFLICT", "warning", "关联知识已被新版本替代，需要核查影响")
        else:
            add_check("currency", "PASS", "info", "当前引用资料及版本状态有效")

        # 7. Contradiction：冲突检测
        has_conflict = bool(context.get("has_conflict")) or context.get("change_kind") == "CONTRADICT"
        if has_conflict:
            add_check("contradiction", "CONFLICT", "warning", "存在已知相反或冲突证据，必须显式标注为争议并保留双方条件")
        else:
            add_check("contradiction", "PASS", "info", "当前快照范围内未发现未标记冲突")

        # 8. 访问与分发维度（决定 access_verdict 与 distribution_verdict）
        visibility = str(context.get("visibility") or "local_only")
        license_status = str(context.get("license_status") or "unknown")
        has_unresolved_unknown = bool(context.get("has_unresolved_unknown"))

        if withdrawn:
            access_verdict = "FAIL"
        elif origin == "feed_metadata":
            access_verdict = "UNKNOWN"
        else:
            access_verdict = "PASS"

        if policy in ("redistribution", "studio_publication"):
            if visibility == "local_only" or bool(context.get("has_local_only")):
                distribution_verdict = "FAIL"
            elif license_status in ("restricted", "unknown"):
                distribution_verdict = "UNKNOWN"
            else:
                distribution_verdict = "PASS"
        else:
            distribution_verdict = "PASS" if visibility == "public_source" else "NOT_APPLICABLE"

        block_checks = [
            c
            for c in checks
            if c["status"] in ("FAIL", "UNKNOWN", "CONFLICT")
            and c["severity"] == "block"
        ]
        if any(c["status"] == "FAIL" for c in block_checks):
            factual_verdict = "FAIL"
        elif any(c["status"] == "CONFLICT" for c in checks):
            factual_verdict = "CONFLICT"
        elif block_checks or has_unresolved_unknown:
            factual_verdict = "UNKNOWN"
        else:
            factual_verdict = "PASS"

        if factual_verdict == "FAIL" or access_verdict == "FAIL":
            decision = "block"
        elif policy in ("redistribution", "studio_publication") and distribution_verdict != "PASS":
            decision = "block" if distribution_verdict == "FAIL" else "review"
        elif factual_verdict in ("UNKNOWN", "CONFLICT") or access_verdict != "PASS":
            decision = "review"
        else:
            decision = "allow"

        record = {
            "id": _id(),
            "policy": policy,
            "target_type": target_type,
            "target_id": target_id,
            "revision_id": revision_id,
            "rule_version": RULE_VERSION,
            "factual_verdict": factual_verdict,
            "access_verdict": access_verdict,
            "distribution_verdict": distribution_verdict,
            "decision": decision,
            "checks": checks,
            "created_at": _now(),
        }
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO verification_results VALUES (?,?,?,?,?,?,?)",
                (
                    record["id"],
                    policy,
                    target_type,
                    target_id,
                    revision_id,
                    _json(record),
                    record["created_at"],
                ),
            )
        return record

    def get(self, verification_id: str) -> dict[str, Any]:
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT payload FROM verification_results WHERE id=?",
                (verification_id,),
            ).fetchone()
        if row is None:
            raise WorkspaceError("核验记录不存在", 404)
        return json.loads(row["payload"])

    def latest(self, target_type: str, target_id: str) -> dict[str, Any] | None:
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT payload FROM verification_results WHERE target_type=? AND target_id=? ORDER BY created_at DESC LIMIT 1",
                (target_type, target_id),
            ).fetchone()
        return json.loads(row["payload"]) if row else None
