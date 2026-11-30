"""内置跨学科权威知识源、领域预设关键词与零成本匹配目录。

在确立人物画像后零 Token 成本即可展开对应领域的权威知识源与关注关键词，
无需每次强制消耗大模型；大模型推荐作为按需增强通道保留。
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

DOMAIN_CATALOG: list[dict[str, Any]] = [
    {
        "id": "switch_network",
        "name": "交换芯片与算力网络",
        "aliases": [
            "交换芯片技术",
            "交换芯片",
            "算力网络",
            "网络互连",
            "光互连",
            "SerDes",
            "CPO",
        ],
        "keywords": [
            "SerDes",
            "224G",
            "448G",
            "CPO",
            "LPO",
            "Tomahawk",
            "UALink",
            "UEC",
            "RoCE",
            "NVLink",
        ],
        "exclude_keywords": ["游戏显卡", "娱乐八卦", "股价涨跌", "促销活动"],
        "sources": [
            {
                "title": "arXiv 计算机架构/网络交换论文流",
                "url": "https://export.arxiv.org/api/query?search_query=(cat:cs.AR+OR+cat:cs.NI)+AND+all:%22switch+architecture%22&sortBy=submittedDate&sortOrder=descending",
                "adapter": "academic_arxiv",
                "interval_hours": 24,
                "keywords": ["switch", "CPO", "interconnect", "RDMA", "congestion"],
                "reason": "跟踪芯片微架构与数据中心网络交换最新学术论文",
            },
            {
                "title": "OCP 官方公告邮件列表",
                "url": "https://ocp-all.groups.io/g/main/rss",
                "adapter": "rss",
                "interval_hours": 24,
                "reason": "订阅 OCP 基金会公开邮件列表，保留公告原文链接",
            },
            {
                "title": "The Next Platform (HPC与AI互连基础设施)",
                "url": "https://www.nextplatform.com/feed/",
                "adapter": "rss",
                "interval_hours": 24,
                "keywords": ["switch", "SerDes", "Ethernet", "InfiniBand", "CPO", "AI cluster"],
                "reason": "覆盖高速交换芯片、超节点互连与大规模 AI 集群一线工程报道",
            },
            {
                "title": "Cisco Data Center 官方技术博客",
                "url": "https://blogs.cisco.com/tag/data-center/feed",
                "adapter": "rss",
                "interval_hours": 24,
                "keywords": ["Silicon One", "Ethernet", "AI", "optics", "fabric"],
                "reason": "交换芯片、光互连与 AI 算力网架构原厂演进口径",
            },
            {
                "title": "Tavily 算力互连与 SerDes/CPO 定向追踪",
                "url": "https://api.tavily.com/search?q=224G+448G+SerDes+CPO+LPO+switch+ASIC+Tomahawk+UALink&topic=news",
                "adapter": "tavily_search",
                "interval_hours": 24,
                "keywords": ["224G", "448G", "SerDes", "CPO", "LPO", "Tomahawk", "UALink"],
                "reason": "全网多 Key 池直搜高速互连、OIF 标准与厂商最新实测发布",
            },
        ],
    },
    {
        "id": "ai_engineering",
        "name": "AI工程与大模型系统",
        "aliases": [
            "AI工程学",
            "AI工程",
            "人工智能",
            "大模型",
            "LLM",
            "Agent",
            "机器学习系统",
        ],
        "keywords": [
            "vLLM",
            "Agent",
            "RAG",
            "Inference",
            "Quantization",
            "KV Cache",
            "Benchmark",
            "MCP",
            "Reasoning",
            "Evaluation",
        ],
        "exclude_keywords": ["AI绘图美女", "Prompt卖课", "股票行情", "网红带货"],
        "sources": [
            {
                "title": "Hugging Face 官方工程博客 RSS",
                "url": "https://huggingface.co/blog/feed.xml",
                "adapter": "rss",
                "interval_hours": 24,
                "keywords": ["inference", "transformers", "agent", "benchmark", "eval"],
                "reason": "开源大模型推理、量化、评测与微调一线实践",
            },
            {
                "title": "arXiv 人工智能与计算语言论文流",
                "url": "https://export.arxiv.org/api/query?search_query=cat:cs.CL+OR+cat:cs.AI&sortBy=submittedDate&sortOrder=descending",
                "adapter": "academic_arxiv",
                "interval_hours": 24,
                "keywords": ["agent", "reasoning", "RAG", "inference", "alignment"],
                "reason": "同步大模型推理、Agent 与检索增强最新论文",
            },
            {
                "title": "vLLM 推理引擎版本发布 (Releases)",
                "url": "https://github.com/vllm-project/vllm/releases.atom",
                "adapter": "git_releases",
                "interval_hours": 24,
                "keywords": ["FP8", "Speculative", "Attention", "CUDA", "ROCm"],
                "reason": "精准追踪主流推理框架版本号、性能特性与架构更新",
            },
            {
                "title": "Tavily AI工程与推理系统定向追踪",
                "url": "https://api.tavily.com/search?q=LLM+inference+vLLM+agent+architecture+benchmark+engineering&topic=news",
                "adapter": "tavily_search",
                "interval_hours": 24,
                "keywords": ["LLM", "inference", "vLLM", "agent", "benchmark"],
                "reason": "跨全网实时捕获框架发布、工程踩坑与量化压测报告",
            },
        ],
    },
    {
        "id": "semiconductor",
        "name": "芯片半导体与先进封装",
        "aliases": [
            "半导体",
            "芯片设计",
            "先进封装",
            "IC设计",
            "HBM",
            "CoWoS",
            "Chiplet",
        ],
        "keywords": [
            "HBM4",
            "CoWoS",
            "Chiplet",
            "UCIe",
            "TSMC",
            "GAA",
            "2nm",
            "Foundry",
            "Interposer",
        ],
        "exclude_keywords": ["股市点评", "概念股推荐", "散户", "营销广告"],
        "sources": [
            {
                "title": "EE Times 电子工程与芯片媒体",
                "url": "https://www.eetimes.com/feed/",
                "adapter": "rss",
                "interval_hours": 24,
                "keywords": ["chiplet", "HBM", "TSMC", "RISC-V", "EDA", "GaN"],
                "reason": "半导体工艺制程、Chiplet 封装与芯片供应链权威媒体",
            },
            {
                "title": "ServeTheHome 硬件与数据中心深度评测",
                "url": "https://www.servethehome.com/feed/",
                "adapter": "rss",
                "interval_hours": 24,
                "keywords": ["ASIC", "GPU", "PCIe", "CXL", "HBM", "NIC"],
                "reason": "服务器芯片、PCIe/CXL 控制器与板级硬件实测报道",
            },
            {
                "title": "Tavily 先进封装与 HBM/UCIe 定向追踪",
                "url": "https://api.tavily.com/search?q=HBM4+CoWoS+UCIe+chiplet+TSMC+GAA+packaging&topic=news",
                "adapter": "tavily_search",
                "interval_hours": 24,
                "keywords": ["HBM4", "CoWoS", "UCIe", "chiplet", "TSMC"],
                "reason": "实时汇总代工厂良率、先进封装路线与标准动态",
            },
        ],
    },
    {
        "id": "clinical_medicine",
        "name": "临床医学与生命科学",
        "aliases": [
            "医学",
            "临床医学",
            "肿瘤学",
            "生物医药",
            "循证医学",
            "药学",
            "生命科学",
        ],
        "keywords": [
            "Phase III",
            "RCT",
            "OS",
            "PFS",
            "FDA",
            "Guideline",
            "NCCN",
            "Biomarker",
            "Immunotherapy",
            "循证",
        ],
        "exclude_keywords": ["养生偏方", "保健品招商", "神医", "医疗广告"],
        "sources": [
            {
                "title": "NEJM 新英格兰医学杂志目录订阅",
                "url": "https://www.nejm.org/action/showFeed?jc=nejm&type=etoc&feed=rss",
                "adapter": "rss",
                "interval_hours": 24,
                "keywords": ["trial", "therapy", "placebo", "survival", "diagnosis"],
                "reason": "顶级临床试验、疗效与安全终点一手原始文献目录",
            },
            {
                "title": "Nature Medicine 官方期刊 RSS",
                "url": "https://www.nature.com/nm.rss",
                "adapter": "rss",
                "interval_hours": 24,
                "keywords": ["clinical", "biomarker", "genomic", "therapy", "cohort"],
                "reason": "转化医学与前沿靶向/免疫治疗突破",
            },
            {
                "title": "The Lancet 柳叶刀杂志 RSS",
                "url": "https://www.thelancet.com/rssfeed/lancet_current.xml",
                "adapter": "rss",
                "interval_hours": 24,
                "keywords": ["randomized", "mortality", "guideline", "screening"],
                "reason": "全球大型随机对照试验与临床指南更新",
            },
            {
                "title": "Tavily 临床试验与指南进展定向追踪",
                "url": "https://api.tavily.com/search?q=clinical+trial+phase+III+guideline+FDA+approval+PubMed&topic=news",
                "adapter": "tavily_search",
                "interval_hours": 24,
                "keywords": ["Phase III", "FDA", "guideline", "PubMed", "approval"],
                "reason": "全网追踪最新三期临床终点报告与 FDA/指南审批动态",
            },
        ],
    },
    {
        "id": "finance_macro",
        "name": "金融研究与宏观投资",
        "aliases": [
            "金融",
            "宏观经济",
            "投资研究",
            "二级市场",
            "量化",
            "资产配置",
        ],
        "keywords": [
            "FOMC",
            "Yield Curve",
            "CPI",
            "Liquidity",
            "Credit Spread",
            "Valuation",
            "Capex",
            "ROE",
        ],
        "exclude_keywords": ["涨停板预测", "带单老师", "币圈喊单", "开户返佣"],
        "sources": [
            {
                "title": "美联储官方政策与新闻订阅 (Fed)",
                "url": "https://www.federalreserve.gov/feeds/press_all.xml",
                "adapter": "rss",
                "interval_hours": 24,
                "keywords": ["FOMC", "monetary", "rate", "reserve", "bank"],
                "reason": "一手央行货币政策、利率决议与金融监管文件",
            },
            {
                "title": "国际清算银行 BIS 研究公告",
                "url": "https://www.bis.org/doclist/all_pressrels.rss",
                "adapter": "rss",
                "interval_hours": 48,
                "keywords": ["liquidity", "stability", "credit", "CBDC", "cross-border"],
                "reason": "全球系统性金融稳定、流动性与央行研究报告",
            },
            {
                "title": "Tavily 宏观流动性与行业资本开支追踪",
                "url": "https://api.tavily.com/search?q=macroeconomic+monetary+policy+credit+spread+capex+earnings&topic=news",
                "adapter": "tavily_search",
                "interval_hours": 24,
                "keywords": ["monetary", "capex", "credit", "CPI", "earnings"],
                "reason": "检索一线机构宏观研报摘要、财报资本开支与信用利差信号",
            },
        ],
    },
    {
        "id": "legal_policy",
        "name": "法律合规与技术政策",
        "aliases": [
            "法律",
            "合规",
            "监管政策",
            "AI治理",
            "数据隐私",
            "知识产权",
        ],
        "keywords": [
            "GDPR",
            "EU AI Act",
            "Compliance",
            "Antitrust",
            "Privacy",
            "NIST",
            "Copyright",
            "Audit",
        ],
        "exclude_keywords": ["法律咨询广告", "婚姻纠纷引流", "八卦花边"],
        "sources": [
            {
                "title": "NIST 网络与标准合规洞察 RSS",
                "url": "https://www.nist.gov/blogs/cybersecurity-insights/rss.xml",
                "adapter": "rss",
                "interval_hours": 48,
                "keywords": ["AI", "privacy", "framework", "risk", "standard"],
                "reason": "美国国家标准局安全合规框架与人工智能风险标准原文",
            },
            {
                "title": "EFF 数字法规与版权治理追踪",
                "url": "https://www.eff.org/rss/updates.xml",
                "adapter": "rss",
                "interval_hours": 48,
                "keywords": ["privacy", "copyright", "AI", "antitrust", "regulation"],
                "reason": "数据合规、开源许可、算法隐私与版权判例动态",
            },
            {
                "title": "Tavily 全球 AI 合规与监管法案追踪",
                "url": "https://api.tavily.com/search?q=AI+regulation+GDPR+compliance+antitrust+privacy+legislation&topic=news",
                "adapter": "tavily_search",
                "interval_hours": 24,
                "keywords": ["AI Act", "GDPR", "compliance", "antitrust", "privacy"],
                "reason": "覆盖中欧美最新监管执法案例、合规指引与立法进展",
            },
        ],
    },
    {
        "id": "systems_cloud",
        "name": "基础软件与云原生系统",
        "aliases": [
            "基础软件",
            "云原生",
            "分布式系统",
            "数据库",
            "操作系统",
            "内核",
            "后端架构",
        ],
        "keywords": [
            "Kubernetes",
            "Rust",
            "eBPF",
            "Raft",
            "LSM",
            "NVMe",
            "io_uring",
            "OLAP",
            "Latency",
        ],
        "exclude_keywords": ["培训班招生", "面试八股文", "软文推广"],
        "sources": [
            {
                "title": "Kubernetes 官方技术博客 RSS",
                "url": "https://kubernetes.io/feed.xml",
                "adapter": "rss",
                "interval_hours": 24,
                "keywords": ["scheduler", "networking", "CRD", "security", "GPU"],
                "reason": "云原生编排、网络插件、GPU 调度与安全机制权威更新",
            },
            {
                "title": "Rust 语言版本发布 (Releases)",
                "url": "https://github.com/rust-lang/rust/releases.atom",
                "adapter": "git_releases",
                "interval_hours": 48,
                "keywords": ["async", "const", "compiler", "memory", "target"],
                "reason": "系统级编程语言工具链与内存安全生态演进",
            },
            {
                "title": "Tavily 分布式存储与内核架构追踪",
                "url": "https://api.tavily.com/search?q=distributed+database+storage+eBPF+Linux+kernel+io_uring&topic=news",
                "adapter": "tavily_search",
                "interval_hours": 24,
                "keywords": ["database", "storage", "eBPF", "kernel", "io_uring"],
                "reason": "全网检索分布式引擎架构演进、数据库基准与内核新特性",
            },
        ],
    },
    {
        "id": "energy_robotics",
        "name": "新能源与具身智能制造",
        "aliases": [
            "新能源",
            "机器人",
            "具身智能",
            "自动驾驶",
            "储能",
            "电池",
            "智能制造",
        ],
        "keywords": [
            "VLA",
            "Sim2Real",
            "Solid-state Battery",
            "BMS",
            "End-to-end",
            "Actuator",
            "LFP",
            "LiDAR",
        ],
        "exclude_keywords": ["买车优惠", "试驾软文", "股价涨停", "车展八卦"],
        "sources": [
            {
                "title": "arXiv 机器人与控制论文流 (cs.RO)",
                "url": "https://export.arxiv.org/api/query?search_query=cat:cs.RO&sortBy=submittedDate&sortOrder=descending",
                "adapter": "academic_arxiv",
                "interval_hours": 24,
                "keywords": ["humanoid", "VLA", "manipulation", "navigation", "sim2real"],
                "reason": "实时跟踪具身智能、操作策略与机器人感知规划前沿论文",
            },
            {
                "title": "IEEE Spectrum 机器人与工业动态",
                "url": "https://spectrum.ieee.org/feeds/topic/robotics.rss",
                "adapter": "rss",
                "interval_hours": 24,
                "keywords": ["robot", "actuator", "battery", "autonomous", "sensor"],
                "reason": "IEEE 官方工程视角下的机器人硬件、传感与能源突破",
            },
            {
                "title": "Tavily 具身智能与固态电池定向追踪",
                "url": "https://api.tavily.com/search?q=embodied+AI+humanoid+robotics+solid+state+battery+autonomous&topic=news",
                "adapter": "tavily_search",
                "interval_hours": 24,
                "keywords": ["embodied AI", "humanoid", "solid state battery", "autonomous"],
                "reason": "汇聚国内外机器人量产进展、电池能量密度与自动驾驶里程碑",
            },
        ],
    },
]


def list_catalog_domains() -> list[dict[str, Any]]:
    """返回内置领域概要（供前端快选芯片与预览使用）。"""
    return [
        {
            "id": d["id"],
            "name": d["name"],
            "keywords": list(d["keywords"]),
            "source_count": len(d["sources"]),
        }
        for d in DOMAIN_CATALOG
    ]


def _match_catalog_entry(user_domain: str) -> dict[str, Any] | None:
    target = (user_domain or "").strip().lower()
    if not target:
        return None
    best: dict[str, Any] | None = None
    best_score = 0
    for cat in DOMAIN_CATALOG:
        terms = [cat["name"], *cat["aliases"], *cat["keywords"]]
        score = 0
        for t in terms:
            tl = t.lower()
            if target == tl:
                score = max(score, 100)
            elif tl in target or target in tl:
                score = max(score, 40 + len(tl))
        if score > best_score:
            best_score = score
            best = cat
    return best if best_score >= 40 else None


def match_catalog_for_domains(
    domains: list[str], *, existing_urls: set[str] | None = None
) -> dict[str, Any]:
    """零 Token 成本：根据人物画像领域匹配内置权威知识源与预设关键词。"""
    clean_domains = [str(d).strip() for d in domains if str(d).strip()]
    seen_urls: set[str] = set(existing_urls or ())
    sources: list[dict[str, Any]] = []
    preset_keywords: list[str] = []
    exclude_keywords: list[str] = []
    matched_ids: list[str] = []

    for user_dom in clean_domains:
        cat = _match_catalog_entry(user_dom)
        if cat is not None:
            if cat["id"] not in matched_ids:
                matched_ids.append(cat["id"])
            for kw in cat["keywords"]:
                if kw not in preset_keywords:
                    preset_keywords.append(kw)
            for ex in cat["exclude_keywords"]:
                if ex not in exclude_keywords:
                    exclude_keywords.append(ex)
            for src in cat["sources"]:
                if src["url"] in seen_urls:
                    continue
                seen_urls.add(src["url"])
                sources.append(
                    {
                        "id": f"cat-{cat['id']}-{len(sources) + 1}",
                        "title": src["title"],
                        "url": src["url"],
                        "domain": user_dom,
                        "adapter": src["adapter"],
                        "interval_hours": int(src.get("interval_hours", 24)),
                        "keywords": list(src.get("keywords") or []),
                        "reason": src["reason"],
                        "selected": True,
                        "origin": "builtin_catalog",
                    }
                )
        else:
            # 未命中内置目录的自定义领域：零成本合成一条 Tavily 定向检索源
            synth_url = (
                f"https://api.tavily.com/search?q={quote(user_dom)}&topic=news"
            )
            if synth_url not in seen_urls:
                seen_urls.add(synth_url)
                sources.append(
                    {
                        "id": f"cat-custom-{len(sources) + 1}",
                        "title": f"关键词追踪「{user_dom}」",
                        "url": synth_url,
                        "domain": user_dom,
                        "adapter": "tavily_search",
                        "interval_hours": 24,
                        "keywords": [user_dom],
                        "reason": "自定义领域内置自动生成的全网关键词追踪源（零模型开销）",
                        "selected": True,
                        "origin": "builtin_catalog",
                    }
                )
            if user_dom not in preset_keywords:
                preset_keywords.append(user_dom)

    return {
        "sources": sources,
        "preset_keywords": preset_keywords,
        "exclude_keywords": exclude_keywords,
        "matched_catalog_ids": matched_ids,
    }
