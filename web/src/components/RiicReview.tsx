import { useState } from 'react'
import type { ExportInfo, ScheduleTime } from '../types'
import { ExportSource } from './DataSource'
import './riic.css'
import { Duties } from './RiicTools'

type Room = {
  kind: string; name: string; product: string; operators: string[]; candidates: string[]
  percent: number | null
  slot?: string; level?: number; limit?: number
  percent_range?:number[]; effect?:string
}
type Skill = {
  id: string; name: string; room: string; elite: number; level: number
  status: string; fixed: number; products: string[]
}
type Review = {
  inclusive?: boolean
  shifts: { name: string; period: string[][]; minutes: number; count: number; rooms: Room[]; linkage: string[] }[]
  developing: boolean
  issues: string[]; notes: string[]; minutes: number; overlap: number
  daily: Record<string, number> | null; skills: Record<string, Skill[]>; partners: Record<string, string[]>
}
export interface RiicResult {
  account_id: string
  operator_pool_size: number
  source: ExportInfo
  recommended_tasks: ScheduleTime[]
  title?: string
  schedule?: { title: string; plans: unknown[] }
  adjustment?: {
    at:number; production_at:number; field?:boolean; active:number; excluded:string[]; protected:string[]; tired:string[]
    moods: Record<string, number|null>
    checks: {changes:{slot:string; before:string[]; after:string[]}[]; unknown:string[]
      resting:string[]; unplaced:string[]}[]
  }
  review: Review
}

const facilities: Record<string, string> = {
  control: '控制中枢', trading: '贸易站', manufacture: '制造站', power: '发电站',
  meeting: '会客室', hire: '办公室', dormitory: '宿舍', training: '训练室',
  processing: '加工站', workshop: '加工站', recycle: '回收站',
}
const products: Record<string, string> = {
  'Pure Gold': '赤金', 'Battle Record': '作战记录', LMD: '龙门币',
  F_EXP: '作战记录', F_GOLD: '赤金', F_DIAMOND: '源石',
  F_ASC: '芯片', F_BUILDING: '基建材料', F_EVOLVE: '精英材料', F_SKILL: '技巧概要',
  CASTER: '术师', MEDIC: '医疗', PIONEER: '先锋', SNIPER: '狙击',
  SPECIAL: '特种', SUPPORT: '辅助', TANK: '重装', WARRIOR: '近卫',
}
const number = (n: number) => n.toLocaleString('zh-CN', { maximumFractionDigits: 2 })

function download(schedule: NonNullable<RiicResult['schedule']>) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(schedule, null, 2)], { type: 'application/json' }))
  const a = document.createElement('a')
  a.href = url
  a.download = 'riic-plan.json'
  a.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function Forecast({ daily }: { daily: Review['daily'] }) {
  const [actual, update] = useState<Record<string, string>>({})
  const [external, setExternal] = useState<Record<string, string>>({})
  return <section className="panel">
    <h3>预计日产 <span className="tag">三级站 · 24 小时</span></h3>
    {daily ? <>
      <div className="riic-numbers">{Object.entries(daily).map(([name, amount]) =>
        <div key={name}><span className="muted-small">{name}</span><strong>{number(amount)}</strong></div>
      )}</div>
      <details><summary>对照实收量与可露希尔预估</summary>
        {Object.entries(daily).map(([name, amount]) => <label className="riic-row" key={name}>
          {name}<input className="input" type="number" min="0" placeholder="外站预计" value={external[name] ?? ''}
            onChange={e => setExternal({ ...external, [name]: e.target.value })} />
          {external[name] && +external[name] >= 0 ? '外站减本地 ' + number(+external[name] - amount) : '—'}
        </label>)}
        <p className="muted-small">请填同一整日的实际产量，差值为实收减预计。仅在本次预览中使用。</p>
        {Object.entries(daily).map(([name, amount]) => <label className="riic-row" key={name}>
          {name}<input className="input" type="number" min="0" placeholder="实收" value={actual[name] ?? ''}
            onChange={e => update({ ...actual, [name]: e.target.value })} />
          {actual[name] && +actual[name] >= 0 ? '较本地 ' + number(+actual[name] - amount) +
            (external[name] && +external[name] >= 0 ? ' · 较外站 ' + number(+actual[name] - +external[name]) : '') : '—'}
        </label>)}
      </details>
    </> : <p className="text-warn">排班待核实，暂不汇总日产。</p>}
    <p className="muted-small">按各班分钟加权，计入部分固定技能与中枢加成。未模拟心情、无人机、收取间隔、全部组合和赤金供给。请核对实际站级。</p>
  </section>
}

