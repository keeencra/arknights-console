import { lazy, Suspense, useEffect, useState } from 'react'
import type { AccountOverview, DailyBaseUsage, DailyPolicy, ExportInfo, MaterialReport, OverviewResponse, SixStar, SpecialKind, SpecialUsage, WorkshopPlan } from '../types'
import { activityScope, activityShop, farmsCurrency, incomeScope, medicineScope, openingWindow, specialSources, workshopScope } from './growthPolicy'
import { ExportSource, formatTime } from './DataSource'
import { dailySteps, materialFarmName, rewards, stepLabel } from './useAutopilot'
import { MODULE_DEPLOY } from './policyOptions'
import GameProgress, { type ObservationMap } from './GameProgress'

const TrainingPanel = lazy(() => import('./TrainingPanel'))
const ModulePanel = lazy(() => import('./ModulePanel'))
const MaterialGaps = lazy(() => import('./MaterialGaps'))
const GrowthWorkshop = lazy(() => import('./GrowthWorkshop'))

type Stock = Record<string, number>
type LiveBattleEvidence = {
  frames: number; kills: number; life: number
  deployments: number; skills: number; adjustments: number; rescues: number
  tracked?: number; warnings?: number; interceptions?: number; repositions?: number
  barless_tracks?: number; camera_pans?: number
  camera_locks?: number; pan_deployments?: number; pan_skill_checks?: number; assists?: number
  devices?: number; cards?: number; barrier_orders?: number; barriers?: number
}
type Receipt = {
  step: string; target: string; event: string; created_at: string; resolved_at: string | null
  outcome: string; facts: { cost?: number; currency?: string; before?: number | string[]; cards?: number
    action?: string; quote?: { balance: number; price: number; pack: number }; gap?: number
    job?: { kind: SpecialKind; name: string; station?: number; gap: number; product_before: number; event?: string; shop?: string }; quantity?: number
    income_job?: {
      kind: 'harvest' | 'orders' | 'produce' | 'accelerate' | 'switch' | 'restore'
      station: number; product: string; previous?: string; quantity: number; gold: number; income: number
    }
    staff?: { kind?: string; restoring?: boolean; before?: string[]; after?: string[]; helper?: boolean; name?: string; skills?: string[] }
    output?: number; category?: 'chip' | 'book' | 'building'
    padding?: { target: string; reserve: Stock }; parts?: Stock
    weekly?: number; cap?: number; gain?: number; minutes_left?: number; job_id?: number; attempt?: number
    need?: { stage: string; cost: number; reserve: number; gap: number; source: string }
    from_role?: string; to_role?: string; sanity?: number
    support?: string; generated?: boolean; replacements?: string[][]
    complex?: boolean; live?: boolean; variant?: number; routes?: number; waves?: number; deployment?: DailyPolicy['module_deploy']; enemy_total?: number
    node_type?: 'tutorial' | 'fixed' | 'battle'; cross?: boolean; unlock_role?: 'WARRIOR' | 'MEDIC'
    kind?: string; count?: number; plan?: string[]; placed?: number; visit?: number; slot?: number; discount?: number; tags?: string[] }
  evidence: { after?: number | string[]; product_after?: number; quantity?: number; cost?: number; station?: number
    queue?: number; received?: number; gold_after?: number
    balance?: number; gain?: number
    weekly?: number; income?: number; placed?: number; stars?: number; strip?: number; device?: number; recorded?: boolean; replaced?: boolean; failure?: 'defeat' | 'rejected'; defeated_enemies?: number; unlocked?: boolean; live?: LiveBattleEvidence }
}

const medicineSources: Record<string, string> = {
  material_farm: '材料与资源', red: '红票', event: '活动币',
  module_mission: '模组任务', module_prerequisite: '模组前置作战',
}

function MedicineReceipt({ facts: f, evidence: e }: Pick<Receipt, 'facts' | 'evidence'>) {
  const need = f.need
  return <>
    理智 {f.before ?? '—'} → {e.after ?? '待核实'} · 1 瓶
    <p className="muted-small">标示恢复 {f.gain ?? '—'} 理智 · 剩余有效期 ≤ {f.minutes_left ?? '—'} 分钟</p>
    {need && <p className="muted-small">{medicineSources[need.source] ?? '培养作战'} · {need.stage}
      {' · '}单场 {need.cost} · 保留 {need.reserve} · 用药前还缺 {need.gap} 理智</p>}
  </>
}

function IncomeReceipt({ facts: f, evidence: e, outcome }: Pick<Receipt, 'facts' | 'evidence' | 'outcome'>) {
  const job = f.income_job
  if (!job) return <>基建回执待核实</>
  const verified = outcome === 'verified'
  if (job.kind === 'switch' || job.kind === 'restore') return <>
    制造站 {job.station} · {verified ? '已核实' : '计划'}{job.kind === 'restore' ? '恢复原配方' : '切换配方'}
    <p className="muted-small">{job.previous || '待核实'} → {job.product}</p>
  </>
  return <>
    {job.product === '龙门商法' ? '贸易站' : '制造站'} {job.station} · {job.product}
    <p className="muted-small">
      {job.kind === 'orders' ? verified
        ? <>赤金 −{job.gold} · 龙门币 +{e.income ?? job.income} · 剩余赤金 {e.gold_after ?? '待核实'}</>
        : <>拟用 {job.gold} 赤金交付 · 预计 {job.income} 龙门币</>
        : job.kind === 'produce' ? <>{verified ? '已提交生产 ' : '拟提交生产 '}{verified ? e.queue ?? job.quantity : job.quantity} 件</>
        : job.kind === 'harvest' ? <>{verified ? '已收货 ' : '拟收货 '}{verified ? e.received ?? job.quantity : job.quantity} 件</>
        : <>无人机 {f.before ?? '待核实'} → {verified ? e.after ?? '待核实' : '待核实'} · {verified ? '使用 ' : '拟用 '}{job.quantity} 架</>}
    </p>
  </>
}

