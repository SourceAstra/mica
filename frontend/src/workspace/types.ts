export type ItemStatus =
  | "pending_review"
  | "excerpt_reviewed"
  | "ai_anchored"
  | "text_unavailable"
  | "metadata_only"
  | "withdrawn"
  | "archived";

export type MaterialCounts = { pending: number; ready: number; no_text: number; failed: number };
export type MaterialProcessingResult = {
  status: "pending" | "ready" | "no_text" | "failed";
  updated_at: string | null;
  method?: "local_extract";
  language?: string;
  target_language?: string;
  language_mode?: "source" | "model";
  model_uid?: string;
  language_note?: string;
  excerpts?: { text: string; start_line: number; end_line: number }[];
  error?: string;
};

export type OutputLanguageSettingsRecord = {
  value: { version: 1; language: string; private_model_uid: string };
  revision_id: string;
  updated_at: string | null;
  options: { id: string; label: string }[];
  default_titles?: Partial<Record<OutputKind | "impact" | "qa_note", string>>;
};

export type ItemCuration = {
  disposition: "core" | "keep" | "review" | "merge" | "archive";
  reason: string;
  canonical_item_id: string | null;
  batch_id: string;
};

export type ReadingRating = "high_value" | "medium_value" | "no_value";

export type UnifiedFeedbackVerdict =
  | "high_value"
  | "useful"
  | "too_shallow"
  | "known"
  | "irrelevant";

export type ReadingEvaluation = {
  article_key: string;
  target_type: string;
  target_id: string;
  visibility: "public_source" | "local_only";
  verdict?: UnifiedFeedbackVerdict;
  rating: ReadingRating;
  reason: string;
  reason_code?: string | null;
  reading_claim_id?: string | null;
  concepts: string[];
  domain: string;
  topic_branch: string;
  taste_applied: boolean;
  created_at: string;
  updated_at: string;
};

export type EvaluationSummary = Pick<ReadingEvaluation, "rating" | "reason"> &
  Partial<ReadingEvaluation>;

export type LearningReference = {
  id?: string | null;
  candidate_id?: string | null;
  title: string;
  url?: string | null;
  verdict?: string;
  reason?: string;
};

export type SleepSearchAction = {
  id: string;
  run_day?: string;
  direction_id?: string;
  direction_name?: string;
  profile_revision?: string | null;
  current_query?: string;
  query: string;
  reason?: string;
  status: string;
  imported: number;
  useful: number;
  high_value: number;
  adopted?: number;
  error?: string | null;
  feedback_refs?: LearningReference[];
  trial?: { independent: number; judged: number; qualified: number; error?: string } | null;
};

type PreferenceReplay = {
  status: "pending" | "no_gain" | "improved" | "rejected";
  evaluated: number;
  matched?: number;
};

export type SleepChangeLog = {
  rule_replay?: Record<string, PreferenceReplay>;
  sleep_day?: string;
  from_revision?: number;
  to_revision?: number;
  rolled_back_to?: number;
  reviewed_articles?: (LearningReference & { rating?: string; feedback_id?: string })[];
  concepts_added_prefer?: string[];
  concepts_added_suppress?: string[];
  depth_changes?: Array<{ topic: string; before: number; after: number; reason?: string }>;
  rules_added?: Array<{ id: string; polarity: "prefer" | "suppress"; text: string; evidence?: string }>;
  rules_removed?: Array<{ id: string; text: string }>;
  searches_spawned?: Array<{ query: string; reason?: string }>;
  hosts_promoted?: string[];
  hosts_demoted?: string[];
  calibration_changes?: number;
  effective_changes?: number;
  replay_gate?: {
    evaluated?: number;
    skipped?: boolean;
    baseline_score?: number;
    final_score?: number;
    gain?: number;
    kept_calibration?: boolean;
    rejected_terms?: string[];
  };
};

export type TasteModelSource =
  | "bootstrap"
  | "realtime_feedback"
  | "sleep_consolidation"
  | "manual_edit"
  | "rollback";

export type TasteHistoryEntry = {
  revision: number;
  source: TasteModelSource | string;
  created_at: string;
  signal_count_30d: number;
  change_log?: SleepChangeLog;
  acknowledged_at?: string | null;
};

export type Item = {
  id: string;
  revision_id: string;
  title: string;
  filename: string;
  primary_topic: string;
  topics?: string[];
  media_type: string;
  origin?: "user_provided" | "feed_metadata" | "external_readonly" | "studio_derived";
  origin_url?: string | null;
  visibility: "local_only" | "public_source";
  license_status?: string;
  created_at: string;
  updated_at: string;
  status: ItemStatus;
  trust_tier?: "ai_anchored" | "human_verified";
  anchor_confidence?: "exact" | "fuzzy";
  summary: string;
  material?: MaterialProcessingResult;
  text_extraction?: { method: "mupdf" | "offline_ocr" };
  excerpt: string | null;
  size_bytes: number;
  source_sha256: string;
  start_line: number | null;
  end_line: number | null;
  curation?: ItemCuration;
  evaluation?: ReadingEvaluation | null;
};

export type OutputKind =
  | "creation_studio"
  | "research_memo"
  | "comparison"
  | "decision_record"
  | "briefing";

export type OutputReference = {
  type: "knowledge_page" | "item" | "note";
  id: string;
  title: string;
  domain?: string;
  source_item_id?: string | null;
  media_type?: string;
  origin?: string;
  origin_url?: string;
  text_chars?: number;
  excerpt?: string;
  trust_tier?: "human_verified" | "ai_anchored" | "archived_vault";
  visibility?: "public_source" | "local_only";
};

export type Output = {
  id: string;
  revision_id: string;
  title: string;
  kind: OutputKind;
  source_id: string | null;
  created_at: string;
  updated_at: string;
  author_mode?: "manual" | "ai";
  ai_draft_state?: "pending" | "done" | "failed" | null;
  references?: OutputReference[];
  revision_count?: number;
  char_count?: number;
  excerpt?: string;
  release_count?: number;
  variant_count?: number;
  published_count?: number;
  has_local_source?: boolean;
  open_impact_count?: number;
  claim_ref_count?: number;
};

