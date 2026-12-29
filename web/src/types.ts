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

export type ShiftStatus = 'current' | 'unbound' | 'unlinked' | 'previous' | 'future' | 'missing' | 'expired' | 'changed' | 'error'
export interface ShiftSummary {
  game_day: string
  period: string
  next_period: string
  status: ShiftStatus
  base_status: ShiftStatus
  base_source: 'skland' | 'field'
  at: number | null
  base_at: number | null
  phase: 'pioneer' | 'routine' | 'unknown'
  stage: { code: string; episode: number; battle: boolean } | null
  control: number | null
  tired: number | null
  ap: [number, number] | null
  weekly: [number, number] | null
}

export interface AccountOverview {
  shift?: ShiftSummary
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
  team?: string[]
  revision?: string
}

export interface PrtsRecommendResponse {
  stage: { code: string; name: string; stage_id: string } | null
  stage_input: string
  account_id: string
  items: PrtsJobItem[]
  synced_at?: string | null
  skland_at?: number | null
  supplemented?: number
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
  event?: string
  activity_id?: string
}

export interface GrowthStaff {
  at: string | null
  linked: boolean
  notes: string[]
  shifts: {
    room: string
    role: 'assistant' | 'factory' | 'dorm'
    name: string
    priority: number
    start: string | null
    finish: string | null
    morale: number | null
    remaining: number | null
    bonus: number
    skill: string
    detail: string
  }[]
}

export interface GrowthWork {
  staff?: GrowthStaff | null
  latest_supply: string | null
  finish: string | null
  rooms: {
    name: string
    state: 'unknown' | 'idle' | 'busy'
    at: string | null
    free_at: string | null
  }[]
  tasks: {
    name: string
    kind: 'mastery' | 'factory' | 'mission'
    priority: number
    deadline: string | null
    start: string | null
    finish: string | null
    seconds: number | null
    source: string
    count: number
    status: 'planned' | 'active' | 'unknown' | 'risk'
  }[]
}

export interface GrowthIncome {
  linked: boolean
  at: string | null
  source: string
  multi?: {
    factories: number[]
    trades: number[]
    products: string[]
    restore: { room: string; original: string; current: string }[]
    notes: string[]
  } | null
  gaps: { lmd: number | null; xp: number | null; gold: number | null }
  projected: { lmd: number; xp: number; gold: number }
  drones: {
    count: number | null
    capacity: number | null
    seconds_per_unit: number | null
    reserve: number
    limit: number
    used: number
  }
  rooms: {
    room: string
    product: string
    original?: string
    crew?: string[]
    morale?: number | null
    efficiency: number | null
    ready: number | null
    remaining: number | null
    queued: number | null
    seconds_per_unit: number | null
    idle?: boolean | null
    orders?: { gold: number; lmd: number }[]
  }[]
  actions: {
    at: string
    room: string
    kind: 'harvest' | 'orders' | 'accelerate' | 'produce' | 'check' | 'switch' | 'restore' | 'staff'
    product: string
    quantity: number
    priority: number
    detail: string
  }[]
  notes: string[]
}

export interface WorkshopMeter {
  name: '因果' | '业报'
  before: number | null
  limit: number
  gain: number
}

export interface WorkshopBatch {
  category?: 'chip' | 'book' | 'building'
  output?: number
  parts?: Record<string, number>
  meter?: WorkshopMeter | null
  padding?: { target: string; reserve: Record<string, number> }
}

export interface WorkshopDorm {
  room: string
  rate: number
  base: number
  comfort: number | null
  bonus: number
  source: string
  helpers: string[]
  measured: number | null
  helper: string
  goal: number
  options: { room: string; rate: number; helper: string; minutes: number; free: number }[]
}

export interface WorkshopRelay {
  worker: string
  action: 'rest' | 'wait' | 'assist' | 'probe' | 'pad' | 'craft' | 'normal'
  dorm?: WorkshopDorm | null
  counter: WorkshopMeter['name'] | ''
  target: string
  mood: number | null
  room: string
  required: number
  next_at: string | null
  rate: number | null
  shifts: number
  extra: number
  note: string
  meters: (Pick<WorkshopMeter, 'name' | 'before' | 'limit'> & {
    live: boolean
    target: string
    need: number | null
    use: number
    hits: string[]
    value: number | null
  })[]
}

