import { useEffect, useRef, useState } from 'react'
import type { AccountOverview, OverviewResponse } from '../types'
import { ObservationTable } from './GameProgress'
import { useBriefing } from './BriefingPanel'
import { formatTime } from './DataSource'

export const tabs = {
  board: '战术总览', review: '策略复核', dailyDesk: '日常事务', riicDesk: '基建经营中心',
  sklandDesk: '森空岛', growthDesk: '养成与收益', modeDesk: '作战与商店', collectionDesk: '长期玩法与收藏',
  analytics: '数据分析', trends: '历史趋势', compare: '多号对比', recovery: '备份与恢复',
  overview: '运行与档案', routine: '活动与资源', briefing: '推图与养成', autopilot: '策略演练与台账',
  event: '限时活动', notebook: '目标手记', prts: 'PRTS 作业匹配', help: '数据与隐私',
  onboarding: '新手引导', tutorials: '教程中心', closureGuide: '可露希尔引导', sklandGuide: '森空岛引导',
  training: '常规培养', modules: '模组培养', growthBudget: '培养总预算',
}
export type Tab = keyof typeof tabs
export type Open = (tab: Tab) => void
export const sections: Partial<Record<Tab, number>> = {
  review: 1, dailyDesk: 0, growthDesk: 2, briefing: 7, trends: 5, compare: 6, training: 3, modules: 4,
}
const detail: Record<string, Tab> = { overview: 'overview', economy: 'routine', progress: 'briefing', ledger: 'autopilot' }
export function route(): Tab | undefined {
  const raw = location.hash.slice(1)
  if (Object.hasOwn(tabs, raw)) return raw as Tab
  if (location.pathname === '/details') {
    const name = new URLSearchParams(location.search).get('tab') || ''
    return Object.hasOwn(detail, name) ? detail[name] : 'overview'
  }
  if (location.pathname === '/terminal') return 'board'
}
export function path(key: Tab) {
  const name = Object.keys(detail).find(d => detail[d] === key)
  return name ? '/details?tab=' + name : '/#' + key
}

const menus: [string, Tab[]][] = [
  ['指挥台', ['board', 'review', 'dailyDesk', 'riicDesk', 'sklandDesk']],
  ['作战规划', ['growthDesk','training','modules','growthBudget','modeDesk','event','collectionDesk','notebook','prts']],
  ['数据中心', ['analytics','trends','compare','recovery']],
  ['详细档案', ['overview','routine','briefing','autopilot']],
  ['帮助与接入', ['tutorials','onboarding','closureGuide','sklandGuide','help']],
]
const paths = [
  'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  'M9 5H5v16h14V5h-4M9 3h6v4H9zM8 13l3 3 5-6',
  'M4 5h16v16H4zM8 3v5m8-5v5M4 10h16M8 14h3m2 3h3',
  'M12 2 2 8l10 6 10-6zM2 12l10 6 10-6M2 16l10 6 10-6',
  'M7 18a5 5 0 1 1 0-10 6 6 0 0 1 11 2 4 4 0 1 1 0 8z',
  'M4 19 18 5M6 5h12v12M4 13V5m7 14h7',
  'M3 21h18M6 17v-6m6 6V4m6 13V8',
  'M3 4h7l2 3h9v13H3zM8 13h8m-8 3h5',
  'M12 6C9 4 6 4 2 5v14q5-1.5 10 1 5-2.5 10-1V5q-6-1-10 1v14',
]
const icon:Partial<Record<Tab,string>>={
  training:'M2 18h20M4 14h16M6 10h12M8 6h8M12 2v20',
  modules:'M8 3v4m8-4v4M8 17v4m8-4v4M3 8h4m10 0h4M3 16h4m10 0h4M7 7h10v10H7z',
  growthBudget:'M5 3h14v18H5zM8 7h8M8 12h2m4 0h2M8 16h2m4 0h2',
  modeDesk:'M4 4l12 12M20 4 8 16M4 4l1 5M4 4l5 1M20 4l-1 5M20 4l-5 1M4 14l6 6m4 0 6-6M4 20l3-3m10 0 3 3',
  event:'M12 3l3 6 6 1-4.5 4.5 1 6-5.5-3-5.5 3 1-6L3 10l6-1z',
  collectionDesk:'M4 5h16v16H4zM3 5l2-3h14l2 3M9 10h6',
  notebook:'M5 3h14v18H5zM3 7h4M3 12h4M3 17h4M10 8h6m-6 4h5',
  prts:'M15 15l6 6M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0',
  trends:'M3 12h4l3-8 4 16 3-8h4',compare:'M3 5h7v14H3zM14 5h7v14h-7zM6 14v2M17 9v7',
  recovery:'M3 5h18v5H3zM5 10v10h14V10M10 14h4',
  overview:'M3 4h18v13H3zM9 21h6m-3-4v4M6 11h3l2-4 3 7 2-3h2',
  routine:'M4 8l8-5 8 5v9l-8 5-8-5zM4 8l8 5 8-5M12 13v9',
  briefing:'M4 6h16v15H4zM8 3v6m8-6v6M8 13h8m-8 4h6',
  autopilot:'M20 9a8 8 0 1 0-1 8m1-14v6h-6M10 9l5 3-5 3z',
  onboarding:'M5 21V4l7-2 7 3v10l-7-3-7 2',
  closureGuide:paths[3],sklandGuide:paths[4],help:'M9 9a3 3 0 1 1 4 3l-1 1v2m0 3h.1M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0',
}
export function Navigation({ tab, open, compact }: {tab: Tab; open: Open; compact: boolean}) {
  const ref = useRef<HTMLElement>(null)
  useEffect(() => {
    const current = ref.current?.querySelector<HTMLElement>('[aria-current]')
    const rail = ref.current
    if (!current || !rail) return
    if (current.offsetTop < rail.scrollTop || current.offsetTop + 56 > rail.scrollTop + rail.clientHeight)
      rail.scrollTop = Math.max(0, current.offsetTop - rail.clientHeight / 2)
    if (rail.scrollWidth > rail.clientWidth) rail.scrollLeft = current.getBoundingClientRect().left - rail.getBoundingClientRect().left + rail.scrollLeft - 40
  }, [tab, compact])
  return <nav className="t-nav" aria-label="工作区" ref={ref}>{menus.map(([label, items], group) =>
    <div key={label}><h3>{label}</h3>{items.map((k,i) =>
      <a key={k} href={path(k)} aria-current={tab === k ? 'page' : undefined} onClick={e => {
        if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return
        e.preventDefault(); open(k)
      }}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d={icon[k] ?? paths[group ? 4 + group : i]} /></svg>{tabs[k]}
      </a>
    )}</div>)}</nav>
}