function SpecialReceipt({ facts: f, evidence: e, outcome }: Pick<Receipt, 'facts' | 'evidence' | 'outcome'>) {
  const job = f.job
  if (!job) return <>专项记录待核实</>
  const verified = outcome === 'verified'
  if (f.action === 'farm') return <>
    {job.kind === 'red' ? '刷红票' : '刷活动币'} · {job.name} × {f.quote?.pack ?? '—'}
    {job.event && <p className="muted-small">{job.event} · {job.shop}</p>}
    <p className="muted-small">单份 {f.quote?.price ?? '—'} · 战前还缺 {f.gap ?? '—'}</p>
    <p className="muted-small">余额 {f.quote?.balance ?? '—'} → {e.balance ?? '待核实'}
      {verified && e.gain != null && '（+' + e.gain + '）'}</p>
    <p className="muted-small">理智 {f.before ?? '—'} → {e.after ?? '待核实'}{e.stars && ' · ' + e.stars + ' 星'}</p>
  </>
  const source = job.kind === 'factory' ? '制造站' + (e.station ?? job.station ?? '待核实') : specialSources[job.kind]
  return <>
    {source} · {job.name} × {e.quantity ?? f.quantity ?? '—'} · 原缺口 {job.gap}
    {job.kind === 'event' && job.event && job.shop && <p className="muted-small">{job.event} · {job.shop}</p>}
    <p className="muted-small">库存 {job.product_before} → {e.product_after ?? '待核实'}</p>
    {job.kind !== 'factory' && <p className="muted-small">
      {job.kind === 'red' ? '采购凭证' : '活动币'}{verified ? '扣除' : '拟扣'} {e.cost ?? f.cost ?? '—'}
      {' · '}{f.before ?? '—'} → {e.after ?? '待核实'}
    </p>}
  </>
}
interface Briefing {
  workshop?: WorkshopPlan | null
  daily?: {
    day: string; policy: DailyPolicy
    materials?: MaterialReport | null
    usage: {
      hired: number[]; started: number[]; visits: number; limited: boolean
      collected: boolean; earned: number | null; slots: number[]; spent: number
      manual: number; last_at: string | null
      crafted: number; craft_lmd: number; padded?: number
      special?: SpecialUsage
      training_steps: number; training_lmd: number
      module_steps: number; module_lmd: number; module_blocks: number; module_runs: number; module_prts_runs: number; module_stalled: string[]
      module_failures: number; module_switches: number
      module_support_runs: number; module_generated_runs: number; module_replacements: number
      module_complex_runs: number; module_optimized_runs: number
      module_chapters: number; module_crystals: number; module_pushes: number; module_forms: number; module_stories: number
      module_tutorials: number; module_fixed: number; module_cross: number; module_role_unlocks: number
      base: DailyBaseUsage
      combat: { week: string; annihilation: number; expiring_medicine: number; sanity_clear: number; material_farm: number; spent: number; restored: number }
    } | null
  }
  rewards?: {
    day: string
    event?: { name: string; starts_at: string; ends_at: string } | null
    selected: string[]
    receipts: Record<string, Pick<Receipt, 'created_at' | 'resolved_at' | 'outcome'>> | null
  }
  observations: ObservationMap | null
  account_id: string
  generated_at: string
  sources: { box: ExportInfo; depot: ExportInfo }
  operators: Array<SixStar & { rarity: number; skill: number | null }>
  history: {
    names: Record<string, string>; current: Stock; skipped: number
    rows: Array<{ day: string; at: string; stock: Stock }>
  }
  log: {
    core?: { at: string; visits: number; limit: boolean; balance: number | null
      purchases: Array<{ at: string; cost: number | null; name?: string; discount?: number | null }>; vacancies: Record<string, boolean>
      clues: Stock; rooms: Array<{ name: string; operators: string[]; product: string }> } | null
    updated_at: string | null; unmatched: number
    daily: Array<{ name: string; at: string; status: string; today: boolean }>
    recruit: Array<{ at: string; tags: string[] }>
    battles: Array<{ at: string; stage: string; runs: number; sanity: number; drops: Stock }>
  }
  review: { receipts: Receipt[]; stages: Record<string, string> } | null
  event: string
  stages: string[]
  bound: boolean
  access?: { issues: string[]; enabled: boolean; read_only: boolean; spending: boolean; limit: number
    rules: Array<{ name: string; selected: boolean; detail: string }> }
}

const outcomes: Record<string, string> = {
  verified: '结果已核验', pending: '待核实', manual_applied: '人工确认已生效', manual_not_applied: '人工确认未生效',
}
const currencies: Record<string, string> = { green: '绿票', yellow: '黄票', event: '活动币', credit: '信用' }
const professions: Record<string, string> = { CASTER: '术师', WARRIOR: '近卫', MEDIC: '医疗' }

function ModuleReceipt({ facts: f, evidence: e, outcome }: Pick<Receipt, 'facts' | 'evidence' | 'outcome'>) {
  const verified = outcome === 'verified' || outcome === 'manual_applied'
  if (f.kind === 'chapter') return <>事相结晶 {f.before ?? '—'} → {e.after ?? '待核实'} · {verified ? '使用' : '计划使用'} {f.cost ?? '—'} 个</>
  if (f.kind === 'form' || f.kind === 'restore') return <>
    {f.kind === 'restore' ? '恢复职业' : '切换职业'} · {professions[f.from_role ?? ''] ?? '—'} → {professions[f.to_role ?? ''] ?? '—'}
  </>
  if (f.kind === 'story') return <>{f.cross && '跨章 · '}{verified ? '已通过前置剧情' : '前置剧情'}</>
  const tutorial = f.node_type === 'tutorial'
  const fixed = f.node_type === 'fixed'
  const preset = tutorial || fixed
  const role = f.unlock_role && professions[f.unlock_role]
  const stageType = tutorial ? '教学关' : fixed ? '固定编队' : '前置关'
  if (f.before == null) return <>{verified ? '已核实' : '计划'} 1 步 · {f.cost} 龙门币</>
  return <>
    {f.cross && '跨章 · '}{f.kind === 'prerequisite' && stageType + ' · '}
    {f.complex ? '本地复杂作业' : f.generated ? '本地生成作业' : f.job_id ? 'PRTS #' + f.job_id : tutorial ? '教学引导' : fixed ? '预设队伍' : '任务代理'}
    {f.complex && f.variant != null ? f.variant === 0 ? ' · 首轮' : ' · 优化方案 ' + f.variant
      : f.attempt && ' · 第 ' + f.attempt + ' 份作业'} · 理智 {f.before} → {e.after ?? '待核实'}{e.stars === 3 && ' · 三星'}
    {(f.routes != null || f.waves != null || f.deployment) && <p className="muted-small">
      {[f.routes != null && f.routes + ' 条路线', f.waves != null && f.waves + ' 波敌人',
        f.deployment && MODULE_DEPLOY[f.deployment],
        e.defeated_enemies != null && f.enemy_total != null && '歼敌 ' + e.defeated_enemies + '/' + f.enemy_total].filter(Boolean).join(' · ')}
    </p>}
    {f.live && <p className="muted-small">{e.live?.frames
      ? <>实战识别 {e.live.frames} 帧 · 末次读数为歼敌 {e.live.kills}、生命 {e.live.life}
        <br />已下达部署指令 {e.live.deployments} 次 · 已为 {e.live.skills} 名干员开启手动技能就绪检查
        <br />已下达动态调整指令 {e.live.adjustments} 次（含漏怪补救 {e.live.rescues} 次）
        {e.live.tracked != null && <><br />确认轨迹 {e.live.tracked} 条 · 预警 {e.live.warnings} 条 · 改位指令 {e.live.repositions} 次 · 提前拦截指令 {e.live.interceptions} 次</>}
        {e.live.barless_tracks != null && <> · 其中无血条轨迹 {e.live.barless_tracks} 条</>}
        {e.live.camera_pans != null && <> · 检测到镜头平移 {e.live.camera_pans} 次</>}
        {e.live.camera_locks != null && <><br />坐标校准 {e.live.camera_locks} 次 · 镜头移动后部署指令 {e.live.pan_deployments} 次 · 技能就绪检查 {e.live.pan_skill_checks} 次</>}
        {e.live.assists != null && <><br />已安排干员配合机关 {e.live.assists} 处</>}
        {e.live.devices != null && <><br />已核对机关 {e.live.devices} 项 · 装置卡 {e.live.cards} 张 · 火力覆盖路障 {e.live.barrier_orders} 格，其中 {e.live.barriers} 格观察到清除迹象</>}</>
      : '实战识别 · 暂无有效读数'}</p>}
    {role && <p className="muted-small">阿米娅 · {role}{verified && e.unlocked ? '职业已解锁' : '解锁路线'}</p>}
    {!!f.replacements?.length && <p className="muted-small">替换方案 · {f.replacements.map(([a, b]) => a + ' → ' + b).join('、')}</p>}
    {f.support && <p className="muted-small">助战目标 · {f.support}</p>}
    {(f.generated || !!f.job_id) && !preset && <p className="muted-small">{e.failure === 'rejected' ? 'MAA 启动前拒绝作业' : e.failure === 'defeat' ? '已核实战败'
      : f.support ? '助战作战无法保存代理' : e.recorded ? (e.replaced ? '已更新代理' : '已生成代理') : '代理记录待核实'}</p>}
  </>
}

