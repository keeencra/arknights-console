import type { AccountConfigItem, DailyPolicy, GrowthSpecialPolicy, WorkshopBatch, WorkshopRelay } from '../types'

export const resourceStage = /^(?:(?:CE|LS)-[1-6]|CA-[1-5]|PR-[A-D]-[12])$/
const storyStage = /^S?[0-9]{1,2}-[0-9]{1,3}$/

export const redPrices: Record<string, number> = { 芯片助剂: 90, 模组数据块: 120 }
export const specialEventItems = [...Object.keys(redPrices), '数据增补条', '数据增补仪']
export const specialSources = { factory: '制造站生产', red: '采购凭证兑换', event: '活动商店兑换' }
export const redCosts: Record<string, number> = { 'AP-1': 10, 'AP-2': 15, 'AP-3': 20, 'AP-4': 25, 'AP-5': 30 }
const eventStage = /^(?!(?:AP|CE|SK|CA|LS|PR|EX|S)-)[A-Z][A-Z0-9]{0,7}-[1-9][0-9]{0,2}$/
export const farmsCurrency = (p: DailyPolicy) =>
  !!(p.growth_red_stages?.length || p.growth_event_stages?.length || p.growth_red_runs || p.growth_event_runs)
export const priorityRange = (n: number) => n === 1 ? '仅 P1' : 'P1 至 P' + n
export const specialLimits = {
  growth_station: ['制造站编号', 1, 9],
  growth_factory_limit: ['每日生产上限（件）', 1, 50],
  growth_red_limit: ['每日采购凭证支出上限', 0, 10000],
  growth_red_reserve: ['保留采购凭证', 0, 9999999],
  growth_event_limit: ['每日活动币支出上限', 0, 999999],
  growth_event_reserve: ['保留活动币', 0, 9999999],
  growth_event_price: ['单份活动币上限', 0, 50000],
  growth_event_runs: ['活动币每日刷取上限（场）', 0, 50],
} as const

export function eventDefaults() {
  return {
    growth_activity: false, growth_event_items: [], growth_event_name: '', growth_shop_name: '',
    growth_event_limit: 0, growth_event_reserve: 0, growth_event_price: 0,
    growth_event_stages: [], growth_event_runs: 0,
  }
}

export function specialDefaults(): GrowthSpecialPolicy {
  return {
    growth_special: false, growth_factory: false, growth_station: 1, growth_factory_limit: 1,
    growth_red_items: [], growth_red_limit: 0, growth_red_reserve: 0,
    growth_red_stages: [], growth_red_runs: 0,
    ...eventDefaults(),
  }
}

export const independentShop = (policy: AccountConfigItem['autopilot']) =>
  policy.allow_activity_shop && policy.activity_shop_mode !== 'off'

export const shopConflict = '同号不能同时开启独立活动商店兑换与总预算活动兑换，请只保留一项。'

export const activityShop = (p: DailyPolicy) =>
  !!p.growth_activity && p.growth_event_price > 0 && p.growth_event_limit > 0

export const manualActivity = (p: DailyPolicy) =>
  !!(p.growth_event_items?.length || p.growth_event_name || p.growth_shop_name || p.growth_event_stages?.length)

export function activityScope(p: DailyPolicy) {
  if (!p.growth_activity) return ''
  return '另行授权在符合条件的限时活动普通关按培养缺口刷材料，不受常规候选清单限制。'
    + (activityShop(p)
      ? '限量商品每份最多 ' + p.growth_event_price + ' 活动币，每日最多支出 ' + p.growth_event_limit
        + '，保留 ' + p.growth_event_reserve + '。' + (p.growth_event_runs
          ? '补活动币每日最多 ' + p.growth_event_runs + ' 场。' : '仅用已有活动币。')
      : '不为活动币开战，不自动兑换活动商品。')
}

export function clearActivity(p: DailyPolicy): DailyPolicy {
  if (!p.growth_activity) return p
  return { ...p, ...eventDefaults(), growth_special: !!(p.growth_factory || p.growth_red_items.length) }
}

