import { useEffect, useState } from 'react'
import type { DailyPolicy } from '../types'
import type { Budget } from './GrowthBudget'
import {
  changeGrowthSanity, changeTrainingMode, disableGrowthIncome, disableGrowthStaff, disableResources,
  farmsCurrency, incomeRequirements, incomeScope, medicineScope, multiDefaults, multiError,
  priorityRange as range, productionRecipes,
  resourceStage, sanityError, staffRequirements,
} from './growthPolicy'
import GrowthSpecialSettings from './GrowthSpecialSettings'
import { OpeningSettings } from './GrowthOpenings'
import { PenguinSettings } from './GrowthPenguin'

function GrowthSource({ id }: { id: string }) {
  const [data, setData] = useState<Pick<Budget, 'account_id' | 'plans' | 'reserve' | 'exp_reserve'> | null>()
  useEffect(() => {
    const abort = new AbortController()
    setData(undefined)
    fetch('/api/accounts/' + encodeURIComponent(id) + '/growth-budget', { signal: abort.signal, cache: 'no-store' })
      .then(async response => response.ok ? response.json() : null)
      .then(body => {
        if (!abort.signal.aborted) setData(body?.account_id === id && body.sources?.box?.source !== 'demo' ? body : null)
      })
      .catch(() => { if (!abort.signal.aborted) setData(null) })
    return () => abort.abort()
  }, [id])
  if (data === undefined) return <p role="status">正在读取本号培养总预算…</p>
  if (!data || data.account_id !== id) return <p className="text-warn">未能读取本号计划，请到「培养总预算」核对。</p>
  const { training, modules } = data.plans
  if (!training.count && !modules.count)
    return <p className="text-warn">本号尚无目标。请先保存常规培养或模组培养计划。</p>
  return <p className="muted-small">
    已保存常规 {training.count} 项、模组 {modules.count} 项（筛选前）。龙门币保留额取两份计划较高值 {data.reserve.toLocaleString()}，另留培养所需费用。保留经验 {data.exp_reserve.toLocaleString()}。
  </p>
}

function GrowthSanitySettings({ p, change, disabled }: {
  p: DailyPolicy; change: (policy: DailyPolicy) => void; disabled: boolean
}) {
  const issue = sanityError(p)
  const limit = (key: 'sanity_runs' | 'growth_days', label: string, max: number) =>
    <label className="field">
      <span className="label">{label}</span>
      <input className="input" type="number" min={1} max={max} disabled={disabled}
        value={Number.isFinite(p[key]) ? p[key] : ''}
        onChange={e => change({ ...p, [key]: e.target.valueAsNumber })} />
    </label>
  return <section className="growth-sanity">
    <label className="check-row"><input type="checkbox" checked={!!p.growth_sanity} disabled={disabled}
      onChange={e => change(changeGrowthSanity(p, e.target.checked))} />
      按培养总预算自动清理智
    </label>
    {p.growth_sanity ? <>
      <p className="muted-small">优先补当前培养缺口。{p.growth_auto_train ? '材料齐了就接着执行已授权的养成。' : '当前只备料，若需自动养成，请在下方开启按总预算优先级培养。'}达标后保留剩余理智，关闭后也不会恢复原固定关卡。</p>
      <div className="form-grid">
        {limit('sanity_runs', '每日刷取总上限（场）', 50)}
        {limit('growth_days', '跨天培养授权天数', 7)}
      </div>
      <p className="muted-small">材料、红票和活动币共用总上限，各项原有场次也生效。沿用上方的保留理智和单场上限。模组任务另计。</p>
      <p className="muted-small">{medicineScope(p)}在上方「理智与作战」中设置「培养缺理智时用药」。关闭联动后，独立用药需重新勾选。</p>
      {issue && issue !== multiError(p) && <p role="status" className="text-warn">{issue}</p>}
      <p className="note-line">日常和轮换只处理本轮。要等理智恢复、关卡开放或次日额度重置，保存后到「任务 → 演练与台账」选择「仅演练本号跨天培养」。{__LOCAL_EDITION__ ? '本地版只演练。' : '需另行确认并保持后台运行。'}</p>
    </> : <p className="muted-small">开启后会清空固定清理智关卡。只刷已授权的材料和兑换所需的货币，够用就停。</p>}
  </section>
}