function Review({ data, onReview }: { data: Briefing; onReview: () => void }) {
  const review = data.review
  const access = data.access
  const issues = [...(access?.issues ?? [])]
  for (const item of data.log.daily) {
    if (item.today && ['出错', '已停止'].includes(item.status)) issues.push(item.name + ' · ' + item.status + ' · ' + formatTime(item.at))
  }
  if (data.log.unmatched) issues.push('近 7 日有 ' + data.log.unmatched + ' 条作战记录无法配对，已从收益统计排除。')
  if (!review) issues.push('操作回执读取异常。')
  return <>
    <h2>异常与授权核对</h2>
    {issues.length ? <ul className="text-warn">{issues.map((message, i) => <li key={i}>{message}</li>)}</ul>
      : <p className="muted-small">当前记录中未发现需优先复核的异常。执行前需确认单轮或限时批次演练。</p>}
    {access && <>
      <div className="chip-list">
        <span className="chip">{access.read_only ? '只读模式' : '只读已关闭'}</span>
        <span className="chip">{access.enabled ? '本号已加入演练' : '本号未加入演练'}</span>
        <span className="chip">货币支出{access.spending ? '已开启' : '已关闭'}</span>
        <span className="chip">全部账号共用每批 {access.limit} 次上限</span>
      </div>
      <div className="table-scroll"><table className="shop-table">
        <thead><tr><th>任务</th><th>账号设置</th><th>本地演练限制</th></tr></thead>
        <tbody>{access.rules.map(r => <tr key={r.name}><td>{r.name}</td><td>{r.selected ? '已勾选' : '未启用'}</td><td>{r.detail}</td></tr>)}</tbody>
      </table></div>
    </>}
    <div className="card-head">
      <div><h2>托管复核 · 最近 50 笔</h2>
        <p className="muted-small">只列当前账号及绑定 UID 的本地提交。演练、任务日志和手记不计入结算。</p></div>
      <button className="btn" onClick={onReview}>查看授权与待核实项</button>
    </div>
    {!review ? <p className="alert">回执读取失败，状态待核实。</p> : !data.bound
      ? <p className="text-warn">尚未绑定 UID，无法归属历史回执。</p>
      : !review.receipts.length ? <p className="muted-small">暂无匹配的提交记录。</p>
      : <div className="table-scroll"><table className="shop-table">
        <thead><tr>{['提交时间', '操作与目标', '消耗或结果', '结论', '结案时间'].map(s => <th key={s}>{s}</th>)}</tr></thead>
        <tbody>{review.receipts.map(({ step, target, event, created_at, resolved_at, outcome, facts: f, evidence: e }, i) =>
          <tr key={i}>
            <td>{formatTime(created_at)}</td>
            <td>{stepLabel(step)} · {target}{event && step.startsWith('event') && <p className="muted-small">{event}</p>}</td>
            <td>{step === 'base_shift' ? <>
                {f.staff?.kind === 'production' && (f.staff.restoring ? '恢复原班组 · ' : '生产换班 · ')}
                {f.staff?.kind === 'workshop' && (f.staff.restoring ? '恢复加工岗位 · ' : '加工站换班 · ')}
                {f.staff?.kind === 'workshop_dorm' && (f.staff.helper
                  ? <>恢复协助 · {f.staff.name}{!!f.staff.skills?.length && '（' + f.staff.skills.join('、') + '）'} · </>
                  : '加工干员休息 · ')}
                {f.staff?.kind === 'workshop_return' && (f.staff.helper ? '结束恢复协助 · ' : '恢复宿舍名单 · ')}
                {Array.isArray(f.before) && f.before.join('、') || f.staff?.before?.join('、') || '空位'} → {Array.isArray(e.after) ? e.after.join('、') || '空位' : '计划 ' + ((f.plan ?? f.staff?.after)?.join('、') || '空位')}
              </>
              : f.income_job && (step === 'base_collect' || step === 'base_drone') ? <IncomeReceipt facts={f} evidence={e} outcome={outcome} />
              : step === 'base_collect' ? <>{f.kind === 'orders' ? '订单交付' : '制造站收货'} · {f.count} 处 {e.income && ' · 龙门币 +' + e.income}</>
              : step === 'base_drone' ? <>无人机 {f.before} → {e.after ?? '待核实'} · 本次 {f.cost} 架</>
              : step === 'expiring_medicine' ? <MedicineReceipt facts={f} evidence={e} />
              : step === 'annihilation' ? <>合成玉 {f.weekly} → {e.weekly ?? '—'} / {f.cap}<p className="muted-small">1 张委托卡 · 理智 {f.before} → {e.after ?? '—'}</p></>
              : step === 'operator_training' ? <>养成 1 步{f.cost ? ' · ' + f.cost + ' 龙门币' : ''}{target.includes('开始专精') && ' · 开始训练不代表已结训'}</>
              : step === 'module_training' ? <ModuleReceipt facts={f} evidence={e} outcome={outcome} />
              : step === 'growth_special' ? <SpecialReceipt facts={f} evidence={e} outcome={outcome} />
              : step === 'material_craft' ? <>
                {outcome !== 'verified' && '拟'}{f.padding ? '垫刀' : f.category === 'chip' ? '转换' : '加工'} {target} × {f.output ?? 1} · 龙门币 {f.before} → {e.after ?? '待核实'}
                {f.padding && <p className="muted-small">保底目标 {f.padding.target} · 原料 {Object.entries(f.parts ?? {}).map(([name, n]) => name + ' × ' + n).join('、') || '待核实'}</p>}
              </>
              : step === 'sanity_clear' || step === 'material_farm' ? <>理智 {f.before} → {e.after ?? '—'} · {e.stars ? e.stars + ' 星' : '无三星回读'}</>
              : step === 'base_clue' ? f.kind === 'insert' ? <>已放入 {f.placed} → {e.placed ?? '待核实'}</> : target
              : f.cost != null ? <>{outcome === 'verified' ? '扣除' : '拟扣'} {f.cost} {currencies[f.currency ?? '']} · {f.before ?? '—'} → {e.after ?? '—'}
                {step === 'credit_shop' && <p className="muted-small">{f.slot} 号货位 · 降价 {f.discount}%</p>}</>
              : step === 'collect_credit' ? <>信用 {f.before} → {e.after ?? '—'}</>
              : step === 'recruit' ? f.kind === 'hire' ? '聘用候选人' : <>9 小时 · 1 张许可 · {f.tags?.join('、') || '不选标签'}</>
              : step === 'visit_friends' ? <>当日第 {f.visit} 次访问</>
              : step.startsWith('claim_') && outcome === 'verified' ? '已核对奖励弹窗、领取状态与首页 UID'
              : e.stars ? e.stars + ' 星' : f.cards ? <>拟用 {f.cards} 张代理卡 · 进度 {e.strip ?? '—'} / {e.device ?? '—'}</> : '—'}</td>
            <td><span className={'tag ' + (outcome === 'verified' ? 'tag-success' : outcome === 'pending' ? 'tag-error' : '')}>{outcomes[outcome] ?? '待核实'}</span></td>
            <td>{resolved_at ? formatTime(resolved_at) : '—'}</td>
          </tr>)}</tbody>
      </table></div>}
    <h3>活动路线 · {data.event || '未指定活动'}</h3>
    <div className="chip-list">
      {data.stages.map(s => <span key={s} className="chip">{s} · {outcomes[review?.stages[s] ?? ''] ?? '待核实'}</span>)}
      {!data.stages.length && <span className="muted-small">在「限时活动」配置关卡后可按顺序查看结算。</span>}
    </div>
  </>
}