function Skills({ report }: { report: Review }) {
  const [filter, setFilter] = useState('')
  const [kind, setKind] = useState('')
  const [state, setState] = useState('生效')
  const [limit, setLimit] = useState(6)
  const query = filter.trim().toLowerCase()
  const rows = Object.entries(report.skills).flatMap(([name, entries]) => {
    const skills = entries.filter(s => (!state || s.status === state) && (!kind || s.room === kind)
      && (name + ' ' + s.name).toLowerCase().includes(query))
    return skills.length ? [{ name, skills }] : []
  })
  return <section className="panel">
    <h3>基建技能 <span className="tag">{rows.length} 名</span></h3>
    <div className="riic-search">
      <input className="input" type="search" placeholder="干员或技能" aria-label="搜索基建技能" value={filter}
        onChange={e => { setFilter(e.target.value); setLimit(6) }} />
      <select className="input" aria-label="设施筛选" value={kind} onChange={e => { setKind(e.target.value); setLimit(6) }}>
        <option value="">全部设施</option>
        {Object.entries(facilities).filter(([id]) => Object.values(report.skills).some(list => list.some(s => s.room === id)))
          .map(([id, title]) => <option key={id} value={id}>{title}</option>)}
      </select>
      <select className="input" aria-label="技能状态" value={state} onChange={e => { setState(e.target.value); setLimit(6) }}>
        <option value="">全部状态</option><option value="生效">已解锁</option>
        <option>未解锁</option><option>已替换</option>
      </select>
    </div>
    <p className="muted-small">按导出练度核对技能。搭档来自整份班表的同室安排。</p>
    {rows.slice(0, limit).map(({ name, skills }) => <div className="riic-skill" key={name}>
      <strong>{name}</strong>{report.partners[name]?.length > 0 &&
        <span className="muted-small"> · 同室 {report.partners[name].join('、')}</span>}
      {skills.map((s, i) => <div key={i} className="muted-small">
        {facilities[s.room] ?? s.room} · {s.name}
        {s.fixed > 0 && ' +' + s.fixed + '%'}
        {s.products.length > 0 && '（' + s.products.map(p => products[p] ?? p).join('、') + '）'}
        {' · '}精{s.elite} Lv.{s.level} · {s.status === '生效' ? '可用' : s.status}
      </div>)}
    </div>)}
    {!rows.length && <p>没有匹配的技能。</p>}
    {rows.length > limit && <button className="btn btn-sm" onClick={() => setLimit(limit + 10)}>查看更多</button>}
  </section>
}

