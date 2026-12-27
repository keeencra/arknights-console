import type { DailyPolicy, MaterialReport } from '../types'
import { formatTime } from './DataSource'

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
  return <>
    <label className="field"><span className="label">候选关卡 · 可选</span>
      <input className="input" disabled={disabled} placeholder="例如 1-7、S3-1" defaultValue={p.material_stages.join('、')}
        onChange={e => change({ ...p, material_stages: [...new Set(e.target.value.toUpperCase().split(/[,，、\s]+/).filter(Boolean))] })} />
    </label>
    <p className="muted-small">留空时从本号 MAA 掉落表筛选普通主题曲关卡。优先补最大缺口，再按能补的材料种数、单场理智和清单顺序选关。请只使用已解锁代理的关卡。</p>
  </>
}

export function MaterialGaps({ report }: { report: MaterialReport }) {
  const plan = report.training
  const amounts = (items: Record<string, number>) =>
    Object.entries(items).map(([name, n]) => name + ' × ' + n.toLocaleString()).join('、')
  return <section className="material-report">
    <div className="card-head">
      <strong>{plan ? '培养用料与合成' : '材料缺口'}</strong>
      <span className="muted-small">{report.source}{report.at && ' · ' + formatTime(report.at)}
        {report.at && !report.current_day && ' · 非本游戏日有效读数'}</span>
    </div>
    {plan && <>
      <p className="muted-small">练度同步 {formatTime(plan.synced_at)} · 按优先级分配库存</p>
      <details className="supply-orders">
        <summary>{Array.from(new Set(plan.orders.map(r => r.operator))).join('、')} · {plan.orders.length} 步培养用料</summary>
        {plan.orders.map((r, i) => <div key={i}>
          <strong>P{r.priority} · {r.operator} · {r.step}</strong><p>{amounts(r.costs)}</p>
        </div>)}
      </details>
    </>}
    <div className="gap-grid">
      {report.rows.map(r => <div key={r.name}>
        <span>{r.name}</span>
        <strong>{r.stock ?? '—'} / {r.target}</strong>
        <span className={r.gap === 0 ? 'text-safe' : 'text-warn'}>{r.gap == null ? '待核实' : r.gap === 0 ? '已达标' : '缺 ' + r.gap}</span>
      </div>)}
    </div>
    <p>{report.choice && <b>建议 {report.choice.stage} · </b>}{report.reason}</p>
    {plan && <div className="supply-budget">
      <strong>龙门币预算</strong>
      <p>培养 {plan.lmd.toLocaleString()} · 保留 {plan.reserve.toLocaleString()} · 预计加工 {plan.fees.toLocaleString()}</p>
      {report.next_craft && <p><b>可合成 {report.next_craft.name} × 1</b> · 需核对加工费 {report.next_craft.cost} 龙门币</p>}
      {!!plan.jobs.length && <details><summary>合成顺序 · {plan.jobs.length} 种</summary>
        {plan.jobs.map(job => <p key={job.name}>{job.name} × {job.count} · 每件需 {amounts(job.parts)}、龙门币 × {job.cost}</p>)}
      </details>}
    </div>}
    <details>
      <summary>候选关卡 · {report.choices.length} 关</summary>
      {report.choices.map(c => <p key={c.stage}>{c.stage} · {c.cost} 理智 · {c.drops.join('、')}</p>)}
      {!report.choices.length && <p>请检查本号掉落表、候选清单和单场理智上限。</p>}
    </details>
    <p className="muted-small">库存仅供规划。按需刷取以当场仓库识别为准，普通掉落不保证每场获得。</p>
  </section>
}