function DailyUsage({ daily, bound }: { daily: NonNullable<Briefing['daily']>; bound: boolean }) {
  const { policy: p, usage: u } = daily
  const growthRuns = u ? u.combat.material_farm + u.combat.sanity_clear + (u.special?.red_runs ?? 0) + (u.special?.event_runs ?? 0) : 0
  const runs = (n: number | undefined, limit: number) => n || limit
    ? '（刷取 ' + (n ?? 0) + (limit ? ' / ' + limit : '') + ' 场）' : ''
  const figures = u && {
    base_collect: [u.base.harvest_rooms?.length ? '制造站 ' + u.base.harvest_rooms.join('、') + ' 已收货'
      : u.base.supply.includes('harvest') ? '已收取产物' : '暂无收货回执',
      (u.base.order_rooms?.length ? '贸易站 ' + u.base.order_rooms.join('、') + ' 已交付'
        : u.base.supply.includes('orders') ? '龙门商法已交付' : p.deliver_orders ? '暂无交付回执' : '订单交付关闭')
        + (u.base.switch_rooms?.length ? ' · 本班切换配方 ' + u.base.switch_rooms.length + ' 间' : '')
        + (u.base.restore_rooms?.length ? ' · 本班恢复原配方 ' + u.base.restore_rooms.length + ' 间' : '')
        + (p.growth_income || u.base.produced ? ' · 今日提交生产 ' + (u.base.produced ?? 0)
          + (p.growth_income ? ' / ' + p.growth_production_limit : '') + ' 件' : '')],
    base_shift: ['已换 ' + u.base.rooms.length + ' 间', u.base.rooms.join('、') || (p.growth_staff || p.growth_workshop ? '按培养计划换班' : p.full_rotation ? '全基建轮换' : '低心情替换与补位')],
    base_drone: ['已用 ' + u.base.drones + ' / ' + p.drone_limit + ' 架',
      (p.growth_multi ? '按缺口跨站分配' : '目标 ' + p.drone_product) + ' · 保留 ' + p.drone_reserve + ' 架'
        + (u.base.drone_rooms?.length ? ' · 今日已加速 ' + u.base.drone_rooms.join('、') : '')],
    base_clue: [u.base.clues.includes('exchange') ? '已开启交流' : '暂无开启回执',
      (['好友收取','自产收取','快速放入'].filter((_, i) => u.base.clues.includes(['friends','self','insert'][i]))).join('、') || '不自动赠送线索'],
    recruit: ['新开 ' + u.started.length + ' / ' + p.recruit_limit, '聘用 ' + u.hired.length + ' 人 · 保留 ' + p.permit_reserve + ' 张许可'],
    visit_friends: ['已访 ' + u.visits + ' / ' + p.visit_limit, u.limited ? '已看到今日上限' : '不推算信用收益'],
    collect_credit: [!u.collected ? '暂无收取回执' : u.earned == null ? '人工确认已收' : '信用 +' + u.earned, '每日收取一次'],
    credit_shop: ['支出 ' + u.spent + ' / ' + p.credit_limit, '已购 ' + u.slots.length + ' 件 · 额度剩余 ' + Math.max(0, p.credit_limit - u.spent)],
    annihilation: ['本周 ' + u.combat.annihilation + ' / ' + p.annihilation_limit + ' 次', u.combat.week + ' 起 · 每次 1 张委托卡'],
    expiring_medicine: ['今日 ' + u.combat.expiring_medicine + ' / ' + (p.growth_sanity ? (p.growth_medicine_limit ?? 1) : 1) + ' 瓶',
      '临期 ≤ ' + p.expiry_hours + ' 小时 · 已恢复 ' + u.combat.restored + ' 理智'],
    depot_scan: [daily.materials?.source ?? '暂无读数', p.material_mode === 'growth' ? '本号培养总预算' : p.material_mode === 'modules' ? '本号模组计划' : p.material_mode === 'training' ? '本号培养计划' : '目标材料 ' + (p.material_goals?.length ?? 0) + ' 种'],
    material_craft: ['今日 ' + u.crafted + ' / ' + p.craft_limit + ' 批', '加工支出 ' + u.craft_lmd + ' / ' + p.craft_lmd_limit + ' 龙门币'
      + (p.growth_karma_pad ? ' · 其中垫刀 ' + (u.padded ?? '—') + ' / ' + p.karma_pad_limit + ' 批' : '')],
    growth_special: ['生产 ' + (u.special?.factory ?? '—') + (p.growth_factory ? ' / ' + p.growth_factory_limit : '') + ' 件',
      '红票支出 ' + (u.special?.red ?? '—') + (p.growth_red_items?.length ? ' / ' + p.growth_red_limit : '') +
      runs(u.special?.red_runs, p.growth_red_runs) +
      ' · 活动币支出 ' + (u.special?.event ?? '—') + (p.growth_event_items?.length || activityShop(p) ? ' / ' + p.growth_event_limit : '') +
      runs(u.special?.event_runs, p.growth_event_runs)],
    operator_training: ['今日 ' + u.training_steps + ' / ' + p.training_limit + ' 步', '养成支出 ' + u.training_lmd + ' / ' + p.training_lmd_limit + ' 龙门币'],
    module_training: [u.module_steps + ' / ' + p.module_limit + ' 步 · 作战 ' + u.module_runs + ' / ' + p.module_mission_runs + ' 场'
      + (u.module_prts_runs || p.module_unlock_roles.length || p.module_routes.some(r => r.mode !== 'proxy') ? ' · PRTS ' + u.module_prts_runs + ' / ' + p.module_prts_runs : ''),
      u.module_lmd + ' / ' + p.module_lmd_limit + ' 龙门币 · 已用 ' + u.module_blocks + ' 数据块'
      + (u.module_chapters || p.module_unlock_kinds.length ? ' · 章节解锁 ' + u.module_chapters + ' / ' + p.module_chapter_limit + ' 章，使用 ' + u.module_crystals + ' 个事相结晶' : '')
      + (u.module_pushes || p.module_push ? ' · 前置作战 ' + u.module_pushes + ' / ' + p.module_push_limit + ' 场' : '')
      + (u.module_tutorials || p.module_tutorial ? ' · 教学 ' + u.module_tutorials + ' 关' : '')
      + (u.module_fixed || p.module_fixed ? ' · 固定编队 ' + u.module_fixed + ' 场' : '')
      + (u.module_cross || p.module_cross_chapter ? ' · 跨章 ' + u.module_cross + ' / ' + p.module_cross_limit + ' 次（含剧情）' : '')
      + (u.module_stories ? ' · 前置剧情 ' + u.module_stories + ' 关' : '')
      + (u.module_role_unlocks || p.module_unlock_roles.length ? ' · 阿米娅新解锁 ' + u.module_role_unlocks + ' 个职业' : '')
      + (u.module_forms ? ' · 阿米娅职业变更 ' + u.module_forms + ' 次' : '')
      + (u.module_replacements ? ' · 累计替换 ' + u.module_replacements + ' 人次' : '')
      + (u.module_support_runs || p.module_support ? ' · 助战 ' + u.module_support_runs + ' / ' + p.module_support_limit + ' 场' : '')
      + (u.module_generated_runs || p.module_generate ? ' · 本地作业 ' + u.module_generated_runs + ' / ' + p.module_generate_limit + ' 场' : '')
      + (u.module_complex_runs || p.module_complex ? ' · 其中复杂作业 ' + u.module_complex_runs + ' 场' : '')
      + (u.module_optimized_runs || p.module_optimize ? ' · 优化重试 ' + u.module_optimized_runs + ' / ' + p.module_optimize_limit + ' 次' : '')
      + (u.module_switches || u.module_failures ? ' · 作业失败 ' + u.module_failures + ' 次 · 切换 ' + u.module_switches + ' 次' : '')],
    material_farm: ['今日 ' + u.combat.material_farm + ' / ' + p.material_runs + ' 场',
      materialFarmName(p, '当前目标 · ' + (p.material_stage || '未选关'), '按需刷取 · 智能选关')],
    sanity_clear: p.growth_sanity
      ? ['合计 ' + growthRuns + ' / ' + p.sanity_runs + ' 场', '仅按培养缺口 · 保留 ' + p.sanity_reserve + ' 理智']
      : ['今日 ' + u.combat.sanity_clear + ' / ' + p.sanity_runs + ' 场', (p.sanity_stage || '未选关') + ' · 保留 ' + p.sanity_reserve + ' 理智'],
  }
  return <>
    <h2>日常托管 · {daily.day}</h2>
    <p className="muted-small">按区服与 UID 汇总客户端已生效回执，待核实项单列。{u?.last_at && <>最近结案 {formatTime(u.last_at)} · 含人工确认 {u.manual} 笔</>}</p>
    {u && <p className="muted-small">收菜、换班统计本班（北京时间 {u.base.period} 起），剿灭按周统计，其余按游戏日统计。今日日常作战共消耗 {u.combat.spent} 理智。</p>}
    {daily.materials && <Suspense fallback={<p>正在读取材料缺口和开放日历…</p>}>
      <MaterialGaps report={daily.materials} />
    </Suspense>}
    {p.material_mode === 'growth' && (p.material_farm || p.material_craft || p.growth_special || p.growth_auto_train) && <p className="muted-small">
      {p.growth_resources ? '已纳入龙门币、作战记录、技巧概要及芯片。' : '总预算只补普通材料。'}
      {openingWindow(p)}
      {p.growth_penguin && !daily.materials?.penguin && '已启用企鹅物流选关，统计状态待核实。'}
      {activityScope(p)}
      {p.growth_special && '专项补缺只按实测缺口生产或兑换，每次 1 件或 1 份。'}
      {farmsCurrency(p) && '仅在可用余额不足一份时按授权选关，每场回店核对余额。'}
      实测库存不全会暂停备料，备齐后停止补缺。
      {p.growth_auto_train && '已授权的养成按总预算顺序执行，每步核对材料和进度，达标即停。'}
      {p.growth_staff && '基建换班已纳入培养计划，按心情和技能安排训练协助、' + (p.growth_multi ? '所选生产与贸易站点' : '制造站') + '和宿舍。'}
      {incomeScope(p)}
      {workshopScope(p)}
      {p.growth_sanity ? '材料、红票和活动币共用每日上限，达标后保留余量。' : p.sanity_clear && '已开启的固定关卡清理智仍会执行。'}
      {p.growth_sanity && medicineScope(p)}
    </p>}
    {u?.module_stalled.map(task => <p key={task} className="text-warn">{task} 今日已暂停，请核对代理打法和任务进度。</p>)}
    <div className="metrics daily-usage">
      {[...dailySteps.filter(r => !r.id.startsWith('base_')), ...dailySteps.filter(r => r.id.startsWith('base_'))].map(({ id, name }) => <div className="metric-box" key={id}>
        <span className="label">{id === 'expiring_medicine' && p.growth_sanity ? '培养缺理智时用药' : name} · {p[id] ? '已勾选' : '未启用'}</span>
        <strong>{!bound ? '未绑定 UID' : figures?.[id][0] ?? '台账读取失败'}</strong>
        {figures && <p className="muted-small">{figures[id][1]}</p>}
      </div>)}
    </div>
  </>
}