export type Workspace = {
  items: Item[];
  outputs: Output[];
  domains: string[];
  item_count: number;
  review_count: number;
  output_count: number;
};

export type VerificationCheck = {
  dimension: string;
  status: "PASS" | "FAIL" | "UNKNOWN" | "CONFLICT" | "NOT_APPLICABLE";
  severity: "info" | "warning" | "block";
  reason: string;
  rule_version: string;
};

export type VerificationResult = {
  id: string;
  policy: string;
  factual_verdict: string;
  access_verdict: string;
  distribution_verdict: string;
  decision: "allow" | "review" | "block";
  checks: VerificationCheck[];
  created_at: string;
};

export type KnowledgeEntry = {
  id: string;
  revision_id: string;
  base_revision_id?: string | null;
  title: string;
  primary_topic: string;
  topics?: string[];
  branch?: string;
  version_tag?: string;
  excerpt: string;
  conditions: string;
  sections?: {
    mechanism: string;
    solutions_conditions: string;
    tradeoffs: string;
    open_questions: string;
  };
  claims?: {
    claim_id: string;
    subject: string;
    assertion: string;
    qualifiers: string;
    source_family_id: string;
    is_key: boolean;
  }[];
  source_item_id: string;
  source_revision_id: string;
  source_sha256: string;
  source_family_id?: string;
  start_line: number;
  end_line: number;
  updated_at: string;
  status: "active" | "disputed" | "retracted";
  change_kind: string;
  phase?: "baseline" | "baseline_recent" | "steady";
  visibility: "local_only" | "public_source";
  verification_id?: string;
  verification_decision?: string;
  factual_verdict?: string;
  trust_tier?: "ai_anchored" | "human_verified";
  usage?: {
    total: number;
    output_count: number;
    answer_count: number;
    mcp_count: number;
    weight_sum: number;
  };
  seq?: number;
};

export type KnowledgeDiff = {
  page_id: string;
  title: string;
  domain: string;
  base_release_id: string | null;
  current_release_id: string;
  change_kind: string;
  phase: string;
  status: string;
  conditions_before: string | null;
  conditions_after: string;
  excerpt_before: string | null;
  excerpt_after: string;
  section_diffs: { section: string; label: string; before: string; after: string }[];
  claim_diffs: {
    claim_id: string;
    target_claim_id: string | null;
    is_key: boolean;
    before_assertion: string | null;
    after_assertion: string;
    before_qualifiers: string | null;
    after_qualifiers: string;
  }[];
};

export type UserNote = {
  id: string;
  title: string;
  body: string;
  topic: string;
  citations: {
    page_id?: string;
    source_item_id?: string;
    url?: string;
    title?: string;
    excerpt?: string;
    start_line?: number;
    end_line?: number;
    /** 伴读来源目标身份（保存伴读笔记时注入），供回链与重开双栏伴读。 */
    reading_target_type?: "candidate" | "item" | "knowledge_page";
    reading_target_id?: string;
  }[];
  bookmarked: boolean;
  created_at: string;
  updated_at: string;
};

export type LicensedAdapter = "scopus_api" | "wos_starter" | "ieee_xplore";

export type SourceAdapter =
  | "rss"
  | "web"
  | "academic_arxiv"
  | "openalex"
  | "pubmed_eutils"
  | "git_releases"
  | "tavily_search"
  | LicensedAdapter
  | (string & {});

export type ProfessionalProvider = {
  adapter: LicensedAdapter;
  title: string;
  access: string;
  documentation: string;
  accepts_institution_token: boolean;
  key_configured: boolean;
  institution_token_configured: boolean;
};

export type ResearchPreset = {
  id: string;
  domain: string;
  aliases: string[];
  category: string;
  topic: string;
  adapters: LicensedAdapter[];
};

export type ProfessionalSources = {
  providers: ProfessionalProvider[];
  presets: ResearchPreset[];
};

export type SourceTier = "primary" | "authority" | "official" | "vendor" | "search";

export type SourceKind =
  | "topic"
  | "journal_toc"
  | "preprint"
  | "proceedings"
  | "working_paper"
  | "standard"
  | "release"
  | "news"
  | "blog"
  | "search";

export type SourceProbeSample = {
  title: string;
  url?: string;
  published_at?: string | null;
};

export type SourceProbeResult = {
  ok: boolean;
  item_count: number;
  latest_published_at?: string | null;
  fresh?: boolean;
  sample_titles?: SourceProbeSample[];
  fit_score?: number | null;
  error?: string;
  resolved_url?: string;
  resolved_adapter?: SourceAdapter;
  suggested_title?: string;
  latency_ms?: number;
};

export type WebListRules = {
  item_selector: string;
  link_selector?: string;
  title_selector?: string;
  date_selector?: string;
  excerpt_selector?: string;
  url_path_prefix?: string;
  encoding?: string;
};

export type FeedSource = {
  id: string;
  revision_id: string;
  title: string;
  url: string;
  domain: string;
  status: "pending" | "ready" | "active" | "paused";
  adapter: SourceAdapter;
  web_list?: WebListRules;
  tier?: SourceTier | "";
  source_kind?: SourceKind | "";
  origin?: string;
  max_age_days?: number | null;
  locked: boolean;
  failures: number;
  interval_hours: number;
  keywords?: string[];
  last_error: string | null;
  last_run_at: string | null;
  next_run_at: string | null;
  sampled_at: string | null;
  entry_count: number;
  startup_status?: "queued" | "running" | "retry" | "complete" | "failed" | "cancelled";
  startup_error?: string | null;
  startup_next_attempt_at?: string | null;
  usage?: {
    recent_candidates_8w: number;
    usage_score: number;
    low_freq_protected: boolean;
    evaluation_status: string;
  };
};

export type SourceCandidate = {
  id: string;
  title: string;
  url: string;
  published_at: string | null;
  publication_date_source?: string | null;
  seen_at: string;
};