function currencyError(p: DailyPolicy) {
  const red = p.growth_red_stages ?? []
  const event = p.growth_event_stages ?? []
  const routes = [
    ['红票', red, p.growth_red_runs ?? 0, p.growth_red_items],
    ['活动币', event.map(row => row.stage), p.growth_activity ? 0 : (p.growth_event_runs ?? 0), p.growth_event_items],
  ] as const
  for (const [name, stages, runs, items] of routes) {
    if (!stages.length && runs === 0) continue
    if (!items?.length) return '刷取' + name + '需先勾选对应的兑换商品。'
    if (!Number.isInteger(runs) || runs < 1 || runs > 50) return name + '每日刷取上限需为 1 至 50 场。'
    if (!stages.length) return '请至少选择一个' + name + '关卡，或关闭该项刷取。'
    if (new Set(stages).size !== stages.length) return name + '候选关卡不能重复。'
  }
  if (red.some(s => !Object.hasOwn(redCosts, s))) return '红票只能选择 AP-1 至 AP-5。'
  const over = red.find(s => redCosts[s] > p.sanity_cost_limit)
  if (over) return over + ' 需要 ' + redCosts[over] + ' 理智，超过单场作战理智上限。'
  if (event.length > 12) return '活动币最多选择 12 个关卡。'
  for (const [i, row] of event.entries()) {
    const prefix = '活动关 ' + (i + 1) + ' · '
    if (!eventStage.test(row.stage)) return prefix + '请填写普通活动关的完整编号，例如 AB-1。'
    if (!Number.isInteger(row.cost) || row.cost < 1 || row.cost > p.sanity_cost_limit)
      return prefix + '单场理智需为 1 至 ' + p.sanity_cost_limit + ' 的整数。'
    if (!Number.isInteger(row.gain) || row.gain < 1 || row.gain > 9999)
      return prefix + '每场预计活动币需为 1 至 9999 的整数。'
  }
}

export function specialError(p: DailyPolicy, shopEnabled: boolean) {
  const red = p.growth_red_items ?? []
  const event = p.growth_event_items ?? []
  if (p.growth_activity !== undefined && typeof p.growth_activity !== 'boolean')
    return '请重新选择是否自动获取限时活动并按培养缺口补缺。'
  if (p.growth_activity) {
    if (!p.growth_special || !p.growth_sanity || !p.material_farm)
      return '自动活动补缺需勾选专项补缺、按培养总预算清理智和刷材料。'
    if (manualActivity(p)) return '自动活动补缺与手填活动商品、关卡和店铺不能同时使用。'
    if (!!p.growth_event_limit !== !!p.growth_event_price)
      return '活动币每日支出和单份上限需同时大于 0，或同时填 0 关闭兑换。'
    if (!activityShop(p) && p.growth_event_runs)
      return '未授权自动兑换时，活动币每日刷取上限必须为 0。'
    if (activityShop(p) && shopEnabled) return shopConflict
  }
  if (!p.growth_special)
    return p.growth_factory || red.length || event.length || farmsCurrency(p) ? '请先开启双芯片生产与专项兑换。' : undefined
  if (!p.growth_resources || p.material_mode !== 'growth') return '专项补缺需要开启总预算资源补缺。'
  if (!p.growth_factory && !red.length && !event.length && !p.growth_activity)
    return '请勾选双芯片生产、自动活动补缺或至少一种兑换商品。'
  for (const key of Object.keys(specialLimits) as (keyof typeof specialLimits)[]) {
    const [label, low, high] = specialLimits[key]
    if (!Number.isInteger(p[key]) || p[key] < low || p[key] > high) return label + '需为 ' + low + ' 至 ' + high + ' 的整数。'
  }
  if (red.some(name => !Object.keys(redPrices).includes(name)) || event.some(name => !specialEventItems.includes(name)))
    return '专项兑换含不支持的商品，请重新选择。'
  if (new Set([...red, ...event]).size !== red.length + event.length) return '同一种商品只能选择一个兑换区。'
  if (red.length && !p.growth_red_limit) return '采购凭证兑换需要填写每日支出上限。'
  if (event.length) {
    if (shopEnabled) return shopConflict
    if ([p.growth_event_name, p.growth_shop_name].some(s =>
      !s.trim() || s.length > 40 || /[\p{C}\p{Z}]/u.test(s.replace(/ /g, ''))))
      return '请分别填写游戏内活动和商店名称，各 1 至 40 个字符。'
    if (!p.growth_event_limit || !p.growth_event_price) return '活动兑换需要填写每日活动币支出上限与单份上限。'
  }
  return currencyError(p)
}

