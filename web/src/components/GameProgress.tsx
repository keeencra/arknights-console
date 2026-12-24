import { useState } from 'react'
import { formatTime } from './DataSource'

type Counter = { amount: number; limit: number } | { obtained: number; total: number } | { strip: number; device: number }
type Value = string | number | Counter
export type ObservationMap = Record<string, { at: string; value: Value; source: string }>
interface Picture {
  first?: Record<string, string>
  missions?: Record<string, string>
  annihilation?: number | { amount: number; limit: number }
  medals?: Counter
  sss?: Counter
}

const titles: Record<string, string> = {
  first: '首通奖励', missions: '活动任务', medals: '蚀刻章', annihilation: '本周剿灭', sss: '保全报酬',
}
const labels: Record<string, string> = {
  open: '未完成', done: '任务已完成', claimed: '已领取', unclaimed: '显示首次掉落', cleared: '已通关，领取待核实',
}

function describe(value: Value) {
  if (typeof value === 'string') return labels[value] ?? '待核实'
  if (typeof value === 'number') return value + ' / 1800'
  if (value && 'amount' in value) return value.amount + ' / ' + value.limit
  if (value && 'obtained' in value) return value.obtained + ' / ' + value.total + ' 枚'
  if (value && 'strip' in value) return value.strip + ' / 60 · ' + value.device + ' / 24'
  return '待核实'
}

export function ObservationTable({ rows, uploaded = false }: { rows: ObservationMap; uploaded?: boolean }) {
  return <div className="table-scroll"><table className="shop-table">
    <thead><tr><th>项目</th><th>可见进度</th><th>来源</th>{!uploaded && <th>观察时间</th>}</tr></thead>
    <tbody>{Object.entries(rows).map(([key, row]) => {
      const [kind, stage] = key.split('/')
      return <tr key={key}>
        <td>{titles[kind]} {stage?.replace('#f#', ' · 突袭')}</td>
        <td className={row.value === 'unknown' ? 'text-warn' : ''}>{describe(row.value)}</td>
        <td>{row.source}</td>{!uploaded && <td>{formatTime(row.at)}</td>}
      </tr>
    })}</tbody>
  </table></div>
}

function flatten(picture: Picture) {
  const rows: ObservationMap = {}
  function add(key: string, value: Value) { rows[key] = { at: '', source: '自选图片 · 未核验', value } }
  for (const [kind, data] of Object.entries(picture)) {
    if (kind === 'missions' || kind === 'first') {
      for (const [stage, status] of Object.entries(data as Record<string, string>)) add(kind + '/' + stage, status)
    } else add(kind, data as Value)
  }
  return rows
}

export default function GameProgress({ id, event, demo, rows, bound, onReview }: {
  id: string; event: string; demo: boolean; bound: boolean; rows: ObservationMap | null; onReview: () => void
}) {
  const [loading, setLoading] = useState(false)
  const [result, setResult] = useState<ObservationMap | null>(null)
  const [error, setError] = useState('')
  async function inspect(file: File) {
    setResult(null)
    setError('')
    if (!['image/png', 'image/jpeg'].includes(file.type) || file.size > 8 * 1024 * 1024) {
      setError('请选择不超过 8 MiB 的 PNG 或 JPEG 图片。')
      return
    }
    setLoading(true)
    try {
      const res = await fetch('/api/accounts/' + encodeURIComponent(id) + '/progress/inspect', { method: 'POST', body: file })
      if (!res.ok) throw new Error()
      const data = await res.json()
      if (data.account_id !== id || data.verified !== false) throw new Error()
      setResult(flatten(data.observations))
    } catch { setError('无法识别，请检查图片、账号和本机 Windows 中文 OCR。') }
    finally { setLoading(false) }
  }
  return <>
    <div className="card-head">
      <div><h2>游戏进度 · {event || '未指定活动'}</h2>
        <p className="muted-small">{demo ? '模拟数据' : '本游戏日 · 已核对 UID 的游戏画面'} · 只列可见读数，关卡详情采集于开战前。</p></div>
      <button className="btn btn-sm" onClick={onReview}>核对三星结算与消费</button>
    </div>
    {!rows ? <p className="alert">本地记录无法读取，请核实进度。</p>
      : !bound ? <p>绑定首页 UID 后可按账号记录进度。</p>
      : Object.keys(rows).length ? <ObservationTable rows={rows} /> : <p>本游戏日暂无可核实的进度画面。</p>}
    <p className="note-line">图片在本地处理。缺失或冲突的读数保留待核实状态。</p>
    <div className="panel">
      <h3>从图片试读</h3>
      <p className="muted-small">只在本机识别任务、关卡详情、蚀刻章、剿灭与保全页面。图片结果不写入档案，不参与托管决策。</p>
      {demo ? <p className="note-line">演示模式仅展示模拟记录。正式实例在只读模式下也可试读。</p>
        : <label className="field">{loading ? '正在本机识别…' : 'PNG 或 JPEG，最多 8 MiB'}
          <input type="file" accept="image/png,image/jpeg" disabled={loading}
            onChange={e => { const file = e.target.files?.[0]; e.target.value = ''; if (file) void inspect(file) }} /></label>}
      {error && <p role="alert" className="text-warn">{error}</p>}
      {result && (Object.keys(result).length ? <ObservationTable rows={result} uploaded /> : <p>未读到明确进度，请保留标题及计数。</p>)}
    </div>
  </>
}
