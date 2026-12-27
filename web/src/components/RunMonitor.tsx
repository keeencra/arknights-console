import { useEffect, useState } from 'react'
import type { AccountConfigItem, AutopilotStatus, DailyRunReport, RunMonitor, RunSummary } from '../types'
import { stepLabel } from './useAutopilot'

const modes: Record<string, string> = {
  daily: '单号日常', reward: '单号领奖', all: '全部托管', batch: '连续托管',
  rotation: '即时轮换', timed: '定时轮换', timer: '定时检查', resume: '断点续跑',
}
const incidentLabels: Record<string, string> = {
  transport: '设备连接中断', network: '游戏断线', crash: '检测到游戏退出', stalled: '画面疑似卡死',
  restored: '已重新核实首页 UID，按回执继续',
}
const states: Record<string, string> = {
  completed: '已完成', running: '执行中', stopped: '已停止', partial: '部分完成', failed: '执行失败',
  pending: '结果待核实', reviewed: '已人工核对', unconfirmed: '缺少结束记录', missed: '已错过时点',
  cancelled: '已取消后续轮换', not_executed: '未完成',
}
const issues: Record<string, string> = {
  offline: '设备不可用，请检查连接', budget: '已达提交上限', interrupted: '前序中断',
  startup: '请检查设备与登录状态', pending: '请先核对游戏内结果，勿重复提交',
  unconfirmed: '请核对操作台账，勿重复提交', cancelled: '请核对授权和待核实记录',
  missed: '已跳过，不补跑', failed: '请检查托管日志', not_executed: '请检查任务条件',
}
export const outcomeLabels: Record<string, string> = {
  observed: '已查看', already_claimed: '已完成或达限',
  verified: '已核验', partial: '部分完成', pending: '待核实', blocked: '已拦截',
  stopped: '已停止', failed: '失败', skipped: '已跳过',
  manual_applied: '人工确认已生效', manual_not_applied: '人工确认未生效',
}

const clock = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})
const time = (stamp: string) => clock.format(new Date(stamp))
function elapsed(start: string, end: string) {
  const seconds = Math.max(0, Math.floor((Date.parse(end) - Date.parse(start)) / 1000))
  return seconds >= 60 ? Math.floor(seconds / 60) + ' 分 ' + seconds % 60 + ' 秒' : seconds + ' 秒'
}

function hint(row: RunSummary, name: (key: string) => string) {
  const event = row.incidents?.at(-1)
  return [row.account_id && name(row.account_id), row.step && stepLabel(row.step),
    event && event.kind !== 'restored' && incidentLabels[event.kind], issues[row.issue || row.state]].filter(Boolean).join(' · ')
}

function title(row: RunSummary) {
  return modes[row.mode] + ' · ' + (states[row.state] ?? '待核实')
}

const readKey = 'ark_console_ack_notices_v1'
function readNotices(): string[] {
  try {
    const value = JSON.parse(localStorage.getItem(readKey) ?? '[]')
    return Array.isArray(value) ? value : []
  } catch { return [] }
}

export function NoticeBar({ data, show, name }: {
  data: RunMonitor; show: (day: string) => void; name: (key: string) => string
}) {
  const [read, setRead] = useState(readNotices)
  useEffect(() => {
    const sync = () => setRead(readNotices())
    window.addEventListener('storage', sync)
    return () => window.removeEventListener('storage', sync)
  }, [])
  const unread = data.notices.filter(n => !read.includes(n.id))
  const row = unread.find(n => !['completed', 'reviewed'].includes(n.state)) || unread[0]
  function acknowledge(all = false) {
    const next = [...new Set([...(all ? unread.map(n => n.id) : [row.id]), ...read])].slice(0, 64)
    setRead(next)
    try { localStorage.setItem(readKey, JSON.stringify(next)) } catch { /* this tab only */ }
  }
  const alert = row && !['completed', 'reviewed'].includes(row.state)
  return <>
    {data.warnings.map(text => <p role="alert" className="alert" key={text}>{text}</p>)}
    {row && <aside className={'run-notice ' + (alert ? 'attention' : '')} role={alert ? 'alert' : 'status'}>
      <div>
        <strong>{title(row)}</strong>
        <p className="muted-small">{row.day} 游戏日 · {time(row.finished_at || row.started_at)} 北京时间
          {row.mode !== 'timer' && ' · 处理 ' + row.processed + ' 项 · 核验 ' + row.verified + ' 次'}
          {hint(row, name) && ' · ' + hint(row, name)}</p>
      </div>
      <div className="toolbar">
        <button className="btn btn-sm" onClick={() => { acknowledge(); show(row.day) }}>查看日报</button>
        <button className="btn btn-sm" onClick={() => acknowledge(true)}>
          {unread.length > 1 ? '全部已读 (' + unread.length + ')' : '知道了'}
        </button>
      </div>
    </aside>}
  </>
}

