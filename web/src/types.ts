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

export interface CertProgress {
  period: string
  resets_at: string
  green_spent: number
  green_paid: [number, string][]
  yellow_tiers: number
  yellow_spent: number
  yellow_pulls: number
  yellow_manual: boolean
  last_receipt: string | null
}

export interface OperationsAccountEntry {
  account_id: string
  account_name: string
  server: string
  state: AccountOperationsState
  computed: {
    event_days_left: number | null
    depot_certs: { green: number | null; yellow: number | null; red: number | null }
    cert_progress?: (CertProgress & { pending: boolean }) | { issue: string }
    sss_rewards?: { strip: number; device: number; at: string; complete: boolean } | null
    materials?: {
      name?: string; start?: string; end?: string; synced_at?: string; issue: string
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

export interface MaterialStage {
  stage: string
  cost: number
  drops: string[]
}

export interface MaterialReport {
  training?: {
    synced_at: string
    reserve: number
    lmd: number
    expand: boolean
    fees: number
    orders: { operator: string; priority: number; step: string; costs: Record<string, number> }[]
    jobs: { name: string; count: number; cost: number; parts: Record<string, number> }[]
  }
  next_craft?: { name: string; cost: number; floor: number } | null
  at: string | null
  source: string
  current_day: boolean
  rows: { name: string; target: number; stock: number | null; gap: number | null }[]
  choices: MaterialStage[]
  choice: MaterialStage | null
  reason: string
}

export interface AutopilotAction {
  materials?: MaterialReport
  cert_months?: (CertProgress & {
    green_left: number; yellow_left: number; green_reserve: number; yellow_reserve: number
  })[]
  event_window?: { name: string; start: string; end: string; shop_end: string }
  event_slots?: string[]
  reward_event?: RewardEvent
  reward_slots?: string[]
  restore_slots?: string[]
  event_budget?: number
  sold_out?: boolean
  event_scope?: { key: string; start: string; end: string } | null
  inventory?: { at: string; goal: number; items: Record<string, { name: string; cost: number; stock: number }> }
  method?: 'copilot' | 'proxy'
  account_id: string
  account_name: string
  step: string
  summary: string
  risk: string
  spends_currency: boolean
  uses_resources?: boolean
  supported: boolean
  blocked_code?: string
  blocked_reason?: string | null
  endpoint: string
  expected_uid: string
  targets: string[]
}

export interface RotationSettings {
  times: string[]
  days: number
  retry_limit: number
  retry_delay_seconds: number
  reconnect: boolean
  restart_crashed: boolean
  resume_tasks: boolean
  stall_seconds: number
}

interface RotationCheckpoint {
  available: true; day: string; updated: string; remaining: number; budget: number
  account_id: string; step: string; version: string
}

export interface RotationPlan extends RotationSettings {
  mode: 'now' | 'timed' | 'resume'
  checkpoint?: RotationCheckpoint
  slots: string[]
  queue: Array<{
    id: string; name: string; order: number; auto_login: boolean; launch_instance: boolean
    instance: number | null; emulator: string; server: string; endpoint: string | null; uid: string
  }>
}

export interface AutopilotPlan {
  rotation?: RotationPlan | null
  reward_account_id: string | null
  daily_account_id: string | null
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

export interface RunSummary {
  incidents: { at: string; kind: string; step: string; account_id: string }[]
  id: string
  day: string
  mode: string
  state: string
  started_at: string
  finished_at: string | null
  slot: string | null
  total: number | null
  processed: number
  verified: number
  retries: number
  account_id: string | null
  step: string | null
  issue: string | null
}

export interface RunMonitor {
  as_of: string
  day: string
  progress: (RunSummary & {
    step_since: string | null
    step_verified: number
    checking: boolean
    retry_at: string | null
    accounts: { account_id: string; total: number | null; processed: number; retries: number }[]
  }) | null
  notices: RunSummary[]
  warnings: string[]
}

interface RunCounts {
  processed: number
  verified: number
  skipped: number
  retries: number
  pending: number
  reviewed: number
}

export interface DailyRunReport {
  day: string
  generated_at: string
  warnings: string[]
  totals: RunCounts & { runs: number; completed: number; alerts: number }
  accounts: (RunCounts & { account_id: string })[]
  runs: (RunSummary & { tasks: {
    account_id: string; step: string; outcome: string; verified_count: number; round: number
    at: string; review: string | null; issue: string | null
  }[] })[]
}

export interface AutopilotStatus {
  checkpoint?: RotationCheckpoint | { available: false; reason: string } | null
  monitor?: RunMonitor
  current_account?: string | null
  rotation_timer?: {
    armed: boolean; message: string; last_slot: string | null
    next_slot: string | null; remaining: number; accounts: string[]
  }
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

export type ModuleStageKind = 'intermezzi' | 'side' | 'special'

export interface DailyPolicy {
  base_collect: boolean
  deliver_orders: boolean
  base_shift: boolean
  full_rotation: boolean
  base_drone: boolean
  drone_product: '赤金' | '作战记录' | '龙门商法'
  drone_limit: number
  drone_reserve: number
  base_clue: boolean
  recruit: boolean
  recruit_limit: number
  permit_reserve: number
  visit_friends: boolean
  visit_limit: number
  collect_credit: boolean
  credit_shop: boolean
  credit_items: string[]
  credit_excluded: string[]
  credit_limit: number
  credit_reserve: number
  max_price: number
  min_discount: number
  annihilation: boolean
  annihilation_limit: number
  expiring_medicine: boolean
  expiry_hours: number
  material_farm: boolean
  depot_scan: boolean
  material_mode: 'fixed' | 'demand' | 'training' | 'modules'
  material_craft: boolean
  craft_limit: number
  craft_lmd_limit: number
  operator_training: boolean
  training_actions: ('level' | 'elite' | 'skill' | 'mastery')[]
  training_limit: number
  training_priority: number
  training_lmd_limit: number
  module_training: boolean
  module_actions: ('mission' | 'unlock' | 'upgrade')[]
  module_priority: number
  module_max_level: number
  module_limit: number
  module_lmd_limit: number
  module_block_reserve: number
  module_mission_runs: number
  module_prts_runs: number
  module_prts_pages: number
  module_prts_verified: boolean
  module_prts_team: number
  module_prts_slot: number
  module_low_cost: boolean
  module_low_rarity: number
  module_substitute: 'off' | 'manual' | 'similar'
  module_substitutions: { source: string; replacement: string }[]
  module_substitute_limit: number
  module_support: boolean
  module_support_names: string[]
  module_support_limit: number
  module_generate: boolean
  module_generate_team: number
  module_generate_limit: number
  module_wave_analysis: boolean
  module_complex: boolean
  module_special: boolean
  module_lane_limit: number
  module_wave_limit: number
  module_allow_air: boolean
  module_deploy: 'balanced' | 'defense' | 'rush'
  module_skill_timing: 'auto' | 'burst' | 'off'
  module_skill_lead: number
  module_live: boolean
  module_live_deploy: boolean
  module_live_skill: boolean
  module_live_rescue: boolean
  module_live_interval: number
  module_live_stall: number
  module_live_limit: number
  module_rescue_limit: number
  module_tracking: boolean
  module_track_frames: number
  module_reposition: boolean
  module_shift_radius: number
  module_intercept: boolean
  module_intercept_distance: number
  module_intercept_limit: number
  module_barless: boolean
  module_motion_threshold: number
  module_motion_actions: boolean
  module_moving_camera: boolean
  module_camera_calibration: boolean
  module_camera_frames: number
  module_camera_fractional: boolean
  module_camera_vertical: boolean
  module_camera_max_y: number
  module_camera_zoom: boolean
  module_camera_zoom_pct: number
  module_camera_height: boolean
  module_pan_deploy: boolean
  module_pan_skill: boolean
  module_pan_device: boolean
  module_mechanism: boolean
  module_device_card: boolean
  module_roadblock: boolean
  module_field_supply: boolean
  module_field_terrain: boolean
  module_field_ids: string[]
  module_field_limit: number
  module_field_reserve: number
  module_field_stages: string[]
  module_optimize: boolean
  module_optimize_limit: number
  module_stage_pool: string[]
  module_stage_order: 'cost' | 'listed'
  module_stage_kinds: ModuleStageKind[]
  module_allow_ex: boolean
  module_allow_zero_cost: boolean
  module_nav_swipes: number
  module_nav_recent: boolean
  module_unlock_kinds: ('intermezzi' | 'side')[]
  module_chapter_limit: number
  module_crystal_reserve: number
  module_push: boolean
  module_push_limit: number
  module_push_story: boolean
  module_tutorial: boolean
  module_tutorial_steps: number
  module_fixed: boolean
  module_cross_chapter: boolean
  module_cross_limit: number
  module_switch_form: boolean
  module_restore_form: boolean
  module_unlock_roles: ('WARRIOR' | 'MEDIC')[]
  module_fill_role: boolean
  module_check_conditions: boolean
  module_switch_failure: boolean
  module_switch_stalled: boolean
  module_switch_limit: number
  module_routes: Array<{
    module: string; mission: number; stage: string
    mode: 'proxy' | 'prts' | 'replace'; skill: number; job_id: number
  }>
  module_expand: boolean
  material_goals: { name: string; target: number }[]
  material_stages: string[]
  material_stage: string
  material_runs: number
  sanity_clear: boolean
  sanity_stage: string
  sanity_runs: number
  sanity_reserve: number
  sanity_cost_limit: number
}

export interface RewardEvent {
  name: string
  starts_at: string
  ends_at: string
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
    rotate: boolean
    rotation_order: number
    auto_login: boolean
    launch_instance: boolean
    daily: DailyPolicy
    reward_claims: ('signin' | 'mail' | 'daily' | 'weekly' | 'event')[]
    reward_event: RewardEvent
    enabled: boolean
    expected_uid: string
    event_name: string
    event_rotation: {
      enabled: boolean; starts_at: string; stages_end: string; shop_end: string
      farm_stage: string; farm_runs: number
    }
    event_stages: string[]
    event_sections: Partial<Record<'normal' | 'ex' | 's', string>>
    copilot_dir: string
    sss_map: string
    activity_shop_name: string
    max_event_spend: number
    max_green_spend: number
    allow_activity_shop: boolean
    allow_cert_redeem: boolean
    cert_rotation: boolean
    allow_sss: boolean
    allow_event_clear: boolean
    max_auto_stages_per_day: number
    event_clear_mode: 'off' | 'daily_cap' | 'rush_all'
    event_clear_tiers: Array<'normal' | 'ex' | 's'>
    green_cert_mode: 'off' | 'tier1' | 'tier1_tier2' | 'all' | 'custom'
    green_cert_reserve: number
    green_cert_max_tier: number
    green_cert_quantity: 'stock' | 'single'
    green_cert_count_limit: number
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
  rotation: RotationSettings
  notifications: { desktop_alerts: boolean; desktop_completed: boolean }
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