export type IntelligenceView = "intelligence" | "pending" | "needs_excerpt" | "filtered";
export type DiscoveryDateRange = "today" | "3d" | "7d" | "30d" | "all";

export type IntelligenceBrief = {
  core_claim?: string;
  core_result?: string;
  version: 1 | 2 | 3 | 4 | 5;
  title: string;
  summary: string;
  method: "model" | "source";
  language?: string;
  language_mode?: "model" | "source";
  topic: string;
  key_points: string[];
  relevance?: number;
  novelty?: number;
  depth?: number;
  signal_type?: string;
  why_you?: string;
  evidence_level?: "primary" | "secondary" | "noise";
  topic_branch?: string;
  knowledge_delta?: "new_evidence" | "data_update" | "counter_evidence" | "routine";
  metrics?: string[];
};

export type CandidateAnalysis = {
  stage: "unprocessed" | "passed" | "filtered";
  substage: "needs_excerpt" | "pending" | "model" | "source" | "rule_filtered" | "model_filtered";
  why_you: string;
  relevance?: number | null;
  novelty?: number | null;
  depth?: number | null;
  signal_type?: string;
  evidence_level?: string;
  topic_branch?: string;
  knowledge_delta?: string;
  metrics?: string[];
};

export type CandidateSignalLink = {
  cluster_id: string;
  day: string;
  tier: "T0" | "T1" | "T2" | "T3";
  score: number;
  is_exploration: boolean;
  is_headline: boolean;
  kept_item_id: string | null;
  dismissed: boolean;
};

export type DiscoveryPaper = {
  candidate_id: string;
  downloaded: boolean;
  item_id: string | null;
};

export type DiscoveryFunnel = {
  range: DiscoveryDateRange;
  day: string;
  today: string;
  timezone: string;
  raw_total: number;
  unprocessed: number;
  pending: number;
  needs_excerpt: number;
  filtered: number;
  analyzed_passed: number;
  signal_clusters: number;
  headline_clusters: number;
  explore_clusters: number;
};

export type DiscoveryCandidate = SourceCandidate & {
  reading_claim?: ReadingCardClaim | null;
  source_id: string;
  source_title: string;
  domain: string;
  adapter: FeedSource["adapter"];
  status: "pending" | "selected" | "filtered";
  view: IntelligenceView;
  reason: string | null;
  screened_at: string | null;
  model_uid: string | null;
  collected_day: string;
  excerpt: string;
  excerpt_kind: "" | "feed" | "web" | "search";
  brief: IntelligenceBrief | null;
  analysis?: CandidateAnalysis;
  signal?: CandidateSignalLink | null;
  kept_item_id?: string | null;
  kept_topics?: string[];
  evaluation?: EvaluationSummary | null;
  user_verdict?: SignalCluster["user_verdict"];
  paper?: DiscoveryPaper | null;
  /** 原件是否已在本地；false 时入库前要先取回（缺省视为已就绪） */
  original_ready?: boolean;
  excerpt_processing?: {
    attempts: number; next_attempt_at: string | null; last_attempt_at: string | null;
    error: string | null; exhausted: number | boolean;
  } | null;
  taste_revision?: number | null;
  taste_effect?: { direction_id?: string; direction_status?: string; direction_reason?: string; feedback_refs?: LearningReference[] } | null;
};

export type SourceSuggestion = Pick<
  FeedSource, "id" | "title" | "domain" | "url" | "adapter" | "interval_hours" | "keywords" | "tier" | "source_kind" | "origin" | "web_list"
> & {
  reason: string;
  profile_query?: boolean;
  selected: boolean;
  tags?: string[];
  requires_search_key?: boolean;
  key_configured?: boolean | null;
  provider?: string;
  probe?: SourceProbeResult;
  learning_refs?: LearningReference[];
  learning_reason?: string;
  query_version?: string;
};

export type DiscoveryCollection = {
  enabled: boolean;
  times: string[];
  auto_recommend?: boolean;
};

export type DiscoveryPolicy = {
  version: 1;
  timezone: string;
  collection: DiscoveryCollection;
  sleep?: {
    enabled: boolean;
    time: string;
    use_model?: boolean;
    auto_search?: boolean;
    tuning_enabled?: boolean;
    domain_search?: string[];
  };
};

export type DiscoveryScreeningProgress = {
  phase: "preparing" | "screening" | "supplementing" | "finalizing";
  updated_at: string;
  processed: number; generated: number; filtered: number; evaluated: number; round_limit: number;
  /** 本轮真实工作量（已处理+待筛，上限封顶）；旧记录缺省时前端回退 round_limit */
  round_total?: number;
  supplemented: number; excerpt_failed: number; deferred: number;
  mode?: "model" | "rules";
  error?: string | null;
  budget_exhausted?: boolean;
};

export type DiscoveryProcessingResult = {
  processed: number; generated: number; filtered: number; missing_excerpt: number;
  supplemented: number; failed: number; started: boolean; running: boolean;
  error: string | null; retry_at: string | null; reason?: string;
  model_uid?: string; interrupted?: boolean; waiting_for_model?: boolean; budget_exhausted?: boolean;
  deferred_only?: boolean;
  auto_resume?: boolean; retry_limit_reached?: boolean;
  paused_pending?: number; excerpt_exhausted?: number;
  excerpt_blocker?: "disabled" | null;
  /** 用户主动停止了本轮萃取（区别于租约丢失等被动中断）。 */
  cancelled?: boolean;
  pending?: number; has_more?: boolean; manual?: boolean; progress?: DiscoveryScreeningProgress;
  started_at?: string; token?: string;
  finished_at?: string; next_material_retry_at?: string | null;
};

type DiscoveryJob<Result> = {
  started_at: string;
  finished_at: string | null;
  running: boolean;
  error: string | null;
  result: Partial<Result>;
  retry_at?: string | null;
  attempts?: number;
};

export type DiscoveryCollectionStatus = {
  running: boolean;
  total: number;
  completed: number;
  imported_count: number;
  failed_sources: number;
  started_at: string;
  finished_at: string | null;
  cancelled?: boolean;
};

