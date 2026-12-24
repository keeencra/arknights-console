import { useEffect, useState } from 'react'
import type { AccountOverview } from '../types'
import { formatTime } from './DataSource'
import CollectionPanel from './CollectionPanel'
import Snapshots from './Snapshots'

const categories = ['集成战略', '生息演算', '常驻首通', '蚀刻章与收藏', '寻访计划'] as const
type Goal = { note: string; due: string; done: boolean }
type Book = { version: 1; account: string; server: string; saved: string; goals: Goal[] }

function storageKey(a: AccountOverview) {
  return 'ark-console.goals.v1.' + a.server + '.' + a.id
}

function blank(a: AccountOverview): Book {
  return { version: 1, account: a.id, server: a.server, saved: '',
    goals: categories.map(() => ({ note: '', due: '', done: false })) }
}

function parse(text: string, a: AccountOverview): Book {
  const data = JSON.parse(text)
  if (data?.version !== 1 || data.account !== a.id || data.server !== a.server ||
      typeof data.saved !== 'string' || !Number.isFinite(Date.parse(data.saved)) ||
      !Array.isArray(data.goals) || data.goals.length !== categories.length) throw new Error()
  const goals = data.goals.map((row: Goal) => {
    if (typeof row?.note !== 'string' || row.note.length > 1000 || typeof row.done !== 'boolean'
        || typeof row.due !== 'string' || (row.due && (!/^\d{4}-\d\d-\d\dT\d\d:\d\d$/.test(row.due)
          || new Date(row.due + 'Z').toISOString().slice(0, 16) !== row.due))) throw new Error()
    return { note: row.note, due: row.due, done: row.done }
  })
  return { ...blank(a), saved: data.saved, goals }
}

function reminder(g: Goal, now: number) {
  if (g.done || !g.due || !g.note.trim()) return ''
  const hours = (Date.parse(g.due + '+08:00') - now) / 3600000
  return hours <= 0 ? '已到期' : hours <= 48 ? '48 小时内到期' : ''
}

export function dueGoals(a: AccountOverview, demo: boolean) {
  if (demo) return ''
  try {
    const raw = localStorage.getItem(storageKey(a))
    if (!raw) return ''
    const goals = parse(raw, a).goals
    const ix = goals.findIndex(row => reminder(row, Date.now()))
    return ix < 0 ? '' : categories[ix] + ' · ' + reminder(goals[ix], Date.now())
  } catch { return '目标手记待核实' }
}

function read(a: AccountOverview, demo: boolean) {
  try {
    const raw = demo ? null : localStorage.getItem(storageKey(a))
    return { raw, book: raw === null ? blank(a) : parse(raw, a), error: false }
  } catch { return { raw: null, book: blank(a), error: true } }
}

