import { useEffect, useState } from 'react'
import type { AccountOverview, OperationsAccountEntry, OperationsOverviewResponse } from '../types'
import { formatTime } from './DataSource'
import { ShiftLine } from './ShiftLine'
import { dueGoals } from './Notebook'
import type { useAutopilot } from './useAutopilot'

type Monitor = ReturnType<typeof useAutopilot>
type Destination = 'autopilot' | 'briefing' | 'onboarding' | 'notebook' | 'event' | 'routine'
type Result = [string, Destination, string]

function nextStep(a: AccountOverview, monitor: Monitor, demo: boolean, operations?: OperationsAccountEntry): Result {
  const status = monitor.status
  if (monitor.unavailable || !status) return ['托管状态待核实', 'autopilot', '检查连接']
  if (status.pending.some(p => p.account_id === a.id)) return ['本账号有未决提交', 'autopilot', '核对游戏结果']
  if (status.pending.length) return ['存在未决提交，设备操作锁定', 'autopilot', '查看待核实项']
  if (status.emergency_stop) return ['急停生效中', 'autopilot', '核对执行记录']
  if (monitor.running) return ['托管执行中', 'autopilot', '查看执行进度']
  if (a.errors.length || !a.box.present || !a.depot.present || a.box.source === 'summary') {
    return ['导出明细不完整', 'onboarding', '核对数据来源']
  }
  if (a.maa.result?.kind === 'error' || a.maa.result?.kind === 'stopped') {
    return ['上次任务异常或中断', 'briefing', '复核日常任务']
  }
  const due = dueGoals(a, demo)
  if (due) return [due, 'notebook', '查看目标']
  const weekly = operations?.state.weekly
  const nearReset = (until?: string) => !!until && Date.parse(until) - Date.now() <= 86400000
  if (weekly && nearReset(weekly.week_until) && weekly.annihilation_orundum < (weekly.annihilation_limit ?? 1800)) {
    return ['剿灭即将重置，请核对合成玉', 'routine', '核对周常']
  }
  if (nearReset(weekly?.sss_until) && !operations?.computed.sss_rewards?.complete) {
    return ['保全即将重置，请核对两项报酬', 'routine', '核对保全']
  }
  const days = operations?.computed.event_days_left
  if (days != null && days <= 2 && operations?.state.event.active_event && !operations.state.event.shop_cleared) {
    return [days < 0 ? '规划日期已过，请核对关店时间' : '活动临近结束，请复核代币', 'event', '核对活动']
  }
  if (a.monthly_card?.enabled && !a.monthly_card.confirmed_today) {
    return ['月卡领取状态待核实', 'briefing', '查看日常记录']
  }
  if (!demo && (!a.depot.synced_at || !a.box.synced_at)) return ['导出同步时间待核实', 'onboarding', '检查本地导出']
  if (!demo && [a.depot.synced_at, a.box.synced_at].some(at => {
    const age = Date.now() - Date.parse(at!)
    return !Number.isFinite(age) || age > 86400000 || age < 0
  })) return ['同步超过一天或时间异常', 'onboarding', '检查本地导出']
  return ['按最近一次记录复盘', 'briefing', '查看主线进度']
}

interface HandoverProps {
  accounts: AccountOverview[]
  selected?: string
  demo: boolean
  monitor: Monitor
  onSelect: (id: string) => void
  onOpen: (next: Destination) => void
}

