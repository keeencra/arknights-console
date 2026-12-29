import { useEffect, useState } from 'react'
import type { AccountOverview, ExportInfo } from '../types'
import { ExportSource, formatTime } from './DataSource'
import { DeadlineField, DeadlineHint, Totals, type Material } from './ModuleShared'

type Goal = {
  operator: string; priority: number; elite: number; level: number; skill: number; mastery: number[]
  deadline?: string | null
  current_skill?: number; current_mastery?: Array<number | null>
}
type Plan = { targets: Goal[]; reserve: number; exp_reserve: number; craft: boolean; estimate_unknown: boolean }
type Operator = {
  trust: number | null
  name: string; owned: boolean; elite: number; level: number; skill: number | null
  mastery: Array<number | null>; rarity: number; caps: number[]; limits: number[]; skill_phases: number[]
}
type Step = { label: string; seconds: number; jobs: Array<{ name: string; count: number }>; materials: Material[] }
type Report = {
  skland?: {at: number; count: number}
  account_id: string; revision: string; saved_at: string | null; plan: Plan
  options: Record<string, Operator>; sources: { box: ExportInfo; depot: ExportInfo }
  rows: Array<{ operator?: string; steps: Step[]; uncertain: string[] }>; totals: Material[]
}

// Allocations may follow deadlines while the editor retains the saved same-priority order.
function rowsByOperator(report: Report) {
  return new Map(report.rows.map((row, i) => [row.operator ?? report.plan.targets[i].operator, row] as const))
}

async function request(id: string, method: 'GET' | 'PUT' | 'POST', signal?: AbortSignal, draft?: Plan, revision?: string) {
  const endpoint = '/api/accounts/' + encodeURIComponent(id) + '/training'
  const r = await fetch(endpoint + (method === 'POST' ? '/preview' : ''), {
    method, signal, headers: draft ? { 'Content-Type': 'application/json' } : {},
    body: draft && JSON.stringify({ account_id: id, revision, ...draft }),
  })
  const result = await r.json()
  if (!r.ok || result.account_id !== id) throw Error(typeof result.detail === 'string'
    ? result.detail : '请核对目标等级与保留数量，重新读取后再试。')
  return result as Report
}

export function TrainingSource({ id }: { id: string }) {
  const [data, setData] = useState<Report | null>()
  useEffect(() => {
    const controller = new AbortController()
    request(id, 'GET', controller.signal).then(setData).catch(() => {
      if (!controller.signal.aborted) setData(null)
    })
    return () => controller.abort()
  }, [id])
  if (data === undefined) return <p role="status">正在读取本号培养计划…</p>
  if (!data || data.account_id !== id || !data.saved_at || !data.plan.targets.length)
    return <p className="text-warn">请先在「作战规划 → 常规培养」添加干员并保存本号计划。</p>
  const rows = rowsByOperator(data)
  return <>
    <div className="card-head"><strong>常规培养 · {data.plan.targets.length} 名干员</strong>
      <span className="muted-small">已保存 {formatTime(data.saved_at)}</span></div>
    <div className="module-chips">{data.plan.targets.map(t =>
      <span className="tag" key={t.operator}>P{t.priority} · {data.options[t.operator].name} · 精{t.elite} Lv.{t.level}
        {t.skill > 0 && ' · 技能 ' + t.skill}
        {t.mastery.map((n, j) => n > 0 && ' · ' + (j + 1) + ' 技能专' + n)}
        {t.deadline && ' · 北京时间 ' + t.deadline.slice(0, 16).replace('T', ' ') + ' 截止'}
        {!!rows.get(t.operator)?.uncertain.length && ' · 待核实'}</span>)}</div>
    <p className="muted-small">保留 {data.plan.reserve.toLocaleString()} 龙门币、{data.plan.exp_reserve.toLocaleString()} 经验 · {data.plan.craft ? '按缺口展开配方' : '仅补成品，需在常规培养开启配方展开后才能自动合成'}</p>
  </>
}