function MultiSettings({ p, change, disabled }: {
  p: DailyPolicy; change: (policy: DailyPolicy) => void; disabled: boolean
}) {
  const stations = (key: 'growth_factories' | 'growth_trades', label: string, required: boolean) => {
    const selected = p[key] ?? []
    return <fieldset disabled={disabled}>
      <legend>{label}编号 · {required ? '至少一间' : '未授权交付，可预选'}</legend>
      <div className="multi-stations">
        {Array.from({ length: 9 }, (_, i) => i + 1).map(id =>
          <label className="check-row" key={id}>
            <input type="checkbox" aria-label={label + id} checked={selected.includes(id)}
              onChange={e => change({ ...p, [key]: e.target.checked
                ? [...selected, id].sort((a, b) => a - b) : selected.filter(item => item !== id) })} />
            {id}
          </label>)}
      </div>
    </fieldset>
  }
  const issue = multiError(p)
  const selected = p.growth_products ?? []
  return <section className="growth-multi">
    <label className="check-row">
      <input type="checkbox" checked={!!p.growth_multi} disabled={disabled}
        onChange={e => change(e.target.checked ? { ...p, ...multiDefaults(), growth_multi: true } : disableGrowthIncome(p))} />
      按培养缺口统筹多个制造站和贸易站
    </label>
    {!p.growth_multi ? <p className="muted-small">开启后可限定站点、允许切换配方，并让已授权的无人机按缺口分配。</p> : <>
      <p className="muted-small">按游戏内各站详情页的编号选择。只在选中的站点排产。订单交付关闭时不操作贸易站。</p>
      {stations('growth_factories', '制造站', true)}
      {stations('growth_trades', '贸易站', p.deliver_orders)}
      <fieldset disabled={disabled}>
        <legend>允许切换到的配方 · 可多选</legend>
        <div className="form-checks">
          {productionRecipes.map(name => <label key={name} className="check-row">
            <input type="checkbox" checked={selected.includes(name)}
              onChange={e => change({ ...p, growth_products: e.target.checked
                ? [...selected, name] : selected.filter(product => product !== name) })} />
            {name}
          </label>)}
        </div>
      </fieldset>
      <p className="muted-small">留空时沿用现有常规配方。只有实际缺料且生产额度足够时，才会在空闲站切换到所选配方。双芯片按下方专项设置单独授权。</p>
      <p className="muted-small">{p.growth_staff ? '已授权按心情和技能安排培养换班。' : '如需调整进驻名单，请另开「按培养计划安排基建换班与训练协助」。'}
        {p.base_drone && '无人机在授权站点间共用每日额度，原固定加速目标暂停生效。'}</p>
      <p className="text-warn">关闭多站排产也会撤销基建产出联动、收菜、交付与加速。关闭授权会保留待恢复记录，不会强行恢复。</p>
      {issue && <p className="text-warn" role="status">{issue}</p>}
    </>}
  </section>
}

