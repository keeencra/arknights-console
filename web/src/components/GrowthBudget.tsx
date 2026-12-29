import { Fragment, useEffect, useState } from 'react'
import type { AccountOverview, ExportInfo, GrowthDraft, GrowthIncome, GrowthSchedule, WorkshopPlan } from '../types'
import { ExportSource, formatTime } from './DataSource'
import Schedule from './GrowthSchedule'
import { beijingMinute } from './growthRefresh'
import { fmt, gapText, type Material } from './ModuleShared'
import type { Open } from './Terminal'
import './growth-budget.css'

const names = { training: '常规培养', modules: '模组培养' }
type Kind = keyof typeof names
type Total = Material & Record<Kind, number>
type Target = {
  kind: Kind; priority: number; name: string; label: string; warnings: string[]
  deadline?: string | null
  materials: Material[]; jobs: { name: string; count: number }[]
}
type Drop = { stage: string; count: number; runs: number; sanity: number; last_at: string }
export type Budget = {
  account_id: string
  schedule?: GrowthSchedule | null
  income?: GrowthIncome | null
  workshop?: WorkshopPlan | null
  plans: Record<Kind, { saved_at: string | null; count: number; reserve: number }>
  sources: { box: ExportInfo; depot: ExportInfo & { lmd_verified_at?: string } }
  skland: { at: number; count: number } | null
  reserve: number; exp_reserve: number; targets: Target[]; totals: Total[]
  drops: {
    source: 'demo' | 'maa_log' | 'missing' | 'error' | 'shared'
    updated_at: string | null; unmatched: number; items: Record<string, Drop[]>
  }
  checklist: string
}

const short = (m: Material) => (m.gap ?? 0) > 0
const shared = (m: Total) => m.training > 0 && m.modules > 0 && short(m)
const status = (m: Material) => m.gap == null ? 'unknown' : m.gap ? 'short' : 'covered'
const filters = {
  '全部': () => true, '有缺口': short, '共同缺口': shared, '库存待核实': (m: Total) => m.gap == null,
}

function Sources({ data, demo }: { data: Budget; demo: boolean }) {
  const { box, depot } = data.sources
  const stamp = depot.synced_at || depot.updated_at
  const age = stamp ? Date.now() - Date.parse(stamp) : NaN
  const stale = !demo && (!Number.isFinite(age) || age < 0 || age > 86400000)
  return <details className="budget-sources">
    <summary>{demo ? '样例计划与仓库' : <>
      {depot.present ? '仓库' + (depot.synced_at ? '同步 ' : '文件更新 ') + formatTime(stamp) : '仓库待导入'}
      {stale && <span className="text-warn"> · 时效待核实</span>}
      {box.source !== 'maa_export' && <span className="text-warn"> · 缺少干员明细</span>}
    </>} · 查看来源与保留额</summary>
    <div className="budget-evidence">
      <div><strong>干员</strong><ExportSource data={box} demo={demo} />
        {data.skland && <p>森空岛补充 {data.skland.count} 名 · {formatTime(new Date(data.skland.at * 1000).toISOString())}</p>}</div>
      <div><strong>仓库</strong><ExportSource data={depot} demo={demo} />
        {depot.lmd_verified_at && <p>龙门币首页核对 · {formatTime(depot.lmd_verified_at)}</p>}</div>
      {(['training', 'modules'] as const).map(kind => {
        const plan = data.plans[kind]
        return <div key={kind}><strong>{names[kind]} · {plan.count} 项</strong>
          <p>{demo ? '演示样例' : plan.saved_at ? '保存 ' + formatTime(plan.saved_at) : '尚未保存'}</p>
          <p>保留龙门币 {fmt(plan.reserve)}</p></div>
      })}
    </div>
    <p>龙门币按两个保留额的较高值扣一次。经验按整级估算，四类作战记录缺少任一项时，可用经验待核实。</p>
  </details>
}

