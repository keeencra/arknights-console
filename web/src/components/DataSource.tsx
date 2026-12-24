import type { ExportInfo } from '../types'

const localTime = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})

export function formatTime(value?: string | null) {
  if (!value) return '时间未知'
  const date = new Date(value)
  return Number.isFinite(date.getTime()) ? localTime.format(date) : '时间未知'
}

export function ExportSource({ data, demo }: { data?: ExportInfo; demo: boolean }) {
  if (demo || data?.source === 'demo') return <p className="muted-small">演示样例</p>
  if (!data || data.source === 'missing') return <p className="muted-small">未找到 MAA 导出文件</p>
  if (data.source === 'error' || !data.present) {
    return <p className="muted-small text-warn">导出文件读取失败，请核实文件内容。</p>
  }
  const summary = data.source === 'summary'
  return (
    <div className="muted-small">
      <span className={summary ? 'text-warn' : undefined}>
        {summary ? '仅有本地摘要，明细待核实' : 'MAA 导出'}
      </span>
      {' · 文件更新 '}{formatTime(data.updated_at)}
      {data.synced_at && <div>文件内同步时间 {formatTime(data.synced_at)}</div>}
    </div>
  )
}