function GrowthIncomeSettings({ p, change, disabled }: {
  p: DailyPolicy; change: (policy: DailyPolicy) => void; disabled: boolean
}) {
  const required = incomeRequirements(p)
  const limit = (key: 'growth_production_limit' | 'growth_gold_reserve', label: string, max: number) =>
    <label className="field">
      <span className="label">{label}</span>
      <input className="input" type="number" min={0} max={max} disabled={disabled}
        value={Number.isFinite(p[key] ?? 0) ? p[key] ?? 0 : ''}
        onChange={e => change({ ...p, [key]: e.target.valueAsNumber })} />
    </label>
  return <section className="growth-sanity">
    <label className="check-row">
      <input type="checkbox" checked={!!p.growth_income} disabled={disabled || (!!required && !p.growth_income)}
        onChange={e => change(e.target.checked ? { ...p, growth_income: true } : disableGrowthIncome(p))} />
      按培养缺口安排基建生产、收货与交付
    </label>
    {required && <p className="muted-small">请先勾选{required}。收菜、订单交付与无人机加速在上方「基建日常」中设置。</p>}
    {!required && <p className="muted-small">按截止时间、订单、制造效率和无人机恢复估算龙门币、作战记录与赤金产出。核实到账后重算缺口，达标即停。</p>}
    {p.growth_income && <>
      <div className="form-grid">
        {limit('growth_production_limit', '每日生产件数上限', 99)}
        {limit('growth_gold_reserve', '交付后保留赤金', 999999)}
      </div>
      <p className="muted-small">上限为 0 时不追加赤金和作战记录。制造站需先关闭自动补货。订单交付与无人机额度沿用「基建日常」。</p>
      <MultiSettings p={p} change={change} disabled={disabled} />
      {!multiError(p) && <p className="note-line">{incomeScope(p)}收菜和加速不再单独执行。关闭联动时一并取消相应勾选。</p>}
    </>}
  </section>
}