function Daily({ data, onReview }: { data: Briefing; onReview: () => void }) {
  const { log, rewards: today } = data
  const [stage, setStage] = useState('')
  const batches = log.battles.filter(b => !stage || stage === b.stage)
  const sanity = batches.reduce((n, b) => n + b.sanity, 0)
  const runs = batches.reduce((n, b) => n + b.runs, 0)
  const drops = new Map<string, number>()
  for (const b of batches) for (const [item, count] of Object.entries(b.drops)) drops.set(item, (drops.get(item) ?? 0) + count)
  return <>
    {data.daily && <DailyUsage daily={data.daily} bound={data.bound} />}
    {data.bound && data.workshop && !data.daily?.materials?.workshop && !data.daily?.materials?.schedule?.workshop &&
      <Suspense fallback={<p className="muted-small">正在读取加工回执…</p>}>
        <GrowthWorkshop plan={data.workshop} brief />
      </Suspense>}
    {today && <>
      <div className="card-head">
        <div><h2>日常领奖</h2>
          <p className="muted-small">{today.day} 游戏日 · 北京时间 04:00 换日 · {data.access?.enabled ? '已加入演练' : '未加入演练'}</p>
        </div>
        <button className="btn" onClick={onReview}>查看日常计划与台账</button>
      </div>
      <div className="metrics">
        {rewards.map(({ id, name }) => {
          const receipt = today.receipts?.['claim_' + id]
          return <div className="metric-box" key={id}>
            <span className="label">{name} · {today.selected.includes(id) ? '已勾选' : '未启用'}</span>
            {id === 'event' && today.event && <p className="muted-small">{today.event.name}
              {' · 北京时间 '}{today.event.ends_at.replace('T', ' ')} 截止</p>}
            <strong className={receipt?.outcome === 'pending' ? 'text-warn' : ''}>
              {!today.receipts ? '台账读取失败' : !data.bound ? '未绑定 UID' : receipt
                ? outcomes[receipt.outcome] ?? '待核实' : '暂无已领记录'}
            </strong>
            {receipt && <p className="muted-small">{formatTime(receipt.resolved_at ?? receipt.created_at)}</p>}
          </div>
        })}
      </div>
      <p className="note-line">仅统计本区服与 UID 的客户端台账。每类每日最多提交一次。无回执时，游戏内的领取状态仍需核实。</p>
    </>}
    <h2>MAA 日常记录</h2>
    <p className="muted-small">MAA 日志更新 {formatTime(log.updated_at)} · 仅统计最近 7 个游戏日的日志尾部，按北京时间 04:00 分日。任务完成不证明实际到账。</p>
    <div className="metrics">
      {log.daily.map(d => <div key={d.name} className="metric-box">
        <span className="label">{d.name} · {d.today ? '当日记录' : '历史记录'}</span>
        <strong className={d.status === '出错' ? 'text-warn' : ''}>{d.status}</strong>
        <p className="muted-small">{formatTime(d.at)}</p>
      </div>)}
    </div>
    {!log.daily.length && <p className="muted-small">暂无可核实的邮件、公招、好友、信用或基建等任务记录。</p>}
    {log.core && <div className="panel">
      <h3>今日会客室与信用记录</h3>
      <p className="muted-small">asst.log · {formatTime(log.core.at)} · 仅列本游戏日可见回调。缺少回调时无法推断是否完成。</p>
      <div className="chip-list">
        <span className="chip">访问回调 {log.core.visits} 次{log.core.limit && ' · 已达上限'}</span>
        <span className="chip">信用余额 {log.core.balance ?? '待核实'}</span>
        <span className="chip">购买回调 {log.core.purchases.length} 次</span>
        {Object.entries(log.core.clues).map(([key, count]) => <span className="chip" key={key}>{key} × {count}</span>)}
      </div>
      <div className="chip-list">{Object.entries(log.core.vacancies).map(([key, empty]) =>
        <span key={key} className={'tag ' + (empty ? 'tag-warn' : 'tag-success')}>线索 {key} · {empty ? '空缺' : '已放入'}</span>)}</div>
      {!!log.core.purchases.length && <details><summary>信用扣款核对</summary>
        {log.core.purchases.map((p, i) => <p key={i}>{formatTime(p.at)} · {p.name || '商品待核实'}
          {p.discount != null && '（减 ' + p.discount + '%）'} · {p.cost == null ? '缺少连续余额' : '余额减少 ' + p.cost}</p>)}
      </details>}
      {!!log.core.rooms.length && <details><summary>基建房间回调 · {log.core.rooms.length}</summary>
        {log.core.rooms.map(r => <p key={r.name}>{r.name} · {r.product || '产物未知'} · {r.operators.join(' / ') || '人员未知'}</p>)}
      </details>}
    </div>}
    {log.recruit.length > 0 && <details><summary>近期公招标签</summary>
      {log.recruit.map((r, i) => <p key={i}>{formatTime(r.at)} · {r.tags.join(' / ')}</p>)}
    </details>}
    <div className="card-head">
      <div><h2>理智与作战收益</h2>
        <p className="muted-small">只统计已匹配的行动和新增掉落。未配对记录 {log.unmatched} 条，已排除。</p></div>
      <select className="input" aria-label="筛选关卡" value={stage} onChange={e => setStage(e.target.value)}>
        <option value="">全部关卡</option>
        {[...new Set(log.battles.map(b => b.stage))].map(s => <option key={s}>{s}</option>)}
      </select>
    </div>
    {batches.length ? <>
      <strong>{runs} 次作战 · 消耗 {sanity} 理智</strong>
      <div className="chip-list">{Array.from(drops, ([item, count]) => <span className="chip" key={item}>
        {item} +{count} · 每百理智 {(count * 100 / sanity).toFixed(2)}
      </span>)}</div>
      <details><summary>查看 {batches.length} 批结算</summary>
        {batches.map((b, i) => <p key={i}>{formatTime(b.at)} · {b.stage} × {b.runs} · −{b.sanity} 理智 · {Object.entries(b.drops).map(([k, v]) => k + ' +' + v).join('、')}</p>)}
      </details>
    </> : <p className="muted-small">缺少可匹配的结算，暂不估算收益。</p>}
  </>
}

