import { useEffect, useRef, useState } from 'react'
import type { AccountOverview, OverviewResponse } from '../types'
import { ObservationTable } from './GameProgress'
import { useBriefing } from './BriefingPanel'
import { formatTime } from './DataSource'

export const tabs = {
  board: '首页', review: '策略复核', dailyDesk: '日常记录', riicDesk: '排班与设施',
  sklandDesk: '森空岛', growthDesk: '干员档案', modeDesk: '凭证商店', collectionDesk: '长期玩法',
  analytics: '数据分析', trends: '历史趋势', compare: '多号对比', recovery: '备份与恢复',
  overview: '仓库与运行', routine: '剿灭与保全', briefing: '主线进度', autopilot: '演练与台账',
  event: '限时活动', notebook: '目标手记', prts: '作业匹配', help: '数据与隐私',
  onboarding: '账号接入', tutorials: '教程', closureGuide: '可露希尔', sklandGuide: '扫码帮助',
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

export const districts = [
  { id: 'combat', name: '作战', en: 'OPERATIONS', items: ['prts', 'briefing', 'routine', 'event', 'collectionDesk'] },
  { id: 'roster', name: '干员', en: 'OPERATORS', items: ['growthDesk', 'training', 'modules', 'growthBudget'] },
  { id: 'base', name: '基建', en: 'INFRASTRUCTURE', items: ['riicDesk', 'closureGuide'] },
  { id: 'shop', name: '采购', en: 'STORE', items: ['modeDesk', 'trends'] },
  { id: 'tasks', name: '任务', en: 'MISSIONS', items: ['dailyDesk', 'notebook', 'autopilot', 'review'] },
  { id: 'archive', name: '档案', en: 'ARCHIVES', items: ['overview', 'compare', 'analytics', 'recovery'] },
  { id: 'support', name: '接入与帮助', en: 'SUPPORT', items: ['onboarding', 'sklandDesk', 'sklandGuide', 'tutorials', 'help'] },
] as const satisfies ReadonlyArray<{ id: string; name: string; en: string; items: readonly Tab[] }>

type District = typeof districts[number]
export type SymbolName = District['id'] | 'home' | 'search' | 'refresh' | 'settings' | 'stop' | 'arrow' | 'expand'

const drawings: Record<SymbolName, string> = {
  combat: 'M3 3l4 1 12 13-2 2L4 7zM15 20l5-5m-1 4 2 2M13 8l4-4 4-1-1 4-4.4 4.3M4 15l5 5m-4-1-2 2m2-4 4.5-4.5M7 19l4.6-4.5',
  roster: 'M12 3a4 4 0 1 0 0 8 4 4 0 0 0 0-8ZM4.4 21v-2a7.6 6 0 0 1 15.2 0v2H4.4ZM2 12l3 1m17-1-3 1M3 6v3m18-3v3',
  base: 'm2 16 10-5 10 5-10 5-10-5Zm2-1V9l8-4 8 4v6M8 12V8m8 4V8M12 3v7m0 6v5M6 18v2m12-2v2',
  shop: 'M4 4h16l2 6a3.4 3.4 0 0 1-5 2 3 3 0 0 1-5 0 3 3 0 0 1-5 0 3.4 3.4 0 0 1-5-2zM4 14v6h16v-6M9 4 8 9m7-5 1 5m-6 11v-4h4v4',
  tasks: 'M8 5H4v16h16V5h-4m-8-2h8v4H8zm0 11 2.5 2.5 5.5-6',
  archive: 'M3 5h7l2 2h9v13H3zM3 10h18M9 14h6',
  support: 'M12 21a9 9 0 1 1 0-18 9 9 0 1 1 0 18Zm-3-12a3 3 0 1 1 4.4 2.7c-1 .5-1.4 1.1-1.4 2.3m0 3h.01',
  home: 'M3 11 12 3l9 8M5 10v11h5v-7h4v7h5V10',
  search: 'M10 17a7 7 0 1 1 0-14 7 7 0 1 1 0 14zm5-2 6 6',
  refresh: 'M19 4v5h-5M5 20v-5h5M4 10a8 8 0 0 1 14.5-2M20 14a8 8 0 0 1-14.5 2',
  settings: 'M4 6h5m4 0h7M4 12h10m4 0h2M4 18h3m4 0h9M9 4h4v4H9zm5 6h4v4h-4zm-7 6h4v4H7z',
  stop: 'M8 3h8l5 5v8l-5 5H8l-5-5V8zM9 9h6v6H9z',
  arrow: 'M4 12h16m-6-6 6 6-6 6',
  expand: 'm5 9 7 7 7-7',
}

export function Glyph({ name }: { name: SymbolName }) {
  return <svg className="game-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65"
    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={drawings[name]} /></svg>
}

export function districtFor(tab: Tab): District | undefined {
  return districts.find(d => (d.items as readonly Tab[]).includes(tab))
}

function Jump({ to, open, children, current, className }: {
  to: Tab; open: Open; children: React.ReactNode; current?: boolean; className?: string
}) {
  return <a href={path(to)} className={className} aria-current={current ? 'page' : undefined} onClick={e => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || e.button !== 0) return
    e.preventDefault()
    open(to)
  }}>{children}</a>
}