export type DiscoveryScreeningStatus = {
  screening: DiscoveryJob<DiscoveryProcessingResult> | null;
  collection?: DiscoveryCollectionStatus | null;
  timezone: string;
  automatic_enabled: boolean;
  model_ready?: boolean;
};

export type DiscoveryCollectionToday = {
  day: string;
  timezone: string;
  enabled_sources: number;
  successful_sources: number;
  failed_sources: number;
  running_sources: number;
  new_candidates: number;
  pending_candidates: number;
  latest_run_at: string | null;
};

export type DiscoveryOverview = {
  revision_id: string;
  value: DiscoveryPolicy;
  jobs: {
    recommend?: DiscoveryJob<{ sources: SourceSuggestion[]; model_uid: string; generated_at: string; budget_exhausted: boolean }>;
    screening?: DiscoveryJob<DiscoveryProcessingResult>;
  };
  last_collection: { title: string; last_run_at: string; last_error: string | null } | null;
  collection_today: DiscoveryCollectionToday;
  source_suggestions?: SourceSuggestion[];
  source_decisions?: { url: string; state: "dismissed" | "revoked"; changed_at: string }[];
  sleep_run?: SleepLearning | null;
};

export type SleepLearning = {
    day: string;
    running: boolean;
    status?: "no_evidence" | "reviewed" | "rules_only" | "degraded_no_llm" | "invalid_model_review" | "model_interrupted"
      | "partially_reviewed" | "input_budget_insufficient"
      | "model_authorization_revoked" | "failed";
    retry_at?: string | null;
    ingested?: number;
    changed?: number;
    error?: string;
    articles?: number;
    pending_after?: number;
    pending_now?: number;
    effective_changes?: number;
    calls_budget?: number;
    input_budget_tokens?: number;
    replay_gate?: SleepChangeLog["replay_gate"];
    input_tokens?: number | null;
    output_tokens?: number | null;
    valuable: number;
    high: number;
    low: number;
    deeper: number;
    high_value?: number;
    medium_value?: number;
    no_value?: number;
    taste_revision?: number | null;
    change_log?: SleepChangeLog;
    direction_diagnostics_error?: string;
    direction_diagnostics?: {
      profile_revision: string | null;
      items: Array<{
        direction_id: string;
        name: string;
        domain: string;
        query: string;
        status: "unbound" | "ambiguous" | "inactive" | "insufficient" | "observed" | "shortfall" | "collection_failure" | "insufficient_feedback" | "healthy" | string;
        classification?: string;
        collected_unique?: number;
        screened_unique?: number;
        evaluated_unique?: number;
        positive_unique?: number;
        collection_errors?: number;
        suggestion: string;
        proposed_query?: string;
        source_error?: string;
        action_id?: string;
        action_status?: string;
        windows?: DirectionYieldWindow[];
        previous?: { query: string; windows: DirectionYieldWindow[] };
        samples?: LearningReference[];
      }>;
    };
    source_diagnostics?: Array<{
      source_id: string;
      title: string;
      locked: boolean;
      judged: number;
      filtered: number;
      duplicates: number;
      ci: number;
      query: string;
      suggestion: string;
      samples: Array<{ title: string; reason: string }>;
    }>;
    searches: SleepSearchAction[];
};

export type DirectionYieldWindow = {
  start: string;
  end: string;
  judged: number;
  qualified: number;
  pending: number;
  duplicates: number;
  positive: number;
  negative: number;
  known?: number;
  shallow?: number;
  adopted?: number;
};

export type DiscoveryQuerySuggestion = {
  profileRevision: string;
  directionId: string;
  currentQuery: string;
  proposedQuery: string;
};

export type DomainBranch = {
  id: string;
  domain: string;
  name: string;
  locked: boolean;
  baseline_page_id: string | null;
  created_at: string;
  keywords: string[];
  base_terms: string[];
  archived?: boolean;
  archived_at?: string | null;
  finding_count?: number;
  unkept_count?: number;
  latest_finding_at?: string;
  has_synthesis?: boolean;
  synthesized_at?: string;
  column_name?: string;
  subtopic_title?: string;
};

export type QuestionMatch =
  | (KnowledgeEntry & { source_type?: "knowledge_page" })
  | {
      id: string;
      revision_id: string;
      source_type: "item";
      title: string;
      primary_topic: string;
      excerpt?: string;
      status?: string;
    };

export type QuestionProbe = {
  id: string;
  revision_id: string;
  text: string;
  keyword: string;
  public_query: string;
  domain: string;
  origin: "user" | "qa_miss" | "studio_gap";
  status: string;
  demand_state:
    | "suggested"
    | "active"
    | "satisfied"
    | "insufficient"
    | "dismissed"
    | "closed";
  matches: QuestionMatch[];
  satisfied_by: string[];
  cooldown_until: string | null;
  suppressed_until: string | null;
  answer?: { knowledge_id: string; knowledge_revision_id: string; title?: string };
  updated_at: string;
};

export type InboxEntry = {
  item_ref: string;
  category: string;
  title: string;
  risk: "low" | "medium" | "high";
  impact_score: number;
  what_to_decide: string;
  why_you: string;
  consequence_if_ignored: string;
  default_action_and_deadline: string;
  route_hint: string;
  target_id: string;
  created_at: string;
  mobile_kind?: "link" | "file";
  mobile_status?: "pending" | "captured" | string;
  is_private?: boolean;
  restricted?: boolean;
  file_name?: string;
  media_type?: string;
  note?: string;
  captured_char_count?: number;
  url?: string;
  content?: string;
  channel_id?: string;
  fail_reason?: string;
};

export type StudioIdea = {
  id: string;
  title: string;
  angle: string;
  domain: string;
  origin: string;
  reason: string;
  score: number;
  readiness: {
    status: string;
    covered: number | null;
    required: number | null;
    doc_type?: "tech_doc" | "wechat_article" | "architecture_rfc" | "comparison";
  };
  knowledge_refs: {
    type?: "knowledge_page" | "item";
    id?: string;
    item_id?: string;
    page_id?: string | null;
    revision_id?: string;
    title: string;
    trust_tier?: string;
  }[];
  gaps: string[];
  saved: boolean;
  dismissed: boolean;
  research_state: string;
  pool: "backup" | "temp";
  expires_at: string | null;
  project_ref: string | null;
  updated_at: string;
};