export interface WorkshopPlan {
  fees: number
  morale: number
  relay?: WorkshopRelay | null
  padding?: {
    worker: string
    target: string
    used: number
    limit: number
    before: number | null
    live?: boolean
    need: number
    note: string
    sources: { name: string; stock: number | null; reserve: number; free: number }[]
  } | null
  jobs: (WorkshopBatch & {
    name: string
    count: number
    cost: number
    priority: number
    deadline: string | null
    worker: string
    mood: number | null
    use: number
    rate: number | null
    skill: string
    ready: boolean
    detail: string
  })[]
  notes: string[]
  restore: { original: string; current: string } | null
  beds?: Record<string, { original: string[]; current: string[]; helpers?: string[] }>
  receipts: (WorkshopBatch & {
    at: string
    name: string
    worker: string
    cost: number
    use: number
    drops: Record<string, number>
    meter_after?: number
  })[]
}

export interface GrowthSchedule {
  as_of: string
  deadline: string
  priority: number
  targets: string[]
  status: 'ready' | 'planned' | 'risk' | 'overdue' | 'unknown'
  message: string
  expected_sanity: number | null
  available: number | null
  capacity: number | null
  reserve: number
  shortfall: number | null
  work?: GrowthWork | null
  income?: GrowthIncome | null
  workshop?: WorkshopPlan | null
  days: {
    day: string
    until: string
    natural: number | null
    medicine: number
    spent: number
    runs: number
    stages: { stage: string; runs: number; cost: number }[]
    actions: string[]
  }[]
  notes: string[]
  goals: { name: string; priority: number; deadline: string | null }[]
}

export interface PenguinStatus {
  state: GrowthOpeningNotice['state']
  checked_at: string | null
  attempted_at?: string | null
  message: string
  stage_count: number
  source: string
}

export interface GrowthFeedback {
  runs: number
  spent: number
  matched: number
  recent: {
    at: string
    stage: string
    cost: number
    drops: Record<string, number> | null
    currency?: string
    gain?: number
  }[]
  rates: {
    stage: string
    name: string
    runs: number
    quantity: number
    spent: number
    public_yield: number
    adjusted_yield: number
    sanity_per_item: number
  }[]
}

export interface StageEfficiency {
  message: string
  stage?: string
  expected_sanity?: number
  candidates: {
    stage: string
    cost: number
    expected_sanity: number
    samples: number
    materials: string[]
    event?: string
    activity_id?: string
    shop_credit?: number
  }[]
}

export interface GrowthActivityReport {
  state: GrowthOpeningNotice['state']
  checked_at: string | null
  attempted_at?: string | null
  message: string
  events: {
    id: string
    name: string
    rerun: boolean
    start: string
    end: string
    shop_end: string
    shop: string
    currency: string
    url: string
    wiki: string
    stages: { stage: string; cost: number; gain: number; drops: string[]; zone?: string; start?: string; end?: string }[]
    offers: { name: string; price: number; pack: number; stock: number }[]
    battle_open: boolean
    shop_open: boolean
  }[]
}

export interface MaterialOpening {
  family: string
  name: string
  weekdays: number[]
  open: boolean
  next_at: string | null
  stages: string[]
  override: boolean
  official?: boolean
  observed_closed: boolean
}

export interface GrowthOpeningNotice {
  state: 'empty' | 'ready' | 'none' | 'error' | 'stale'
  checked_at: string | null
  message: string
  windows: {
    start: string
    end: string
    scope: 'both' | 'supplies' | 'chips'
    title: string
    url: string
    published: string
  }[]
}

export type SpecialKind = 'factory' | 'red' | 'event'
export type SpecialUsage = Record<SpecialKind, number> & { red_runs?: number; event_runs?: number }

