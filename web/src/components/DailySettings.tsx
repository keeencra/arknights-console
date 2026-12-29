import { useEffect, useRef, useState } from 'react'
import type { DailyPolicy, ModuleStageKind } from '../types'
import { combatSteps, dailyStepName, dailySteps } from './useAutopilot'
import { GrowthSettings, MaterialSettings, StageChoices } from './MaterialSettings'
import { TrainingSource } from './TrainingPanel'
import { ModuleSettings } from './ModuleSettings'
import { ModuleJobSettings, ModuleTacticsSettings, moduleJobError, requiresJobChecks } from './ModuleJobSettings'
import { moduleStageLabels } from './moduleNavigation'
import KarmaPadding from './KarmaPadding'
import {
  changeMaterialMode, changeMedicine, changeWorkshopOption, clearActivity, disableGrowthIncome, disableGrowthShifts, disableGrowthWorkshop,
  farmsCurrency, growthError, medicineScope, specialError, workshopOptions, workshopRequirements, workshopScope, workshopVisible,
} from './growthPolicy'

const stageKinds = Object.keys(moduleStageLabels) as ModuleStageKind[]
const moduleStageCode = /^(?:S?[0-9]{1,2}|R8|[A-Z]{2}(?:-EX|-HX)?)-[0-9]{1,3}$/

const limits = {
  recruit_limit: ['每日新开上限', 1, 4],
  permit_reserve: ['保留招聘许可', 0, 9999],
  drone_limit: ['每日无人机上限', 0, 200],
  drone_reserve: ['保留无人机', 0, 200],
  visit_limit: ['每日访问上限', 1, 10],
  credit_limit: ['每日信用额度', 0, 9999],
  credit_reserve: ['保留信用', 0, 9999],
  max_price: ['单件最高价', 1, 9999],
  min_discount: ['最低降价幅度（%）', 0, 99],
  annihilation_limit: ['每周委托卡上限', 1, 10],
  expiry_hours: ['临期范围（小时）', 1, 48],
  material_runs: ['刷材料每日场次', 1, 50],
  growth_priority: ['总预算优先级', 1, 4],
  craft_limit: ['每日加工批次上限', 1, 50],
  craft_lmd_limit: ['每日加工龙门币上限', 0, 20000],
  training_limit: ['每日养成步数上限', 1, 20],
  training_priority: ['执行优先级', 1, 4],
  training_lmd_limit: ['每日养成龙门币上限', 0, 10000000],
  module_priority: ['模组优先级', 1, 4],
  module_max_level: ['模组最高等级', 1, 3],
  module_limit: ['每日模组解锁与升级步数', 1, 20],
  module_lmd_limit: ['每日模组龙门币上限', 0, 10000000],
  module_block_reserve: ['保留模组数据块', 0, 9999],
  module_mission_runs: ['每日模组作战总场次', 1, 50],
  module_prts_runs: ['每日 PRTS 作战上限', 1, 50],
  module_prts_pages: ['每关查询页数', 1, 4],
  module_prts_team: ['编队人数上限', 1, 12],
  module_prts_slot: ['自动编队栏位', 1, 4],
  module_low_rarity: ['低配偏好星级', 3, 6],
  module_substitute_limit: ['单场替换人数上限', 1, 6],
  module_support_limit: ['每日助战场次上限', 1, 20],
  module_generate_team: ['生成作业人数上限', 1, 12],
  module_generate_limit: ['每日生成作业场次上限', 1, 20],
  module_lane_limit: ['防线数量上限', 1, 8],
  module_wave_limit: ['敌人波次上限', 1, 20],
  module_skill_lead: ['技能提前量（击杀数）', 0, 10],
  module_live_interval: ['采样间隔（毫秒）', 500, 3000],
  module_live_stall: ['击杀停滞阈值（秒）', 5, 60],
  module_live_limit: ['每场动态调整上限', 1, 12],
  module_rescue_limit: ['每场漏怪补救上限', 1, 3],
  module_track_frames: ['连续确认帧数', 2, 5],
  module_camera_frames: ['镜头稳定帧数', 2, 5],
  module_camera_max_y: ['纵向位移上限（格）', 1, 4],
  module_camera_zoom_pct: ['缩放偏差上限（%）', 5, 30],
  module_shift_radius: ['选位半径（格）', 1, 3],
  module_intercept_distance: ['距防守点预警（格）', 1, 5],
  module_intercept_limit: ['每场提前拦截上限', 1, 6],
  module_motion_threshold: ['运动识别阈值', 16, 64],
  module_field_limit: ['每场场地目标上限', 1, 12],
  module_field_reserve: ['保留部署费用', 0, 50],
  module_optimize_limit: ['每日优化重试上限', 1, 3],
  module_nav_swipes: ['导航滑动总次数上限', 1, 16],
  module_chapter_limit: ['每日解锁章节上限', 1, 10],
  module_crystal_reserve: ['保留事相结晶', 0, 99],
  module_push_limit: ['每日前置作战上限', 1, 20],
  module_tutorial_steps: ['每关教学引导步数上限', 1, 100],
  module_cross_limit: ['每日跨章上限（含剧情）', 1, 10],
  module_switch_limit: ['每项任务每日切换上限', 1, 3],
  sanity_runs: ['清理智每日上限', 1, 50],
  sanity_reserve: ['保留理智', 0, 999],
  sanity_cost_limit: ['单场作战理智上限', 1, 99],
} as const

function invalidLimit(policy: DailyPolicy, key: keyof typeof limits) {
  const [, min, max] = limits[key]
  const n = policy[key]
  return !Number.isInteger(n) || n < min || n > max
}

