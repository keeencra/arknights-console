import { useEffect, useState } from 'react'
import type { AccountOverview, ExportInfo, OverviewResponse, SixStar } from '../types'
import { ExportSource, formatTime } from './DataSource'
import { stepLabel } from './useAutopilot'
import GameProgress, { type ObservationMap } from './GameProgress'
import ModulePanel from './ModulePanel'
import TrainingPanel from './TrainingPanel'

type Stock = Record<string, number>
type Receipt = {
  step: string; target: string; event: string; created_at: string; resolved_at: string | null
  outcome: string; facts: { cost?: number; currency?: string; before?: number; cards?: number }
  evidence: { after?: number; stars?: number; strip?: number; device?: number }
}
interface Briefing {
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
const currencies: Record<string, string> = { green: '绿票', yellow: '黄票', event: '活动币' }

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
            <td>{f.cost != null ? <>拟扣 {f.cost} {currencies[f.currency ?? '']} · {f.before ?? '—'} → {e.after ?? '待核实'}</>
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

function Daily({ log }: { log: Briefing['log'] }) {
  const [stage, setStage] = useState('')
  const batches = log.battles.filter(b => !stage || stage === b.stage)
  const sanity = batches.reduce((n, b) => n + b.sanity, 0)
  const runs = batches.reduce((n, b) => n + b.runs, 0)
  const drops = new Map<string, number>()
  for (const b of batches) for (const [item, count] of Object.entries(b.drops)) drops.set(item, (drops.get(item) ?? 0) + count)
  return <>
    <h2>日常事务</h2>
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
      {tab === 3 ? <TrainingPanel key={account.id} account={account} demo={demo} />
        : tab === 4 ? <ModulePanel key={account.id} account={account} demo={demo} initialSearch={moduleSearch} />
        : error ? <p role="alert">未能读取当前账号档案，请刷新核对账号。</p> : !data ? '正在读取本地档案…'
        : tab === 0 ? <Daily log={data.log} /> : tab === 1 ? <Review data={data} onReview={onReview} />
        : tab === 2 ? <Roster data={data} account={account} demo={demo}
            onModules={search => { setModuleSearch(search); setTab(4) }} />
        : tab === 5 ? <History data={data} demo={demo} /> : tab === 6 ? <Comparison data={data} overview={overview} />
        : <GameProgress key={data.account_id} id={data.account_id} event={data.event} rows={data.observations}
            demo={demo} bound={data.bound} onReview={() => setTab(1)} />}
    </section>
  </main>
}
