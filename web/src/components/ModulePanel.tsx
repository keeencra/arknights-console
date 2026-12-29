import { lazy, Suspense, useEffect, useState } from 'react'
import type { AccountOverview, ExportInfo } from '../types'
import { ExportSource, formatTime } from './DataSource'
import { navigationText, type ModuleNavigation } from './moduleNavigation'
import { DeadlineField, DeadlineHint, ModulePrerequisites, Totals, fmt, gapText, type Material } from './ModuleShared'

const ModuleStageExplorer = lazy(() => import('./ModuleStageExplorer'))

type Target = { module: string; priority: number; level: number; deadline?: string | null }
type Plan = { reserve: number; targets: Target[]; confirmed: Record<string, number> }
type Choice = {
  current_trust: number | null
  name: string; code: string; owned: boolean; level: number; missions: number
  conditions: {
    summary: string; stage?: string; skills?: number[]; navigation?: ModuleNavigation
    profession?: 'WARRIOR' | 'MEDIC' | 'CASTER'; prerequisites?: string[]; cross_prerequisites?: string[]
  }[]
  elite: number | null; op_level: number | null; current: number | null
}
export type ModuleReport = {
  skland?: {at: number; count: number}
  account_id: string; revision: string; plan: Plan; saved_at: string | null
  sources: { box: ExportInfo; depot: ExportInfo }
  options: Record<string, Choice>
  steps: Array<Target & { start: number; materials: Material[]; trust: number; unlisted: boolean }>
  totals: Material[]
}
type Report = ModuleReport

const current = (o: Choice, confirmed?: number) => {
  const n = o.current ?? confirmed
  return n == null ? '模组等级待核实' : (o.current == null ? '核实补录' : '档案读数') + ' · ' + (n === 0 ? '未解锁' : 'Lv.' + n)
}
const describe = (o: Choice) => o.name + ' · ' + o.code
const failure = (err: unknown) => err instanceof Error ? err.message : '请求失败，请重新读取。'

function checkPlan(plan: Plan) {
  if (!Number.isInteger(plan.reserve) || plan.reserve < 0 || plan.reserve > 2147483647)
    return '请填写 0 到 2,147,483,647 之间的整数作为龙门币保留额。'
  const last = new Map<string, Target>()
  for (const step of plan.targets) {
    const earlier = last.get(step.module)
    if (earlier && (earlier.priority === step.priority || earlier.level >= step.level))
      return '同一模组每档只能安排一次，后续档的目标等级须更高。'
    last.set(step.module, step)
  }
  return ''
}

async function request(id: string, method: 'GET' | 'POST' | 'PUT', base?: Report, plan?: Plan, signal?: AbortSignal) {
  const path = '/api/accounts/' + encodeURIComponent(id) + '/modules' + (method === 'POST' ? '/preview' : '')
  const response = await fetch(path, {
    method, signal,
    headers: plan ? { 'Content-Type': 'application/json' } : {},
    body: plan && JSON.stringify({ account_id: id, revision: base?.revision, ...plan }),
  })
  const result = await response.json()
  if (!response.ok || result.account_id !== id) {
    throw Error(typeof result.detail === 'string' ? result.detail : '账号或计划无法核对，请重新读取。')
  }
  return result as Report
}

function StagePicker({ value, onChange, label, priority = false, disabled = false }: {
  value: number; onChange: (n: number) => void; label: string; priority?: boolean; disabled?: boolean
}) {
  return <select className="input" disabled={disabled} aria-label={label}
    value={value} onChange={e => onChange(Number(e.target.value))}>
    {(priority ? [1, 2, 3, 4] : [1, 2, 3]).map(n =>
      <option key={n} value={n}>{priority ? 'P' + n : 'Lv.' + n}</option>)}
  </select>
}