function Materials({ step }: { step: Step }) {
  return <div className="training-step">
    <strong>{step.label}{step.seconds > 0 && ' · 基础 ' + step.seconds / 3600 + ' 小时'}</strong>
    {!!step.jobs.length && <p className="muted-small">拟合成 {step.jobs.map(j => j.name + ' × ' + j.count).join('、')}</p>}
    <div className="module-chips">{step.materials.map(m => <span className="tag" key={m.id}>
      {m.name} × {m.required.toLocaleString()}
      {m.gap !== 0 && <span className="text-warn"> · {m.gap == null ? '库存未知' : '缺 ' + m.gap.toLocaleString()}</span>}
    </span>)}</div>
  </div>
}

function TargetFields({ op, goal, patch }: { op: Operator; goal: Goal; patch: (p: Partial<Goal>) => void }) {
  const ceiling = 1 + op.skill_phases.filter(e => e <= goal.elite).length
  const currentLimit = 1 + op.skill_phases.filter(e => e <= op.elite).length
  const manual = goal.current_mastery ?? [null, null, null]
  return <div className="training-controls">
    <label>优先级<select className="input" value={goal.priority} onChange={e => patch({ priority: +e.target.value })}>
      {[1, 2, 3, 4].map(i => <option key={i} value={i}>P{i}</option>)}
    </select></label>
    <label>精英阶段<select className="input" value={goal.elite} onChange={e => {
      const elite = +e.target.value
      const max = 1 + op.skill_phases.filter(p => p <= elite).length
      patch({ elite, level: Math.min(goal.level, op.caps[elite]), skill: Math.min(max, goal.skill), mastery: [0, 0, 0] })
    }}>
      {op.caps.map((_, i) => <option key={i} value={i} disabled={i < op.elite}>精{i}</option>)}
    </select></label>
    <label>目标等级<input className="input" type="number" min="1" max={op.caps[goal.elite]}
      value={goal.level || ''} placeholder={'上限 ' + op.caps[goal.elite]} onChange={e => patch({ level: +e.target.value })} /></label>
    {!!op.skill_phases.length && <label>技能等级<select className="input" value={goal.skill}
      onChange={e => patch({ skill: +e.target.value, mastery: [0, 0, 0] })}>
      <option value={0}>不规划</option>
      {Array.from({ length: ceiling }, (_, i) => <option key={i} value={i + 1}>{i + 1} 级</option>)}
    </select></label>}
    {goal.elite === 2 && goal.skill === 7 && op.limits.map((limit, i) =>
      <label key={i}>技能 {i + 1}<select className="input" value={goal.mastery[i]}
        onChange={e => patch({ mastery: goal.mastery.map((n, j) => j === i ? +e.target.value : n) })}>
        <option value={0}>不专精</option>
        {Array.from({ length: limit }, (_, j) => <option key={j} value={j + 1}>专 {j + 1}</option>)}
      </select></label>)}
    {(goal.skill > 1 || goal.current_skill || manual.some(v => v != null)) &&
      (op.skill == null || op.limits.some((_, i) => (goal.mastery[i] || manual[i] != null) && op.mastery[i] == null)) &&
      <div className="training-controls training-manual">
        <span className="muted-small">补录当前练度 · 随本号计划保存，优先采用导出</span>
        {op.skill == null && <label>当前技能<select className="input" value={goal.current_skill ?? ''}
          onChange={e => patch({ current_skill: +e.target.value || undefined,
            current_mastery: +e.target.value === 7 ? manual : [null, null, null] })}>
          <option value="">未知</option>
          {Array.from({ length: currentLimit }, (_, i) => <option key={i} value={i + 1}>{i + 1} 级</option>)}
        </select></label>}
        {op.limits.map((limit, i) => op.mastery[i] == null && (goal.mastery[i] > 0 || manual[i] != null) &&
          <label key={i}>技能 {i + 1} 当前专精<select className="input" value={manual[i] ?? ''}
            onChange={e => patch({ current_mastery: manual.map((v, j) => j === i
              ? e.target.value === '' ? null : +e.target.value : v) })}>
            <option value="">未知</option><option value={0}>未专精</option>
            {op.elite === 2 && (op.skill ?? goal.current_skill) === 7 &&
              Array.from({ length: limit }, (_, j) => <option key={j} value={j + 1}>专 {j + 1}</option>)}
          </select></label>)}
      </div>}
  </div>
}

