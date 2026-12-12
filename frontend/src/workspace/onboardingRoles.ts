import type { Persona } from "./Onboarding";
import type { DiscoveryDirection } from "./DiscoveryProfileEditor";

export type RoleTemplate = {
  id: string;
  occupation: string;
  shortName: string;
  goal: string;
  depth: Persona["depth"];
  topics: readonly (readonly [id: string, fallback: string])[];
  focus: string;
  terms: string[];
  avoidTerms: string[];
  evidence: DiscoveryDirection["evidence"];
};

export const roleTemplates: readonly RoleTemplate[] = [
  {
    id: "llm",
    occupation: "AI / 大模型工程师",
    shortName: "AI 工程师",
    goal: "比较长上下文和高并发条件下的推理成本与尾延迟",
    depth: "expert",
    topics: [["llm_systems", "大模型与推理系统"], ["ml_research", "机器学习研究"]],
    focus: "推理吞吐与长上下文成本",
    terms: ["KV cache", "推理吞吐", "首字延迟", "continuous batching"],
    avoidTerms: ["工具盘点", "无基准跑分"],
    evidence: "measurement",
  },
  {
    id: "software",
    occupation: "软件 / 平台工程师",
    shortName: "软件工程师",
    goal: "了解工程实践里被实证验证过的架构、测试和代码质量方法",
    depth: "practical",
    topics: [["software_eng", "软件工程"], ["systems_cloud", "系统与云原生"]],
    focus: "工程实践的实证与取舍",
    terms: ["可靠性", "代码审查", "可观测性", "技术债"],
    avoidTerms: ["框架口水战", "无数据经验帖"],
    evidence: "any",
  },
  {
    id: "perception",
    occupation: "视觉 / 语言算法研究员",
    shortName: "算法研究员",
    goal: "跟踪视觉与语言模型的新方法、评测设置和复现细节",
    depth: "expert",
    topics: [["computer_vision", "计算机视觉"], ["nlp", "自然语言处理"]],
    focus: "视觉与语言模型的方法与评测",
    terms: ["benchmark", "ablation", "多模态", "数据集"],
    avoidTerms: ["刷榜标题党", "无代码复现"],
    evidence: "primary",
  },
  {
    id: "hardware",
    occupation: "芯片与硬件架构师",
    shortName: "硬件架构师",
    goal: "评估 Chiplet 互连带宽、封装功耗与量产约束之间的取舍",
    depth: "expert",
    topics: [["chips_packaging", "芯片与先进封装"], ["network_interconnect", "网络与互连"]],
    focus: "Chiplet 与先进封装的工程取舍",
    terms: ["Chiplet", "UCIe", "HBM", "先进封装"],
    avoidTerms: ["概念炒作", "新品传闻"],
    evidence: "measurement",
  },
  {
    id: "research",
    occupation: "科研学者 / 博士生",
    shortName: "科研人员",
    goal: "比较新型储能材料的实验条件、可重复性和负结果",
    depth: "expert",
    topics: [["chem_materials", "化学与材料"], ["energy_storage", "新能源与储能"]],
    focus: "储能材料实验与可重复性",
    terms: ["电极材料", "循环寿命", "electrolyte", "reproducibility"],
    avoidTerms: ["科普转载", "突破性新闻稿"],
    evidence: "primary",
  },
  {
    id: "medicine",
    occupation: "临床医学 / 生物医药",
    shortName: "临床研究者",
    goal: "追踪临床研究的入组人群、主要终点及不良事件报告",
    depth: "expert",
    topics: [["clinical_medicine", "临床医学"], ["bio_life", "生命科学与生物医药"]],
    focus: "临床研究的终点与适用人群",
    terms: ["随机对照", "主要终点", "adverse events", "real-world evidence"],
    avoidTerms: ["保健品营销", "未经证实的疗效"],
    evidence: "primary",
  },
  {
    id: "markets",
    occupation: "宏观与投研分析",
    shortName: "投研分析师",
    goal: "用可追溯的数据辨别利率预期与信用条件如何传导到实体经济",
    depth: "expert",
    topics: [["econ_macro", "经济学与宏观研究"], ["investing_quant", "投资研究与量化金融"]],
    focus: "利率、信用与政策传导",
    terms: ["信用利差", "货币政策", "yield curve", "credit conditions"],
    avoidTerms: ["荐股", "无数据解读"],
    evidence: "primary",
  },
  {
    id: "product",
    occupation: "产品与设计负责人",
    shortName: "产品负责人",
    goal: "找到有用户研究和上线指标支撑的复杂工作台设计案例",
    depth: "practical",
    topics: [["product_design", "产品与设计"]],
    focus: "复杂工作台的研究与交互决策",
    terms: ["可用性测试", "用户研究", "information architecture", "workflow"],
    avoidTerms: ["趋势盘点", "纯视觉案例"],
    evidence: "any",
  },
  {
    id: "policy",
    occupation: "科技政策与法律",
    shortName: "政策研究者",
    goal: "跟踪 AI 治理立法、执法案例与合规义务的变化",
    depth: "practical",
    topics: [["tech_policy_ai", "科技政策与 AI 治理"], ["law_regulation", "法律与监管"]],
    focus: "AI 治理条文与执行案例",
    terms: ["AI 治理", "监管指南", "AI Act", "enforcement"],
    avoidTerms: ["无出处评论", "标题党"],
    evidence: "primary",
  },
];

export const depthLabels: Record<Persona["depth"], string> = {
  overview: "概览理解",
  practical: "专业实践",
  expert: "深入研究",
};

export function roleExample(role: RoleTemplate) {
  return `我目前的角色是${role.occupation}。我关注${role.focus}，希望${role.goal}。希望减少${role.avoidTerms.join("和")}。`;
}