function Roster({ data, account, demo, onModules }: {
  data: Briefing; account: AccountOverview; demo: boolean; onModules: (search: string) => void
}) {
  const [search, setSearch] = useState('')
  const [rarity, setRarity] = useState('')
  const ops = data.operators.filter(o => (!rarity || o.rarity === Number(rarity)) && o.name.includes(search.trim()))
  return <>
    <h2>养成计划与干员图鉴</h2>
    <ExportSource data={data.sources.box} demo={demo} />
    <div className="job-list">{account.plans.map((p, i) => {
      const current = data.operators.find(o => o.name === p.name)
      const gaps = []
      if (current && current.elite < p.elite) gaps.push('精英 ' + current.elite + ' → ' + p.elite)
      if (current && p.skill_level && current.skill == null) gaps.push('技能等级待核实')
      if (current?.skill != null && current.skill < p.skill_level) gaps.push('技能 ' + current.skill + ' → ' + p.skill_level)
      return <div className="plan-row" key={i}>
        <strong>{p.name} · {p.role}</strong>
        <span>目标 E{p.elite} / 技{p.skill_level} / 专{p.mastery.join('-')}</span>
        <span className="muted-small">{current ? gaps.join(' · ') || '精英与技能等级无已知缺口' : '持有和练度待核实'}{p.mastery.some(Boolean) && ' · 专精请单独核实'}</span>
      </div>
    })}</div>
    <div className="toolbar">
      <input className="input" aria-label="筛选干员" placeholder="查找已持有干员" value={search} onChange={e => setSearch(e.target.value)} />
      <select className="input" aria-label="筛选星级" value={rarity} onChange={e => setRarity(e.target.value)}>
        <option value="">全部星级</option>
        {[6, 5, 4, 3, 2, 1].map(n => <option key={n} value={n}>{n} 星</option>)}
      </select>
      <span>{demo ? '示例节选' : '匹配'} {ops.length} 名</span>
      <button className="btn btn-sm" onClick={() => onModules(demo ? '' : search)}>查看模组培养</button>
    </div>
    {!data.operators.length && <p className="muted-small">没有可供比对的干员明细，请导入完整 Box。</p>}
    <div className="table-scroll"><table className="shop-table">
      <thead><tr>{['干员', '星级', '练度', '潜能', '技能等级'].map(s => <th key={s}>{s}</th>)}</tr></thead>
      <tbody>{ops.map(o => <tr key={o.name}>
        <td>{o.name}</td><td>{o.rarity || '—'}</td><td>{o.level ? 'E' + o.elite + ' L' + o.level : '待核实'}</td>
        <td>{o.potential || '—'}</td><td>{o.skill ?? '待核实'}</td>
      </tr>)}</tbody>
    </table></div>
  </>
}