export default function TrainingPanel({ account, demo }: { account: AccountOverview; demo: boolean }) {
  const id = account.id
  const [base, setBase] = useState<Report>()
  const [draft, setDraft] = useState<Plan>()
  const [preview, setPreview] = useState<Report>()
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [version, reload] = useState(0)
  const [search, setSearch] = useState('')
  const [selection, select] = useState('')

  useEffect(() => {
    const abort = new AbortController()
    request(id, 'GET', abort.signal).then(value => { if (!abort.signal.aborted) setBase(value) })
      .catch(e => { if (!abort.signal.aborted) setError(e.message) })
    return () => abort.abort()
  }, [id, version])

  useEffect(() => {
    if (!draft || !base) return
    const abort = new AbortController()
    const timer = window.setTimeout(() => {
      request(id, 'POST', abort.signal, draft, base.revision)
        .then(data => { if (!abort.signal.aborted) setPreview(data) })
        .catch(e => { if (!abort.signal.aborted) setError(e.message) })
    }, 240)
    return () => { window.clearTimeout(timer); abort.abort() }
  }, [draft, id, base])
  const reset = () => {
    if (draft && !window.confirm('放弃未保存的培养目标，重新读取本号档案？')) return
    setDraft(undefined); setPreview(undefined); setBase(undefined); setError(''); reload(n => n + 1)
  }
  if (!base || base.account_id !== id) return error
    ? <p role="alert">{error} <button className="btn" onClick={reset}>重新读取</button></p> : '正在核对干员档案…'
  const plan = draft ?? base.plan
  const result = draft ? preview : base
  const rows = result && rowsByOperator(result)
  const options = Object.entries(base.options).filter(([cid, op]) => op.owned &&
    !plan.targets.some(t => t.operator === cid) && op.name.toLowerCase().includes(search.trim().toLowerCase()))
    .sort(([, a], [, b]) => b.rarity - a.rarity || a.name.localeCompare(b.name, 'zh-CN'))
  const picked = options.find(([key]) => key === selection) ?? options[0]
  const change = (values: Partial<Plan>) => {
    setDraft({ ...plan, ...values })
    setPreview(undefined); setError('')
  }
  const targets = (rows: Goal[]) => change({ targets: rows.sort((a, b) => a.priority - b.priority) })
  const add = () => {
    if (!picked) return
    const [operator, op] = picked
    const elite = op.caps.length - 1
    targets([...plan.targets, { operator, priority: 1, elite, level: Math.min(op.caps[elite],
      Math.max(elite === op.elite ? op.level : 1, 30)), skill: 0, mastery: [0, 0, 0] }])
    setSearch(''); select('')
  }
  const move = (i: number, delta: number) => {
    const list = [...plan.targets]
    list.splice(i + delta, 0, ...list.splice(i, 1))
    targets(list)
  }
  const save = async () => {
    if (!draft || !preview || demo || saving) return
    setSaving(true)
    try {
      setBase(await request(id, 'PUT', undefined, draft, base.revision))
      setDraft(undefined); setPreview(undefined)
    } catch (e) {
      setPreview(undefined)
      setError(e instanceof Error ? e.message : '保存结果待核实，请重新读取。')
    } finally { setSaving(false) }
  }

  return <div className="module-planner">
    <div className="card-head">
      <div><h2>常规培养 <span className="tag">{account.name}</span></h2>
        <p className="muted-small">保存本号计划后，可在设置向导的「干员养成」逐项开启执行，在「理智与作战」选择刷取或合成。保存本身不会操作游戏。</p></div>
      <div className="actions">
        <button className="btn" disabled={saving} onClick={reset}>重新读取</button>
        {!demo && <button className="btn btn-primary" disabled={!preview || saving} onClick={() => void save()}>
          {saving ? '保存中…' : '保存本号培养计划'}</button>}
      </div>
    </div>
    {base.skland && <p className="note-line">森空岛 · {new Date(base.skland.at*1000).toLocaleString()} · 匹配 {base.skland.count} 名，仅补充缺失记录</p>}
    <div className="module-sources">
      <div><strong>干员</strong><ExportSource data={base.sources.box} demo={demo} /></div>
      <div><strong>仓库</strong><ExportSource data={base.sources.depot} demo={demo} /></div>
      <div role="status"><strong>{demo ? '演示试算' : draft ? '草稿未保存' : '本号计划'}</strong>
        <p className="muted-small">{draft ? '切换页面前请保存' : base.saved_at ? formatTime(base.saved_at) : '尚未保存'}</p></div>
    </div>
    <fieldset className="module-fields" disabled={saving}>
      <div className="panel training-controls">
        <label>搜索干员<input className="input" type="search" placeholder="干员名称" value={search}
          onChange={e => { setSearch(e.target.value); select('') }} /></label>
        <label>可添加 · {options.length}<select className="input" value={picked?.[0] ?? ''} onChange={e => select(e.target.value)}>
          {!picked && <option value="">暂无匹配</option>}
          {options.map(([key, op]) => <option value={key} key={key}>{op.name} · E{op.elite} L{op.level}</option>)}
        </select></label>
        <button className="btn" disabled={!picked || plan.targets.length >= 40} onClick={add}>＋ 添加干员</button>
        <label>保留龙门币<input className="input" type="number" min="0" max="1000000000" value={plan.reserve}
          onChange={e => change({ reserve: +e.target.value })} /></label>
        <label>保留经验<input className="input" type="number" min="0" max="1000000000" value={plan.exp_reserve}
          onChange={e => change({ exp_reserve: +e.target.value })} /></label>
      </div>
      <div className="toolbar training-switch">
        <label><input type="checkbox" checked={plan.craft} onChange={e => change({ craft: e.target.checked })} /> 展开已知缺口的合成配方</label>
        <label><input type="checkbox" checked={plan.estimate_unknown}
          onChange={e => change({ estimate_unknown: e.target.checked })} /> 未知技能按 1 级、未知专精按 0 估算</label>
      </div>
      <DeadlineHint />
      <p className="muted-small">精二且技能七级时可设置专精。经验按整级计算，未扣当前等级内进度。缺少任一类作战记录时总经验待核实。保存后可到「培养总预算」与模组一起核算。</p>
      {error && <p className="alert" role="alert">{error}</p>}
      {!plan.targets.length && <p className="module-empty">添加已持有的干员即可试算。请使用含编号、精英阶段和等级的国服 MAA 导出。</p>}
      <div className="module-grid">
        <div className="module-steps">{plan.targets.map((goal, i) => {
          const op = base.options[goal.operator]
          const row = rows?.get(goal.operator)
          const patch = (values: Partial<Goal>) => targets(plan.targets.map(t => t === goal ? { ...t, ...values } : t))
          return <article className="panel module-step" key={goal.operator}>
            <div className="module-toolbar"><strong>{op.name} · {op.rarity} 星</strong>
              <div className="actions">
                <button className="btn btn-sm" disabled={plan.targets[i-1]?.priority !== goal.priority} onClick={() => move(i,-1)}>上移</button>
                <button className="btn btn-sm" disabled={plan.targets[i+1]?.priority !== goal.priority} onClick={() => move(i,1)}>下移</button>
                <button className="btn btn-sm" onClick={() => targets(plan.targets.filter(t => t !== goal))}>移除</button>
              </div>
            </div>
            {op.owned ? <>
              {op.trust != null && <span className="tag">信赖 {op.trust}%</span>}
              <span className="muted-small">当前 E{op.elite} L{op.level} · 技能 {op.skill ?? '待核实'} · 专精 {op.mastery.slice(0, op.limits.length).map(n => n ?? '?').join(' / ') || '—'}</span>
              <TargetFields op={op} goal={goal} patch={patch} />
            </> : <span className="text-warn">导出暂缺，已保留目标。</span>}
            <DeadlineField name={op.name} value={goal.deadline} disabled={!op.owned} onChange={deadline => patch({ deadline })} />
            {row && op.owned && <>
              {!!row.uncertain.length && <p className="text-warn">{row.uncertain.join('、')}待核实，{plan.estimate_unknown ? '已按最低等级估算' : '未计入相关费用'}。</p>}
              {row.steps.length > 0 ? <Materials step={row.steps[0]} /> : !row.uncertain.length && <span className="module-ok">已达到当前目标</span>}
              {row.steps.length > 1 && <details><summary>后续 {row.steps.length - 1} 步</summary>
                {row.steps.slice(1).map(s => <Materials key={s.label} step={s} />)}</details>}
            </>}
          </article>
        })}</div>
        {result && !!plan.targets.length && (result.totals.length > 0
          ? <Totals rows={result.totals} /> : <p>暂无可计算的材料。</p>)}
        {draft && !preview && !error && <p role="status">正在试算…</p>}
      </div>
    </fieldset>
  </div>
}