function LiveProgress({ data, status, name }: {
  data: RunMonitor; status: AutopilotStatus; name: (key: string) => string
}) {
  const run = data.progress
  if (!run) return null
  const wait = status.batch?.waiting_until
  const last = run.incidents?.at(-1)
  return <div className="run-live">
    <div className="card-head">
      <h2>{modes[run.mode]} · {wait ? '等待下一轮' : status.current_account
        ? name(status.current_account) + ' · ' + stepLabel(status.current_step) : '核对执行记录'}</h2>
      <strong>已处理 {run.processed}{run.total != null && '/' + run.total} 项</strong>
    </div>
    {run.total != null && run.total > 0 &&
      <progress aria-label="本轮已处理任务" value={run.processed} max={run.total} />}
    <p className="muted-small">已用时 {elapsed(run.started_at, data.as_of)}
      {run.step_since && ' · 当前步骤 ' + elapsed(run.step_since, data.as_of)}
      {' · '}累计核验 {run.verified + run.step_verified} 次
      {run.step_verified > 0 && '（本项 ' + run.step_verified + ' 次）'} · 重试 {run.retries} 次
      {wait && ' · 下轮 ' + time(wait)}
      {status.batch && ' · 第 ' + status.batch.round + '/' + status.batch.rounds + ' 轮'}</p>
    {last && <p className={last.kind === 'restored' ? 'muted-small' : 'text-warn'} role="status">
      {time(last.at)} · {name(last.account_id)} · {incidentLabels[last.kind]}</p>}
    {run.retry_at && <p className="text-warn" role="status">将于 {time(run.retry_at)} 重试</p>}
    {run.checking && <p className="muted-small" role="status">正在核对本次操作结果，请勿重复提交。</p>}
    <div className="run-accounts">{run.accounts.map(a =>
      <span key={a.account_id} className={a.account_id === status.current_account ? 'current' : ''}>
        {name(a.account_id)} · {a.processed}{a.total != null && '/' + a.total} 项
        {a.retries > 0 && ' · 重试 ' + a.retries + ' 次'}
      </span>)}</div>
  </div>
}

function ReportDetails({ report, name }: { report: DailyRunReport; name: (key: string) => string }) {
  return <div className="run-details">
    {report.accounts.map(a => <div className="run-line" key={a.account_id}>
      <strong>{name(a.account_id)}</strong>
      <span>处理 {a.processed} 项 · 核验 {a.verified} 次 · 跳过或达限 {a.skipped} 项 · 重试 {a.retries} 次
        {' · '}人工核对 {a.reviewed} 项{a.pending > 0 && <b className="text-warn"> · 待核实 {a.pending} 项</b>}</span>
    </div>)}
    {report.runs.map(r => <details key={r.id}>
      <summary>
        <time>{time(r.started_at)}</time>{' '}
        <strong className={['completed','running','reviewed'].includes(r.state) ? '' : 'text-warn'}>{title(r)}</strong>
        {r.slot && ' · 计划 ' + time(r.slot)}
        {r.mode !== 'timer' && ' · 处理 ' + r.processed + ' 项 · 核验 ' + r.verified + ' 次'}
        {r.retries > 0 && ' · 重试 ' + r.retries + ' 次'}
        {r.mode !== 'timer' && r.finished_at && ' · ' + elapsed(r.started_at, r.finished_at)}
      </summary>
      {hint(r, name) && <p className="muted-small">{hint(r, name)}</p>}
      {[...(r.incidents ?? []), ...r.tasks].sort((a,b) => Date.parse(a.at) - Date.parse(b.at)).map((t, i) =>
        <div className="run-line" key={i}>
          <span>{time(t.at)} · {name(t.account_id)} · {'round' in t && t.round > 0 && '第 ' + t.round + ' 轮 · '}{stepLabel(t.step)}</span>
          {'kind' in t ? <span className={t.kind === 'restored' ? '' : 'text-warn'}>{incidentLabels[t.kind]}</span>
            : <span>{t.outcome === 'verified' && !t.review ? '' : outcomeLabels[t.review || t.outcome] || '待核实'}
              {t.verified_count > 0 && (t.outcome === 'verified' ? '已核验 ' : ' · 核验 ') + t.verified_count + ' 次'}
              {t.issue && ' · ' + issues[t.issue]}</span>}
        </div>)}
    </details>)}
  </div>
}