export function dailyError(policy: DailyPolicy, shopEnabled: boolean) {
  for (const key of Object.keys(limits) as (keyof typeof limits)[]) {
    const [name, min, max] = limits[key]
    if (invalidLimit(policy, key)) return name + '需为 ' + min + ' 至 ' + max + ' 的整数。'
  }
  for (const [enabled, stage, label] of [
    [policy.material_farm && policy.material_mode === 'fixed', policy.material_stage, '刷材料'],
    [policy.sanity_clear && !policy.growth_sanity, policy.sanity_stage, '清理智'],
  ] as const) {
    if ((enabled || stage) && !/^(?:[A-Z0-9]{1,8}-[0-9]{1,3}|PR-[A-D]-[12])$/.test(stage)) {
      return label + '需指定一个完整的普通关卡编号，例如 1-7、CE-6 或 PR-A-1。'
    }
  }
  const goals = policy.material_goals
  const budgetError = growthError(policy) || specialError(policy, shopEnabled)
  if (budgetError) return budgetError
  if (policy.operator_training && !policy.training_actions.length) return '请勾选允许执行的养成项目。'
  if (policy.module_training && !policy.module_actions.length) return '请勾选允许执行的模组项目。'
  if (policy.module_training && policy.module_actions.includes('mission') && !policy.module_routes.length)
    return '请为至少一个模组任务勾选智能选关或填写关卡。'
  const jobError = moduleJobError(policy)
  if (jobError) return jobError
  if (!policy.module_push && (policy.module_tutorial || policy.module_fixed || policy.module_cross_chapter || policy.module_unlock_roles.length))
    return '请先勾选前置关推图，再选择特殊前置关或阿米娅职业解锁。'
  if (policy.module_unlock_roles.length && !policy.module_switch_form)
    return '自动解锁阿米娅职业前，请先开启职业自动切换。'
  if (policy.module_unlock_roles.includes('MEDIC') && !policy.module_fixed)
    return '解锁医疗职业需要开启固定编队作战。'
  if (policy.module_routes.some(r => !Number.isInteger(r.job_id) || r.job_id < 0 || r.job_id > 2147483647))
    return '作业编号请填写 1 至 2147483647 的整数，留空自动匹配。'
  if (policy.module_routes.some(r => r.stage === 'AUTO' ? r.mode === 'proxy' : !moduleStageCode.test(r.stage)))
    return '请勾选智能选关，或填写普通主题曲及任务限定的关卡编号，如 1-7、DM-EX-1、R8-8。'
  if (policy.module_stage_pool.length > 8 || new Set(policy.module_stage_pool).size !== policy.module_stage_pool.length
    || policy.module_stage_pool.some(s => !/^S?[0-9]{1,2}-[0-9]{1,3}$/.test(s)))
    return '智能选关最多填写 8 个不重复的普通主题曲关卡。'
  const growth = policy.material_mode === 'growth'
  const plan = growth || policy.material_mode === 'training' || policy.material_mode === 'modules'
  if (growth && !['training', 'modules'].includes(policy.growth_first)) return '请设置总预算同档分配顺序。'
  if (policy.material_craft && (!plan || (policy.material_mode === 'modules' && !policy.module_expand) || (growth && !policy.growth_expand)))
    return '自动合成需要本号培养计划并展开配方。'
  if (((policy.depot_scan && !plan) || (policy.material_farm && policy.material_mode === 'demand')) && !goals.length)
    return '请先添加目标材料。'
  if (goals.some(g => !g.name || !Number.isInteger(g.target) || g.target < 1 || g.target > 9999))
    return '请选择材料，目标库存为 1 至 9999 的整数。'
  if (new Set(goals.map(g => g.name)).size !== goals.length) return '请合并重复材料的目标。'
  for (const list of [policy.credit_items, policy.credit_excluded]) {
    if (list.length > 40 || list.some(name => !/^[\u4e00-\u9fffA-Za-z0-9·-]{1,24}$/.test(name))) {
      return '每份清单最多 40 项，请填写完整名称，每项最多 24 字，不含空格或通配符。'
    }
  }
}

interface Props {
  accountId: string
  fromBudget?: boolean
  shopEnabled: boolean
  readOnly: boolean
  enrolled: boolean
  policy: DailyPolicy
  materialNames: string[]
  disabled: boolean
  spending: boolean
  change: (value: DailyPolicy) => void
}