function medicineError(p: DailyPolicy) {
  const limit = p.growth_medicine_limit ?? 1
  if (!Number.isInteger(limit) || limit < 1 || limit > 10)
    return '培养每日用药上限需为 1 至 10 的整数。'
  if (p.expiring_medicine && (!Number.isInteger(p.expiry_hours) || p.expiry_hours < 1 || p.expiry_hours > 48))
    return '临期范围需为 1 至 48 小时的整数。'
  if (p.growth_medicine_fallback !== undefined && typeof p.growth_medicine_fallback !== 'boolean')
    return '请重新勾选是否允许使用其他限时理智药。'
  if (p.growth_medicine_fallback && !(p.growth_sanity && p.expiring_medicine))
    return '使用其他限时理智药需先勾选按培养总预算清理智和培养缺理智时用药。'
}

export function staffRequirements(p: DailyPolicy) {
  return [
    !p.base_shift && '基建自动换班',
    !p.growth_resources && '资源补缺',
    !p.growth_sanity && '按培养总预算自动清理智',
    !p.growth_auto_train && '资源充足后按总预算优先级培养',
  ].filter(Boolean).join('、')
}

export function workshopRequirements(p: DailyPolicy) {
  return [
    staffRequirements(p),
    !p.growth_expand && '展开合成配方',
    !p.material_craft && '培养材料自动合成',
  ].filter(Boolean).join('、')
}

export const workshopOptions = [
  { key: 'growth_chip_convert', label: '芯片与芯片组转换', hint: '只用配对职业的同级余量，保留直接培养和双芯片所需材料。每批 3 换 2，只缺 1 件时不转。' },
  { key: 'growth_book_craft', label: '技巧概要合成', hint: '每批 3 合 1，保留培养需要的低卷。企鹅物流样本可用时，还会比较直刷高卷与补低卷再合成的理智消耗。' },
  { key: 'growth_karma', label: '九色鹿因果与业报', hint: '核对当班计数，默认只加工培养需要的配方。额外消耗材料攒因果需要单独授权。' },
  { key: 'growth_karma_shifts', label: '九色鹿双保底与跨班加工', hint: '分别安排因果和业报，优先补高价值缺口。允许九色鹿到宿舍休息，默认满心情返岗。只用培养必需的 8 点心情配方积累业报。' },
  { key: 'growth_dorms', label: '多宿舍协同恢复', hint: '按空床、氛围、技能和实测速率选宿舍，可临时派待命恢复干员。九色鹿心情够用即返岗。不替换住员，达标恢复原班。' },
] as const

type WorkshopOption = typeof workshopOptions[number]['key']

export function workshopVisible(p: DailyPolicy, key: WorkshopOption) {
  if (p[key]) return true // Keep stale grants visible so they can be revoked.
  if (key === 'growth_dorms') return p.growth_karma_shifts
  return key !== 'growth_karma_shifts' || p.growth_karma
}

export function changeWorkshopOption(p: DailyPolicy, key: WorkshopOption, enabled: boolean): DailyPolicy {
  if (!enabled && key === 'growth_karma') return disableKarma(p)
  if (!enabled && key === 'growth_karma_shifts') return { ...p, growth_karma_shifts: false, growth_dorms: false }
  return { ...p, [key]: enabled }
}