export function Board({ account: a, overview, open, pending }: {
  account: AccountOverview; overview: OverviewResponse; open: Open; pending?: number
}) {
  const {data, error} = useBriefing(a.id, overview)
  const counts = a.box.rarities
  const total = counts.reduce((s,r) => s + r.count, 0)
  const last = a.depot.synced_at || a.depot.updated_at
  const stale = !last || Date.now() - Date.parse(last) > 86400000 || Date.parse(last) > Date.now()
  return <>
    <section className="card t-command">
      <div className="t-heading"><span>RHODES ISLAND　 /　 OPERATIONS</span>
        <span>{overview.mode === 'demo' ? '样例预览' : '本机生成 · ' + formatTime(overview.generated_at)}</span></div>
      <div className="t-top"><div><h2>{a.name}<small>{a.server}</small></h2>
        <p>{a.errors.length ? a.errors.join(' · ') : pending === undefined ? '托管状态待核实'
          : pending ? '有 ' + pending + ' 项托管记录需要核实' : !a.box.present || !a.depot.present ? '先导入干员与仓库，补齐规划依据'
          : stale && overview.mode !== 'demo' ? '仓库时效待核实，建议更新后再规划' : '干员与仓库已导入，可核对培养目标'}</p></div>
        <div className="toolbar"><button className="btn" onClick={() => open('tutorials')}>教程中心</button>
          <button className="btn btn-primary" onClick={() => open(pending ? 'review' : !a.box.present || !a.depot.present || stale ? 'onboarding' : 'training')}>
            {pending ? '复核记录' : !a.box.present || !a.depot.present || stale ? '导入与同步' : '规划培养'}　→</button></div>
      </div>
      <div className="t-metrics">
        <button onClick={() => open('growthDesk')}>干员档案<strong>{a.box.present ? a.box.total : '—'} <small>名</small></strong>
          <span className="t-spectrum">{counts.map(r => <i key={r.rarity} title={r.rarity + ' 星 · ' + r.count} style={{width: 100*r.count/total+'%', opacity: .2 + r.rarity*.13}} />)}</span>
          {total ? counts.slice(0,3).map(r => r.rarity + '★ ' + r.count).join('　') : '星级明细待同步'}</button>
        <button onClick={() => open('trends')}>仓库种类<strong>{a.depot.present ? a.depot.kinds : '—'} <small>种</small></strong>
          {a.depot.synced_at ? '同步 ' : '文件 '}{last ? formatTime(last) : '待导入'}</button>
        <button onClick={() => open('dailyDesk')}>今日日常记录<strong>{data ? data.log.daily.filter(d => d.today).length : '—'} <small>条</small></strong>
          {error ? '日志读取失败' : '查看日常与收益　↗'}</button>
        <button onClick={() => open('review')}>待核实操作<strong>{pending ?? '—'} <small>项</small></strong>查看策略复核　↗</button>
      </div>
    </section>
    <section className="card"><div className="card-head"><h2>资源概览</h2>
      <button className="btn btn-sm" onClick={() => open('modeDesk')}>兑换设置与作战　→</button></div>
      <div className="t-stock">{a.depot.currency.map(c => <div key={c.id}><span>{c.name}{c.id === '4001' && a.depot.lmd_verified_at && ' · 首页核对'}</span><b>{c.count.toLocaleString()}</b></div>)}
        {!a.depot.currency.length && <span>暂无可核实的核心资源。请在新手引导中导入完整仓库。</span>}</div>
    </section>
  </>
}

