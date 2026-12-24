import { useEffect, useRef, useState } from 'react'
import { formatTime } from './DataSource'

const kinds = ['主线', '活动与支线', '悖论模拟', '其他关卡', '蚀刻章', '集成战略', '生息演算']
interface Catalog {
  account_id: string; revision: string; generated_at: string
  queue: Array<{ kind: string; enabled: boolean | null; theme: string; squad: string; starts: string[] }>
  items: Array<{ key: string; kind: string; name: string; group: string; detail: string
    source: string; status: string; at: string | null; historical?: boolean }>
}

export default function CollectionPanel({ accountId, demo }: { accountId: string; demo: boolean }) {
  const [data, setData] = useState<Catalog>()
  const [kind, setKind] = useState('主线')
  const [group, setGroup] = useState('')
  const [filter, setFilter] = useState('')
  const [query, setQuery] = useState('')
  const [name, setName] = useState('')
  const [candidates, setCandidates] = useState<string[] | null>(null)
  const [ocrNote, setOcrNote] = useState('')
  const imageInput = useRef<HTMLInputElement>(null)
  const [page, setPage] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [version, refresh] = useState(0)
  const path = '/api/accounts/' + encodeURIComponent(accountId) + '/collection'
  useEffect(() => {
    const controller = new AbortController()
    setBusy(true)
    setError('')
    fetch(path, { signal: controller.signal }).then(async res => {
      const body = await res.json()
      if (!res.ok || body.account_id !== accountId) throw Error()
      if (!controller.signal.aborted) setData(body)
    }).catch(() => {
      if (!controller.signal.aborted) setError('无法读取本号目录，请检查资料和登记文件后刷新。')
    }).finally(() => { if (!controller.signal.aborted) setBusy(false) })
    return () => controller.abort()
  }, [path, accountId, version])

  async function change(key: string, status: string) {
    if (!data || busy || demo || error) return
    setBusy(true)
    try {
      const res = await fetch(path, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ revision: data.revision, key, status, ...(!key && { kind, name: name.trim() }) }),
      })
      const body = await res.json()
      if (!res.ok || body.account_id !== accountId) throw Error()
      setData(body)
      if (!key) { setName(''); setGroup('自建'); setFilter(''); setQuery(''); setPage(0); clearImageFilter() }
    } catch { setError('未确认保存，请检查重复项目或文件异常，刷新后核对。') }
    finally { setBusy(false) }
  }

  function clearImageFilter() {
    setCandidates(null); setOcrNote(''); setPage(0)
  }

  async function inspect(file?: File) {
    if (!file || !data || busy || demo) return
    clearImageFilter()
    if (file.size > 8 * 1024 * 1024 || !['image/png', 'image/jpeg'].includes(file.type)) {
      setOcrNote('请选择 8 MiB 以内的 PNG 或 JPEG 图片。')
      return
    }
    setBusy(true)
    setOcrNote('正在本机识别图片…')
    try {
      const res = await fetch(path + '/inspect', { method: 'POST', body: file })
      const result = await res.json()
      if (!res.ok) throw Error(typeof result.detail === 'string' ? result.detail : '图片识别失败。')
      const keys = new Set<string>(result.matches)
      const found = data.items.filter(r => keys.has(r.key))
      if (found.length) {
        setCandidates(found.map(r => r.key))
        setKind(found[0].kind); setGroup(''); setFilter(''); setQuery(''); setPage(0)
      }
      setOcrNote('匹配 ' + found.length + ' 项，跳过同名 ' + result.ambiguous + ' 项。只筛选名称，进度仍需本人核对。')
    } catch (e) { setOcrNote(e instanceof Error ? e.message : '请检查本机中文 OCR。') }
    finally { setBusy(false) }
  }

  const entries = (data?.items ?? []).filter(r => !candidates || candidates.includes(r.key))
  const subset = entries.filter(r => r.kind === kind)
  const rows = subset.filter(r => (!group || group === r.group) && (!filter || filter === (r.status || '未登记'))
    && [r.name, r.group, r.detail].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  const last = Math.max(0, Math.ceil(rows.length / 40) - 1)
  const index = Math.min(last, page)
  const done = subset.filter(r => r.status === '完成').length
  const locked = busy || demo || !!error
  return <section className="card catalog">
    <div className="card-head">
      <div><h2>首通与收藏目录</h2>
        <p className="muted-small">{demo ? '演示样例' : '本地资料 · ' + formatTime(data?.generated_at)} · 目录和任务模板只供查阅。完成状态由本人登记，不参与托管。</p>
      </div>
      <div className="actions">
        <button className="btn" disabled={locked || !data?.items.length}
          onClick={() => imageInput.current?.click()}>图片筛选 · 本机 OCR</button>
        <input ref={imageInput} hidden type="file" accept="image/png,image/jpeg"
          onChange={e => { void inspect(e.target.files?.[0]); e.target.value = '' }} />
        <button className="btn" disabled={busy} onClick={() => { clearImageFilter(); refresh(v => v + 1) }}>刷新目录</button>
      </div>
    </div>
    <p className="muted-small">{demo ? '演示模式不处理用户图片。' : '图片仅发往本机客户端，用 Windows 中文 OCR 匹配独立成行的完整名称。不会保存原图或自动登记。'}</p>
    {ocrNote && <p role="status">{ocrNote} {candidates && <button className="btn btn-sm" onClick={clearImageFilter}>显示全部目录</button>}</p>}
    {error && <p role="alert" className="alert">{error}</p>}
    <div className="catalog-groups">{kinds.map(k =>
      <button key={k} aria-pressed={kind === k} onClick={() => {
        setKind(k); setGroup(''); setFilter(''); setQuery(''); setPage(0); setName('')
      }}><span>{k}</span><strong>{entries.filter(r => r.kind === k).length}</strong></button>)}</div>
    {data?.queue.filter(q => q.kind === kind).map((q, i) => <p key={i} className="muted-small">
      MAA 任务 · {q.enabled == null ? '开关未知' : q.enabled ? '已启用' : '已停用'} · {[q.theme, q.squad, ...q.starts].filter(Boolean).join(' / ') || '未指定主题'}
    </p>)}
    <div className="plan-row catalog-progress">
      <strong>{kind} · 手动完成 {done} / {subset.length}</strong>
      <progress value={done} max={subset.length || 1} />
      <span>追踪中 {subset.filter(r => r.status === '追踪').length}</span>
    </div>
    <div className="toolbar">
      <input className="input" placeholder="搜索关卡、名称或条件" aria-label="搜索目录" value={query}
        onChange={e => { setQuery(e.target.value); setPage(0) }} />
      <select className="input" aria-label="分组" value={group} onChange={e => { setGroup(e.target.value); setPage(0) }}>
        <option value="">全部分组</option>{[...new Set(subset.map(r => r.group))].map(g => <option key={g}>{g}</option>)}
      </select>
      <select className="input" aria-label="登记状态" value={filter} onChange={e => { setFilter(e.target.value); setPage(0) }}>
        <option value="">全部状态</option><option>未登记</option><option>追踪</option><option>完成</option>
      </select>
      <span className="muted-small">匹配 {rows.length} 项</span>
    </div>
    {rows.length > 0 ? <div className="table-scroll"><table className="shop-table">
      <thead><tr><th>项目与分组</th><th>说明与来源</th><th>本人登记</th><th>操作</th></tr></thead>
      <tbody>{rows.slice(index * 40, index * 40 + 40).map(r => <tr key={r.key}>
        <td><strong>{r.name}</strong><div className="muted-small">{r.group}</div></td>
        <td>{r.detail}<div className="muted-small">{r.historical && '历史条目 · '}{r.source}</div></td>
        <td><span className={'tag ' + (r.status === '完成' ? 'tag-success' : r.status ? 'tag-running' : '')}>{r.status || '未登记'}</span>
          {r.at && <div className="muted-small">{formatTime(r.at)}</div>}</td>
        <td><div className="actions">{['追踪', '完成', '清除'].filter(v => v !== r.status && (v !== '清除' || r.status)).map(v =>
          <button className="btn btn-sm" key={v} disabled={locked} onClick={() => {
            if (v !== '清除' || window.confirm('清除「' + r.name + '」的登记？自建或历史条目也会移除。')) void change(r.key, v)
          }}>{v}</button>)}</div></td>
      </tr>)}</tbody>
    </table></div> : <p>{busy ? '正在读取…' : '没有匹配的条目。可切换分组或添加追踪项目。'}</p>}
    {last > 0 && <div className="toolbar">
      <button className="btn btn-sm" disabled={!index} onClick={() => setPage(index - 1)}>上一页</button>
      {index + 1} / {last + 1}
      <button className="btn btn-sm" disabled={index === last} onClick={() => setPage(index + 1)}>下一页</button>
    </div>}
    <form className="toolbar" onSubmit={e => { e.preventDefault(); if (name.trim()) void change('', '追踪') }}>
      <input className="input" disabled={locked} value={name} maxLength={80} placeholder={'添加' + kind + '项目'} aria-label="自建项目"
        onChange={e => setName(e.target.value)} />
      <button className="btn" disabled={locked || !name.trim()}>添加到追踪</button>
    </form>
    <details><summary>如何补充本地目录</summary>
      <p>配置本号 MAA 目录后自动读取资源中的关卡、集成战略和生息演算模板。也可将公开关卡表 levels.json 和蚀刻章表 medal_table.json 放入客户端数据目录的 catalog 子目录后刷新。目录条数随本机资料变化。</p>
    </details>
  </section>
}