export const paddingSources = {
  碳系与建材: ['碳', '碳素', '碳素组', '基础加固建材', '进阶加固建材', '高级加固建材'],
  低级养成材料: ['源岩', '代糖', '酯原料', '异铁碎片', '双酮', '破损装置', '固源岩', '糖', '聚酸酯', '异铁', '酮凝集', '装置'],
}
const paddingNames = Object.values(paddingSources).flat()

export function paddingError(p: DailyPolicy) {
  const { growth_karma_pad: enabled = false, karma_pad_limit: limit = 0, karma_pad_reserves: reserves = {} } = p
  if (typeof enabled !== 'boolean') return '请重新勾选是否允许九色鹿自动垫刀。'
  if (enabled && !p.growth_karma) return '自动垫刀需先开启九色鹿因果与业报。'
  if (!Number.isInteger(limit) || limit < (enabled ? 1 : 0) || limit > 50)
    return '每日额外垫刀上限需为 ' + (enabled ? 1 : 0) + ' 至 50 的整数。'
  if (!reserves || Array.isArray(reserves) || typeof reserves !== 'object')
    return '请重新填写允许用于垫刀的原料和保留量。'
  for (const [name, count] of Object.entries(reserves)) {
    if (!paddingNames.includes(name)) return name + ' 不能用于垫刀。'
    if (!Number.isInteger(count) || count < 0 || count > 999999)
      return name + ' 的垫刀保留量需为 0 至 999999 的整数。'
  }
  if (enabled && !Object.keys(reserves).length) return '请至少为一种允许用于垫刀的原料填写保留量。'
}

// A partial invalid edit must not prevent the user from revoking permission.
export function disablePadding(p: DailyPolicy): DailyPolicy {
  const off = { ...p, growth_karma_pad: false }
  return paddingError(off) ? { ...off, karma_pad_limit: 0, karma_pad_reserves: {} } : off
}

export function disableKarma(p: DailyPolicy): DailyPolicy {
  return { ...disablePadding(p), growth_karma: false, growth_karma_shifts: false, growth_dorms: false }
}

function paddingScope(p: DailyPolicy) {
  if (!p.growth_karma_pad) return ''
  const issue = paddingError(p)
  if (issue) return issue
  const reserves = Object.entries(p.karma_pad_reserves).map(([name, n]) => name + ' 留 ' + n).join('、')
  return '允许九色鹿每日额外垫刀最多 ' + p.karma_pad_limit + ' 批，占用加工额度。仅可消耗以下原料的余量，' + reserves + '。'
}

export function workshopScope(p: DailyPolicy) {
  if (!p.growth_workshop) return ''
  const extras = workshopOptions.filter(option => p[option.key]).map(option => option.label)
  return '按缺口和截止时间逐批加工，允许调整加工站和宿舍名单并消耗心情。'
    + (extras.length ? '另授权' + extras.join('、') + '。' : '只合成普通养成材料。')
    + (p.growth_karma_shifts ? '允许九色鹿换班休息，返岗后复核两种保底。业报只安排必要合成。' : '')
    + (p.growth_dorms ? '可派待命恢复干员入住空床，九色鹿心情够用可提前返岗。' : '')
    + paddingScope(p)
    + '副产品回仓核实后再调整计划，达标后按记录恢复原排班。'
}

export function workshopRelayAllowed(p: DailyPolicy, relay: WorkshopRelay) {
  if (!p.growth_workshop || !p.growth_karma || !p.growth_karma_shifts) return false
  if ((relay.action === 'pad' || relay.extra > 0) && !p.growth_karma_pad) return false
  if (relay.dorm && p.growth_dorms !== true) return false
  if (relay.action === 'assist') {
    const dorm = relay.dorm
    return !!dorm && relay.worker === '九色鹿' && /^宿舍[1-9]$/.test(relay.room) && dorm.room === relay.room
      && typeof dorm.helper === 'string' && !!dorm.helper.trim() && dorm.helper !== relay.worker
      && Number.isFinite(dorm.rate) && dorm.rate > 0 && Number.isInteger(dorm.goal) && dorm.goal <= 24
      && relay.mood != null && Number.isFinite(relay.mood) && relay.mood >= 0 && relay.mood < dorm.goal
      && Array.isArray(dorm.options) && dorm.options.some(row => row.room === dorm.room
        && row.helper === dorm.helper && row.rate === dorm.rate && Number.isInteger(row.free) && row.free > 0 && row.free < 5)
  }
  return true
}

