import { useEffect, useRef, useState } from 'react'
import type { AccountConfigItem, AppConfigPayload, BatchOptions, HealthResponse } from '../types'
import { BatchControls, BatchProgress, defaults, validBatch } from './BatchControls'
import { AutopilotReview, PendingReview } from './AutopilotReview'
import { formatTime } from './DataSource'
import { stepLabel, type useAutopilot } from './useAutopilot'

interface Props {
  health: HealthResponse
  monitor: ReturnType<typeof useAutopilot>
  onEmergencyChanged: () => void
  onOpenSettings: () => void
  onNavigate: (tab: 'routine' | 'event') => void
}

const stateLabels: Record<string, string> = {
  idle: '待命', running: '执行中', completed: '执行结束', partial: '部分完成',
  not_executed: '未执行', pending: '待核实', stopped: '已停止', failed: '执行失败',
}
const outcomeLabels: Record<string, string> = {
  observed: '已查看',
  verified: '已核验', partial: '部分完成', pending: '待核实', blocked: '已拦截',
  stopped: '已停止', failed: '失败', skipped: '已跳过',
  manual_applied: '人工确认已生效', manual_not_applied: '人工确认未生效',
}

async function getConfig(signal?: AbortSignal): Promise<AppConfigPayload> {
  const response = await fetch('/api/config', { signal, cache: 'no-store' })
  if (!response.ok) throw new Error('无法读取账号配置。')
  return (await response.json()).config
}

async function request(url: string, payload?: object, method = 'POST') {
  const response = await fetch(url, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: payload ? JSON.stringify(payload) : undefined,
  })
  const data = await response.json()
  if (!response.ok || !data.ok) {
    throw new Error(typeof data.detail === 'string' ? data.detail : '请求未通过，请刷新并核对状态。')
  }
  return data
}