export type ImpactNotice = {
  id: string;
  output_id: string;
  output_title: string;
  release_id: string;
  delta_id: string;
  page_id: string;
  severity: "high" | "medium" | "low";
  status: "open" | "marked_valid" | "dismissed";
  valid_reason: string;
  created_at: string;
};

export type ChannelVariant = {
  id: string;
  output_id: string;
  release_id: string;
  channel: "wechat_official_account" | "markdown_blog" | "weibo";
  title: string;
  body: string;
  status: string;
  preflight: { passed?: boolean; issues?: string[]; checked_at?: string };
  approval: { account_label?: string; approved_at?: string; published_manually_at?: string; wechat_app_id?: string };
  updated_at: string;
};

export type Connector = {
  id: string;
  name: string;
  adapter: "markdown" | "obsidian" | "astrawiki";
  scope_ref: string;
  status: string;
  last_probe_at: string | null;
  last_scan_at: string | null;
  last_error: string | null;
};

export type ProviderPreset = {
  id: string;
  name: string;
  provider: string;
  protocol: "openai" | "anthropic" | "ollama";
  base_url: string;
  default_env: string;
  default_user_agent?: string;
  default_model_id?: string;
  offer_label?: string;
  offer_url?: string;
};

export type EnvKeyInfo = {
  name: string;
  masked: string;
};

export type ModelPricing = {
  input_per_1m: number;
  output_per_1m: number;
  cache_read_per_1m: number;
  cache_write_per_1m: number;
  source?: "custom" | "builtin" | "local_free" | "unpriced";
  matched_rule?: string;
};

export type ModelPoolEntry = {
  uid: string;
  label: string;
  model_id: string;
  provider: string;
  protocol: "openai" | "anthropic" | "ollama";
  base_url: string;
  user_agent?: string;
  api_key_env: string;
  api_key_configured?: boolean;
  api_key_masked?: string;
  new_api_key?: string;
  copy_key_from_uid?: string;
  is_private_boundary: boolean;
  max_output_tokens: number;
  timeout_seconds: number;
  context_window?: number;
  enabled: boolean;
  pricing?: Omit<ModelPricing, "source" | "matched_rule"> | null;
  resolved_pricing?: ModelPricing;
};

export type AppRouteConfig = {
  strategy: "primary_backup" | "pool";
  thinking: "default" | "off" | "on";
  reasoning_effort: "default" | "low" | "medium" | "high";
  retries: number;
  max_output_tokens: number;
  timeout_seconds: number;
  max_input_tokens: number;
  max_item_chars: number;
  workers: number;
};

export type ModelPoolResponse = {
  models: ModelPoolEntry[];
  active_model_uid: string;
  apps?: Record<string, string[]>;
  app_labels?: Record<string, string>;
  app_configs?: Record<string, AppRouteConfig>;
  app_reasoning_recommendations?: Record<string, Pick<AppRouteConfig, "thinking" | "reasoning_effort">>;
  app_workers?: Record<string, number>;
  revision_id: string;
  presets: ProviderPreset[];
  available_envs: EnvKeyInfo[];
  env_base_url: string;
};

export type ModelTestResult = {
  ok: boolean;
  uid?: string;
  protocol?: ModelPoolEntry["protocol"];
  user_agent?: string;
  latency_ms?: number;
  reply_preview?: string;
  error?: string;
};

export type FigureItem = {
  name: string;
  path: string;
  size: number;
};

/** 公共图库分组 */
export type FigureGroup = {
  id: string;
  name: string;
  count: number;
};

/** 公共图库中的配图（可被任意文章引用插入） */
export type SharedFigure = {
  name: string;
  group_id: string;
  group_name: string;
  path: string;
  size: number;
  updated_at?: string;
};

export type StudioChatMessage = {
  id: string;
  output_id: string;
  role: "user" | "assistant";
  content: string;
  model: string;
  duration_ms: number;
  created_at: string;
};

export type TavilyKeySlot = {
  index: number;
  fingerprint: string;
  masked: string;
  source: string;
  status: "available" | "jailed";
  is_active: boolean;
  jailed_month: string;
  jailed_until: string;
  reason: string;
  last_used_at: string;
};

export type TavilyPoolStatus = {
  current_month: string;
  next_reset_at: string;
  total_keys: number;
  available_keys: number;
  jailed_keys: number;
  active_fingerprint: string;
  endpoint: string;
  enabled: boolean;
  daily_search_cap: number;
  keys: TavilyKeySlot[];
};

export type DomainDocTypeConfig = {
  id: string;
  label: string;
  rubric: string;
};

export type DomainPolicyConfig = {
  positive_gate_mode: "broad_sources" | "all" | "off";
  broad_source_patterns: string[];
  min_relevance: number;
  min_depth: number;
  drop_routine_signals: boolean;
  drop_shallow_secondary?: boolean;
  min_excerpt_chars?: number;
  blocked_domains?: string[];
  blocked_url_paths?: string[];
  evidence_rubric?: {
    primary_examples: string;
    depth_scale: string;
    pseudo_evidence: string;
  };
  empirical_hints?: {
    quant_patterns: string[];
    cues: string[];
  };
  term_synonyms?: Record<string, string[]>;
  academic_engine: "auto" | "pubmed" | "arxiv" | "both" | "none";
  audit_pass_score: number;
  doc_types: DomainDocTypeConfig[];
};

export type DomainPromptsConfig = {
  high_keywords: string[];
  exclude_keywords: string[];
  generated_for_domains: string[];
  prompts: {
    source_discovery: string;
    digest_filter: string;
    deep_intel?: string;
    studio_coauthor: string;
    audit_rubric: string;
    visual_director?: string;
  };
  policy?: DomainPolicyConfig;
};