export function workshopAllowed(p: DailyPolicy, job: WorkshopBatch) {
  if (!p.growth_workshop || (job.meter && !p.growth_karma)) return false
  if (job.padding) {
    const meter = job.meter
    if (!p.growth_karma_pad || paddingError(p) || !job.padding.target || meter?.name !== '因果'
      || meter.limit !== 40 || ![1, 2, 4].includes(meter.gain) || meter.before == null
      || !Number.isInteger(meter.before) || meter.before < 0 || meter.before + meter.gain >= meter.limit) return false
    const parts = Object.entries(job.parts ?? {})
    const reserves = job.padding.reserve
    if (!parts.length || parts.length !== Object.keys(reserves ?? {}).length
      || parts.some(([name, quantity]) => !Number.isInteger(quantity) || quantity < 1
        || !Object.hasOwn(p.karma_pad_reserves, name) || reserves[name] !== p.karma_pad_reserves[name])) return false
    if (job.category === 'building') return Number.isInteger(job.output) && (job.output ?? 0) > 0
    return !job.category && (job.output == null || job.output === 1)
  }
  if (job.category === 'chip') return p.growth_chip_convert && job.output === 2
  if (job.category === 'book') return p.growth_book_craft && job.output === 1
  return !job.category && (job.output == null || job.output === 1)
}

export function incomeRequirements(p: DailyPolicy) {
  return [
    !p.base_collect && '基建收菜',
    !p.growth_resources && '资源补缺',
    !p.growth_sanity && '按培养总预算自动清理智',
  ].filter(Boolean).join('、')
}

export const productionRecipes = ['赤金', '基础作战记录', '初级作战记录', '中级作战记录']

export function multiDefaults() {
  return { growth_multi: false, growth_factories: [], growth_trades: [], growth_products: [] }
}

export function multiError(p: DailyPolicy) {
  if (p.growth_multi !== undefined && typeof p.growth_multi !== 'boolean')
    return '请重新勾选是否启用多站排产。'
  const { growth_factories: factories = [], growth_trades: trades = [], growth_products: products = [] } = p
  const validStations = (ids: number[]) => Array.isArray(ids) && new Set(ids).size === ids.length
    && ids.every(id => Number.isInteger(id) && id >= 1 && id <= 9)
  if (!validStations(factories) || !validStations(trades))
    return '请选择 1 至 9 号站点，同类站点不能重复。'
  if (!Array.isArray(products) || new Set(products).size !== products.length
    || products.some(product => !productionRecipes.includes(product)))
    return '请重新选择允许切换的生产配方。'
  if (!p.growth_multi) return
  if (!p.growth_income) return '多站排产需先开启基建产出联动。'
  if (!factories.length) return '多站排产至少要选择一间制造站。'
  if (p.deliver_orders && !trades.length) return '已勾选订单交付，请至少选择一间贸易站。'
  if (p.growth_factory && !Number.isInteger(p.growth_station))
    return '请在专项补缺中填写有效的双芯片制造站编号。'
  if (p.growth_factory && !factories.includes(p.growth_station))
    return '已允许生产双芯片，请选中制造站' + p.growth_station + '，或在专项补缺中调整指定站。'
}

function multiScope(p: DailyPolicy) {
  const products = p.growth_products ?? []
  return '仅在制造站 ' + p.growth_factories.join('、') + (p.deliver_orders ? ' 和贸易站 ' + p.growth_trades.join('、') : '') + ' 按缺口排产。'
    + (products.length && p.growth_production_limit
      ? '可将空闲制造站切换为' + products.join('、') + '。'
      : '不切换新的常规配方。')
    + (p.growth_factory ? '允许在所选制造站切换和生产双芯片，每日合计最多 ' + p.growth_factory_limit + ' 件。' : '')
    + (p.growth_production_limit ? '赤金与作战记录每日合计最多新生产 ' + p.growth_production_limit + ' 件。' : '不追加赤金或作战记录。')
    + '全部目标达成后，在授权内恢复登记的原配方' + (p.growth_staff ? '和生产班组' : '') + '。'
    + '有在制品、人为变更、结果待核实或授权到期时，保留记录并暂停。'
}