export function GrowthSettings({ id, p, change, disabled, spending, shopEnabled }: {
  id: string; p: DailyPolicy; change: (p: DailyPolicy) => void; disabled: boolean
  spending: boolean; shopEnabled: boolean
}) {
  const required = staffRequirements(p)
  return <>
    <div className="card-head">
      <strong>按培养总预算备料{p.growth_auto_train && '与养成'}</strong>
      <span className="tag">{[p.depot_scan && '识别仓库', p.material_farm && '按缺口刷取',
        p.material_craft && (p.growth_workshop ? '加工站排班与合成' : '逐件合成'), p.growth_special && '专项补缺',
        farmsCurrency(p) && '按需补币', p.growth_activity && '自动活动补缺', p.growth_sanity && '按缺口清理智',
        p.growth_penguin && '企鹅物流选关', p.growth_income && (p.growth_multi ? '多站排产' : '基建产出'), p.growth_staff && '培养排班',
        p.growth_auto_train && (p.operator_training || p.module_training) && '按优先级培养']
        .filter(Boolean).join(' · ') || '尚未勾选备料操作'}</span>
    </div>
    <GrowthSource id={id} />
    <div className="form-grid">
      <label className="field"><span className="label">总预算优先级</span>
        <select className="input" value={p.growth_priority} disabled={disabled}
          onChange={e => change({ ...p, growth_priority: Number(e.target.value) })}>
          {[1, 2, 3, 4].map(n => <option key={n} value={n}>{range(n)}</option>)}
        </select>
      </label>
      <label className="field"><span className="label">同档同期限顺序</span>
        <select className="input" value={p.growth_first} disabled={disabled}
          onChange={e => change({ ...p, growth_first: e.target.value as DailyPolicy['growth_first'] })}>
          <option value="training">常规先分配</option><option value="modules">模组先分配</option>
        </select>
      </label>
    </div>
    <p className="muted-small">常规 {range(p.growth_auto_train ? Math.min(p.growth_priority, p.training_priority) : p.growth_priority)}，模组 {range(Math.min(p.growth_priority, p.module_priority))}、最高 {p.module_max_level} 级。模组限制可在下方「模组养成」调整。</p>
    <label className="check-row"><input type="checkbox" checked={p.growth_expand} disabled={disabled || p.material_craft}
      onChange={e => change({ ...p, growth_expand: e.target.checked })} />展开合成配方，按原料缺口选关</label>
    <p className="muted-small">上方勾选「刷材料」允许作战。展开配方后可独立勾选自动合成。两项都会核对仓库，读数不全暂停。只想核对库存可单选「单独识别仓库」。</p>
    {p.growth_expand && p.material_farm && !p.material_craft && <p className="text-warn">已按配方补原料，尚未勾选自动合成。原料齐备后停止补充该配方，成品需手动加工。</p>}
    <label className="check-row"><input type="checkbox" checked={p.growth_resources} disabled={disabled}
      onChange={e => change(e.target.checked ? { ...p, growth_resources: true } : disableResources(p))} />
      资源补缺 · 龙门币、作战记录、技巧概要和芯片
    </label>
    {p.growth_resources ? <>
      <p className="muted-small">勾选「刷材料」后也会按缺口刷资源关。作战记录按经验折算，缺双芯片时核对芯片组与助剂。</p>
      <p className="muted-small">关闭资源补缺会移除资源关候选、清空手动时段及专项设置，并关闭官网公告同步、企鹅物流选关、基建产出联动、培养与加工站排班、按总预算清理智和培养。</p>
      {!p.material_farm && <p className="text-warn">未勾选「刷材料」，不会刷取普通材料、龙门币、作战记录、技巧概要或芯片。红票和活动币可在下方单独开启刷取。</p>}
      <OpeningSettings p={p} change={change} disabled={disabled} />
      <GrowthSanitySettings p={p} change={change} disabled={disabled} />
      <GrowthIncomeSettings p={p} change={change} disabled={disabled} />
      <PenguinSettings p={p} change={change} disabled={disabled} />
      <GrowthSpecialSettings p={p} change={change} disabled={disabled} spending={spending} shopEnabled={shopEnabled} />
      <label className="check-row"><input type="checkbox" checked={p.growth_auto_train} disabled={disabled}
        onChange={e => change(changeTrainingMode(p, e.target.checked))} />
        资源充足后按总预算优先级培养
      </label>
      <p className="muted-small">切换后需在下方重新勾选干员或模组及具体动作，并核对各自额度。先做 P1，同档先看截止时间，再按上方顺序。目标逾期后仍在授权内继续。每次消费前核对仓库和确认页，下一步材料不足或核验未通过即暂停，达标后停止。</p>
      {p.growth_auto_train && !p.operator_training && !p.module_training &&
        <p className="text-warn">还需勾选「按目标培养干员」或「按目标培养模组」。</p>}
      <label className="check-row">
        <input type="checkbox" checked={!!p.growth_staff} disabled={disabled || (!!required && !p.growth_staff)}
          onChange={e => change(e.target.checked ? { ...p, growth_staff: true } : disableGrowthStaff(p))} />
        按培养计划安排基建换班与训练协助
      </label>
      {required
        ? <p className="muted-small">请先勾选{required}。基建自动换班在上方「基建日常」中设置。</p>
        : <p className="muted-small">依据本号基建布局、干员心情和技能选择训练室协助干员，安排制造站和宿舍换班。双芯片生产与技能专精仍需分别授权。</p>}
      {p.growth_staff && <p className="note-line">
        {__LOCAL_EDITION__ ? '仅试算班组变化。' : '执行时会变更实际进驻名单。'}{p.growth_multi
          ? '多站排产时，可调整所选制造站和贸易站的生产班组。达标后按记录核实原班组。'
          : p.full_rotation ? '允许为指定制造站调入效率更高的替补。' : '制造站仅补空位和替换心情低于 5 的干员。'}
        换班与培养一起安排。加工站排班在下方「培养材料自动合成」中单独设置。
      </p>}
    </> : <p className="muted-small">当前只补普通材料。开启资源补缺后，可选择按总预算顺序培养。</p>}
    {!p.growth_auto_train && (p.operator_training || p.module_training) &&
      <p className="text-warn">已勾选的干员或模组养成将单独安排，不受总预算顺序限制。</p>}
    <p className="muted-small">备齐即停止刷取、合成、生产与兑换，其他日常任务单独安排。</p>
    {p.sanity_clear && !p.growth_sanity && <p className="text-warn">已勾选自动清理智。备齐后，计划中仍包含 {p.sanity_stage || '指定关卡'}。</p>}
  </>
}

