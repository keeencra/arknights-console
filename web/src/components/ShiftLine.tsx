import { useEffect, useState } from 'react'
import type { ShiftStatus, ShiftSummary } from '../types'

const explanation: Record<ShiftStatus, string> = {
  current: '已核对', previous: '上个时段', missing: '缺少读数', future: '时间异常', expired: '快照已过期',
  unbound: '未绑定角色', unlinked: '未关联森空岛', changed: '换班后待复扫', error: '读取失败',
}
const cn = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})

export function shiftAt(stamp?: number | null) {
  return stamp ? cn.format(stamp * 1000) : ''
}

export function phaseLabel(value?: ShiftSummary) {
  return value?.phase === 'pioneer' ? '开荒期' : value?.phase === 'routine' ? '长草期' : '进度待核实'
}

export function shiftLabel(value?: ShiftSummary) {
  if (!value) return '暂无进度'
  return [
    value.control && '中枢 ' + value.control + ' 级',
    value.stage && '主线 ' + value.stage.code,
  ].filter(Boolean).join(' · ') || explanation[value.status]
}

export function useShift(snapshot: ShiftSummary | undefined, demo: boolean) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    if (!snapshot || demo) return
    const advance = () => setNow(Date.now())
    advance()
    const timer = window.setInterval(advance, 15_000)
    document.addEventListener('visibilitychange', advance)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', advance)
    }
  }, [snapshot, demo])
  if (!snapshot || demo) return snapshot
  const current = Date.now()
  const time = Math.max(now, current)
  if (time >= Date.parse(snapshot.next_period)) return undefined
  const expire = (state: ShiftStatus, at: number | null) => {
    if (state !== 'current') return state
    if (!at || at * 1000 > current) return 'future'
    return time >= (at + 901) * 1000 ? 'expired' : 'current'
  }
  const status = expire(snapshot.status, snapshot.at)
  const base_status = expire(snapshot.base_status, snapshot.base_at)
  const stage = status === 'current' ? snapshot.stage : null
  const control = base_status === 'current' ? snapshot.control : null
  const phase = control && control < 5 || stage && stage.episode < 4 ? 'pioneer'
    : control || stage ? 'routine' : 'unknown'
  return {
    ...snapshot, status, base_status, stage, control, phase,
    tired: base_status === 'current' ? snapshot.tired : null,
    ap: status === 'current' ? snapshot.ap : null,
    weekly: status === 'current' ? snapshot.weekly : null,
  } as ShiftSummary
}

export function ShiftLine({ raw, demo }: { raw?: ShiftSummary; demo: boolean }) {
  const value = useShift(raw, demo)
  if (!value) return <div className="shift-line">班次待刷新</div>
  return <div className="shift-line">
    <b>{phaseLabel(value)}</b>
    <span>{shiftLabel(value)}</span>
    {value.ap && <span>理智 {value.ap.join(' / ')}</span>}
    {value.weekly && <span>周剿灭 {value.weekly.join(' / ')}</span>}
    {value.tired != null && <span>疲劳 {value.tired} 人</span>}
    <span>{demo ? '示例' : '森空岛'} {shiftAt(value.at)} · {explanation[value.status]}</span>
    {value.base_at && <span>{value.base_source === 'field' ? '游戏复扫' : '基建'} {shiftAt(value.base_at)} · {explanation[value.base_status]}</span>}
  </div>
}