export function RiicReview({ data }: { data: RiicResult }) {
  const { review, schedule, adjustment } = data
  const [selected, setIndex] = useState(adjustment?.active ?? 0)
  const index = selected < review.shifts.length ? selected : 0
  const shift = review.shifts[index], check = adjustment?.checks[index]
  return <div className="riic-review">
    <div className="card-head">
      <div><h3>{schedule?.title ?? data.title} · {data.operator_pool_size} 名干员</h3>
        <ExportSource data={data.source} demo={data.source.source === 'demo'} /></div>
      {schedule && !adjustment && !review.developing && !review.issues.length && !review.notes.length &&
        <button className="btn" onClick={() => download(schedule)}>下载排班 JSON</button>}
    </div>
    {adjustment && <div className="panel">
      <strong>无人机已关闭 · 宿舍固定名单</strong>
      <p className="muted-small">{adjustment.field?'实机进驻与心情':'森空岛产线最早更新'} {new Date(adjustment.production_at*1000).toLocaleString()} · 计算时为第 {adjustment.active+1} 班。按房间位置、站级和配方匹配，序号仅用于显示。</p>
      {!!adjustment.excluded.length && <p>未匹配或不参与排班，已跳过 {adjustment.excluded.join('、')}</p>}
      {!!adjustment.tired.length && <p>疲劳停工 {adjustment.tired.join('、')}</p>}
      {!!adjustment.protected.length && <p>训练中或在岗心情缺失，未调配 {adjustment.protected.join('、')}</p>}
      <p className="muted-small">按每小时 1 点、余量 1 点估算整班，累计最多 16 小时，暂不计宿舍回复。换班前请刷新本号并重新调整，在游戏内确认心情与技能。</p>
    </div>}
    <div className="riic-summary">
      {review.inclusive && <span>已将含结束分钟的时段换算为下一班起点</span>}
      <strong className={review.issues.length ? 'text-warn' : 'module-ok'}>{review.issues.length
        ? review.issues.length + ' 项待核实' : '班次与产线检查通过'}</strong>
      <span>覆盖 {review.minutes} / 1440 分钟</span><span>重叠 {review.overlap} 分钟</span>
      {!!data.recommended_tasks.length && <span>建议采集 {data.recommended_tasks.map(t => t.time).join(' · ')}</span>}
    </div>
    {!!(review.issues.length + review.notes.length) && <details open className="riic-warnings">
      <summary>查看排班提示</summary>
      {[...review.issues, ...review.notes].map((message, i) => <div key={i}>{message}</div>)}
    </details>}
    <div className="riic-grid">
      <section className="panel">
        <div className="toolbar">{review.shifts.map((s, i) => <button key={i} aria-pressed={i === index}
          className={'btn btn-sm' + (i === index ? ' btn-primary' : '')}
          onClick={() => setIndex(i)}>{s.name}</button>)}</div>
        <p>{shift.period.map(p => p.join(' – ')).join(' / ') || '时段未知'} · {shift.count} 人 · {shift.minutes} 分钟</p>
        {check && <>
          {!!check.resting.length && <p>优先休息 · {check.resting.join('、')}</p>}
          {!!check.unplaced.length && <p className="text-warn">宿舍不足，仍需休息 · {check.unplaced.join('、')}</p>}
          {!!check.unknown.length && <p className="text-warn">上岗前请在游戏核对心情 · {check.unknown.join('、')}</p>}
          <details><summary>本班调整 · {check.changes.length} 间</summary>
            {check.changes.map(c=><p key={c.slot}>{c.slot}　{c.before.join('、')||'空缺'} → {c.after.join('、')||'空缺'}</p>)}
          </details>
        </>}
        <Duties id={data.account_id} shift={shift} at={adjustment?.at}/>
        {!!shift.linkage.length && <p className="muted-small">中枢联动 · {shift.linkage.join(' · ')}（同类取最高）</p>}
        {shift.rooms.map((room, i) => <div className="riic-row" key={i}>
          <strong>{room.name}{room.slot && <div className="muted-small">{room.slot} · Lv.{room.level} · {room.limit} 位</div>}{room.product && <div className="muted-small">{Object.hasOwn(products, room.product)
            ? products[room.product] : room.product}</div>}</strong>
          <div>{room.operators.map(n=>adjustment ? n+'（'+(adjustment.moods[n]??'待核')+'）' : n).join('、') || '空缺'}
            {room.effect && <div className="muted-small">{room.effect}</div>}
            {!!room.candidates.length && <div className="muted-small">候补 {room.candidates.join('、')}</div>}</div>
          <span className="muted-small">{!review.issues.length && (room.percent_range ?
            room.percent_range.join('–')+'%' : room.percent !== null && room.percent + '%')}</span>
        </div>)}
      </section>
      <div className="stack">
        {review.developing || adjustment ? <section className="panel"><h3>{adjustment?'按实况调整':'发展中基建'} · 仅预览</h3>
          <p className="muted-small">房间效率含基础 100%、进驻人数和已计入的技能。未按三级站推算日产，不导出排班或提供采集时间。</p>
        </section> : <Forecast daily={review.daily} />}
        <Skills report={review} />
      </div>
    </div>
  </div>
}