function incomeError(p: DailyPolicy) {
  if (p.growth_income !== undefined && typeof p.growth_income !== 'boolean')
    return '请重新勾选是否按培养缺口安排基建产出。'
  if (p.growth_income && incomeRequirements(p))
    return '按培养缺口安排基建产出需先勾选' + incomeRequirements(p) + '。'
  const issue = multiError(p)
  if (issue) return issue
  if (p.growth_income && p.base_drone) {
    if (!Number.isInteger(p.drone_limit) || p.drone_limit < 1 || p.drone_limit > 200)
      return '按培养缺口加速需将每日无人机上限设为 1 至 200 的整数。'
    if (!Number.isInteger(p.drone_reserve) || p.drone_reserve < 0 || p.drone_reserve > 200)
      return '保留无人机需为 0 至 200 的整数。'
    if (!['赤金', '作战记录', '龙门商法'].includes(p.drone_product))
      return '请在「基建日常」重新选择加速目标。'
  }
  const { growth_production_limit: limit = 0, growth_gold_reserve: reserve = 0 } = p
  if (!Number.isInteger(limit) || limit < 0 || limit > 99)
    return '每日生产件数上限需为 0 至 99 的整数。'
  if (!Number.isInteger(reserve) || reserve < 0 || reserve > 999999)
    return '交付后保留赤金需为 0 至 999999 的整数。'
}

export function incomeScope(p: DailyPolicy) {
  if (!p.growth_income) return ''
  const issue = incomeError(p)
  if (issue) return issue
  const production = p.growth_production_limit ? '仅在空闲制造站按原配方生产，每日最多 ' + p.growth_production_limit + ' 件。' : '不追加生产。'
  const boost = p.growth_multi ? '按缺口在已授权站点间分配无人机，每日合计' : '只加速' + p.drone_product + '，每日最多一次，'
  return '按培养缺口收货。' + (p.growth_multi ? multiScope(p) : production)
    + (p.deliver_orders ? '交付龙门商法订单可消耗赤金，至少保留 ' + (p.growth_gold_reserve ?? 0) + ' 块。' : '不交付订单。')
    + (p.base_drone && p.drone_limit > 0
      ? boost + '限用 ' + p.drone_limit + ' 架无人机，保留 ' + p.drone_reserve + ' 架。'
      : '不使用无人机。')
}

export function sanityError(p: DailyPolicy) {
  const issue = medicineError(p) || incomeError(p) || paddingError(p)
  if (issue) return issue
  if (p.growth_staff !== undefined && typeof p.growth_staff !== 'boolean')
    return '请重新勾选是否按培养计划安排基建换班与训练协助。'
  if (p.growth_staff && staffRequirements(p))
    return '按培养计划排班需先勾选' + staffRequirements(p) + '。'
  if (p.growth_workshop !== undefined && typeof p.growth_workshop !== 'boolean')
    return '请重新勾选是否按培养计划安排加工站。'
  if (p.growth_workshop && workshopRequirements(p))
    return '加工站排班需先勾选' + workshopRequirements(p) + '。'
  for (const { key, label } of workshopOptions) {
    if (p[key] !== undefined && typeof p[key] !== 'boolean') return '请重新勾选是否允许' + label + '。'
    if (p[key] && !p.growth_workshop) return label + '需先开启加工站排班。'
  }
  if (p.growth_karma_shifts && !p.growth_karma) return '双保底与跨班加工需先开启九色鹿因果与业报。'
  if (p.growth_dorms && !p.growth_karma_shifts) return '多宿舍协同恢复需先开启九色鹿双保底与跨班加工。'
  if (p.growth_penguin !== undefined && typeof p.growth_penguin !== 'boolean')
    return '请重新勾选是否使用企鹅物流掉落统计。'
  if (p.growth_penguin && !(p.material_mode === 'growth' && p.growth_resources && p.material_farm && p.growth_sanity))
    return '使用企鹅物流掉落统计需开启培养总预算、资源补缺、刷材料和按培养总预算自动清理智。'
  if (!p.growth_sanity) return
  if (p.material_mode !== 'growth' || !p.growth_resources || !p.sanity_clear || p.sanity_stage)
    return '按培养总预算清理智需要开启资源补缺，并清空固定清理智关卡。'
  if (!p.material_farm && !p.growth_red_runs && !p.growth_event_runs)
    return '请勾选「刷材料」，或在专项兑换中开启红票或活动币刷取。'
  if (!Number.isInteger(p.growth_days) || p.growth_days < 1 || p.growth_days > 7)
    return '跨天培养授权天数需为 1 至 7 的整数。'
}