export function Navigation({ tab, open }: { tab: Tab; open: Open }) {
  const current = districtFor(tab)
  if (!current) return null
  return <nav className="game-rail" aria-label="主要功能">
    <Jump to="board" open={open}><Glyph name="home" />首页</Jump>
    {districts.map(section =>
      <Jump key={section.id} open={open} to={section.items[0]} current={current.id === section.id}>
        <Glyph name={section.id} />
        {section.id === 'support'
          ? <span aria-label={section.name}><span className="rail-prefix">接入与</span>帮助</span>
          : section.name}
      </Jump>)}
  </nav>
}

export function SectionLinks({ tab, open }: { tab: Tab; open: Open }) {
  const current = districtFor(tab)
  if (!current) return null
  return <div className="section-row">
    <div><h2>{current.name}</h2><small>{current.en}</small></div>
    <nav aria-label={current.name + '菜单'}>
      {current.items.map(t => <Jump key={t} to={t} open={open} current={t === tab}>{tabs[t]}</Jump>)}
    </nav>
  </div>
}

const keywords: Partial<Record<Tab, string>> = {
  board: '首页 主页 指挥台 账号交接', prts: '抄作业 自动战斗 maa 关卡 练度 阵容',
  briefing: '主题曲 主线 首通 游戏进度 推图 养成', growthDesk: '图鉴 练度 技能 精英化 养成 收益',
  training: '升级 精英化 专精 材料', growthBudget: '材料 理智 备料 缺口 刷取',
  dailyDesk: '签到 邮件 好友 公招 公开招募 线索 信用 日常事务',
  routine: '剿灭 周常 保全派驻 资源 抽卡 规划', event: '活动关卡 商店 活动代币 兑换',
  modeDesk: '黄票 绿票 凭证 商店 兑换 采购中心 红票', riicDesk: '换班 宿舍 生产 排班 可露希尔 经营',
  recovery: '快照 恢复 备份 迁移', notebook: '提醒 目标 备忘',
  collectionDesk: '集成战略 肉鸽 生息演算 蚀刻章 寻访', overview: '仓库 库存 MAA 导出 材料 票据 档案',
  autopilot: '托管 台账 急停 解除 轮换', review: '异常 回执 复核', trends: '历史 库存 趋势',
  onboarding: '模拟器 导入 同步 添加 账号 设备 绑定', sklandDesk: '扫码 同步 理智',
  compare: '双号 多号 比较', analytics: '历史 作战收益 掉落', tutorials: '上手 指南 帮助',
}

export function Finder({ open }: { open: Open }) {
  const ref = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const [text, setText] = useState('')
  const [active, setActive] = useState(0)
  const show = () => {
    const d = ref.current
    if (!d || d.open || document.querySelector('dialog[open], [aria-modal="true"]')) return
    setText('')
    setActive(0)
    d.showModal()
    input.current?.focus()
  }
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k' && !e.altKey) {
        e.preventDefault()
        show()
      }
    }
    document.addEventListener('keydown', key)
    return () => document.removeEventListener('keydown', key)
  }, [])
  const terms = text.toLowerCase().trim().split(/\s+/)
  const options = (Object.keys(tabs) as Tab[]).filter(tab => {
    const d = districtFor(tab)
    const value = [tabs[tab], keywords[tab], d?.name, d?.en].join(' ').toLowerCase()
    return terms.every(t => value.includes(t))
  })
  const go = (tab: Tab) => {
    ref.current?.close()
    open(tab)
  }
  useEffect(() => {
    if (ref.current?.open) ref.current.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' })
  }, [active, text])
  return <>
    <button type="button" className="command-search" onClick={show} aria-label="查找功能">
      <Glyph name="search" /><span>查找功能</span><kbd>Ctrl K</kbd>
    </button>
    <dialog ref={ref} className="finder" aria-label="查找功能" onClick={e => {
      if (e.target === ref.current) ref.current.close()
    }}>
      <div>
        <div className="finder-input"><Glyph name="search" />
          <input ref={input} aria-label="输入功能名" autoComplete="off" placeholder="搜索关卡、排班、培养、仓库…"
            role="combobox" aria-expanded="true" aria-controls="function-list" aria-autocomplete="list"
            aria-activedescendant={options[active] ? 'option-' + options[active] : undefined}
            value={text} onChange={e => { setText(e.target.value); setActive(0) }}
            onKeyDown={e => {
              if (!options.length || e.nativeEvent.isComposing) return
              if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                e.preventDefault()
                setActive((active + (e.key === 'ArrowDown' ? 1 : -1) + options.length) % options.length)
              } else if (e.key === 'Enter') go(options[active])
            }} />
          <button type="button" onClick={() => ref.current?.close()} aria-label="关闭搜索">Esc</button>
        </div>
        <div id="function-list" role="listbox" aria-label="功能列表">{options.map((tab, i) =>
          <button key={tab} id={'option-' + tab} role="option" tabIndex={-1}
            aria-selected={active === i} onClick={() => go(tab)}>
            <Glyph name={districtFor(tab)?.id ?? 'home'} /><span>{tabs[tab]}</span>
            <small>{districtFor(tab)?.name ?? '首页'}</small><Glyph name="arrow" />
          </button>)}
        </div>
        {!options.length && <p role="status">没有匹配的功能。试试“排班”或“仓库”。</p>}
      </div>
    </dialog>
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
      {!order.length && <p>暂无可统计的战斗。请先在设置中配置本号 MAA 目录，再到「档案 → 仓库与运行」核对。</p>}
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