export function ReportPanel({ status, data, accounts, target, offline, refresh }: {
  status: AutopilotStatus; data: RunMonitor; accounts: AccountConfigItem[]; target: { day: string } | null
  offline: boolean; refresh: () => Promise<void>
}) {
  const [chosen, setChosen] = useState('')
  const [expanded, setExpanded] = useState(false)
  const [report, setReport] = useState<DailyRunReport | null>(null)
  const [error, setError] = useState(false)
  const [version, setVersion] = useState(0)
  const day = chosen || data.day
  const name = (key: string) => accounts.find(a => a.id === key)?.name || key
  useEffect(() => {
    if (target) { setChosen(target.day); setExpanded(true) }
  }, [target])

  const revision = [day, version, status.pending.length, data.progress?.id, data.progress?.processed, data.progress?.incidents?.length,
    data.progress?.retries, ...data.notices.map(n => n.id + n.state)].join('|')
  useEffect(() => {
    const controller = new AbortController()
    const timer = window.setTimeout(() => controller.abort(), 10000)
    let disposed = false
    fetch('/api/autopilot/report?day=' + encodeURIComponent(day), { signal: controller.signal, cache: 'no-store' })
      .then(async res => {
        if (!res.ok) throw new Error()
        const next: DailyRunReport = await res.json()
        if (next.day !== day || !next.totals || !Array.isArray(next.runs)) throw new Error()
        if (!disposed) { setReport(next); setError(false) }
      }).catch(() => { if (!disposed) setError(true) }).finally(() => window.clearTimeout(timer))
    return () => { disposed = true; controller.abort(); window.clearTimeout(timer) }
  }, [revision, day])

  const current = report?.day === day && !error ? report : null
  const counts = current?.totals
  return <section className="card run-panel">
    {offline && <p className="text-warn">连接中断，以下为上次读取的进度。</p>}
    <LiveProgress data={data} status={status} name={name} />
    <div className="card-head">
      <div>
        <h2>每日运行报告</h2>
        <p className="muted-small">本机托管记录 · 北京时间 04:00 换日 · 任务结束后计入，演练除外
          {current && ' · 更新于 ' + time(current.generated_at)}</p>
      </div>
      <div className="toolbar">
        <input type="date" className="input" aria-label="报告游戏日" value={day} max={data.day}
          onChange={e => { setChosen(e.target.value); setExpanded(true) }} />
        {chosen && <button className="btn btn-sm" onClick={() => setChosen('')}>今天</button>}
        <button className="btn btn-sm" onClick={() => { setVersion(v => v + 1); void refresh() }}>刷新日报</button>
      </div>
    </div>
    {error ? <p role="alert" className="text-warn">无法读取运行报告，请检查后台和本地记录。</p> :
      !current || !counts ? <p className="muted-small">正在读取报告…</p> : <>
      {current.warnings.map(w => <p className="text-warn" key={w}>{w}</p>)}
      {!current.runs.length ? <p className="muted-small">本游戏日暂无可显示的托管记录。</p> : <>
        <div className="run-totals">
          <span>运行批次<b>{counts.runs}</b></span><span>完成批次<b>{counts.completed}</b></span>
          <span>核验次数<b>{counts.verified}</b></span><span>重试次数<b>{counts.retries}</b></span>
          <span>异常记录<b className={counts.alerts ? 'text-warn' : ''}>{counts.alerts}</b></span>
          <span>待核实项<b className={counts.pending ? 'text-warn' : ''}>{counts.pending}</b></span>
        </div>
        <div className="run-line">
          <span>处理 {counts.processed} 项 · 跳过或达限 {counts.skipped} 项 · 人工核对 {counts.reviewed} 项</span>
          <button className="btn btn-sm" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
            {expanded ? '收起明细' : '查看账号与任务'}</button>
        </div>
        {expanded && <ReportDetails report={current} name={name} />}
      </>}
    </>}
  </section>
}
