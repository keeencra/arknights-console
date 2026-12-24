export interface HealthResponse {
  status: string
  version: string
  demo_mode: boolean
  forced_demo: boolean
  read_only_mode: boolean
  account_count: number
  emergency_stop: boolean
}

export interface SixStar {
  name: string
  elite: number
  level: number
  potential: number
}

export interface DepotItem {
  id: string
  name: string
  count: number
}

export interface OperPlan {
  name: string
  role: string
  elite: number
  skill_level: number
  mastery: number[]
}

export interface ExportInfo {
  present: boolean
  source: 'maa_export' | 'summary' | 'missing' | 'error' | 'demo'
  updated_at: string | null
  synced_at: string | null
}

export interface AccountOverview {
  id: string
  name: string
  server: string
  pulls: PullBudget
  certs: { green: number | null; yellow: number | null }
  autopilot_enabled: boolean
  box: ExportInfo & {
    total: number
    rarities: Array<{ rarity: number; count: number }>
    six_stars: SixStar[]
  }
  depot: ExportInfo & {
    lmd_verified_at?: string | null
    kinds: number
    currency: DepotItem[]
    materials: DepotItem[]
    supplies: DepotItem[]
  }
  monthly_card: {
    enabled: boolean
    remaining_days?: number
    last_day?: string
    confirmed_today?: boolean
    auto_verified?: boolean
    evidence?: string | null
    alert?: boolean
    text?: string
  } | null
  maa: {
    ok: boolean
    source: 'maa_log' | 'missing' | 'error' | 'demo'
    updated_at: string | null
    default_stage: string | null
    current_profile: string | null
    result: {
      kind: string
      time: string | null
      duration: string | null
    } | null
    summary?: {
      items: Array<{ tone: string; text: string }>
      notes: string[]
    }
    error: string | null
  }
  plans: OperPlan[]
  errors: string[]
}

export interface ScheduledTaskItem {
  name: string
  state: string
  schedule: string
  last_run: string | null
  last_result: string
  next_run: string | null
}

export interface ScheduledTasks {
  sandbox: boolean
  enabled: boolean
  prefix: string
  supported: boolean
  ok: boolean
  items: ScheduledTaskItem[]
  error: string | null
}

export interface ScheduleTime {
  time: string
  purpose: string
}

export interface SchedulerResult {
  ok: boolean
  mode: 'sandbox-dry-run' | 'dry-run' | 'sandbox' | 'apply' | 'unsupported'
  sandbox: boolean
  prefix: string
  tasks: Array<ScheduleTime & { name: string }>
  current?: Record<string, string>
  removed: string[]
  preview_id?: string
  verified?: boolean
  applied_count?: number
  removed_count?: number
  error?: string
}

export interface OverviewResponse {
  generated_at: string
  mode: string
  accounts: AccountOverview[]
  tasks?: ScheduledTasks
}

export interface DoctorCheckResponse {
  summary: { ok: number; warn: number; error: number }
  checks: Array<{ name: string; status: 'ok' | 'warn' | 'error'; detail: string }>
}

export interface EmulatorProbeResult {
  account_id: string
  configured: boolean
  connected: boolean
  resolution: [number, number] | null
  is_16_9: boolean | null
  ready_for_autopilot: boolean
  message: string
}

export interface AccountOperationsState {
  event: {
    active_event: string
    material_target: number
    end_date: string
    shop_cleared: boolean
    currency_balance: number
    currency_target: number
    notes: string
  }
  certs: {
    green_certs: number
    yellow_certs: number
    red_certs: number
    green_tier1_done: boolean
    green_tier2_done: boolean
    yellow_258_ready: boolean
    period?: string
  }
  weekly: {
    annihilation_limit?: number
    annihilation_orundum: number
    sss_completed: boolean
    rogue_note: string
    annihilation_at?: string | null
    annihilation_note?: number | null
    annihilation_note_at?: string | null
    annihilation_source?: string
    sss_at?: string | null
    week_until?: string
    sss_until?: string
  }
  plan: {
    target_banner: string
    sanity_potions: number
    extra_tickets: number
  }
}

export interface PullBudget {
  orundum: number | null
  originite_prime: number | null
  tickets: number
  known_tickets: number
  available: number | null
  pulls_without_op: number | null
  pulls_with_op: number | null
}

export interface OperationsAccountEntry {
  account_id: string
  account_name: string
  server: string
  state: AccountOperationsState
  computed: {
    event_days_left: number | null
    depot_certs: { green: number | null; yellow: number | null; red: number | null }
    sss_rewards?: { strip: number; device: number; at: string; complete: boolean } | null
    materials?: {
      name?: string; end?: string; synced_at?: string; issue: string
      rows: Array<{ name: string; stage: string; stock: number | null; cost: number | null }>
    }
    depot?: ExportInfo
    pulls: PullBudget
  }
}

export interface ScannedShopItem {
  id: string
  name: string
  category: string
  exchangeable_qty: number | null
  depot_qty: number | null
  owned: boolean | null
  selected: boolean
  recommendation: string
}

export interface ShopScan {
  ok: boolean
  source: string
  scanned_at?: string | null
  message: string
  items: ScannedShopItem[]
}