export function MaterialSettings({ p, change, names, disabled }: {
  p: DailyPolicy
  change: (policy: DailyPolicy) => void
  names: string[]
  disabled: boolean
}) {
  const goals = p.material_goals
  const demand = p.material_farm && p.material_mode === 'demand'
  const edit = (index: number, patch: Partial<typeof goals[number]>) =>
    change({ ...p, material_goals: goals.map((g, i) => i === index ? { ...g, ...patch } : g) })
  return <section className="material-settings">
    <div className="card-head">
      <strong>目标库存 · {goals.length} / 12</strong>
      <button type="button" className="btn btn-sm" disabled={disabled || goals.length >= 12}
        onClick={() => change({ ...p, material_goals: [...goals, { name: '', target: 1 }] })}>＋ 添加材料</button>
    </div>
    <p className="muted-small">{demand
      ? '每场前后自动核对仓库，按缺口选关。所有目标达标或任一库存不明时停刷。'
      : '单独识别只更新目标材料的库存和缺口，不会自动开战。'}</p>
    {demand && p.depot_scan && <p className="muted-small">已额外勾选单独识别，将在刷材料前多检查一次仓库。</p>}
    {goals.map((g, i) => <div className="goal-row" key={i}>
      <label className="field"><span className="label">材料 {i + 1}</span>
        <select className="input" disabled={disabled} value={g.name} onChange={e => edit(i, { name: e.target.value })}>
          <option value="">选择材料</option>
          {names.map(name => <option key={name} value={name}
            disabled={goals.some((r, j) => r.name === name && i !== j)}>{name}</option>)}
        </select>
      </label>
      <label className="field"><span className="label">目标数量</span>
        <input className="input" type="number" min={1} max={9999} disabled={disabled}
          value={Number.isFinite(g.target) ? g.target : ''} onChange={e => edit(i, { target: e.target.valueAsNumber })} />
      </label>
      <button className="btn btn-sm" type="button" aria-label={'移除材料 ' + (i + 1)} disabled={disabled}
        onClick={() => change({ ...p, material_goals: goals.filter((_, j) => j !== i) })}>移除</button>
    </div>)}
    <StageChoices p={p} change={change} disabled={disabled} />
  </section>
}

export function StageChoices({ p, change, disabled }: {
  p: DailyPolicy; change: (p: DailyPolicy) => void; disabled: boolean
}) {
  const resources = p.material_mode === 'growth' && p.growth_resources
  const resourceCount = p.material_stages.filter(s => resourceStage.test(s)).length
  return <>
    <label className="field"><span className="label">候选关卡 · 可选</span>
      <input key={String(resources)} className="input" disabled={disabled}
        placeholder={resources ? '例如 1-7、CE-6、LS-6、CA-5、PR-A-2' : '例如 1-7、S3-1'} defaultValue={p.material_stages.join('、')}
        onChange={e => change({ ...p, material_stages: [...new Set(e.target.value.toUpperCase().split(/[,，、\s]+/).filter(Boolean))] })} />
    </label>
    {resources
      ? <p className="muted-small">本清单限制常规材料与资源关，支持普通主题曲、CE-1 至 6、LS-1 至 6、CA-1 至 5、PR-A 至 D 的 1 或 2 关。留空自动筛选，跳过未开放的关卡。{p.growth_activity && '另行授权的活动普通关不受此清单限制，按材料掉落刷取时共用材料场次。'}补币关卡在专项兑换区单独授权。请核对代理和单场理智上限。</p>
      : <p className="muted-small">留空时从本号 MAA 掉落表筛选普通主题曲关卡。{p.material_mode === 'growth'
        ? '先看优先级、截止时间和同档偏好，再补最大缺口' : p.material_mode === 'demand' ? '优先补最大缺口' : '先看优先级和截止时间，再补最大缺口'}，再按能补的材料种数、单场理智和清单顺序选关。请只使用已解锁代理的关卡。</p>}
    {resources && p.material_stages.length > 0 && !resourceCount &&
      <p className="text-warn">清单中没有资源关，暂时无法自动刷取资源。</p>}
    {resources && resourceCount > 0 && resourceCount === p.material_stages.length &&
      <p className="text-warn">清单仅包含资源关，无法刷普通材料。关闭资源补缺时也会取消刷取，以免扩大选关范围。</p>}
  </>
}