const quantity = (stock: Stock, id: string) => Object.hasOwn(stock, id) ? stock[id] : null
function History({ data, demo }: { data: Briefing; demo: boolean }) {
  const { rows, current, names, skipped } = data.history
  const [query, setQuery] = useState('')
  const [chosen, setChosen] = useState('4003')
  const [from, setFrom] = useState('')
  const base = rows.find(r => r.day === from) ?? rows[0]
  const last = rows.at(-1)
  const ids = Object.keys(names)
  const id = ids.includes(chosen) ? chosen : ids[0]
  const max = Math.max(1, ...rows.map(r => quantity(r.stock, id) ?? 0))
  return <>
    <div className="card-head"><div>
      <h2>仓库历史与净变化</h2>
      <ExportSource data={data.sources.depot} demo={demo} />
    </div><span className="tag">{rows.length} 个游戏日 · 跳过 {skipped} 份异常或缺时间的导出</span></div>
    <p className="muted-small">同一游戏日取最后一次同步。缺项显示「—」，仅在两期都记录时计算净变化。净变化包含使用与兑换，不能当作关卡掉落。</p>
    {rows.length > 0 && <>
      <h3>{names[id]} · {rows[0].day} 至 {last?.day}</h3>
      <div className="stock-chart">
        {rows.map(row => {
          const n = quantity(row.stock, id)
          return <div key={row.day} title={formatTime(row.at) + ' · ' + (n ?? '未记录')}>
            <span>{n ?? '—'}</span>
            <div style={{ height: n == null ? 0 : Math.max(2, n / max * 88) }} />
            <span>{row.day.slice(5)}</span>
          </div>
        })}
      </div>
    </>}
    <div className="toolbar">
      <input className="input" aria-label="筛选库存" placeholder="物品名称或编号" value={query} onChange={e => setQuery(e.target.value)} />
      {rows.length > 1 && <label>比较起点 <select className="input" value={base.day} onChange={e => setFrom(e.target.value)}>
        {rows.slice(0, -1).map(r => <option key={r.day}>{r.day}</option>)}
      </select></label>}
      <span className="muted-small">选择物品查看趋势</span>
    </div>
    {ids.length ? <div className="table-scroll"><table className="shop-table">
      <thead><tr><th>物品</th><th>当前导出</th><th>{base?.day ?? '起点'}</th><th>{last?.day ?? '终点'}</th><th>净变化</th></tr></thead>
      <tbody>{ids.filter(k => (k + names[k]).includes(query.trim())).map(k => {
        const before = base && quantity(base.stock, k)
        const after = last && quantity(last.stock, k)
        const delta = rows.length > 1 && before != null && after != null ? after - before : null
        return <tr key={k}><td><button className="account-link" aria-pressed={id === k} onClick={() => setChosen(k)}>{names[k]}</button></td>
          <td>{quantity(current, k) ?? '—'}</td><td>{before ?? '—'}</td><td>{after ?? '—'}</td>
          <td>{delta == null ? '—' : (delta > 0 ? '+' : '') + delta}</td></tr>
      })}</tbody>
    </table></div> : <p>暂无可核实的库存。</p>}
  </>
}