export type CatalogDomain = {
  id: string;
  name: string;
  aliases: string[];
  /** 学科大类 id（cs_ai/hardware/natural/life/engineering/econ/law/humanities）。 */
  parent: string;
  /** 学科大类展示名，与 parent 一一对应。 */
  parent_label: string;
  /** 兼容旧字段：现在等于 parent。 */
  group: string;
  group_label: string;
  description: string;
  keywords: string[];
  source_count: number;
  public_source_count?: number;
  primary_count?: number;
  authority_count?: number;
  official_count?: number;
  preview_titles: string[];
  preview_sources?: {
    title: string;
    tier: SourceTier;
    kind: SourceKind;
    adapter: SourceAdapter;
  }[];
};

export type SignalClusterMember = {
  cluster_id: string;
  is_primary: number;
  candidate_id: string;
  source_id: string;
  title: string;
  url: string;
  published_at: string | null;
  publication_date_source?: string | null;
  seen_at: string;
  excerpt: string;
  source_title: string;
  adapter: FeedSource["adapter"];
};

export type ScoreBreakdown = {
  taste_revision?: number;
  feedback_refs?: LearningReference[];
  quality: number;
  taste: number;
  vault: number;
  known_penalty?: number;
  anchor: number;
  freshness: number;
  matched_concepts?: string[];
  suppressed_concepts?: string[];
  evidence_level?: "primary" | "secondary" | "noise";
  topic_branch?: string;
  knowledge_delta?: "new_evidence" | "data_update" | "counter_evidence" | "routine";
};

export type ReadingCardClaim = {
  id: string;
  text: string;
  title?: string;
  markdown?: string;
  coverage: "short" | "excerpt" | "sampled" | "full_text" | "unknown" | "external";
  report_key: string | null;
};

export type SignalCluster = {
  reading_claim?: ReadingCardClaim | null;
  core_claim?: string;
  core_result?: string;
  id: string;
  cluster_key: string;
  day: string;
  latest_seen_at?: string;
  latest_seen_day?: string;
  is_today_new?: boolean;
  domain: string;
  title: string;
  summary: string;
  signal_type: string;
  why_you: string;
  metrics: string[];
  depth: number;
  relevance: number;
  novelty: number;
  score: number;
  score_breakdown?: ScoreBreakdown;
  evidence_level?: "primary" | "secondary" | "noise";
  topic_branch?: string;
  knowledge_delta?: "new_evidence" | "data_update" | "counter_evidence" | "routine";
  tier: "T0" | "T1" | "T2" | "T3";
  is_exploration: boolean;
  matched_probes: { id: string; text: string; public_query: string }[];
  conflict_page_id: string | null;
  conflict_summary: string;
  kept_item_id: string | null;
  kept_topics?: string[];
  cover_hash?: string;
  cover_kind?: "web_image" | "pdf_figure" | "pdf_page1" | "";
  cover_meta?: string;
  paper?: DiscoveryPaper | null;
  /** 原件是否已在本地；false 时入库前要先取回（缺省视为已就绪） */
  original_ready?: boolean;
  evaluation?: EvaluationSummary | null;
  user_verdict:
    | "high_value"
    | "medium_value"
    | "no_value"
    | "useful"
    | "known"
    | "too_shallow"
    | "irrelevant"
    | null;
  members: SignalClusterMember[];
  created_at: string;
  updated_at: string;
};

export type BriefingFunnel = {
  scanned_sources: number;
  raw_candidates: number;
  filtered_count: number;
  noise_filtered_pct: number;
  distilled_count: number;
};

export type BriefingIdea = {
  id: string;
  title: string;
  reason: string;
  cluster_id: string;
  domain: string;
};

export type TodayBriefingStats = {
  day: string;
  raw_count: number;
  pending_count: number;
  filtered_count: number;
  passed_count: number;
  signal_count: number;
};

export type DailyBriefingResponse = {
  day: string;
  funnel: BriefingFunnel;
  synthesis: string;
  generated_at: string;
  model_uid: string;
  signals: SignalCluster[];
  today_signals?: SignalCluster[];
  recent_signals?: SignalCluster[];
  today_stats?: TodayBriefingStats;
  ideas: BriefingIdea[];
  domain_counts: Record<string, number>;
  probes: QuestionProbe[];
  high_priority_inbox: {
    items: InboxEntry[];
    total: number;
    snoozed_count: number;
  };
  taste_revision: number | null;
  sleep_learning?: SleepLearning | null;
  pending_source_suggestions?: number;
};

export type TasteTopic = {
  name: string;
  direction_id?: string;
  affinity: number;
  depth_floor: number;
  depth_label: string;
  trend: "up" | "down" | "flat";
  known_count?: number;
  parent_domain?: string;
  hidden?: boolean;
  pinned?: boolean;
  manual_depth?: boolean;
};

export type EditorialRule = {
  replay?: PreferenceReplay;
  match_when?: string;
  not_enough?: string;
  domain?: string;
  topic_branch?: string;
  id: string;
  polarity: "prefer" | "suppress";
  text: string;
  evidence: string;
  locked: boolean;
};

export type TasteDelta = {
  action: string;
  target: string;
  effect: string;
  at: string;
};

export type TasteModel = {
  revision: number;
  computed_at: string;
  signal_count_30d: number;
  exploration_quota: number;
  topics: TasteTopic[];
  concept_weights?: Record<string, { pos: number; neg: number; score: number; updated_at?: string }>;
  signal_type_weights?: Record<string, { pos: number; neg: number; score: number }>;
  editorial_rules: EditorialRule[];
  active_anchors: string[];
  recent_deltas: TasteDelta[];
  source?: TasteModelSource | string;
  change_log?: SleepChangeLog;
  acknowledged_at?: string | null;
  unseen_sleep_update?: SleepChangeLog | null;
  source_signals?: { proven_hosts?: string[]; noisy_hosts?: string[] };
};

export type SourceHealthItem = {
  source_id: string;
  title: string;
  domain: string;
  recent_candidates_8w: number;
  usage_score: number;
  locked: boolean;
  low_freq_protected: boolean;
  evaluation_status: string;
  captured_30d: number;
  selected_30d: number;
  adopted_30d: number;
  shallow_30d: number;
  snr_pct: number | null;
  recommendation: "core" | "healthy" | "protected" | "throttle";
};