export interface MaterialReport {
  training?: {
    mode?: 'growth' | 'training' | 'modules'
    first?: DailyPolicy['growth_first']
    priority?: number
    training_priority?: number
    module_priority?: number
    module_max_level?: number
    farm_gaps?: Record<string, number>
    resources?: boolean
    exp_reserve?: number
    manual_gaps?: Record<string, number>
    special?: {
      name: string; kind: SpecialKind; gap: number
      event?: string; shop?: string
      activity?: { id: string; currency: string; price: number; pack: number }
    }[]
    synced_at: string
    reserve: number
    lmd: number
    expand: boolean
    fees: number
    orders: {
      kind?: DailyPolicy['growth_first']; operator: string; priority: number; deadline?: string | null
      step: string; costs: Record<string, number>
    }[]
    jobs: (WorkshopBatch & { name: string; count: number; cost: number; parts: Record<string, number> })[]
  }
  next_craft?: (WorkshopBatch & { name: string; cost: number; floor: number }) | null
  at: string | null
  source: string
  current_day: boolean
  rows: { name: string; target: number; stock: number | null; gap: number | null }[]
  choices: MaterialStage[]
  openings?: MaterialOpening[]
  notice?: GrowthOpeningNotice | null
  activity?: GrowthActivityReport | null
  penguin?: PenguinStatus | null
  feedback?: GrowthFeedback | null
  efficiency?: StageEfficiency | null
  schedule?: GrowthSchedule | null
  income?: GrowthIncome | null
  workshop?: WorkshopPlan | null
  choice: MaterialStage | null
  reason: string
}

export interface DailyBaseUsage {
  period: string
  rooms: string[]
  supply: string[]
  drones: number
  clues: string[]
  produced?: number
  production_rooms?: number[]
  harvest_rooms?: number[]
  order_rooms?: number[]
  switch_rooms?: number[]
  restore_rooms?: number[]
  drone_rooms?: string[]
}

export interface AutopilotAction {
  materials?: MaterialReport
  daily_usage?: { special?: SpecialUsage; combat?: { expiring_medicine: number }; base?: DailyBaseUsage }
  growth_order?: { start: number; count: number }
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
  growth?: { account_id: string; days: number; until: string } | null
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
    growth?: boolean; until?: string | null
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

export type GrowthDraft = Pick<DailyPolicy, 'growth_priority' | 'growth_first' | 'growth_expand'> & { accountId: string }

export interface GrowthSpecialPolicy {
  growth_special: boolean
  growth_activity: boolean
  growth_factory: boolean
  growth_station: number
  growth_factory_limit: number
  growth_red_items: string[]
  growth_red_limit: number
  growth_red_reserve: number
  growth_red_stages: string[]
  growth_red_runs: number
  growth_event_items: string[]
  growth_event_name: string
  growth_shop_name: string
  growth_event_limit: number
  growth_event_reserve: number
  growth_event_price: number
  growth_event_stages: { stage: string; cost: number; gain: number }[]
  growth_event_runs: number
}

export interface DailyPolicy extends GrowthSpecialPolicy {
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
  material_mode: 'fixed' | 'demand' | 'training' | 'modules' | 'growth'
  growth_priority: number
  growth_first: 'training' | 'modules'
  growth_expand: boolean
  growth_resources: boolean
  growth_auto_open: boolean
  growth_open_from: string
  growth_open_until: string
  growth_sanity: boolean
  growth_penguin: boolean
  growth_days: number
  growth_medicine_limit: number
  growth_medicine_fallback: boolean
  growth_auto_train: boolean
  growth_staff: boolean
  growth_workshop: boolean
  growth_chip_convert: boolean
  growth_book_craft: boolean
  growth_karma: boolean
  growth_karma_shifts: boolean
  growth_dorms: boolean
  growth_karma_pad: boolean
  karma_pad_limit: number
  karma_pad_reserves: Record<string, number>
  growth_income: boolean
  growth_multi: boolean
  growth_factories: number[]
  growth_trades: number[]
  growth_products: string[]
  growth_production_limit: number
  growth_gold_reserve: number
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