function DropHistory({ item, drops }: { item: Total; drops: Budget['drops'] }) {
  if (!short(item)) return null
  if (drops.source === 'shared') return <p>多个账号共用 MAA 目录，无法确认掉落归属。</p>
  if (drops.source === 'missing') return <p>没有可用的 MAA 结算记录。</p>
  if (drops.source === 'error') return <p>掉落记录读取失败，库存试算仍可查看。</p>
  const records = drops.items[item.id]
  return <div className="budget-drops">
    <strong>近 7 个游戏日的掉落 · {drops.source === 'demo' ? '演示样例' : 'MAA 日志'}</strong>
    <p className="muted-small">更新 {formatTime(drops.updated_at)} · 未匹配 {drops.unmatched} 批。按最近掉落列出至多三关，场次含未掉落该材料的已解析批次。请另行核对关卡开放情况。</p>
    {records?.length ? records.map(r => <div key={r.stage}>
      <b>{r.stage}</b><span>获得 {fmt(r.count)} 个</span>
      <span>{fmt(r.runs)} 场 · {fmt(r.sanity)} 理智</span>
      <span>最近掉落 {formatTime(r.last_at)}</span>
    </div>) : <p>已解析的结算中未找到该材料。</p>}
  </div>
}

function Allocation({ item, targets }: { item: Total; targets: Target[] }) {
  return <div className="budget-flow">
    {targets.map((t, index) => {
      const m = t.materials.find(row => row.id === item.id)
      return m && <div key={index}>
        <span>P{t.priority} · {t.name} · {t.label}</span>
        <span>分配前可用 {m.available == null ? '—' : fmt(m.available)}　需要 {fmt(m.required)}</span>
        <strong className={status(m)}>{gapText(m)}</strong>
      </div>
    })}
  </div>
}

function Inventory({ data }: { data?: Budget }) {
  const [filter, select] = useState<keyof typeof filters>('全部')
  const [query, search] = useState('')
  const [active, expand] = useState('')
  // Keep the same material in view while comparing priorities or allocation order.
  if (!data?.totals.length) return null
  const rows = data.totals.filter(filters[filter]).filter(m =>
    (m.name + m.id).toLowerCase().includes(query.trim().toLowerCase()))
  const rank = (m: Total) => shared(m) ? 0 : short(m) ? 1 : m.gap == null ? 2 : 3
  rows.sort((a, b) => rank(a) - rank(b))
  return <section className="card">
    <div className="card-head">
      <div><h2>材料明细</h2>
        <p className="muted-small">共同缺口指两份计划都需要、合计超过可用量的资源。展开材料可查分配顺序和历史掉落。</p>
      </div>
      <input className="input" type="search" aria-label="搜索材料" placeholder="搜索材料或编号"
        value={query} onChange={e => search(e.target.value)} />
    </div>
    <div className="toolbar budget-filters">
      {(Object.keys(filters) as (keyof typeof filters)[]).map(key =>
        <button className="btn btn-sm" key={key} aria-pressed={filter === key}
          onClick={() => select(key)}>{key}　{data.totals.filter(filters[key]).length}</button>)}
    </div>
    {!rows.length ? <p role="status">当前条件下没有材料。<button className="btn btn-sm"
      onClick={() => { select('全部'); search('') }}>清除筛选</button></p> :
      <div className="budget-table"><table>
        <thead><tr><th>材料</th><th>常规</th><th>模组</th><th>合计需求</th><th>可用库存</th><th>缺口</th></tr></thead>
        <tbody>{rows.map(m => <Fragment key={m.id}>
          <tr>
            <td><button className="account-link" aria-expanded={active === m.id}
              onClick={() => expand(active === m.id ? '' : m.id)}>
              <span aria-hidden="true">{active === m.id ? '▾' : '▸'}</span> {m.name}</button>
              {shared(m) && <small>共同缺口</small>}
              {data.drops.items[m.id]?.length > 0 && <small className="budget-observed">有掉落记录</small>}</td>
            <td data-label="常规">{fmt(m.training)}</td><td data-label="模组">{fmt(m.modules)}</td>
            <td data-label="合计需求"><strong>{fmt(m.required)}</strong></td>
            <td data-label="可用库存">{m.available == null ? '—' : fmt(m.available)}</td>
            <td className={status(m)}>{m.gap == null ? '待核实' : gapText(m)}</td>
          </tr>
          {active === m.id && <tr className="budget-expanded"><td colSpan={6}>
            <Allocation item={m} targets={data.targets} />
            <DropHistory item={m} drops={data.drops} />
          </td></tr>}
        </Fragment>)}</tbody>
      </table></div>}
  </section>
}