export default function ModulePanel({ account, demo, initialSearch }: {
  account: AccountOverview; demo: boolean; initialSearch: string
}) {
  const [base, setBase] = useState<Report>()
  const [draft, setDraft] = useState<Plan>()
  const [preview, setPreview] = useState<Report>()
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  const [saving, setSaving] = useState(false)
  const [version, reload] = useState(0)
  const [query, setQuery] = useState(initialSearch)
  const [selected, select] = useState('')
  const [priority, setPriority] = useState(1)
  const [level, setLevel] = useState(1)
  const [showRoutes, setShowRoutes] = useState(false)
  const id = account.id
  const reset = () => {
    if (draft && !window.confirm('放弃本次未保存的修改，重新读取本号计划？')) return
    setBase(undefined)
    setDraft(undefined)
    setPreview(undefined)
    setSaved(false)
    setError('')
    reload(x => x + 1)
  }
  useEffect(() => {
    const abort = new AbortController()
    request(id, 'GET', undefined, undefined, abort.signal)
      .then(data => { if (!abort.signal.aborted) setBase(data) })
      .catch(err => { if (!abort.signal.aborted) setError(failure(err)) })
    return () => abort.abort()
  }, [id, version])

  useEffect(() => {
    if (!draft || !base) return
    const issue = checkPlan(draft)
    if (issue) { setError(issue); return }
    const abort = new AbortController()
    const timer = window.setTimeout(() => {
      request(id, 'POST', base, draft, abort.signal)
        .then(data => { if (!abort.signal.aborted) setPreview(data) })
        .catch(err => { if (!abort.signal.aborted) setError(failure(err)) })
    }, 200)
    return () => { window.clearTimeout(timer); abort.abort() }
  }, [base, draft, id])

  if (!base || base.account_id !== id) return error
    ? <p role="alert">{error} <button className="btn" onClick={reset}>重新读取</button></p>
    : <p role="status">正在读取本地模组资料…</p>

  const available = Object.entries(base.options)
    .filter(([, o]) => o.owned && describe(o).toLowerCase().includes(query.trim().toLowerCase()))
    .sort(([, a], [, b]) => describe(a).localeCompare(describe(b), 'zh-CN'))
  const option = available.find(([key]) => key === selected) ?? available[0]
  const plan = draft ?? base.plan
  const report = draft ? preview : base
  const change = (targets: Target[], reserve = plan.reserve, levels = plan.confirmed) => {
    const confirmed = Object.fromEntries(Object.entries(levels).filter(([mid]) =>
      targets.some(t => t.module === mid) && base.options[mid]?.current == null))
    setDraft({ targets: [...targets].sort((a, b) => a.priority - b.priority), reserve, confirmed })
    setError('')
    setPreview(undefined)
    setSaved(false)
  }
  const replace = (index: number, patch: Partial<Target>) =>
    change(plan.targets.map((row, n) => n === index ? { ...row, ...patch } : row))
  const move = (index: number, offset: number) => {
    const next = [...plan.targets]
    const [target] = next.splice(index, 1)
    next.splice(index + offset, 0, target)
    change(next)
  }
  const save = async () => {
    if (demo || saving || !draft || !preview) return
    setSaving(true)
    setError('')
    try {
      const result = await request(id, 'PUT', base, draft)
      setBase(result)
      setDraft(undefined)
      setPreview(undefined)
      setSaved(true)
    } catch (err) {
      setError(failure(err))
      setPreview(undefined)
    } finally { setSaving(false) }
  }
  return <div className="module-planner">
    <div className="card-head">
      <div>
        <h2>模组培养 <span className="tag">{account.name}</span></h2>
        <p className="muted-small">保存只更新本号计划。在设置向导的「模组养成」授权任务、解锁或升级，在「理智与作战」选择按模组目标刷取。</p>
      </div>
      <div className="actions">
        <button className="btn" disabled={saving} onClick={reset}>重新读取</button>
        {!demo && <button className="btn btn-primary" disabled={!draft || !preview || saving}
          onClick={() => void save()}>{saving ? '保存中…' : '保存本号计划'}</button>}
      </div>
    </div>
    {base.skland && <p className="note-line">森空岛 · {new Date(base.skland.at*1000).toLocaleString()} · 匹配 {base.skland.count} 名，仅补充缺失记录</p>}
    <div className="module-sources">
      <div><strong>干员</strong><ExportSource data={base.sources.box} demo={demo} /></div>
      <div><strong>仓库</strong><ExportSource data={base.sources.depot} demo={demo} /></div>
      <div role="status"><strong>{demo ? '示例试算' : draft ? '草稿未保存' : saved ? '已保存并回读' : '本号计划'}</strong>
        <p className="muted-small">{draft ? '切换页面或账号前请保存' : base.saved_at ? formatTime(base.saved_at) : '尚无保存记录'}</p>
      </div>
      <button type="button" className="btn" aria-expanded={showRoutes} onClick={() => setShowRoutes(!showRoutes)}>
        {showRoutes ? '收起路线图' : '敌人路线与波次图'}
      </button>
    </div>
    {showRoutes && <Suspense fallback={<p role="status">正在加载路线图…</p>}>
      <ModuleStageExplorer />
    </Suspense>}
    <fieldset disabled={saving} className="module-fields">
      <div className="module-add panel">
        <label>干员或型号<input className="input" type="search" value={query} placeholder="输入名称或型号"
          onChange={e => { setQuery(e.target.value); select('') }} /></label>
        <label>可选模组 · {available.length}<select className="input" disabled={!option}
          value={option?.[0] ?? ''} onChange={e => select(e.target.value)}>
          {!option && <option value="">无匹配项</option>}
          {available.map(([key, o]) => <option value={key} key={key}>{describe(o)}</option>)}
        </select></label>
        <label>优先级<StagePicker priority label="新增优先级" value={priority} onChange={setPriority} /></label>
        <label>目标<StagePicker label="新增目标等级" value={level} onChange={setLevel} /></label>
        <button className="btn" disabled={!option || plan.targets.length >= 120}
          onClick={() => change([...plan.targets, { module: option[0], priority, level }])}>＋ 加入计划</button>
      </div>
      {!option && <p className="muted-small">{query ? '没有符合条件的本号模组。' : '未匹配到可用模组，请核对 MAA 完整干员导出中的干员编号。'}</p>}
      <div className="module-toolbar">
        <strong>培养顺序 · {plan.targets.length} 步</strong>
        <label>保留龙门币 <input className="input" type="number" min="0" max="2147483647" step="1"
          value={plan.reserve} onChange={e => change(plan.targets, Number(e.target.value))} /></label>
      </div>
      <DeadlineHint />
      <p className="muted-small">同一模组分档培养时，每一步可单独设截止时间。等级未知时仅从 0 试算。托管前需核对并补录，信赖与任务以游戏实测为准。</p>
      {error && <p className="alert" role="alert">{error}</p>}
      {report?.steps.some(step => step.unlisted) && <p className="text-warn">
        部分等级未列费用，合计仅包含已知材料，请在游戏内核实。
      </p>}
      {!plan.targets.length ? <p className="module-empty">选择本号干员的模组，加入计划后即可查看各级材料与缺口。</p>
        : <div className="module-grid">
          <div className="module-steps">{plan.targets.map((target, i) => {
            const o = base.options[target.module]
            const step = report?.steps.find(s => s.module === target.module && s.priority === target.priority)
            const info = describe(o)
            const ready = o.elite === 2 && (o.op_level ?? 0) >= o.level
            return <article className="panel module-step" key={i}>
              <div className="module-toolbar">
                <strong><span className="tag tag-running">P{target.priority}</span> {info}</strong>
                <span className="muted-small">{current(o, plan.confirmed[target.module])}</span>
              </div>
              <div className="actions">
                {o.owned && o.current == null && <label className="module-current">实测等级
                  <select className="input" value={plan.confirmed[target.module] ?? ''}
                    onChange={e => {
                      const levels = { ...plan.confirmed }
                      if (e.target.value === '') delete levels[target.module]
                      else levels[target.module] = Number(e.target.value)
                      change(plan.targets, plan.reserve, levels)
                    }}>
                    <option value="">待核实</option><option value={0}>0 · 未解锁</option>
                    {[1,2,3].map(n => <option key={n} value={n}>{n} 级</option>)}
                  </select></label>}
                <StagePicker priority label={'第' + (i + 1) + '步优先级'} value={target.priority} disabled={!o.owned}
                  onChange={priority => replace(i, { priority })} />
                <StagePicker label={'第' + (i + 1) + '步目标等级'} value={target.level} disabled={!o.owned}
                  onChange={level => replace(i, { level })} />
                <button className="btn btn-sm" disabled={plan.targets[i - 1]?.priority !== target.priority}
                  onClick={() => move(i, -1)}>上移</button>
                <button className="btn btn-sm" disabled={plan.targets[i + 1]?.priority !== target.priority}
                  onClick={() => move(i, 1)}>下移</button>
                <button className="btn btn-sm" onClick={() => change(plan.targets.filter((_, j) => i !== j))}>移除</button>
              </div>
              <DeadlineField name={info + ' P' + target.priority} value={target.deadline} disabled={!o.owned}
                onChange={deadline => replace(i, { deadline })} />
              {!o.owned ? <p className="text-warn">本号导出暂缺，只能保留或移除。</p> :
                <p className="muted-small">干员 E{o.elite} L{o.op_level} · <span className={ready ? '' : 'text-warn'}>解锁需精二 {o.level} 级</span>
                  {step && step.trust > 0 && <span className={o.current_trust != null && o.current_trust < step.trust ? 'text-warn' : ''}> · 信赖 {o.current_trust ?? '待核实'} / 需 {step.trust}%</span>}
                  {step?.start === 0 && o.missions > 0 && ' · 解锁任务 ' + o.missions + ' 项'}</p>}
              {step?.start === 0 && o.conditions.map((rule, index) =>
                <div className="muted-small" key={index}>任务 {index + 1} · {rule.summary}
                  {rule.navigation && <><br />{navigationText(rule.navigation)}</>}
                  <ModulePrerequisites stages={rule.prerequisites} cross={rule.cross_prerequisites} />
                </div>)}
              {step?.unlisted && <span className="text-warn">用料待核实</span>}
              {step && (step.materials.length ? <>
                <strong>Lv.{step.start} → Lv.{step.level} 预计用料</strong>
                <div className="module-chips">{step.materials.map(m =>
                  <span key={m.id} className="tag">{m.name} × {fmt(m.required)}
                    {m.gap !== 0 && <span className="text-warn"> · {gapText(m)}</span>}</span>)}</div>
              </> : !step.unlisted && <span className="module-ok">导出等级已达标</span>)}
            </article>
          })}</div>
          {report && (report.totals.length > 0 || !report.steps.some(s => s.unlisted)) &&
            <Totals rows={report.totals} />}
          {!report && !error && <p role="status">正在试算…</p>}
        </div>}
    </fieldset>
    <p className="muted-small">国服离线模组资料 · 型号与费用以游戏为准。这里只算模组，保存后可到「培养总预算」与常规培养一起核对库存。</p>
  </div>
}