export function Analytics({account,overview}: {account: AccountOverview; overview: OverviewResponse}) {
  const { data, error } = useBriefing(account.id, overview)
  const [days, range] = useState('7')
  const [query, search] = useState('')
  const [stage, select] = useState('')
  if (!data) return <section className="card">{error ? '档案读取失败，请刷新。' : '正在读取本地档案…'}</section>
  const logs = data.log.battles
  const time = (s:string) => Date.parse(s.replace(' ', 'T'))
  const day = (s:string) => Math.floor((time(s)+4*3600000)/86400000)
  const end = day(data.generated_at)
  const recent = (s:string,d:number) => day(s) <= end && day(s)>end-d
  const period = logs.filter(b => !+days || recent(b.at,+days))
  const groups = new Map<string, {runs:number; sanity:number}>()
  for (const b of period) {
    const g = groups.get(b.stage) ?? {runs:0, sanity:0}
    groups.set(b.stage,{runs:g.runs + b.runs, sanity:g.sanity + b.sanity})
  }
  const order = [...groups].sort((a,b) => b[1].sanity - a[1].sanity)
  const max = Math.max(1,period.reduce((s,r)=>s+r.sanity,0))
  const rows = period.filter(b => !stage || b.stage === stage)
  const drops = new Map<string,number>()
  for (const b of rows) for (const [k,v] of Object.entries(b.drops)) drops.set(k,(drops.get(k) ?? 0) + v)
  const matches = [...drops].filter(([name]) => name.includes(query.trim())).sort((a,b) => b[1] - a[1])
  const cost = rows.reduce((n,r)=>n+r.sanity,0)
  const runs = rows.reduce((n,r) => n+r.runs,0)
  return <main className="stack">
    <section className="card"><div className="card-head"><h2>理智去向与掉落</h2>
      <div className="toolbar">{['1','3','7','0'].map(d => <button className={d === days ? 'btn btn-primary' : 'btn'} key={d}
        onClick={() => {range(d);select('')}}>{+d ? '近 ' + d + ' 天' : '全部记录'}</button>)}</div></div>
      <p className="muted-small">北京时间 04:00 换日 · 档案生成 {formatTime(data.generated_at)} · 完整日志窗口未匹配 {data.log.unmatched} 条。点击关卡筛选掉落，仓库净变动请看历史趋势。</p>
      <div className="t-stock">{[['记录作战',period.length?period.reduce((n,r)=>n+r.runs,0):'—'],['标示理智',period.length?max:'—'],['关卡种类',groups.size],['结算批次',period.length]].map(([k,v])=><div key={k}>{k}<b>{v}</b></div>)}</div>
      <div className="t-bars">{order.map(([key,g]) => <button key={key} aria-pressed={key===stage} onClick={() => select(stage === key ? '' : key)}>
        <b>{key}</b><span><i style={{width:g.sanity/max*100+'%'}} /></span><small>{g.runs} 次 · {g.sanity} 理智 · {(100*g.sanity/max).toFixed(1)}%</small>
      </button>)}</div>
      {!order.length && <p>暂无可统计的战斗。请先在设置中配置本号 MAA 目录，核对运行与档案。</p>}
    </section>
    <section className="card"><div className="card-head"><h2>{stage || '所有关卡'} · {runs} 次 · {cost} 理智</h2>
      <input className="input" aria-label="筛选掉落" placeholder="筛选掉落" value={query} onChange={e => search(e.target.value)} /></div>
      <div className="t-stock">{matches.map(([name,count]) => <div key={name}>{name}<b>× {count}</b>{runs ? (count/runs).toFixed(2)+' / 次' : '—'}{stage && count>0 && <p>{(cost/count).toFixed(2)} 理智 / 件</p>}</div>)}
        {!matches.length && '没有匹配的掉落记录'}</div>
      <details><summary>逐条核对 · {rows.length} 条</summary>{rows.map((b,i) => <p key={i}>{b.at}　{b.stage}　{b.runs} 次　{b.sanity} 理智　{Object.entries(b.drops).map(([n,v])=>n+' ×'+v).join('、')}</p>)}</details>
    </section>
    <section className="card"><h2>周报与月报 · 托管回执</h2>
      <p className="muted-small">仅统计当前账号最近 50 笔提交，按创建时间归属。人工核对与自动核验分开统计。</p>
      {data.review ? [7,30].map(n=>{
        const list=data.review!.receipts.filter(r=>recent(r.created_at,n))
        return <div key={n} className="t-row"><b>近 {n} 个游戏日 · {list.length} 笔</b>
          <span>已核验 {list.filter(r=>r.outcome==='verified').length}</span>
          <span>人工核对 {list.filter(r=>r.outcome.startsWith('manual_')).length}　待核实 {list.filter(r=>r.outcome==='pending').length}</span></div>
      }) : '回执不可用，暂不统计。'}
      <details><summary>游戏进度与观察时间</summary>
        {data.observations && Object.keys(data.observations).length ? <ObservationTable rows={data.observations}/> : '没有已核实的观察记录。'}</details>
    </section>
  </main>
}
