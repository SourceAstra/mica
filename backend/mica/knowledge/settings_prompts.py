"""领域提示词与领域策略配置管理（SettingsStore 领域子模块）。"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from mica.core.primitives import WorkspaceError
from mica.knowledge.domain_policy import (
    DEFAULT_DOMAIN_POLICY,
    domain_key,
    merge_policy_dicts,
    normalize_domain_policy as _normalize_domain_policy,
    policy_difference,
    policy_for,
)
from mica.knowledge.workspace import _id, _json, _now

DEFAULT_DOMAIN_PROMPTS = {
    "high_keywords": [],
    "exclude_keywords": [],
    "generated_for_domains": [],
    "prompts": {
        "source_discovery": (
            "根据人物画像所属行业与学科范式匹配高信噪比一手来源（如医学领域用 PubMed/NEJM/ClinicalTrials RSS + Tavily 定向搜索，"
            "工程领域用官方发布/论文检索 RSS + Tavily 定向搜索，金融/法务用监管公告/官方研究 + Tavily 定向搜索）。"
            "每个关注领域优先配置稳定可解析的 RSS/API 与至少 1 条 Tavily 联网检索源，避免推荐无列表的纯首页链接。"
        ),
        "digest_filter": (
            "按当前领域核心决策口径提炼严谨要点，优先抽取可核对的量化指标、条件边界、实验/临床样本或版本发布变化，"
            "主动过滤八卦、营销软文、无实据情绪帖与非相关行业噪音。"
        ),
        "deep_intel": (
            "围绕目标专题核心问题与待补证缺口筛选真正构成知识增量的一手证据（规范/指南/同行评审论文/官方发布/可核验实测或临床样本/反例纠偏），"
            "严禁凑数，无实质增量返回空列表。"
        ),
        "studio_coauthor": (
            "你是 Mica 创作台的深度共创编辑助手，兼顾逻辑严谨性、结构节奏与可读性。"
            "严格依据已知证据与设定受众展开分析，不编造未经核实的指标、引用或文献编号；明确区分事实结论与条件推演。"
        ),
        "audit_rubric": (
            "核查核心判断是否具备可核验的一手/二级来源支撑，论证因果是否成立，边界条件、适用范围与限制假设是否明确披露，"
            "确认无残留占位符或与已知资料矛盾的断言。"
        ),
        "visual_director": (
            "从读者认知卡点出发，诊断最需要图表降维解释的 2 至 4 个节点（如机制通路、诊疗/工作决策流、系统架构、时序交互或状态演进），"
            "输出规范 Mermaid 代码，不编造数据、不插入占位符。"
        ),
    },
    "policy": DEFAULT_DOMAIN_POLICY,
}



class DomainPromptsMixin:
    """领域提示词与策略读写、差量合并及 AI 自动生成。"""

    @staticmethod
    def _clean_kw_list(raw: Any) -> list[str]:
        items: list[str] = []
        if isinstance(raw, str):
            seq = re.split(r"[,，、\n]+", raw)
        elif isinstance(raw, list):
            seq = [str(x) for x in raw]
        else:
            seq = []
        for s in seq:
            t = s.strip()[:100]
            if t and t not in items:
                items.append(t)
            if len(items) >= 50:
                break
        return items

    @staticmethod
    def _domain_prompt_record(row: sqlite3.Row | None) -> dict[str, Any]:
        raw = json.loads(row["value"]) if row else {}
        merged_prompts = dict(DEFAULT_DOMAIN_PROMPTS["prompts"])
        if isinstance(raw.get("prompts"), dict):
            for key in merged_prompts:
                value = raw["prompts"].get(key)
                if isinstance(value, str) and value.strip():
                    merged_prompts[key] = value.strip()[:4000]
        overrides = raw.get("overrides")
        raw_term_revs = raw.get("exclude_term_revisions")
        term_revs = (
            {
                str(dk): {str(tw): str(rv) for tw, rv in rev_map.items() if str(tw).strip() and str(rv).strip()}
                for dk, rev_map in raw_term_revs.items()
                if isinstance(rev_map, dict)
            }
            if isinstance(raw_term_revs, dict) else {}
        )
        return {
            "key": "domain_prompts",
            "value": {
                "high_keywords": DomainPromptsMixin._clean_kw_list(raw.get("high_keywords")),
                "exclude_keywords": DomainPromptsMixin._clean_kw_list(raw.get("exclude_keywords")),
                "generated_for_domains": [
                    str(value)[:120] for value in (raw.get("generated_for_domains") or []) if str(value).strip()
                ][:30],
                "prompts": merged_prompts,
                "policy": _normalize_domain_policy(raw.get("policy")),
            },
            "overrides": overrides if isinstance(overrides, dict) else {},
            "exclude_term_revisions": term_revs,
            "revision_id": row["revision_id"] if row else "",
            "updated_at": row["updated_at"] if row else _now(),
        }

    def get_domain_prompts(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT value, revision_id, updated_at FROM workspace_settings WHERE key='domain_prompts'"
            ).fetchone()
        record = self._domain_prompt_record(row)
        active = self.profile_provider() if self.profile_provider else None
        domains = ((active or {}).get("profile") or {}).get("domains") or []
        record["confirmed_domains"] = {domain_key(domain) for domain in domains}
        return record

    def _patch_domain_prompts(
        self, current: dict[str, Any], body: dict[str, Any], fallback: dict[str, Any],
    ) -> dict[str, Any]:
        if body.get("reset_default") is True:
            return fallback
        raw_prompts = body.get("prompts")
        if raw_prompts is None:
            raw_prompts = {}
        if not isinstance(raw_prompts, dict):
            raise WorkspaceError("领域提示词 prompts 必须为对象", 422)
        prompts = dict(current["prompts"])
        for key in prompts.keys() & raw_prompts.keys():
            value = raw_prompts[key]
            if not isinstance(value, str) or len(value) > 4000:
                raise WorkspaceError(f"提示词 {key} 须为不超过 4000 字符的文本", 422)
            prompts[key] = value.strip() or fallback["prompts"][key]
        policy = (
            merge_policy_dicts(current["policy"], body["policy"], explicit_override=True)
            if isinstance(body.get("policy"), dict)
            else dict(current["policy"])
        )
        generated = body.get("generated_for_domains")
        return {
            **current,
            **{key: self._clean_kw_list(body[key]) for key in ("high_keywords", "exclude_keywords") if key in body},
            "generated_for_domains": (
                [str(value)[:120] for value in generated if str(value).strip()][:30]
                if isinstance(generated, list) else current["generated_for_domains"]
            ),
            "prompts": prompts,
            "policy": _normalize_domain_policy(policy, fallback=current["policy"]),
        }

    def update_domain_prompts(self, body: dict[str, Any], domain: str = "", *, db: Any | None = None) -> dict[str, Any]:
        key = domain_key(domain)

        def _apply(conn: Any) -> dict[str, Any]:
            row = conn.execute(
                "SELECT value, revision_id, updated_at FROM workspace_settings WHERE key='domain_prompts'"
            ).fetchone()
            record = self._domain_prompt_record(row)
            expected = body.get("revision_id")
            if expected is not None and expected != record["revision_id"]:
                raise WorkspaceError("领域策略已在其他窗口修改，请重新加载", 409)
            shared = record["value"]
            overrides = dict(record["overrides"])
            term_revs = {dk: dict(rmap) for dk, rmap in (record.get("exclude_term_revisions") or {}).items()}
            new_rev = _id()
            now_iso = _now()

            def _sync_term_revs(dk: str, prev_words: list[Any], next_words: list[Any]) -> None:
                prev_low = {str(w).strip().casefold() for w in (prev_words or []) if str(w).strip()}
                next_low = {str(w).strip().casefold() for w in (next_words or []) if str(w).strip()}
                dmap = {w: r for w, r in (term_revs.get(dk) or {}).items() if w in next_low}
                for w in next_low - prev_low:
                    dmap[w] = new_rev
                if dmap:
                    term_revs[dk] = dmap
                else:
                    term_revs.pop(dk, None)

            if key:
                prev_eff = policy_for(record, domain)
                effective = self._patch_domain_prompts(prev_eff, body, shared)
                difference = policy_difference(shared, effective)
                if difference:
                    overrides[key] = difference
                else:
                    overrides.pop(key, None)
                _sync_term_revs(key, prev_eff.get("exclude_keywords") or [], effective.get("exclude_keywords") or [])
            else:
                prev_shared_exc = list(shared.get("exclude_keywords") or [])
                tracked_domains = set(overrides) | (set(term_revs) - {""})
                prev_by_dk = {dk: list(policy_for(record, dk).get("exclude_keywords") or []) for dk in tracked_domains}
                shared = self._patch_domain_prompts(shared, body, DEFAULT_DOMAIN_PROMPTS)
                _sync_term_revs("", prev_shared_exc, shared.get("exclude_keywords") or [])
                next_rec = {"value": shared, "overrides": overrides}
                for dk in tracked_domains:
                    _sync_term_revs(dk, prev_by_dk[dk], policy_for(next_rec, dk).get("exclude_keywords") or [])
            conn.execute(
                "INSERT OR REPLACE INTO workspace_settings VALUES ('domain_prompts',?,?,?)",
                (_json({**shared, "version": 2, "overrides": overrides, "exclude_term_revisions": term_revs}), new_rev, now_iso),
            )
            return {
                "key": "domain_prompts",
                "value": shared,
                "overrides": overrides,
                "exclude_term_revisions": term_revs,
                "revision_id": new_rev,
                "updated_at": now_iso,
            }

        if db is not None:
            return _apply(db)
        with self.workspace.connection(write=True) as conn:
            _apply(conn)
        return self.get_domain_prompts()

    def generate_domain_prompts(self, profile: dict[str, Any]) -> dict[str, Any]:
        """根据公开人物画像维度（剥离 private_constraints）用领域无关元提示词生成专属提示词与全套策略包。"""
        domains = profile.get("domains") or []
        if not isinstance(domains, list) or not domains:
            raise WorkspaceError("请先配置人物画像及关注领域，再生成专属提示词", 409)
        public_persona = {
            "occupation": profile.get("occupation", ""),
            "goal": profile.get("goal", ""),
            "domains": domains,
            "depth": profile.get("depth", "practical"),
            "languages": profile.get("languages", ["zh"]),
            "task_title": profile.get("task_title", ""),
        }
        system = (
            "你是跨学科知识工程与主动情报架构师。"
            "请根据给定的人物画像，为其生成完全贴合所属行业/学科范式（例如临床医学、生物医药、芯片硬件、AI工程、金融研究、法务合规等）的搜索词、提示词与采集/审计策略包。\n"
            "严格只输出单个 JSON 对象（不要额外解释）：\n"
            "{\n"
            '  "high_keywords": ["8至15个该领域高精度核心关键词或术语（中英文结合）"],\n'
            '  "exclude_keywords": ["5至12个该领域常见低质量/营销/消费级/无关噪声排除词（中英文结合）"],\n'
            '  "prompts": {\n'
            '    "source_discovery": "该领域寻找权威一手来源的指令（说明优先采用哪些学科主流 RSS/API/机构源与检索词风格）",\n'
            '    "digest_filter": "该领域每日情报去噪与核心参数/证据提纯口径",\n'
            '    "deep_intel": "针对该领域专题缺口做定向深挖时的严苛增量筛选标准",\n'
            '    "studio_coauthor": "该领域创作台 AI 共创编辑的人设、行文风格与核证规则",\n'
            '    "audit_rubric": "该领域成稿独立审计的硬核核查准绳与反例边界",\n'
            '    "visual_director": "该领域最常见的可视化认知图谱类型（如医学为病理通路/诊疗决策树/试验设计流程；工程为架构图/时序图）"\n'
            "  },\n"
            '  "policy": {\n'
            '    "academic_engine": "临床医学/生物医药填 pubmed；计算机/理工填 arxiv；医学AI交叉填 both；纯商业/法务填 none",\n'
            '    "broad_source_patterns": ["至多4个该领域偏泛的综合站点或分类标识，如 medrxiv.org 或 huggingface.co"],\n'
            '    "evidence_rubric": {\n'
            '      "primary_examples": "该领域最权威的一手来源与实证形态（<=120字）",\n'
            '      "depth_scale": "该领域 1=快讯 2=观点 3=机制/条款拆解 4=一线实证/定量分析 的判别刻度（<=160字）",\n'
            '      "pseudo_evidence": "该领域常见的伪实证、公关软文或空洞二手转述特征（<=120字）"\n'
            '    },\n'
            '    "empirical_hints": {\n'
            '      "cues": ["6至12个该领域高质量实证/一手研究常见标志词（中英文结合，同时供实证放行与睡梦检索补强）"]\n'
            '    },\n'
            '    "term_synonyms": {"高频缩写小写": ["对应全称1", "对应全称2"]},\n'
            '    "doc_types": [\n'
            '      {"id": "tech_doc", "label": "贴合该行业的专业文档/综述名", "rubric": "针对该文体的审计侧重点"},\n'
            '      {"id": "architecture_rfc", "label": "贴合该行业的深度方案/指南路径名", "rubric": "针对该文体的审计侧重点"},\n'
            '      {"id": "paper_review", "label": "贴合该行业的文献/论文精读名", "rubric": "针对该文体的审计侧重点"},\n'
            '      {"id": "comparison", "label": "贴合该行业的多方案/疗法/器件对比名", "rubric": "针对该文体的审计侧重点"},\n'
            '      {"id": "wechat_article", "label": "贴合该行业的深度长文/科普名", "rubric": "针对该文体的审计侧重点"}\n'
            "    ]\n"
            "  }\n"
            "}"
        )
        res = self.invoke_pool_model(
            app="writing",
            usage_app="domain_policy",
            model_uid="",
            system=system,
            messages=[
                {
                    "role": "user",
                    "content": f"人物画像（已脱敏）：\n{json.dumps(public_persona, ensure_ascii=False)}",
                }
            ],
            has_local_only=False,
        )
        from mica.llm.runtime import parse_json_block

        try:
            parsed = parse_json_block(str(res["reply"] or ""))
        except ValueError as exc:
            raise WorkspaceError("大模型返回的提示词策略不是有效 JSON", 502) from exc
        if not isinstance(parsed, dict):
            raise WorkspaceError("大模型返回的提示词策略格式无效", 502)

        raw_prompts = parsed.get("prompts") if isinstance(parsed.get("prompts"), dict) else {}
        merged_prompts = dict(DEFAULT_DOMAIN_PROMPTS["prompts"])
        for k in merged_prompts:
            v = raw_prompts.get(k)
            if isinstance(v, str) and v.strip():
                merged_prompts[k] = v.strip()[:4000]
        raw_policy = parsed.get("policy") if isinstance(parsed.get("policy"), dict) else {}
        return {
            "model_uid": res["model_uid"],
            "value": {
                "high_keywords": self._clean_kw_list(parsed.get("high_keywords")),
                "exclude_keywords": self._clean_kw_list(parsed.get("exclude_keywords")),
                "generated_for_domains": [str(d)[:120] for d in domains],
                "prompts": merged_prompts,
                "policy": _normalize_domain_policy(raw_policy),
            },
        }