function Targets({ targets }: { targets: Target[] }) {
  return <section className="card">
    <h2>按目标分配 · {targets.length} 项</h2>
    <p className="muted-small">先按 P1 至 P4 分配。同档先看截止时间，未设置的排在同档最后，再按同档偏好和保存顺序分配。解锁条件、信赖和任务进度请在原计划核对。</p>
    {targets.map((t, i) => {
      const gaps = t.materials.filter(short)
      const unknown = t.materials.filter(m => m.gap == null)
      return <article className="budget-target" key={i}>
        <div><span className="tag">P{t.priority} · {names[t.kind]}</span> <strong>{t.name}</strong> · {t.label}</div>
        {t.deadline && <p className="muted-small">目标截止 {beijingMinute(t.deadline)}（北京时间）</p>}
        {t.warnings.map(w => <p className="text-warn" key={w}>{w}</p>)}
        {!!gaps.length && <p className="short">缺口　{gaps.map(m => m.name + ' × ' + fmt(m.gap!)).join('、')}</p>}
        {!!unknown.length && <p className="unknown">库存待核实　{unknown.map(m => m.name).join('、')}</p>}
        {!!t.jobs.length && <p>计划合成　{t.jobs.map(j => j.name + ' × ' + fmt(j.count)).join('、')}</p>}
        {!gaps.length && !unknown.length && !t.warnings.length &&
          <p className="covered">{t.materials.length ? '已列材料够用' : '无需新增用料'}</p>}
      </article>
    })}
  </section>
}

function Summary({ data }: { data: Budget }) {
  const lmd = data.totals.find(m => m.id === '4001')
  const gaps = data.totals.filter(short).length
  const unknown = data.totals.filter(m => m.gap == null).length
  const warnings = data.targets.filter(t => t.warnings.length).length
  return <>
    <div className="budget-summary">
      <div>
        <span>龙门币需求</span>
        <strong>{lmd ? fmt(lmd.required) : warnings ? '待核实' : '0'}</strong>
        {lmd && <span className={status(lmd)}>{gapText(lmd)}</span>}
        {lmd && lmd.available != null && <div className="budget-track" aria-hidden="true">
          <i style={{ width: Math.min(1, lmd.available / lmd.required) * 100 + '%' }} />
        </div>}
      </div>
      <div><span>纳入目标</span><strong>{data.targets.length}</strong>
        常规 {data.targets.filter(t => t.kind === 'training').length} · 模组 {data.targets.filter(t => t.kind === 'modules').length}</div>
      <div><span>材料有缺口</span><strong>{gaps} 种</strong>
        其中共同缺口 {data.totals.filter(shared).length} 种</div>
      <div><span>库存待核实</span><strong>{unknown} 种</strong>缺项不按零计算</div>
    </div>
    <p className="muted-small">可用量已扣除保留额 · 龙门币 {fmt(data.reserve)}（两份计划取较高值） · 经验 {fmt(data.exp_reserve)}</p>
    {!!warnings && <p className="text-warn" role="status">{warnings} 项目标含估算或资料不全，合计仅供参考。请在「按目标分配」核对原因。</p>}
  </>
}

function downloadList(text: string) {
  const link = document.createElement('a')
  link.download = '培养备料清单.txt'
  link.href = URL.createObjectURL(new Blob(['\uFEFF', text], { type: 'text/plain;charset=utf-8' }))
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000)
}