export default function AutopilotPanel({
  health, monitor, onEmergencyChanged, onNavigate, onOpenSettings,
}: Props) {
  const { status, running, unavailable, refresh } = monitor
  const [config, setConfig] = useState<AppConfigPayload | null>(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [submitted, setSubmitted] = useState<string | null>(null)
  const locked = useRef(false)
  const plan = status?.last_plan
  const [continuous, setContinuous] = useState(false)
  const [options, setOptions] = useState(defaults)
  const invalid = continuous && !validBatch(options)
  const changed = !!plan?.batch !== continuous || (continuous &&
    (Object.keys(defaults) as (keyof BatchOptions)[]).some(k => plan?.batch?.[k] !== options[k]))
  const pending = status?.pending ?? []
  const accounts = config?.accounts.filter(a => a.enabled && !a.archived) ?? []
  const demo = health.forced_demo || health.demo_mode || health.account_count === 0
  const readOnly = health.read_only_mode || status?.read_only_mode || config?.safety.read_only_mode
  const stopped = health.emergency_stop || status?.emergency_stop
  const disabled = busy || running || unavailable || !status
  const blocked = disabled ? '等待当前操作结束并核对状态。'
    : demo ? '样例模式不能实际执行。'
    : stopped ? '已急停，请先核实任务状态。'
    : readOnly ? '只读模式仅可演练。需要实机执行时，请在设置向导中关闭只读并重新演练。'
    : pending.length ? '请先核实上次执行结果。'
    : changed || invalid ? '连续设置已变化，请重新演练。'
    : submitted && submitted === plan?.plan_id ? '本次计划已提交。请核实结果，勿重复执行。'
    : null

  useEffect(() => {
    const controller = new AbortController()
    getConfig(controller.signal).then(setConfig).catch(() => {
      if (!controller.signal.aborted) setConfig(null)
    })
    return () => controller.abort()
  }, [health, plan?.plan_id])

  async function perform(job: () => Promise<string>) {
    if (locked.current || running) return
    locked.current = true
    setBusy(true)
    setError(null)
    setMessage(null)
    try {
      setMessage(await job())
    } catch (err) {
      setError(err instanceof Error && !(err instanceof TypeError || err instanceof SyntaxError)
        ? err.message : '请求结果未知。请检查后台和游戏内状态，勿重复提交。')
    } finally {
      await refresh()
      setBusy(false)
      locked.current = false
    }
  }

  const preview = (account?: AccountConfigItem) => perform(async () => {
    if (account) {
      if (demo) throw new Error('样例模式不能修改账号。')
      const current = (await getConfig()).accounts.find(a => a.id === account.id)
      if (!current || JSON.stringify(current) !== JSON.stringify(account)) {
        throw new Error('账号设置已变更，请刷新后重试。')
      }
      await request('/api/accounts/' + encodeURIComponent(account.id) + '/autopilot-policy',
        { ...account.autopilot, enabled: !account.autopilot.enabled }, 'PUT')
      setConfig(await getConfig())
    }
    const data = await request('/api/autopilot/dry-run', continuous ? options : undefined)
    return '已生成 ' + data.plan.total_actions + ' 项演练计划，未操作游戏。'
  })

  const run = (id: string, spend: boolean) => {
    if (__LOCAL_EDITION__) return
    if (blocked || !id || plan?.plan_id !== id || locked.current) return
    setSubmitted(id)
    void perform(async () => {
      await request('/api/autopilot/run', { plan_id: id, confirm: true, confirm_spend: spend, confirm_batch: !!plan.batch })
      return '执行请求已受理。请查看下方逐项核验结果。'
    })
  }

  const resolve = (id: string, applied: boolean) => {
    if (health.demo_mode || health.forced_demo || disabled || !pending.some(record => record.id === id)) return
    void perform(async () => {
      await request('/api/autopilot/resolve', { id, applied, confirm: true })
      return '已记录人工核对结果，未重新执行。下次执行前请重新演练。'
    })
  }

  const reset = () => perform(async () => {
    const data = await request('/api/autopilot/reset-stop')
    if (data.emergency_stop !== false) throw new Error('解除结果待核实，请刷新状态。')
    onEmergencyChanged()
    return '已解除急停，不会自动继续上次任务。'
  })

  return (
    <div className="stack autopilot">
      <section className="card">
        <div className="card-head">
          <div>
            <h2>策略演练</h2>
            <p className="muted-small">
              {__LOCAL_EDITION__ ? '仅在本机推演，不会派发任务或消耗游戏资源。' : '中文官服与 B 服 · 请打开游戏首页，确认后执行。'}
            </p>
          </div>
          <div className="head-tags">
            <span className="tag">{status ? stateLabels[status.state] ?? '状态待核实' : '读取中…'}</span>
            {readOnly && <span className="badge badge-safe">只读模式</span>}
            {stopped && (
              <button className="btn btn-sm" disabled={disabled} onClick={() => void reset()}>
                解除急停锁定
              </button>
            )}
          </div>
        </div>
        {!running && <BatchControls enabled={continuous} onToggle={setContinuous} disabled={disabled}
          value={options} change={setOptions} />}
        <div className="toolbar">
          <button className="btn btn-primary" disabled={disabled || invalid} onClick={() => void preview()}>
            {continuous ? '生成连续演练' : '生成演练计划'}
          </button>
          <button className="btn" disabled={busy || running || health.forced_demo} onClick={onOpenSettings}>
            绑定账号与设备
          </button>
          <button className="btn" onClick={() => onNavigate('routine')}>配置凭证与保全</button>
          <button className="btn" onClick={() => onNavigate('event')}>配置推图与商店</button>
          <button className="btn" disabled={busy} onClick={onEmergencyChanged}>刷新状态</button>
        </div>
        {demo ? (
          <p className="note-line">{health.forced_demo
            ? '独立演示实例无法绑定账号或执行游戏操作。请用 start.bat 打开正式实例。'
            : '请先使用设置向导配置账号，再选择需要演练的策略。'}</p>
        ) : !config ? <p className="note-line">尚未读取账号配置，请刷新状态。</p> : (
          <div className="job-list">
            {accounts.map(acc => (
              <div className="plan-row" key={acc.id}>
                <div>
                  <strong>{acc.name} · {acc.autopilot.enabled ? '已加入演练' : '未加入演练'}</strong>
                  <p className="muted-small">
                    UID {acc.autopilot.expected_uid || '未绑定'} · 设备 {acc.emulator.adb_endpoint || '未绑定'}
                    {' · '}{config.safety.allow_spend_currency ? '允许按额度消费' : '禁止货币消费'}
                  </p>
                </div>
                <button className="btn btn-sm" disabled={disabled || invalid} onClick={() => void preview(acc)}>
                  {acc.autopilot.enabled ? '移出演练' : '加入演练'}
                </button>
              </div>
            ))}
          </div>
        )}
        {message && <p className="note-line" role="status">{message}</p>}
        {error && <p className="alert" role="alert">{error}</p>}
        {status?.last_error && <p className="text-warn">{status.last_error}</p>}
      </section>

      {!running && !!pending.length && (
        <section className="card">
          <h2>待核实 · {pending.length} 项</h2>
          <p className="note-line text-warn">
            请先检查游戏内结果、余额或关卡进度。无法判断时保留锁定，避免重复消费。
          </p>
          <div className="job-list">
            {pending.map(record => (
              <PendingReview key={record.id} record={record} disabled={disabled || health.demo_mode || health.forced_demo} onResolve={resolve} />
            ))}
          </div>
        </section>
      )}

      {status?.batch && <BatchProgress batch={status.batch} running={running} refresh={refresh} />}
      {status && (running || status.results.length > 0) && (
        <section className="card">
          <h2>{running ? '执行进度' : '上次结果'}</h2>
          <p className="muted-small">{running ? status.batch?.waiting_until ? '等待下一轮' : stepLabel(status.current_step) : formatTime(status.last_run_at)}</p>
          <div className="job-list">
            {status.results.map((result, i) => (
              <div className="plan-row" key={i}>
                <div>
                  <strong>{!!result.round && '第 ' + result.round + ' 轮 · '}{result.account_id} · {stepLabel(result.step)}</strong>
                  <p className="muted-small">{result.message}</p>
                </div>
                <span className={'tag ' + (result.outcome === 'verified' && result.verified_count > 0
                  ? 'tag-success' : ['skipped', 'observed'].includes(result.outcome) || result.outcome.startsWith('manual_') ? '' : 'tag-error')}>
                  {result.outcome === 'verified' && !result.verified_count
                    ? '待核实' : outcomeLabels[result.outcome] ?? '待核实'}
                  {result.verified_count > 0 && ' · 核验 ' + result.verified_count + ' 次'}
                </span>
              </div>
            ))}
          </div>
        </section>
      )}

      {plan && config && !running && (
        <AutopilotReview key={plan.plan_id} plan={plan} config={config} blocked={blocked} onRun={run} />
      )}

      <section className="card">
        <h2>托管日志</h2>
        <div className="log-box" style={{ marginTop: 12 }}>
          {status?.logs.length ? status.logs.map((entry, idx) => (
            <div className={'log-line log-' + entry.level} key={idx}>
              <span>{formatTime(entry.time)}</span> {entry.message}
            </div>
          )) : <span className="muted-small">暂无日志</span>}
        </div>
      </section>
    </div>
  )
}