export type RadarClustersResponse = {
  clusters: SignalCluster[];
  queue_counts: {
    total_candidates: number;
    filtered: number;
    needs_excerpt: number;
  };
};

export type ReaderChatMessage = {
  id: string;
  target_type: "item" | "knowledge_page";
  target_id: string;
  role: "user" | "assistant";
  content: string;
  model: string;
  duration_ms: number;
  created_at: string;
};

export type ResearchChatCitation = {
  index: number;
  target_type: "knowledge_page" | "item";
  id: string;
  page_id: string;
  source_item_id: string;
  title: string;
  domain: string;
  trust_tier: string;
  excerpt: string;
};

export type ResearchChatSession = {
  id: string;
  title: string;
  scope_domain: string;
  message_count: number;
  created_at: string;
  updated_at: string;
};

export type ResearchChatMessage = {
  id: string;
  session_id: string;
  role: "user" | "assistant";
  content: string;
  citations: ResearchChatCitation[];
  model: string;
  duration_ms: number;
  created_at: string;
};

export type WeChatMPConfig = {
  enabled: boolean;
  app_id: string;
  author: string;
  default_thumb_media_id: string;
  need_open_comment: number;
  only_fans_can_comment: number;
  secret_configured: boolean;
  secret_masked: string;
  revision_id: string;
  updated_at: string | null;
};

export type UnifiedVaultDoc = {
  id: string;
  target_type: "knowledge_page" | "item";
  group_id?: string;
  source_item_id?: string | null;
  revision_id?: string | null;
  title: string;
  primary_topic: string;
  topics?: string[];
  summary: string;
  status: string;
  trust_tier: "human_verified" | "ai_anchored" | "archived_vault";
  visibility: "public_source" | "local_only";
  origin_url?: string | null;
  filename?: string;
  media_type?: string;
  usage: {
    output_count: number;
    answer_count: number;
    mcp_count: number;
  };
  updated_at: string;
  curation?: ItemCuration;
  evaluation?: EvaluationSummary | null;
  reading_oneliner?: string;
  reading_claims?: string[];
  cover_hash?: string;
  cover_kind?: string;
  from_mobile?: boolean;
};

export type RelatedDoc = {
  id: string;
  target_type: "knowledge_page" | "item";
  source_item_id?: string | null;
  title: string;
  primary_topic: string;
  topics?: string[];
  summary: string;
  trust_tier: "human_verified" | "ai_anchored" | "archived_vault";
  visibility: "public_source" | "local_only";
  score: number;
  shared_concepts: string[];
  reason: string;
  origin_url?: string;
  updated_at: string;
};

export type ColumnSubtopicDoc = {
  id: string;
  page_id?: string | null;
  title: string;
  summary: string;
  trust_tier?: "human_verified" | "ai_anchored" | "archived_vault";
  visibility?: "local_only" | "public_source";
  brief_kind?: string;
};

export type ColumnSubtopic = {
  id: string;
  topic: string;
  title: string;
  angle: string;
  angle_type?: string;
  lead_title?: string;
  readiness_label?: string;
  concepts: string[];
  doc_count: number;
  anchored_count: number;
  recent_count: number;
  score: number;
  doc_type: "tech_doc" | "comparison";
  docs: ColumnSubtopicDoc[];
};

export type VaultTopicCluster = {
  topic: string;
  is_archive?: boolean;
  count: number;
  anchored_count?: number;
  l3_count?: number;
  recent_count?: number;
  recommended_title?: string;
  top_concepts: string[];
  subtopics?: ColumnSubtopic[];
  sample_docs: ColumnSubtopicDoc[];
};

export type OutputDocType = string;

export type ExternalDraftReceipt = {
  display_name: string;
  draft_url?: string;
  synced_at: string;
  revision_id?: string;
};

export type OutputBrief = {
  output_id: string;
  doc_type: OutputDocType;
  doc_types?: DomainDocTypeConfig[];
  question: string;
  audience: string;
  falsifier_and_gaps: string;
  instructions?: string;
  model_uid?: string;
  /** 以主文为底稿：AI 撰稿时主文给更大上下文预算并按底稿策略生成。 */
  use_primary_as_draft?: boolean;
  primary_ref_id?: string;
  /** 目标篇幅：short | medium | long | xlong；空为不限。AI 撰稿时写入系统提示并封顶输出 token。 */
  target_length?: string;
  evidence_brief?: {
    facts?: { ref_id: string; claim: string; conditions?: string; quote?: string }[];
    tensions?: string[];
    outline?: { section: string; refs?: string[]; focus?: string }[];
    gaps?: string[];
  } | null;
  wechat_draft?: {
    media_id: string;
    pushed_at: string;
    title?: string;
  } | null;
  external_drafts?: Record<string, ExternalDraftReceipt> | null;
  updated_at: string;
};

export type AuditIssue = {
  severity: "block" | "revise";
  section: string;
  quote: string;
  problem: string;
  fix_action: string;
};

export type MissingEvidence = {
  gap: string;
  suggested_query: string;
};

export type DeepIntelFinding = {
  id: string;
  target_type: "branch" | "output" | "question";
  target_id: string;
  target_title: string;
  domain: string;
  title: string;
  url: string;
  source: string;
  published_at: string | null;
  impact: "new_evidence" | "gap_fill" | "data_update" | "counter_evidence";
  evidence_level: "primary" | "secondary";
  key_params: string;
  summary: string;
  why_relevant: string;
  suggested_action: string;
  status: "new" | "kept" | "dismissed";
  kept_item_id?: string;
  has_original?: boolean;
  created_at: string;
};

export type StructuredDiffUnit = {
  n: number;
  k: "h" | "para" | "quote" | "table" | "list" | "formula" | "code";
  lvl: number;
  s: string;
};

export type StructuredDiffSide = {
  kind: "title" | "lead" | "sec";
  title: string;
  line: number;
  chars: number;
  tables: number;
  images: number;
};