export default function Notebook({ account, demo, initial: initialSection }: { account: AccountOverview; demo: boolean; initial?: number }) {
  const [initial, setInitial] = useState(() => read(account, demo))
  const [draft, setDraft] = useState(initial.book)
  const [preview, setPreview] = useState<Book | null>(null)
  const [undo, setUndo] = useState<Book | null>(null)
  const [notice, setNotice] = useState('')
  const [now, setNow] = useState(Date.now)
  const dirty = JSON.stringify(draft) !== JSON.stringify(initial.book)
  const locked = demo || initial.error
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 60000)
    return () => window.clearInterval(timer)
  }, [])

  function update(i: number, patch: Partial<Goal>) {
    setDraft({ ...draft, goals: draft.goals.map((g, idx) => idx === i ? { ...g, ...patch } : g) })
    setNotice('')
    setPreview(null)
  }

  function save(book: Book, restoring = false) {
    if (locked) return
    try {
      const key = storageKey(account)
      if (localStorage.getItem(key) !== initial.raw) {
        setNotice('其他页面已修改手记，请重新打开本页核对。')
        return
      }
      const raw = JSON.stringify({ ...book, saved: new Date().toISOString() })
      const saved = parse(raw, account)
      localStorage.setItem(key, raw)
      setUndo(restoring ? initial.book : null)
      setInitial({ raw, book: saved, error: false })
      setDraft(saved)
      setPreview(null)
      setNotice('已保存到当前浏览器。')
    } catch { setNotice('未能保存，请核对日期、浏览器权限和可用空间。') }
  }

  function download() {
    const link = document.createElement('a')
    link.href = URL.createObjectURL(new Blob([JSON.stringify(initial.book, null, 2)], { type: 'application/json' }))
    link.download = 'goals-' + account.id + '.json'
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(link.href), 1000)
  }

  async function inspect(file?: File) {
    setPreview(null)
    setNotice('')
    if (!file) return
    try {
      if (file.size > 65536) throw new Error()
      setPreview(parse(await file.text(), account))
    } catch { setNotice('导入失败，请使用本号导出的手记文件。原有记录已保留。') }
  }

  const [section, setSection] = useState(() => initialSection ?? (dueGoals(account, demo) ? 1 : 0))
  return <main className="stack desk">
    <div className="toolbar">{['首通与收藏', '目标手记', '本地快照'].map((title, i) =>
      <button key={i} className={'btn ' + (i === section ? 'btn-primary' : '')} aria-pressed={section === i}
        onClick={() => setSection(i)}>{title}{i === 1 && dirty ? ' · 未保存' : ''}</button>)}</div>
    {section === 0 && <CollectionPanel accountId={account.id} demo={demo} />}
    {section === 2 && <Snapshots demo={demo} />}
    <section className="card" hidden={section !== 1}>
      <div className="card-head">
        <div><h2>长期目标与收藏手记</h2>
          <p className="muted-small">只存当前浏览器、本站点和账号。截止时间按北京时间，提前 48 小时在总览提醒。手动登记不参与托管。</p>
          <p className="muted-small">{demo ? '演示可试填，无法保存或覆盖手记。' : initial.error ? '本地手记读取异常，已禁止覆盖。'
            : dirty ? '尚未保存，切换页面或账号将丢失修改。' : initial.book.saved ? '上次保存 ' + formatTime(initial.book.saved) : '尚未建立手记'}</p>
        </div>
        <button className="btn btn-primary" disabled={locked || !dirty} onClick={() => save(draft)}>保存手记</button>
      </div>
      <div className="job-list">
        {draft.goals.map((g, i) => <div key={categories[i]} className="panel goal-row">
          <label className="field"><strong>{categories[i]}</strong>
            <textarea className="input" maxLength={1000} value={g.note} placeholder="记录目标、进度或待核对的奖励"
              onChange={e => update(i, { note: e.target.value })} />
          </label>
          <label className="field"><span>截止时间（可选）</span>
            <input className="input" type="datetime-local" value={g.due}
              onChange={e => update(i, { due: e.target.value })} />
            <span className="text-warn">{reminder(g, now)}</span>
          </label>
          <label className="check-row"><input type="checkbox" checked={g.done}
            onChange={e => update(i, { done: e.target.checked })} />已完成</label>
          <button className="btn btn-sm" onClick={() => update(i, { note: '', due: '', done: false })}>清空</button>
        </div>)}
      </div>
    </section>
    <section className="card" hidden={section !== 1}>
      <h2>手记备份与恢复</h2>
      <p className="muted-small">先保存修改再导出或恢复。备份含账号标识与手记正文，请妥善保管。只恢复当前账号的手记。</p>
      <div className="toolbar">
        <button className="btn" disabled={locked || dirty || !initial.raw} onClick={download}>导出手记</button>
        <label>预览恢复 <input type="file" accept=".json" disabled={locked || dirty}
          onChange={e => { void inspect(e.target.files?.[0]); e.target.value = '' }} /></label>
        {undo && <button className="btn" disabled={dirty} onClick={() => save(undo)}>撤销本次恢复</button>}
      </div>
      {preview && !dirty && <div className="job-list">
        <strong>待恢复的备份 · {formatTime(preview.saved)}</strong>
        {preview.goals.map((g, i) => <div className="panel" key={i}>
          <strong>{categories[i]} · {JSON.stringify(g) === JSON.stringify(draft.goals[i]) ? '相同' : '将替换'}</strong>
          <p>{g.note || '空白'} · {g.due || '无期限'} · {g.done ? '已完成' : '未完成'}</p>
        </div>)}
        <div className="toolbar">
          <button className="btn btn-primary" onClick={() => save(preview, true)}>确认恢复本号手记</button>
          <button className="btn" onClick={() => setPreview(null)}>取消</button>
        </div>
      </div>}
      {notice && <p role="status">{notice}</p>}
    </section>
  </main>
}
