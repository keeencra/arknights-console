import type { DailyPolicy } from '../types'
import { redCosts } from './growthPolicy'

type EventRoute = DailyPolicy['growth_event_stages'][number]
const blank = (): EventRoute => ({ stage: '', cost: NaN, gain: NaN })
const value = (n: number) => Number.isFinite(n) ? n : ''

export default function CurrencyRoutes({ p, kind, disabled, update }: {
  p: DailyPolicy
  kind: 'red' | 'event'
  disabled: boolean
  update: (patch: Partial<DailyPolicy>) => void
}) {
  const red = kind === 'red'
  const currency = red ? '红票' : '活动币'
  const redList = p.growth_red_stages ?? []
  const eventList = p.growth_event_stages ?? []
  const runsKey = red ? 'growth_red_runs' : 'growth_event_runs'
  const runs = p[runsKey] ?? 0
  const active = runs !== 0 || !!(red ? redList : eventList).length
  const toggle = (on: boolean) => update(red
    ? { growth_red_runs: on ? 1 : 0, growth_red_stages: [] }
    : { growth_event_runs: on ? 1 : 0, growth_event_stages: on ? [blank()] : [] })
  const edit = (i: number, patch: Partial<EventRoute>) =>
    update({ growth_event_stages: eventList.map((row, j) => i === j ? { ...row, ...patch } : row) })
  return <section className="currency-routes">
    <label className="check-row">
      <input type="checkbox" checked={active} disabled={disabled} onChange={e => toggle(e.target.checked)} />
      {currency}不足时自动选关刷取
    </label>
    {active && <>
      <div className="form-grid">
        <label className="field">
          <span className="label">{currency}每日刷取上限（场）</span>
          <input className="input" type="number" min={1} max={50} disabled={disabled}
            value={value(runs)} onChange={e => update({ [runsKey]: e.target.valueAsNumber })} />
        </label>
        <p className="muted-small">
          沿用「理智与作战」的设置，每场最多 {value(p.sanity_cost_limit) || '—'} 理智，保留 {value(p.sanity_reserve)} 理智。
        </p>
      </div>
      {red ? <>
        <strong>粉碎防御 · 选择已开通代理的关卡</strong>
        <p className="muted-small">AP 关沿用资源补缺的开放日历，未开放时先处理其他缺口。</p>
        <div className="form-checks">{Object.entries(redCosts).map(([stage, cost]) => {
          const checked = redList.includes(stage)
          return <label className="check-row" key={stage}>
            <input type="checkbox" checked={checked} disabled={disabled}
              onChange={() => update({ growth_red_stages: checked
                ? redList.filter(s => s !== stage) : [...redList, stage] })} />
            {stage} · {cost} 理智
          </label>
        })}</div>
      </> : <>
        <p className="muted-small">仅填写本期活动中已能代理、会掉落该活动币的普通关卡。预估数量只用于选关，结算后按商店余额核对。</p>
        {eventList.map((row, i) => <div key={i} className="currency-route" role="group" aria-label={'活动关 ' + (i + 1)}>
          <label className="field">
            <span className="label">活动关 {i + 1} · 编号</span>
            <input className="input" maxLength={12} placeholder="例如 AB-1" disabled={disabled}
              value={row.stage} onChange={e => edit(i, { stage: e.target.value.trim().toUpperCase() })} />
          </label>
          <label className="field">
            <span className="label">单场理智</span>
            <input className="input" type="number" min={1} max={p.sanity_cost_limit} disabled={disabled}
              value={value(row.cost)} onChange={e => edit(i, { cost: e.target.valueAsNumber })} />
          </label>
          <label className="field">
            <span className="label">预计活动币 / 场</span>
            <input className="input" type="number" min={1} max={9999} disabled={disabled}
              value={value(row.gain)} onChange={e => edit(i, { gain: e.target.valueAsNumber })} />
          </label>
          <button type="button" className="btn" disabled={disabled} aria-label={'移除活动关 ' + (i + 1)}
            onClick={() => update({ growth_event_stages: eventList.filter((_, j) => i !== j) })}>移除</button>
        </div>)}
        <button type="button" className="btn" disabled={disabled || eventList.length >= 12}
          onClick={() => update({ growth_event_stages: [...eventList, blank()] })}>添加活动关 · {eventList.length}/12</button>
      </>}
    </>}
  </section>
}