export interface CollectedAccount {
  collected_at?: string
  riic_layout?: string | null
  riic_source?: string | null
  activity_shop?: ShopScan
  activity_shop_scanned_at?: string | null
  activity_shop_cached?: boolean
  activity_shop_error?: string | null
}

export interface OperationsOverviewResponse {
  mode: string
  accounts: OperationsAccountEntry[]
  auto_collect?: {
    last_collected_at: string | null
    trigger?: string
    accounts: Record<string, CollectedAccount>
  }
}

export interface PrtsJobItem {
  id: string
  code: string
  title: string
  uploader: string
  rating: number
  like: number
  views: number
  missing: string[]
  missing_count: number
  unverified: string[]
  unverified_count: number
  used_count: number
  operator_count: number
}

export interface PrtsRecommendResponse {
  stage: { code: string; name: string; stage_id: string } | null
  stage_input: string
  account_id: string
  items: PrtsJobItem[]
  total: number
  feasible_count: number
  error: string | null
}

export interface BatchOptions {
  rounds: number
  interval_seconds: number
  duration_minutes: number
  strategy: 'progress' | 'materials' | 'ordered' | 'inspect'
  scan_event: boolean
  delegations: number
  farm_limit: number
}

export interface BatchDecision {
  round: number
  account_id: string
  step: string
  target: string
  reason: string
}

export interface AutopilotAction {
  event_scope?: { key: string; start: string; end: string } | null
  inventory?: { at: string; goal: number; items: Record<string, { name: string; cost: number; stock: number }> }
  method?: 'copilot' | 'proxy'
  account_id: string
  account_name: string
  step: string
  summary: string
  risk: string
  spends_currency: boolean
  supported: boolean
  blocked_reason?: string | null
  endpoint: string
  expected_uid: string
  targets: string[]
}

export interface AutopilotPlan {
  batch?: BatchOptions | null
  max_actions_per_run: number
  read_only_mode: boolean
  allow_spend_currency: boolean
  mode: string
  plan_id: string
  generated_at: string
  expires_at: string
  total_actions: number
  executable_actions: number
  actions: AutopilotAction[]
}

export interface PendingAction {
  id: string
  account_id: string
  owner: string
  step: string
  target: string
  created_at: string
  facts: Record<string, unknown>
}

export interface AutopilotStatus {
  batch?: BatchOptions & {
    round: number; remaining: number; ends_at: string; waiting_until: string | null
    decisions: BatchDecision[]; reason: string; finishing: boolean
  } | null
  state: string
  emergency_stop: boolean
  read_only_mode: boolean
  last_run_at: string | null
  last_error: string | null
  last_plan: AutopilotPlan | null
  current_step: string | null
  pending: PendingAction[]
  results: Array<{
    round?: number
    account_id: string
    step: string
    outcome: string
    message: string
    verified_count: number
  }>
  logs: Array<{ time: string; level: string; message: string }>
}

export interface AccountConfigItem {
  id: string
  name: string
  server: string
  enabled: boolean
  archived: boolean
  maa_dir: string | null
  maa_profile: string | null
  maa_export_dir: string | null
  emulator: {
    type: string
    adb_path: string
    adb_endpoint: string | null
    install_dir: string | null
    instance_index: number | null
    expected_resolution: [number, number]
  }
  monthly_card: {
    enabled: boolean
    observed_on: string | null
    remaining_days: number
    alert_days: number[]
  }
  autopilot: {
    enabled: boolean
    expected_uid: string
    event_name: string
    event_stages: string[]
    event_sections: Partial<Record<'normal' | 'ex' | 's', string>>
    copilot_dir: string
    sss_map: string
    activity_shop_name: string
    max_event_spend: number
    max_green_spend: number
    allow_activity_shop: boolean
    allow_cert_redeem: boolean
    allow_sss: boolean
    allow_event_clear: boolean
    max_auto_stages_per_day: number
    event_clear_mode: 'off' | 'daily_cap' | 'rush_all'
    event_clear_tiers: Array<'normal' | 'ex' | 's'>
    green_cert_mode: 'off' | 'tier1' | 'tier1_tier2' | 'all' | 'custom'
    green_cert_reserve: number
    green_cert_items: string[]
    yellow_cert_mode: 'off' | 'pulls_258'
    yellow_cert_reserve: number
    activity_shop_mode: 'off' | 'priority_only' | 'clear_all' | 'custom'
    activity_shop_items: string[]
    activity_shop_t4t5_whitelist: string[]
    activity_shop_names: string[]
    activity_shop_excluded: string[]
    post_shop_clear_action: 'restore_normal' | 'keep_farming_event'
  }
}

export interface AppConfigPayload {
  schema_version: '1.0'
  data_dir: string
  retention_days: number
  demo_mode: boolean
  safety: {
    read_only_mode: boolean
    require_dry_run_before_apply: boolean
    allow_spend_currency: boolean
    enforce_resolution_check: boolean
    max_actions_per_run: number
    external_lock_paths: string[]
  }
  scheduler: {
    enabled: boolean
    sandbox_mode: boolean
    windows_task_prefix: string
    protected_prefixes: string[]
  }
  server: {
    host: string
    port: number
    open_browser: boolean
  }
  accounts: AccountConfigItem[]
}