export function useBriefing(id: string | undefined, overview: OverviewResponse) {
  const [data, setData] = useState<Briefing | null>(null)
  const [error, setError] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    setData(null)
    setError(false)
    if (!id) return
    fetch('/api/accounts/' + encodeURIComponent(id) + '/briefing', { signal: controller.signal, cache: 'no-store' })
      .then(async r => {
        if (!r.ok) throw new Error()
        const record: Briefing = await r.json()
        if (record.account_id !== id) throw new Error()
        if (!controller.signal.aborted) setData(record)
      })
      .catch(() => { if (!controller.signal.aborted) setError(true) })
    return () => controller.abort()
  }, [id, overview])
  return { data: data?.account_id === id ? data : null, error }
}

function Comparison({ data, overview }: { data: Briefing; overview: OverviewResponse }) {
  const others = overview.accounts.filter(a => a.id !== data.account_id)
  const [peer, setPeer] = useState(others[0]?.id)
  const [query, setQuery] = useState('')
  const [roster, setRoster] = useState(false)
  const [changed, setChanged] = useState(false)
  const { data: other, error } = useBriefing(peer, overview)
  if (!others.length) return <p>请先在设置向导中启用第二个独立账号。</p>
  const key = roster ? 'box' : 'depot'
  const label = (row: Briefing) => overview.accounts.find(a => a.id === row.account_id)?.name
  const index = (row: Briefing) => new Map(row.operators.map(o => [o.name, o]))
  const left = index(data)
  const right = other && index(other)
  const names = { ...data.history.names, ...other?.history.names }
  const ids = roster ? [...new Set([...left.keys(), ...right?.keys() ?? []])] : Object.keys(names)
  const level = (o?: SixStar) => o?.level ? 'E' + o.elite + ' L' + o.level : '待核实'
  return <>
    <h2>账号对比</h2>
    <div className="toolbar">
      <label>对照账号 <select className="input" value={peer} onChange={e => setPeer(e.target.value)}>
        {others.map(a => <option key={a.id} value={a.id}>{a.name} · {a.id}</option>)}
      </select></label>
      <select className="input" aria-label="对比内容" value={roster ? 'box' : 'depot'}
        onChange={e => { setRoster(e.target.value === 'box'); setQuery('') }}>
        <option value="depot">库存数量</option><option value="box">干员练度</option>
      </select>
      <input className="input" aria-label="对比筛选" placeholder={roster ? '搜索干员' : '物品名称或编号'}
        value={query} onChange={e => setQuery(e.target.value)} />
      <label><input type="checkbox" checked={changed} onChange={e => setChanged(e.target.checked)} />仅看已知差异</label>
    </div>
    {error ? <p role="alert">对照账号不可用，请刷新。</p> : !other ? '正在读取对照账号…' : <>
      <div className="metrics">{[data, other].map(row => <div key={row.account_id} className="panel">
        <strong>{label(row)} · {row.account_id}</strong>
        <ExportSource data={row.sources[key]} demo={false} />
      </div>)}</div>
      <p className="muted-small">两侧使用各自导出时间。缺少记录时显示待核实，无法判断未持有。差额按当前账号减去对照账号计算。</p>
      <div className="table-scroll"><table className="shop-table">
        <thead><tr><th>{roster ? '干员' : '物品'}</th><th>{label(data)}</th><th>{label(other)}</th><th>{roster ? '练度' : '差额'}</th></tr></thead>
        <tbody>{ids.filter(k => (roster ? k : k + names[k]).includes(query.trim())).map(k => {
          const a = roster ? level(left.get(k)) : quantity(data.history.current, k)
          const b = roster ? level(right?.get(k)) : quantity(other.history.current, k)
          const known = a != null && b != null && a !== '待核实' && b !== '待核实'
          if (changed && (!known || a === b)) return null
          return <tr key={k}><td>{roster ? k : names[k]}</td><td>{a ?? '待核实'}</td><td>{b ?? '待核实'}</td>
            <td>{!known ? '—' : roster ? a === b ? '相同' : '不同' : Number(a) - Number(b)}</td></tr>
        })}</tbody>
      </table></div>
    </>}
  </>
}

const sections = ['日常与收益', '托管复核', '干员养成', '常规培养', '模组培养', '库存趋势', '账号对比', '游戏进度']
export default function BriefingPanel({ account, overview, demo, onReview, initial = 0 }: {
  initial?: number
  account: AccountOverview; overview: OverviewResponse; demo: boolean; onReview: () => void
}) {
  const [tab, setTab] = useState(initial)
  const [moduleSearch, setModuleSearch] = useState('')
  const { data, error } = useBriefing(account.id, overview)
  return <main className="stack desk">
    <div className="plan-row">
      <div className="toolbar">{sections.map((s, i) => <button key={s} className={'btn ' + (tab === i ? 'btn-primary' : '')}
        aria-pressed={tab === i} onClick={() => { setModuleSearch(''); setTab(i) }}>{s}</button>)}</div>
      <span className="muted-small">{data && (demo ? '演示样例' : '档案生成 ' + formatTime(data.generated_at))}</span>
    </div>
    <section className="card">
      {tab === 3 ? <Suspense fallback={<p role="status">正在加载常规培养…</p>}>
            <TrainingPanel key={account.id} account={account} demo={demo} />
          </Suspense>
        : tab === 4 ? <Suspense fallback={<p role="status">正在加载模组培养…</p>}>
            <ModulePanel key={account.id} account={account} demo={demo} initialSearch={moduleSearch} />
          </Suspense>
        : error ? <p role="alert">未能读取当前账号档案，请刷新核对账号。</p> : !data ? '正在读取本地档案…'
        : tab === 0 ? <Daily data={data} onReview={onReview} /> : tab === 1 ? <Review data={data} onReview={onReview} />
        : tab === 2 ? <Roster data={data} account={account} demo={demo}
            onModules={search => { setModuleSearch(search); setTab(4) }} />
        : tab === 5 ? <History data={data} demo={demo} /> : tab === 6 ? <Comparison data={data} overview={overview} />
        : <GameProgress key={data.account_id} id={data.account_id} event={data.event} rows={data.observations}
            demo={demo} bound={data.bound} onReview={() => setTab(1)} />}
    </section>
  </main>
}