function validMinute(value: string) {
  if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d$/.test(value) || value.startsWith('0000')) return false
  // Compare calendar fields without applying the browser's time zone.
  const date = new Date(value + ':00Z')
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 16) === value
}

export function openingError(p: DailyPolicy) {
  const from = p.growth_open_from ?? ''
  const until = p.growth_open_until ?? ''
  if (p.growth_auto_open !== undefined && typeof p.growth_auto_open !== 'boolean')
    return '请重新选择是否自动获取官网公告。'
  if ((p.growth_auto_open || from || until) && (p.material_mode !== 'growth' || !p.growth_resources))
    return '官网公告和全开放时段仅适用于培养总预算的资源补缺。'
  if (!from && !until) return
  if (!from || !until) return '请同时填写全开放开始和截止时间，或清空两项。'
  if (!validMinute(from) || !validMinute(until)) return '请按北京时间填写有效的年月日、小时和分钟。'
  if (from >= until) return '全开放开始时间须早于截止时间。'
}

export function openingWindow(p: DailyPolicy) {
  if (openingError(p)) return ''
  if (!p.growth_open_from) return p.growth_auto_open
    ? '按国服官网公告核对开放时段，未能确认时沿用周表。' : ''
  return '手动设置的资源关与芯片关（含 AP）全开放时段为北京时间 '
    + p.growth_open_from.replace('T', ' ') + ' 至 ' + p.growth_open_until.replace('T', ' ') + '，不含截止时刻。'
    + (p.growth_auto_open ? '手动时段优先，不叠加官网公告。' : '')
}

export function growthError(p: DailyPolicy) {
  const issue = openingError(p) || sanityError(p)
  if (issue) return issue
  if (p.material_mode !== 'growth' && (p.growth_resources || p.growth_auto_train))
    return '资源补缺与按总预算培养仅适用于「按培养总预算」。'
  if (p.growth_auto_train && !p.growth_resources)
    return '按总预算培养需要先开启资源补缺。'
  if (p.growth_auto_train && !p.operator_training && !p.module_training)
    return '按总预算培养需要在下方勾选干员养成或模组养成，并选择具体动作。'
  if (p.material_stages.length > 40) return '候选清单最多 40 关。'
  if (p.material_stages.some(s => !storyStage.test(s) && !(p.growth_resources && resourceStage.test(s))))
    return p.growth_resources
      ? '候选清单只接受普通主题曲关卡、CE-1 至 6、LS-1 至 6、CA-1 至 5、PR-A 至 D 的 1 或 2 关。'
      : '当前候选清单只接受普通主题曲关卡。资源关需在「按培养总预算」中开启资源补缺。'
}

export function disableGrowthStaff(p: DailyPolicy): DailyPolicy {
  return { ...p, growth_staff: false, base_shift: p.base_shift && (!p.growth_staff || !!p.growth_workshop) }
}

