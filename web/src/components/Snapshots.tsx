import { useEffect, useState } from 'react'
import { formatTime } from './DataSource'

type Archive = { id: string; at: string }
type Diff = { name: string; status: string; bytes: number | null }

async function request(path: string, write = false) {
  const res = await fetch('/api/snapshots' + path, write ? {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ confirm: true }),
  } : {})
  const result = await res.json()
  if (!res.ok) throw Error(typeof result.detail === 'string' ? result.detail : '快照请求失败')
  return result
}

export default function Snapshots({ demo }: { demo: boolean }) {
  const [list, setList] = useState<Archive[]>([])
  const [chosen, setChosen] = useState('')
  const [diff, setDiff] = useState<Diff[]>()
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    if (demo) return
    let current = true
    setBusy(true)
    request('').then(items => {
      if (current) { setList(items); setChosen(items[0]?.id ?? '') }
    }).catch(() => { if (current) setError('快照目录读取失败。') })
      .finally(() => { if (current) setBusy(false) })
    return () => { current = false }
  }, [demo])

  async function act(action: 'create' | 'compare' | 'extract') {
    if (busy || demo) return
    if (action === 'create' && !window.confirm('确认将所有本地账号的运营、登记、排班及已归档导出保存到本机？')) return
    if (action === 'extract' && (!diff || !window.confirm('确认将全部快照文件解包至独立新目录？当前文件会保留。'))) return
    setBusy(true)
    setError('')
    setMessage('')
    setDiff(undefined)
    try {
      let key = chosen
      if (action === 'create') {
        key = (await request('', true)).id
        setList(await request(''))
        setChosen(key)
      }
      if (action === 'extract') {
        const result = await request('/' + key + '/extract', true)
        setMessage('已验证并解包至 ' + result.destination + '。当前档案未更改。')
      } else {
        setDiff(await request('/' + key))
        setMessage(action === 'create' ? '快照已创建，完整性校验通过。' : '快照完整性校验通过。')
      }
    } catch (e) { setError(e instanceof Error ? e.message : '请求失败，请重新核对。') }
    finally { setBusy(false) }
  }

  return <section className="card">
    <div className="card-head"><div><h2>本地数据快照 · 全部账号</h2>
      <p className="muted-small">包含运营记录、收藏登记、客户端排班和本机归档的最新干员与仓库文件。每次最多 32 MiB。</p>
      <p className="muted-small">不含登录和授权配置、操作账本、MAA 原始目录或浏览器手记。快照未加密，请妥善保管。</p>
    </div>
    <button className="btn btn-primary" disabled={demo || busy} onClick={() => void act('create')}>创建本地快照</button></div>
    <div className="toolbar">
      <select className="input" aria-label="快照时间" value={chosen} disabled={demo || busy || !list.length}
        onChange={e => { setChosen(e.target.value); setDiff(undefined); setMessage(''); setError('') }}>
        {!list.length && <option value="">{demo ? '演示不访问本地快照' : '暂无快照'}</option>}
        {list.map(v => <option key={v.id} value={v.id}>{formatTime(v.at)} · {v.id.slice(-8)}</option>)}
      </select>
      <button className="btn" disabled={!chosen || busy} onClick={() => void act('compare')}>校验并比对</button>
      <button className="btn" disabled={!diff || busy} onClick={() => void act('extract')}>解包到新目录</button>
    </div>
    <p className="muted-small">快照保存在客户端数据目录的 snapshots 下。解包前再次校验，结果仅写入 recovered 下的独立目录。</p>
    {busy && <p>正在处理本地文件…</p>}
    {error && <p role="alert" className="alert">{error}</p>}
    {message && <p role="status">{message}</p>}
    {diff && <div className="table-scroll"><table className="shop-table">
      <thead><tr><th>相对路径</th><th>快照大小</th><th>与当前档案对比</th></tr></thead>
      <tbody>{diff.map(r => <tr key={r.name}><td>{r.name}</td>
        <td>{r.bytes == null ? '—' : r.bytes.toLocaleString() + ' B'}</td>
        <td className={r.status !== '相同' ? 'text-warn' : ''}>{r.status}</td></tr>)}</tbody>
    </table></div>}
  </section>
}