export default function GrowthBudget({ account, demo, open, onConfigure }: {
  account: AccountOverview; demo: boolean; open: Open
  onConfigure?: (draft: GrowthDraft) => void
}) {
  const [priority, limit] = useState('4')
  const [first, prefer] = useState<Kind>('training')
  const [craft, toggle] = useState(false)
  const [reload, refresh] = useState(0)
  const [result, setResult] = useState<{
    account: AccountOverview; url: string; reload: number; data?: Budget; error?: string
  }>()
  const params = new URLSearchParams({ priority, first, craft: String(craft) })
  const url = '/api/accounts/' + encodeURIComponent(account.id) + '/growth-budget?' + params
  const current = result?.account === account && result.url === url && result.reload === reload
    ? result : undefined
  const data = current?.data
  const error = current?.error
  useEffect(() => {
    const ctrl = new AbortController()
    setResult(undefined)
    async function load() {
      const response = await fetch(url, { signal: ctrl.signal, cache: 'no-store' })
      const body = await response.json()
      if (!response.ok || body.account_id !== account.id) {
        throw new Error(typeof body.detail === 'string' ? body.detail : '预算与本号不匹配，请刷新数据。')
      }
      if (!ctrl.signal.aborted) setResult({ account, url, reload, data: body })
    }
    load().catch(e => {
      if (!ctrl.signal.aborted) setResult({
        account, url, reload, error: e instanceof TypeError || e instanceof SyntaxError
          ? '无法读取预算，请检查本地后台。' : e.message,
      })
    })
    return () => ctrl.abort()
  }, [account, url, reload])

  const hasPlans = data && (data.plans.training.count + data.plans.modules.count > 0)
  return <main className="stack growth-budget">
    <section className="card">
      <div className="card-head">
        <div><h2>合并试算</h2>
          <p className="muted-small">{demo ? '使用两份样例计划。' : '只读本号已保存的计划，不含草稿。'}不修改库存、计划或策略设置。</p>
        </div>
        <div className="actions">
          <button className="btn btn-sm" onClick={() => open('training')}>常规培养 ↗</button>
          <button className="btn btn-sm" onClick={() => open('modules')}>模组培养 ↗</button>
          <button className="btn btn-sm" onClick={() => refresh(n => n + 1)}>重新读取</button>
          <button className="btn btn-sm btn-primary" disabled={!data?.targets.length}
            title="导出当前优先级与合成方案的全部缺口和待核实项，不受材料筛选影响"
            onClick={() => data && downloadList(data.checklist)}>导出备料清单</button>
        </div>
      </div>
      <div className="toolbar budget-controls">
        <label>目标范围<select className="input" value={priority} onChange={e => limit(e.target.value)}>
          {[1, 2, 3, 4].map(n => <option key={n} value={n}>{n === 1 ? '仅 P1' : 'P1 至 P' + n}</option>)}
        </select></label>
        <label>同档同期限顺序<select className="input" value={first} onChange={e => prefer(e.target.value as Kind)}>
          <option value="training">常规先分配</option><option value="modules">模组先分配</option>
        </select></label>
        <label><input type="checkbox" checked={craft} onChange={e => toggle(e.target.checked)} />展开合成配方</label>
        {!demo && <button className="btn btn-sm" disabled={!onConfigure || !data?.targets.length}
          onClick={() => onConfigure?.({
            accountId: account.id, growth_priority: Number(priority), growth_first: first, growth_expand: craft,
          })}>带入日常备料设置</button>}
      </div>
      {!demo && <p className="muted-small">仅带入以上三项，草稿会清除备料、按总预算清理智、基建产出、培养与加工站排班（含芯片转换、技巧概要合成、九色鹿计数、跨班加工与自动垫刀）、培养用药与养成授权、专项设置、官网公告同步、手动时段及资源关候选。开启资源补缺后默认按国服周表选关，可按需重新勾选。跨天继续需在演练页单独确认。{' '}
        <button className="btn btn-sm" onClick={() => open('autopilot')}>任务 → 演练与台账 ↗</button>
      </p>}
      {craft && <p className="muted-small">两份计划都按剩余库存展开已知缺口，计入原料和加工费。库存未知时保留成品需求。</p>}
      {error ? <p role="alert" className="alert">{error}</p> : !data ? <p role="status">正在合并两份计划…</p> : <>
        {data.targets.length ? <Summary data={data} /> : hasPlans ?
          <p>当前优先级内没有目标。<button className="btn btn-sm" onClick={() => limit('4')}>查看全部优先级</button></p>
          : <p>本号还没有培养目标。先到「常规培养」或「模组培养」保存一份计划。</p>}
        <Sources data={data} demo={demo} />
        <Schedule plan={data.schedule} income={data.income} workshop={data.workshop} />
        {!data.schedule && !!data.targets.length &&
          <p className="muted-small">可在「常规培养」或「模组培养」中为目标设置截止时间，保存后查看按日计划。留空沿用原顺序。</p>}
      </>}
    </section>
    <Inventory data={data} />
    {data && data.targets.length > 0 && <Targets targets={data.targets} />}
  </main>
}