export default function DailySettings({ accountId, policy: p, disabled, spending, change, materialNames, fromBudget, readOnly, enrolled, shopEnabled }: Props) {
  const modules = p.material_mode === 'modules'
  const growth = p.material_mode === 'growth'
  const workshopNeeds = workshopRequirements(p)
  const [notice, setNotice] = useState('')
  const changeBudget = (next: DailyPolicy) => {
    const modeChanged = p.material_mode !== next.material_mode && (growth || next.material_mode === 'growth')
    const trainingChanged = p.growth_auto_train !== next.growth_auto_train
    const staffCleared = p.growth_staff && !next.growth_staff
    const workshopCleared = p.growth_workshop && !next.growth_workshop
    const incomeCleared = p.growth_income && !next.growth_income
    const specialCleared = p.growth_special && !next.growth_special
    const activityCleared = p.growth_activity && !next.growth_activity
    const penguinCleared = p.growth_penguin && !next.growth_penguin
    const sanityChanged = p.growth_sanity !== next.growth_sanity
    const removed = p.material_stages.length - next.material_stages.length
    if (modeChanged || trainingChanged || staffCleared || workshopCleared || incomeCleared || specialCleared || activityCleared || penguinCleared || sanityChanged || removed > 0) setNotice([
      modeChanged ? '切换总预算模式时已取消备料、养成及具体动作的勾选。'
        : trainingChanged ? '已重置两类养成授权，请在下方重新勾选需要的养成及具体动作。' : '',
      specialCleared && '双芯片生产、补币关卡及专项兑换授权和限额已清空。',
      staffCleared && '已取消培养排班与训练协助。',
      workshopCleared && '已取消加工站排班、芯片转换、技巧概要合成、九色鹿计数、跨班加工和自动垫刀，待恢复记录仍会保留。' + (next.material_craft ? '普通自动合成仍已勾选。' : ''),
      (staffCleared || workshopCleared) && (next.base_shift
        ? (next.growth_workshop ? '加工站排班仍已开启。' : '培养排班与训练协助仍已开启。')
        : '已取消基建自动换班。若需独立换班，请重新勾选。'),
      incomeCleared && '已取消基建产出联动、收菜、订单交付和无人机加速，生产上限和赤金保留量已清零。如需单独安排，请重新勾选。',
      incomeCleared && p.growth_multi && '多站排产的站点与配方授权已清空。待恢复记录仍会保留，请核对原计划。',
      activityCleared && '自动活动补缺已关闭，活动兑换额度和补币场次已清空。',
      penguinCleared && '已关闭企鹅物流掉落统计，按原规则选关。',
      sanityChanged && (next.growth_sanity ? '已改为按培养缺口清理智，原固定关卡已清空。'
        : '已取消按培养总预算清理智，不会恢复固定关卡。'),
      sanityChanged && p.expiring_medicine && (next.growth_sanity
        ? '已勾选的临期药只在培养作战缺理智时使用。' : '已取消培养用药。若需独立使用临期药，请重新勾选。'),
      removed > 0 && '仅保留普通候选关卡，已移除 ' + removed + ' 项。',
      removed > 0 && !next.material_stages.length && '清单已清空并取消刷取，请在重新开启时核对选关范围。',
    ].filter(Boolean).join(''))
    else if (p.material_mode !== next.material_mode || p.growth_special !== next.growth_special
      || p.growth_income !== next.growth_income || p.growth_multi !== next.growth_multi || p.growth_workshop !== next.growth_workshop
      || p.material_craft !== next.material_craft || p.growth_karma_pad !== next.growth_karma_pad || workshopOptions.some(({ key }) => p[key] !== next[key])
      || p.base_collect !== next.base_collect || p.base_drone !== next.base_drone
      || p.growth_penguin !== next.growth_penguin || p.base_shift !== next.base_shift || p.growth_staff !== next.growth_staff) setNotice('')
    change(next)
  }
  const combat = useRef<HTMLElement>(null)
  useEffect(() => {
    if (fromBudget) combat.current?.scrollIntoView({ block: 'start' })
  }, [fromBudget])
  const tasks = p.module_training && p.module_actions.includes('mission')
  const upgrades = p.module_training && p.module_actions.some(x => x !== 'mission')
  const prts = tasks && p.module_routes.some(r => r.mode !== 'proxy')
  const unlockRole = p.module_training && p.module_unlock_roles.length > 0
  const battles = tasks || unlockRole
  const playsStages = p.material_farm || p.sanity_clear || battles || farmsCurrency(p)
  const unlockChapters = p.module_unlock_kinds.length > 0
  const cameraVisible = prts && p.module_camera_calibration
  const hiddenCameraLimits = ([
    ['module_camera_frames', cameraVisible],
    ['module_camera_max_y', cameraVisible && p.module_camera_vertical],
    ['module_camera_zoom_pct', cameraVisible && p.module_camera_zoom],
  ] as const).filter(([key, visible]) => !visible && invalidLimit(p, key))
  const number = (key: keyof typeof limits) => {
    const [label, min, max] = limits[key]
    return <label className="field" key={key}>
      <span className="label">{label}</span>
      <input className="input" type="number" min={min} max={max} disabled={disabled}
        value={Number.isFinite(p[key]) ? p[key] : ''}
        onChange={e => change({ ...p, [key]: e.target.valueAsNumber })} />
    </label>
  }
  const names = (key: 'credit_items' | 'credit_excluded', label: string) =>
    <label className="field">
      <span className="label">{label}</span>
      <input className="input" disabled={disabled} defaultValue={p[key].join('、')}
        placeholder={key === 'credit_items' ? '例如 招聘许可、龙门币' : '可留空'}
        onChange={e => change({ ...p, [key]: [...new Set(e.target.value.split(/[,，、]/).map(s => s.trim().toUpperCase()).filter(Boolean))] })} />
    </label>
  const items = p.credit_items.filter(name => !p.credit_excluded.includes(name))
  const stage = (key: 'material_stage' | 'sanity_stage', label: string) =>
    <label className="field">
      <span className="label">{label}</span>
      <input className="input" disabled={disabled} value={p[key]} maxLength={12} placeholder="例如 1-7"
        onChange={e => change({ ...p, [key]: e.target.value.trim().toUpperCase() })} />
    </label>
  const toggles = (steps: ReadonlyArray<typeof dailySteps[number]>) => <div className="form-checks">
    {steps.map(step => <label className="check-row" key={step.id}>
      <input type="checkbox" disabled={disabled} checked={p[step.id]}
        onChange={e => {
          if (step.id === 'expiring_medicine') {
            setNotice('')
            change(changeMedicine(p, e.target.checked))
          } else if (step.id === 'base_shift') {
            changeBudget(e.target.checked ? { ...p, base_shift: true } : disableGrowthShifts({ ...p, base_shift: false }))
          } else if (step.id === 'material_craft') {
            changeBudget(e.target.checked ? { ...p, material_craft: true } : disableGrowthWorkshop({ ...p, material_craft: false }))
          } else if (step.id === 'base_collect' || step.id === 'base_drone') {
            const next = { ...p, [step.id]: e.target.checked }
            changeBudget(step.id === 'base_collect' && !e.target.checked ? disableGrowthIncome(next) : next)
          } else if (step.id === 'material_farm' && !e.target.checked && (p.growth_activity || p.growth_penguin)) {
            changeBudget({ ...clearActivity(p), material_farm: false, growth_penguin: false })
          } else change({ ...p, [step.id]: e.target.checked })
        }} />
      {step.id === 'expiring_medicine' ? dailyStepName(step, p) : step.name}
    </label>)}
  </div>
  return <section className="daily-settings">
    <h3>{__LOCAL_EDITION__ ? '日常演练' : '日常托管'}</h3>
    {__LOCAL_EDITION__ && <p className="muted-small">这里的勾选只用于推演。下方提到的换班、消耗和领取都不会在游戏内发生。</p>}
    {hiddenCameraLimits.length > 0 && <>
      <p className="text-warn">请修正以下镜头参数。修改数值不会开启镜头权限。</p>
      <div className="form-grid">{hiddenCameraLimits.map(([key]) => number(key))}</div>
    </>}
    {toggles(dailySteps.filter(s => !s.id.startsWith('base_') && !combatSteps.some(c => c.id === s.id)))}
    <p className="muted-small">各项共用本批提交额度，每日限额按区服和 UID 于北京时间 04:00 重置。领奖安排在日常最后。</p>
    {(p.recruit || p.visit_friends) && <div className="form-grid">
      {p.recruit && <>{number('recruit_limit')}{number('permit_reserve')}</>}
      {p.visit_friends && number('visit_limit')}
    </div>}
    {p.recruit && <p className="muted-small">先聘用，再开 9 小时公招。优先四星组合，普通组合不选标签。保留资深、高资、支援机械和可保五星组合，不刷新、不加急。</p>}
    {p.credit_shop && <>
      <div className="form-grid">
        {names('credit_items', '按购买优先级填写完整商品名')}
        {names('credit_excluded', '排除商品（优先于购买清单）')}
      </div>
      <div className="form-grid">
        {number('credit_limit')}{number('credit_reserve')}{number('max_price')}{number('min_discount')}
      </div>
      <p className="muted-small">名称用顿号或逗号分隔。同名商品可买多个货位。最低降价填 20 表示至少便宜 20%，填 0 允许原价。</p>
      {!spending && <p className="text-warn">全局货币支出已关闭，购买会被拦截。</p>}
      {items.length && p.credit_limit > 0
        ? <p className="note-line">购买顺序 · {items.join(' → ')} · 每日最多支出 {p.credit_limit} 信用</p>
        : <p className="text-warn">未设置有效商品或每日额度，无法购买。</p>}
    </>}
    <h3>基建日常</h3>
    {toggles(dailySteps.filter(s => s.id.startsWith('base_')))}
    <p className="muted-small">基建操作需要 1920×1080 横屏与本号 MAA 识别资源。收菜和换班按北京时间 04:00、12:00、20:00 分班，勾选不会创建定时任务。</p>
    {p.base_collect && <label className="check-row">
      <input type="checkbox" disabled={disabled} checked={p.deliver_orders}
        onChange={e => change({ ...p, deliver_orders: e.target.checked })} />
      {p.growth_income ? '按培养缺口交付龙门商法订单（消耗赤金）' : '制造站收货后交付龙门商法订单（消耗赤金）'}
    </label>}
    {p.growth_income && <p className="note-line">收菜、已勾选的交付与加速随培养计划执行。取消基建收菜也会关闭基建产出联动并撤销交付和加速。</p>}
    {p.base_shift && (!p.growth_workshop || p.growth_staff) && <label className="check-row">
      <input type="checkbox" disabled={disabled} checked={p.full_rotation}
        onChange={e => change({ ...p, full_rotation: e.target.checked })} />
      {p.growth_staff
        ? '允许为' + (p.growth_multi ? '所选制造站和贸易站' : '指定制造站') + '调入效率更高的替补（默认仅替换心情低于 5 的干员和补空位）'
        : '全基建轮换（默认仅替换心情低于 5 的干员、补空位和安排休息）'}
    </label>}
    {(p.growth_staff || p.growth_workshop) && <p className="note-line">换班已纳入培养总预算，日常不再单独换班。取消基建自动换班也会关闭{[p.growth_staff && '培养排班与训练协助', p.growth_workshop && '加工站排班'].filter(Boolean).join('、')}。</p>}
    {(p.base_shift || (p.base_collect && p.deliver_orders) || p.growth_income) && <p className="muted-small">基建产出联动、换班和交付需本号森空岛布局及已导入的干员明细。每间换班分别计入本批额度。</p>}
    {p.base_drone && <>
      <div className="form-grid">
        {!p.growth_multi && <label className="field"><span className="label">加速目标</span>
          <select className="input" disabled={disabled} value={p.drone_product}
            onChange={e => change({ ...p, drone_product: e.target.value as DailyPolicy['drone_product'] })}>
            {['赤金', '作战记录', '龙门商法'].map(product => <option key={product}>{product}</option>)}
          </select>
        </label>}
        {number('drone_limit')}{number('drone_reserve')}
      </div>
      {p.drone_limit > 0 ? <p className="muted-small">{p.growth_multi
        ? '多站排产期间按培养缺口在授权站点间分配无人机。每日上限和保留量由所有站点共用，暂停固定加速目标。'
        : '每天最多加速一次，不改配方。仅确认能核实且不超出额度和保留量的用量。'}</p>
        : <p className="text-warn">{p.growth_income ? '请设置每日无人机上限（1 至 200 架），或取消无人机加速。' : '无人机上限为 0，加速会被拦截。'}</p>}
    </>}
    {p.base_clue && <p className="muted-small">收取好友与自产线索。剩余空位能一次填满时快速放入，确认集齐七条后开启交流。不移除、不赠送。</p>}
    <section className="combat-settings" ref={combat}>
      <h3>理智与作战</h3>
      {fromBudget && growth && <p className="note-line" role="status">
        已带入 {accountId} 的试算参数，尚未保存。草稿仅保留普通候选关卡，请重新勾选所需的备料、生产、兑换、基建产出、培养排班与养成操作。关闭设置可放弃草稿。
      </p>}
      {toggles(combatSteps.filter(s => !['material_craft', 'growth_special', 'operator_training', 'module_training'].includes(s.id)
        && !(s.id === 'sanity_clear' && p.growth_sanity)))}
      <p className="muted-small">{p.growth_sanity
        ? '清理智已交给下方的培养总预算。按实际缺口使用理智，达标后保留余量。'
        : '先查剿灭、仓库和临期药，再处理已勾选的刷取、合成、兑换、生产与养成，最后清理智。'}
        每场、每瓶、每件或每份各占一次提交额度。</p>
      <div className="form-grid">
        {(p.annihilation || playsStages || invalidLimit(p, 'sanity_reserve')) && number('sanity_reserve')}
        {p.annihilation && number('annihilation_limit')}
        {(p.expiring_medicine || invalidLimit(p, 'expiry_hours')) && number('expiry_hours')}
        {p.growth_sanity && p.expiring_medicine && <label className="field">
          <span className="label">培养每日用药上限（瓶）</span>
          <input className="input" type="number" min={1} max={10} disabled={disabled}
            value={Number.isNaN(p.growth_medicine_limit) ? '' : (p.growth_medicine_limit ?? 1)}
            onChange={e => change({ ...p, growth_medicine_limit: e.target.valueAsNumber })} />
        </label>}
        {(playsStages || invalidLimit(p, 'sanity_cost_limit')) && number('sanity_cost_limit')}
      </div>
      {p.annihilation && <p className="muted-small">周一 04:00 重置。只用终端推荐关卡的全权委托，每次 1 张卡、最多 25 理智。合成玉满即停。</p>}
      {p.expiring_medicine && (p.growth_sanity ? <>
        <label className="check-row">
          <input type="checkbox" disabled={disabled} checked={!!p.growth_medicine_fallback}
            onChange={e => change({ ...p, growth_medicine_fallback: e.target.checked })} />
          临期药用完后，允许使用其他已核实有效期的限时理智药
        </label>
        <p className="muted-small">只为已授权的培养作战补足下一场及保留量。先用最早到期的药，同期限优先选够用且余量少的。逐瓶核对，够用即停，不超过自然上限。</p>
        <p className="muted-small">永久药、期限或恢复量不明的药均跳过，绝不使用源石。无合适药剂或用完每日额度时，跨天培养会等自然恢复。</p>
      </> : <p className="muted-small">{medicineScope(p)}有效期和恢复量须能核实，恢复后不得超过自然上限。禁止使用源石。</p>)}
      <div className="form-grid">
        <label className="field"><span className="label">刷材料方式</span>
          <select className="input" value={p.material_mode} disabled={disabled || p.material_craft}
            onChange={e => changeBudget(changeMaterialMode(p, e.target.value as DailyPolicy['material_mode']))}>
            <option value="fixed">指定关卡 · 按场次</option>
            <option value="demand">按需刷取 · 智能选关</option>
            <option value="training">按培养目标 · 干员养成</option>
            <option value="modules">按培养目标 · 模组养成</option>
            <option value="growth">按培养总预算 · 常规与模组</option>
          </select>
        </label>
        {p.material_farm && p.material_mode === 'fixed' && stage('material_stage', '刷材料关卡')}
        {p.material_farm && number('material_runs')}
      </div>
      {notice && <p className="text-warn" role="status">{notice}</p>}
      {(p.material_mode === 'training' || modules || growth) && <section className="material-settings training-settings">
        {growth ? <>
          <GrowthSettings id={accountId} p={p} change={changeBudget} disabled={disabled}
            spending={spending} shopEnabled={shopEnabled} />
          <p className="muted-small">
            {__LOCAL_EDITION__ ? '本地版仅提供演练。' : readOnly ? '只读安全模式禁止主动操作设备。' : '实机执行需另行确认。'}
            {!enrolled && '本号尚未加入策略演练。'}保存后到「任务 → 演练与台账」核对本号日常。
          </p>
        </> : modules ? <>
          <strong>按模组计划备料</strong>
          <p className="muted-small">沿用下方「模组养成」的优先级与等级上限。只刷普通材料，不刷模组数据块、数据增补条或增补仪。</p>
          <label className="check-row"><input type="checkbox" checked={p.module_expand} disabled={disabled || p.material_craft}
            onChange={e => change({ ...p, module_expand: e.target.checked })} />展开合成配方，按原料缺口选关</label>
        </> : <>
          <TrainingSource id={accountId} />
          <p className="muted-small">按 P1 到 P4 分配库存。刷材料与自动合成可独立勾选，都会自动核对仓库。芯片、技巧概要和经验只计入计划，不会自动加工或刷取。</p>
        </>}
        {p.material_farm && <StageChoices p={p} change={change} disabled={disabled} />}
        {(growth ? p.growth_expand : !modules || p.module_expand) && toggles(combatSteps.filter(s => s.id === 'material_craft'))}
        {p.material_craft && <>
          <div className="form-grid">{number('craft_limit')}{number('craft_lmd_limit')}</div>
          <p className="muted-small">每次只加工 1 批，普通材料每批 1 件。保留培养所需龙门币和设置的余额。关闭自动合成后可切换刷材料方式。</p>
          {!__LOCAL_EDITION__ && !spending && <p className="text-warn">加工站需要全局货币支出授权，当前不会合成。</p>}
          {!__LOCAL_EDITION__ && spending && !p.growth_workshop && p.craft_lmd_limit < 100 && <p className="text-warn">
            每日加工费上限过低，当前不会合成。
          </p>}
          {growth && <section className="growth-sanity">
            <label className="check-row">
              <input type="checkbox" checked={!!p.growth_workshop} disabled={disabled || (!!workshopNeeds && !p.growth_workshop)}
                onChange={e => changeBudget(e.target.checked ? { ...p, growth_workshop: true } : disableGrowthWorkshop(p))} />
              按培养缺口安排加工干员与宿舍换班
            </label>
            {workshopNeeds
              ? <p className="muted-small">请先勾选{workshopNeeds}。基建自动换班在上方「基建日常」中设置。</p>
              : <p className="muted-small">比较干员技能、副产品概率与心情消耗。所有配方共用上方的批次和加工费限额。可独立于训练协助开启。</p>}
            {p.growth_workshop && <>
              {workshopOptions.map(({ key, label, hint }) => workshopVisible(p, key) && <div key={key}>
                <label className="check-row">
                  <input type="checkbox" checked={!!p[key]} disabled={disabled || (!!workshopNeeds && !p[key])}
                    onChange={e => changeBudget(changeWorkshopOption(p, key, e.target.checked))} />
                  {label}
                </label>
                <p className="muted-small">{hint}</p>
              </div>)}
              {p.growth_karma && <KarmaPadding policy={p} disabled={disabled} change={changeBudget} />}
              <p className="note-line">{workshopScope(p)}关闭跨班加工会取消多宿舍协同恢复。关闭九色鹿计数还会取消跨班加工和自动垫刀。关闭加工站排班会撤销以上授权，保留普通合成和待恢复记录。</p>
            </>}
            {p.growth_workshop && p.craft_lmd_limit === 0 && <p className="text-warn">
              加工费上限为 0，只能使用已核实的零费用配方或免加工费技能。仍须授权货币支出，每批照常计入加工额度。
            </p>}
          </section>}
        </>}
      </section>}
      {!growth && !modules && p.material_mode !== 'training' && (p.depot_scan || (p.material_farm && p.material_mode === 'demand')) &&
        <MaterialSettings p={p} names={materialNames} disabled={disabled} change={change} />}
      {p.sanity_clear && !p.growth_sanity && <div className="form-grid">{stage('sanity_stage', '清理智关卡')}{number('sanity_runs')}</div>}
      {((p.material_farm && p.material_mode === 'fixed') || (p.sanity_clear && !p.growth_sanity)) && <p className="muted-small">指定关卡支持主题曲、资源关及终端上一次作战。只用普通难度单次代理。固定关卡清理智独立计次，材料达标后仍会执行。</p>}
    </section>
    <section className="combat-settings operator-settings">
      <h3>干员养成</h3>
      {toggles(combatSteps.filter(s => s.id === 'operator_training'))}
      <p className="muted-small">{p.growth_auto_train
        ? '与模组共用总预算顺序。干员执行优先级和总预算取较小值，仍按下方动作和每日额度执行。'
        : '独立使用「常规培养」已保存的本号目标。刷图和加工后再培养。关闭后仍可单独备料。'}</p>
      {(p.operator_training || p.growth_auto_train) && <div className="material-settings">
        {p.operator_training && p.material_mode !== 'training' && <TrainingSource id={accountId} />}
        {p.operator_training && <div className="form-checks">
          {([['level', '升级干员'], ['elite', '精英化'], ['skill', '技能升级'], ['mastery', '专精训练与结训']] as const)
            .map(([key, label]) => <label className="check-row" key={key}>
              <input type="checkbox" disabled={disabled} checked={p.training_actions.includes(key)}
                onChange={e => change({ ...p, training_actions: e.target.checked
                  ? [...p.training_actions, key] : p.training_actions.filter(k => k !== key) })} />{label}
            </label>)}
        </div>}
        <div className="form-grid">
          <label className="field"><span className="label">执行优先级</span>
            <select className="input" value={p.training_priority} disabled={disabled}
              onChange={e => change({ ...p, training_priority: Number(e.target.value) })}>
              {['仅 P1', 'P1 至 P2', 'P1 至 P3', '全部优先级'].map((text, i) =>
                <option key={text} value={i + 1}>{text}</option>)}
            </select>
          </label>
          {p.operator_training && <>{number('training_limit')}{number('training_lmd_limit')}</>}
        </div>
        <p className="muted-small">{p.operator_training
          ? '一次升级到目标等级、精英化、技能升一级、开始专精或结训各占一步。沿用培养计划保留的经验和龙门币。训练室占用时不替换干员。'
          : '尚未勾选干员养成，此处优先级只限制总预算中的常规备料范围。'}</p>
        {!__LOCAL_EDITION__ && p.operator_training && p.training_actions.some(k => k === 'level' || k === 'elite') && (!p.training_lmd_limit || !spending) &&
          <p className="text-warn">已选择升级或精英化，需设置养成龙门币额度并允许全局货币支出后才能执行。</p>}
      </div>}
    </section>
    <section className="combat-settings module-settings">
      <h3>模组养成</h3>
      {toggles(combatSteps.filter(s => s.id === 'module_training'))}
      <p className="muted-small">{p.growth_auto_train
        ? '与干员共用总预算顺序。模组按实际精二与等级进度核验，未达成前置条件时暂停。'
        : '读取「干员 → 模组培养」的本号目标。只想备料时，在「理智与作战」选择模组或总预算模式，保持此处关闭。'}</p>
      {(modules || growth || p.module_training) && <div className="material-settings">
        {p.module_training && <div className="form-checks">
          {([['mission', '模组任务作战'], ['unlock', '自动解锁模组'], ['upgrade', '逐级升级']] as const)
            .map(([key,label]) => <label className="check-row" key={key}>
              <input type="checkbox" checked={p.module_actions.includes(key)} disabled={disabled}
                onChange={e => change({ ...p, module_actions: e.target.checked
                  ? [...p.module_actions, key] : p.module_actions.filter(k => k !== key) })} />{label}
            </label>)}
        </div>}
        <div className="form-grid">
          <label className="field"><span className="label">模组优先级</span>
            <select className="input" value={p.module_priority} disabled={disabled}
              onChange={e => change({ ...p, module_priority: Number(e.target.value) })}>
              {['仅 P1', 'P1 至 P2', 'P1 至 P3', '全部优先级'].map((x,i) => <option key={x} value={i+1}>{x}</option>)}
            </select></label>
          <label className="field"><span className="label">模组最高等级</span>
            <select className="input" value={p.module_max_level} disabled={disabled}
              onChange={e => change({ ...p, module_max_level: Number(e.target.value) })}>
              <option value={1}>1 级 · 只解锁</option><option value={2}>升至 2 级</option><option value={3}>升至 3 级</option>
            </select></label>
          {battles && number('module_mission_runs')}
          {upgrades && <>{number('module_limit')}{number('module_lmd_limit')}{number('module_block_reserve')}</>}
        </div>
        {battles && <p className="muted-small">单场最多 {p.sanity_cost_limit} 理智，保留 {p.sanity_reserve} 理智。模组作战与刷材料分开计次。</p>}
        {!__LOCAL_EDITION__ && upgrades && (!spending || !p.module_lmd_limit) && <p className="text-warn">解锁或升级模组前，需设置模组龙门币额度并开启全局货币支出。</p>}
        {p.module_training && (tasks || p.module_switch_form || p.module_push) && <div className="module-source module-navigation">
          <div className="card-head"><strong>{tasks ? '扩展关卡导航' : '职业解锁推图'}</strong><span className="tag">本号共用</span></div>
          {tasks && <>
          <div className="form-checks">
            {stageKinds.map(kind => <label className="check-row" key={kind}>
              <input type="checkbox" disabled={disabled} checked={p.module_stage_kinds.includes(kind)}
                onChange={e => change(e.target.checked ? { ...p, module_stage_kinds: [...p.module_stage_kinds, kind] }
                  : { ...p, module_stage_kinds: p.module_stage_kinds.filter(k => k !== kind),
                      module_unlock_kinds: p.module_unlock_kinds.filter(k => k !== kind) })} />
              {moduleStageLabels[kind]}
            </label>)}
          </div>
          {p.module_stage_kinds.length > 0 && <div className="module-nav-options">
            <div>
              <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_allow_ex}
                onChange={e => change({ ...p, module_allow_ex: e.target.checked })} />允许 EX / HX 普通难度</label>
              <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_allow_zero_cost}
                onChange={e => change({ ...p, module_allow_zero_cost: e.target.checked })} />允许已核实的零理智关卡</label>
              <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_nav_recent}
                onChange={e => change({ ...p, module_nav_recent: e.target.checked })} />允许从终端「上一次作战」进入同一关卡</label>
            </div>
            {number('module_nav_swipes')}
          </div>}
          <p className="muted-small">仅进入任务指定关卡和已授权的前置关。入口或页面无法核实时暂停。{p.module_allow_zero_cost && p.module_stage_kinds.length > 0 && '零理智关卡仍占场次，并检查理智保留量。'}</p>
          </>}
          <div className="module-preparation">
            {tasks && <div>
              <strong>自动解锁常驻章节</strong>
              <div className="form-checks">
                {(['intermezzi', 'side'] as const).map(kind => {
                  const checked = p.module_unlock_kinds.includes(kind)
                  return <label className="check-row" key={kind}>
                    <input type="checkbox" checked={checked} disabled={disabled || (!checked && !p.module_stage_kinds.includes(kind))}
                      onChange={e => change({ ...p, module_unlock_kinds: e.target.checked
                        ? [...p.module_unlock_kinds, kind] : p.module_unlock_kinds.filter(k => k !== kind) })} />
                    自动解锁{moduleStageLabels[kind]}
                  </label>
                })}
              </div>
              {(unlockChapters || invalidLimit(p, 'module_chapter_limit') || invalidLimit(p, 'module_crystal_reserve')) &&
                <div className="form-grid">{number('module_chapter_limit')}{number('module_crystal_reserve')}</div>}
              <p className="muted-small">先勾选上方对应导航。只解锁目标任务所需章节，每章消耗 1 个事相结晶，不自动购买。</p>
              {unlockChapters && !spending && <p className="text-warn">执行章节解锁前，需开启全局货币支出。</p>}
            </div>}
            <div>
              <strong>前置关卡</strong>
              <div className="form-checks">
                <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_push}
                  onChange={e => change(e.target.checked ? { ...p, module_push: true } : {
                    ...p, module_push: false, module_push_story: false, module_tutorial: false,
                    module_fixed: false, module_cross_chapter: false, module_unlock_roles: [],
                  })} />{__LOCAL_EDITION__ ? '前置关推图演练' : '前置关自动推图'}</label>
                {p.module_push && <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_push_story}
                  onChange={e => change({ ...p, module_push_story: e.target.checked })} />允许跳过前置剧情</label>}
              </div>
              <div className="form-grid">
                {(p.module_push || invalidLimit(p, 'module_push_limit')) && number('module_push_limit')}
                {(!tasks || !p.module_stage_kinds.length) && (p.module_push || invalidLimit(p, 'module_nav_swipes')) && number('module_nav_swipes')}
              </div>
              <p className="muted-small">仅在目标关或职业确认锁定时推进。只用演练核对过的路线与作业，不覆盖已有代理。</p>
              {p.module_push && !prts && !unlockRole && <p className="text-warn">请为模组任务选择 PRTS 作战，或在下方授权阿米娅职业解锁。</p>}
            </div>
            {(p.module_push || invalidLimit(p, 'module_tutorial_steps') || invalidLimit(p, 'module_cross_limit')) &&
              <div className="module-push-options">
                <strong>推图范围</strong>
                {p.module_push && <div className="form-checks">
                  <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_tutorial}
                    onChange={e => change({ ...p, module_tutorial: e.target.checked })} />教学关自动通关</label>
                  <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_fixed}
                    onChange={e => change({ ...p, module_fixed: e.target.checked,
                      module_unlock_roles: e.target.checked ? p.module_unlock_roles : p.module_unlock_roles.filter(role => role !== 'MEDIC') })} />固定编队作战</label>
                  <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_cross_chapter}
                    onChange={e => change({ ...p, module_cross_chapter: e.target.checked })} />跨章节推图</label>
                </div>}
                <div className="form-grid">
                  {(p.module_tutorial || invalidLimit(p, 'module_tutorial_steps')) && number('module_tutorial_steps')}
                  {(p.module_cross_chapter || invalidLimit(p, 'module_cross_limit')) && number('module_cross_limit')}
                </div>
                {(p.module_tutorial || p.module_fixed) && <p className="muted-small">勾选的教学关和固定编队关含零理智关卡。固定编队沿用关卡预设。</p>}
                {p.module_push && <p className="muted-small">前置作战计入模组总场次，按当前上限每日最多 {Math.min(p.module_push_limit, p.module_mission_runs) || 0} 场。使用 PRTS 作业时另计 PRTS 场次。</p>}
              </div>}
          </div>
        </div>}
        {p.module_training && <div className="module-source module-navigation">
          <strong>阿米娅职业</strong>
          <div className="form-checks">
            <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_switch_form}
              onChange={e => change({ ...p, module_switch_form: e.target.checked,
                module_unlock_roles: e.target.checked ? p.module_unlock_roles : [] })} />按模组目标自动切换职业</label>
            {p.module_switch_form && <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_restore_form}
              onChange={e => change({ ...p, module_restore_form: e.target.checked })} />任务完成后恢复原职业</label>}
            {tasks && <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_fill_role}
              onChange={e => change({ ...p, module_fill_role: e.target.checked })} />按目标职业补全缺少职业的 PRTS 作业</label>}
          </div>
          <p className="muted-small">{!p.module_switch_form && '请提前在游戏中切到目标职业。'}
            {p.module_switch_form && p.module_restore_form && '本轮正常结束时也会恢复。中断后请核对回执。'}
            {tasks && '补全只修改作业，职业冲突时跳过。'}</p>
          {p.module_switch_form && !p.module_restore_form && <p className="text-warn">本轮结束后，阿米娅将保留目标职业。</p>}
          {p.module_switch_form && <>
            <div className="form-checks">
              {(['WARRIOR', 'MEDIC'] as const).map(role => {
                const selected = p.module_unlock_roles.includes(role)
                const ready = p.module_push && (role === 'WARRIOR' || p.module_fixed)
                return <label key={role} className="check-row">
                  <input type="checkbox" disabled={disabled || !ready} checked={selected}
                    onChange={e => change({ ...p, module_unlock_roles: e.target.checked
                      ? [...p.module_unlock_roles, role] : p.module_unlock_roles.filter(r => r !== role) })} />
                  {role === 'WARRIOR' ? '自动解锁近卫 · JT8-2' : '自动解锁医疗 · 14-21 → 14-22'}
                </label>
              })}
            </div>
            <p className="muted-small">仅解锁模组目标需要的职业。需勾选前置关推图，医疗另需「固定编队作战」。</p>
            {unlockRole && <p className="text-warn">即使模组任务只用已有代理，解锁职业也会使用 PRTS 作业，消耗理智和前置作战场次。恢复职业不会撤销解锁。</p>}
          </>}
        </div>}
        {(modules || p.module_training) && <ModuleSettings id={accountId} p={p} disabled={disabled} change={change} />}
        {(prts || unlockRole) && <div className="module-source module-prts">
          <div className="card-head"><strong>PRTS 匹配与编队</strong><span className="tag">本号共用</span></div>
          <div className="form-grid">
            <label className="field"><span className="label">自动编队栏位</span>
              <select className="input" value={p.module_prts_slot} disabled={disabled}
                onChange={e => change({ ...p, module_prts_slot: Number(e.target.value) })}>
                {[1,2,3,4].map(n => <option value={n} key={n}>第 {n} 编队</option>)}
              </select></label>
            {number('module_prts_team')}{number('module_prts_pages')}{number('module_prts_runs')}
          </div>
          <label className="check-row"><input type="checkbox" checked={p.module_prts_verified} disabled={disabled}
            onChange={e => change({ ...p, module_prts_verified: e.target.checked })} />仅匹配评价充足的 PRTS 作业</label>
          {prts && <label className="check-row"><input type="checkbox" checked={p.module_check_conditions || requiresJobChecks(p)} disabled={disabled || requiresJobChecks(p)}
            onChange={e => change({ ...p, module_check_conditions: e.target.checked })} />手填普通主题曲关卡时也按任务条件筛选 PRTS 作业{requiresJobChecks(p) && '（已随推图或作业策略开启）'}</label>}
          <p className="muted-small">演练按关卡和作业编号查询公开资料，每页最多 30 份。干员档案仅在本机匹配。</p>
          <p className="text-warn">执行会改写第 {p.module_prts_slot} 编队，请预留该栏位。每天最多自动编队作战 {Math.min(p.module_mission_runs, p.module_prts_runs) || 0} 场，计入模组总场次。{p.growth_sanity && p.growth_auto_train && p.expiring_medicine ? '模组任务与已授权前置作战共用培养用药额度。' : '不补理智。'}</p>
          {prts && <ModuleJobSettings p={p} disabled={disabled} change={change} number={number} />}
          {prts && <ModuleTacticsSettings p={p} disabled={disabled} change={change} number={number} />}
          {prts && p.module_routes.some(r => r.stage === 'AUTO') && <div className="module-source">
            <strong>智能选关</strong>
            <div className="form-grid">
              <label className="field"><span className="label">普通主题曲候选 · 最多 8 个</span>
                <input className="input" disabled={disabled} key={accountId}
                  defaultValue={p.module_stage_pool.join('、')} placeholder="1-7、1-8、S3-3"
                  onChange={e => change({ ...p, module_stage_pool: e.target.value.toUpperCase().split(/[,，、\s]+/).filter(Boolean),
                    module_routes: p.module_routes.map(r => r.stage === 'AUTO' ? { ...r, mode: 'prts' } : r) })} /></label>
              <label className="field"><span className="label">候选顺序</span>
                <select className="input" disabled={disabled} value={p.module_stage_order}
                  onChange={e => change({ ...p, module_stage_order: e.target.value === 'cost' ? 'cost' : 'listed',
                    module_routes: p.module_routes.map(r => r.stage === 'AUTO' ? { ...r, mode: 'prts' } : r) })}>
                  <option value="cost">优先低理智</option><option value="listed">按填写顺序</option>
                </select></label>
            </div>
            <p className="muted-small">限定关卡的任务只选指定地图。其他任务在候选中选择有匹配作业的关卡。调整候选或顺序后，请重新勾选覆盖权限。</p>
          </div>}
          {prts && <div className="module-source">
            <strong>备用作业</strong>
            <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_switch_failure}
              onChange={e => change({ ...p, module_switch_failure: e.target.checked })} />确认战败或 MAA 启动前拒绝作业时切换</label>
            <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_switch_stalled}
              onChange={e => change({ ...p, module_switch_stalled: e.target.checked })} />三星后进度未变时更换作业（须允许覆盖代理）</label>
            {(p.module_switch_failure || p.module_switch_stalled) && <>
              <div className="form-grid">{number('module_switch_limit')}</div>
              <p className="muted-small">只用演练中列出的同关备用作业。指定作业编号时不切换。每份尝试均计入模组与 PRTS 两项场次，结果不明时暂停。</p>
              {Math.min(p.module_prts_runs, p.module_mission_runs) <= 1 &&
                <p className="text-warn">当天切换至少需要 2 次尝试，请同时检查模组作战总场次和 PRTS 上限。</p>}
              {p.module_switch_stalled && !p.module_routes.some(r => r.mode === 'replace' && !r.job_id) &&
                <p className="text-warn">尚无可自动调整的任务。请在对应任务允许覆盖代理，并留空作业编号。</p>}
            </>}
          </div>}
        </div>}
      </div>}
    </section>
    {dailyError(p, shopEnabled) && <p className="text-warn">{dailyError(p, shopEnabled)}</p>}
  </section>
}