export function disableGrowthWorkshop(p: DailyPolicy): DailyPolicy {
  return {
    ...disableKarma(p), growth_workshop: false, growth_chip_convert: false, growth_book_craft: false,
    base_shift: p.base_shift && (!p.growth_workshop || !!p.growth_staff),
  }
}

export function disableGrowthShifts(p: DailyPolicy): DailyPolicy {
  // Never turn the last cultivation-only grant into an independent base rotation.
  return disableGrowthWorkshop(disableGrowthStaff(p))
}

export function disableGrowthIncome(p: DailyPolicy): DailyPolicy {
  // Revoking a linked grant must not reactivate independent collection or acceleration.
  if (!p.growth_income && !p.growth_multi) return p
  return {
    ...p, ...multiDefaults(), growth_income: false, growth_production_limit: 0, growth_gold_reserve: 0,
    base_collect: false, deliver_orders: false, base_drone: false,
  }
}

export function changeTrainingMode(p: DailyPolicy, enabled: boolean): DailyPolicy {
  return {
    ...disableGrowthShifts(p), growth_auto_train: enabled,
    operator_training: false, module_training: false, training_actions: [], module_actions: [],
  }
}

export function changeGrowthSanity(p: DailyPolicy, enabled: boolean): DailyPolicy {
  return {
    ...(enabled ? p : clearActivity(disableGrowthIncome(disableGrowthShifts(p)))),
    growth_sanity: enabled, sanity_clear: enabled, sanity_stage: '',
    growth_penguin: enabled && p.material_farm && p.growth_penguin === true,
    expiring_medicine: enabled && p.expiring_medicine,
    growth_medicine_limit: enabled ? (p.growth_medicine_limit ?? 1) : 1,
    growth_medicine_fallback: false,
    growth_days: enabled ? (p.growth_days ?? 2) : 2,
    sanity_runs: Number.isInteger(p.sanity_runs) && p.sanity_runs >= 1 && p.sanity_runs <= 50
      ? p.sanity_runs : 10,
  }
}

export function changeMedicine(p: DailyPolicy, enabled: boolean): DailyPolicy {
  return {
    ...p, expiring_medicine: enabled, growth_medicine_fallback: false,
    growth_medicine_limit: enabled && p.growth_sanity ? (p.growth_medicine_limit ?? 1) : 1,
  }
}

export function medicineScope(p: DailyPolicy) {
  if (!p.expiring_medicine) return '未授权用药。'
  const issue = medicineError(p)
  if (issue) return issue
  if (!p.growth_sanity) return '每日最多 1 瓶，仅限 ' + p.expiry_hours + ' 小时内到期的预选药剂。'
  return '仅在培养作战缺理智时用药，每日最多 ' + (p.growth_medicine_limit ?? 1) + ' 瓶。'
    + (p.growth_medicine_fallback ? '优先用 ' + p.expiry_hours + ' 小时内到期的药，用完后可用其他已核实的限时理智药。'
      : '只用 ' + p.expiry_hours + ' 小时内到期的药。')
}

export function disableResources(p: DailyPolicy): DailyPolicy {
  const stages = p.material_stages.filter(stage => storyStage.test(stage))
  const base = p.growth_sanity ? changeGrowthSanity(p, false) : disableGrowthIncome(p)
  return {
    ...(p.growth_auto_train ? changeTrainingMode(base, false) : disableGrowthShifts(base)),
    ...specialDefaults(),
    growth_resources: false, growth_penguin: false,
    growth_auto_open: false, growth_open_from: '', growth_open_until: '',
    material_stages: stages,
    // An empty list means unrestricted selection. Never widen a resource-only whitelist.
    material_farm: p.material_farm && (!p.material_stages.length || stages.length > 0),
  }
}

export function changeMaterialMode(p: DailyPolicy, mode: DailyPolicy['material_mode']): DailyPolicy {
  if (mode !== 'growth' && p.material_mode !== 'growth') return { ...p, material_mode: mode }
  return {
    ...disableResources(changeTrainingMode(p, false)), material_mode: mode,
    depot_scan: false, material_farm: false, material_craft: false,
  }
}