export function AccountHandover({ accounts, selected, demo, monitor, onSelect, onOpen }: HandoverProps) {
  const [operations, setOperations] = useState<OperationsOverviewResponse | null>(null)
  const [unavailable, setUnavailable] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    setOperations(null)
    setUnavailable(false)
    fetch('/api/operations', { signal: controller.signal, cache: 'no-store' })
      .then(async response => {
        if (!response.ok) throw new Error()
        const data: OperationsOverviewResponse = await response.json()
        if ((data.mode === 'demo') !== demo) throw new Error()
        if (!controller.signal.aborted) setOperations(data)
      }).catch(() => { if (!controller.signal.aborted) setUnavailable(true) })
    return () => controller.abort()
  }, [accounts, demo])

  return <section className="card desk">
    <div className="card-head">
      <div>
        <h2>账号交接 · {accounts.length} 个账号</h2>
        <p className="muted-small">页面可见时每 5 分钟重读。抽数仅计仓库合成玉和已知券，凭证以各自导出为准。</p>
      </div>
      <span className="tag">本地规则 · 只读建议</span>
    </div>
    {unavailable && <p className="text-warn">运营计划暂不可用，请刷新核实活动截止日期。</p>}
    <div className="handover-list">
      {accounts.map(a => {
        const ops = operations?.accounts.find(row => row.account_id === a.id)
        const event = ops?.state.event
        const collected = operations?.auto_collect?.accounts[a.id]
        const [note, dest, action] = nextStep(a, monitor, demo, ops)
        return <article key={a.id} className={a.id === selected ? 'handover selected' : 'handover'}>
          <div>
            <button className="account-link" aria-pressed={a.id === selected} onClick={() => onSelect(a.id)}>
              {a.name} · {a.id}
            </button>
            <p className="muted-small">{a.autopilot_enabled ? '已加入演练' : '未加入演练'} · {a.server}</p>
          </div>
          <div><span className="label">干员 / 可用抽数</span>
            <strong>{a.box.present ? a.box.total : '—'} / {a.pulls.available ?? '—'}</strong></div>
          <div><span className="label">绿票 / 黄票</span>
            <strong>{a.certs.green ?? '—'} / {a.certs.yellow ?? '—'}</strong></div>
          <div><span className="label">{demo ? '示例库存' : a.depot.synced_at ? '仓库同步' : '文件更新'} · {formatTime(a.depot.synced_at ?? a.depot.updated_at)}</span>
            <strong className={dest === 'autopilot' || dest === 'onboarding' ? 'text-warn' : ''}>{note}</strong></div>
          <button className="btn btn-sm btn-primary" onClick={() => { onSelect(a.id); onOpen(dest) }}>{action}</button>
          <ShiftLine raw={a.shift} demo={demo} />
          {event?.active_event && <div className="handover-event">
            <span>活动计划 · {event.active_event} · 截止 {event.end_date || '待核实'}</span>
            <span>代币 {event.currency_balance} / {event.currency_target || '未设目标'} · {event.shop_cleared ? '手动标记已搬空' : '进度待核实'}</span>
            <span>商店画面 · {collected?.activity_shop_scanned_at ? formatTime(collected.activity_shop_scanned_at) : '无识别时间'}</span>
            {ops?.computed.materials?.rows.map(r => <span key={r.stage}>
              {r.stage} · {r.name} {ops.computed.materials?.issue ? '待核实' : r.stock ?? '待核实'}
            </span>)}
            <button className="account-link" onClick={() => { onSelect(a.id); onOpen('event') }}>查看活动</button>
          </div>}
        </article>
      })}
    </div>
  </section>
}

const features = [
  ['本地档案', '从独立的 MAA 导出目录读取干员和仓库。培养、模组、材料缺口和基建班表都在本机计算。'],
  ['作业查询', '手动查询和模组托管按关卡或作业编号访问 PRTS。干员与练度匹配、作业生成都在本地完成。'],
  ['森空岛', '扫码授权后按指定角色读取档案。自动刷新默认关闭。换班后请核对数据时间。'],
  ['可露希尔', '从基建页下载练度文件，自行在外站登录、上传与求解。取回班表后在本地导入并逐间核对。'],
  ['设备识别', '首次同步与基建识别需独立设备、正确的区服与 UID。仅做文件导入和试算时可以保持只读。'],
  ['策略演练', '用本地规则比较不同策略。演练不会操作游戏或消耗资源。'],
]

export function Assistance() {
  return <main className="stack desk">
    <section className="card">
      <h2>数据来源与使用条件</h2>
      <div className="job-list">
        {features.map(([name, detail]) => <div className="feature-row" key={name}><strong>{name}</strong><span>{detail}</span></div>)}
      </div>
    </section>
  </main>
}