export type StructuredDiffOp = {
  t: "eq" | "del" | "ins" | "mod";
  a: number[];
  b: number[];
  sim?: number;
  segs?: [string, string][];
};

export type StructuredDiffItem = {
  status: "same" | "edited" | "rewritten" | "heavy" | "added" | "removed";
  sim: number | null;
  a: StructuredDiffSide | null;
  b: StructuredDiffSide | null;
  retitled?: boolean;
  merged_into?: string | null;
  ops: StructuredDiffOp[];
  removed: number;
  added: number;
};

export type StructuredDiff = {
  a: { revision_id: string; version: string; title: string; updated_at: string };
  b: { revision_id: string; version: string; title: string; updated_at: string };
  a_units: StructuredDiffUnit[];
  b_units: StructuredDiffUnit[];
  items: StructuredDiffItem[];
  totals: {
    added: number;
    removed: number;
    counts: Record<string, number>;
  };
};

export type SleepTuningExcludeSample = {
  id: string;
  title: string;
  source_title?: string;
  at?: string;
};

export type SleepTuningExcludeStat = {
  term: string;
  blocked_count: number;
  samples: SleepTuningExcludeSample[];
};

export type SleepTuningExcludeSuggestion = {
  term: string;
  reason?: string;
  evidence_titles?: string[];
};

export type SleepTuningDomainPlan = {
  domain: string;
  current_exclude: string[];
  current_exclude_stats: SleepTuningExcludeStat[];
  add_exclude: SleepTuningExcludeSuggestion[];
  l1_blocked_count?: number;
  protection_sample_count?: number;
  verification_status?: string;
  verification_label?: string;
};

export type SleepTuningSourceRow = {
  source_id: string;
  title: string;
  domain: string;
  adapter: string;
  action: "edit_query" | "mute_source" | "reduce_frequency";
  profile_query?: boolean;
  profile_direction_id?: string;
  locked: boolean;
  reason: string;
  current_query?: string;
  proposed_query?: string;
  revision_id?: string;
  filter_rate?: number;
  judged_count?: number;
  positive_count?: number;
  irrelevant_count?: number;
};

export type SleepTuningBatchItem = {
  item_key: string;
  kind: string;
  target_id: string;
  delta: Record<string, unknown>;
  reverted: boolean;
};

export type SleepTuningBatchSummary = {
  batch_id: string;
  created_at?: string;
  applied_at?: string;
  item_count?: number;
  reverted: boolean;
  summary?: string;
  items?: SleepTuningBatchItem[];
};

export type SleepTuningRejectedItem = {
  stage: string;
  kind: string;
  target: string;
  raw_value: string;
  reason: string;
};

export type SleepTuningPlan = {
  status?: string;
  mode?: "local" | "model" | string;
  analysis_badge?: string;
  model_configured?: boolean;
  window_days: number;
  generated_at?: string;
  from_cache?: boolean;
  evidence_fingerprint?: string;
  l1_blocked_count: number;
  pending_count?: number;
  partial_retry_pending?: boolean;
  policy_revision_id: string;
  baseline_profile_revision?: string;
  rejected_items?: SleepTuningRejectedItem[];
  screening: {
    domains: SleepTuningDomainPlan[];
  };
  collection: {
    rows: SleepTuningSourceRow[];
  };
  recent_batches?: SleepTuningBatchSummary[];
};

export type SleepTuningPreview = {
  exclude_warnings: Array<{
    domain: string;
    term: string;
    false_kill_count: number;
    message: string;
    samples?: Array<{ id?: string; title?: string }>;
  }>;
  query_checks: Array<{
    source_id: string;
    ok: boolean;
    error: string;
  }>;
};

export type TopicResearchIntent = "auto" | "evidence" | "latest" | "debate";
export type TopicReadingFocus = "overview" | "deep" | "debate";
export type TopicBriefFormat = "one_pager" | "comparison_matrix" | "presentation_outline";

export type TopicFocusSummary = {
  headline: string;
  bullets: string[];
};

export type TopicSynthesis = {
  mode: "model";
  overview: TopicFocusSummary;
  deep: TopicFocusSummary;
  debate: TopicFocusSummary;
  comparison_matrix: {
    dimension: string;
    summary: string;
    evidence_source: string;
  }[];
  selected_counts?: { vault: number; findings: number };
  evidence_hash?: string;
  selected_vault_ids?: string[];
  selected_finding_ids?: string[];
  truncated?: { vault: number; findings: number };
  stale?: boolean;
  updated_at?: string;
};

export type TopicLinkedColumn = {
  column_name: string;
  subtopic_title: string;
  doc_count: number;
  explicit: boolean;
};

export const RESEARCH_USE_LABELS = {
  engineering: "工程研发",
  science: "科学研究",
  evaluation: "技术评估",
} as const;

export type ResearchUse = keyof typeof RESEARCH_USE_LABELS;

export type ResearchTopicView = {
  id: string;
  evidence_hash: string;
  column_name: string;
  linked_column?: TopicLinkedColumn | null;
  title: string;
  tags: string[];
  status: "hunting" | "archived";
  branch_id: string;
  locked: boolean;
  keywords: string[];
  conflict_count: number;
  updated_at: string;
  vault_evidence: ColumnSubtopicDoc[];
  web_findings: DeepIntelFinding[];
  synthesis_limits?: { vault: number; findings: number };
  synthesis: TopicSynthesis | null;
  research_scope?: {
    angle: string; test: string; private: boolean; stale: boolean;
    research_use?: ResearchUse; public_goal?: string;
  } | null;
};

export type TopicColumnSuggestions = {
  result_id: string;
  total_docs: number;
  sampled_docs: number;
  private: boolean;
  public_only: boolean;
  rejected_count: number;
  empty_reason: "" | "insufficient_evidence" | "covered" | "no_open_question";
  candidates: {
    candidate_id: string;
    name: string;
    angle: string;
    test: string;
    keywords: string[];
    evidence: { item_id: string; title: string; quote: string; brief_kind: string }[];
  }[];
};
