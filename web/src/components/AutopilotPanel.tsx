import { useEffect, useRef, useState } from 'react'
import type { AccountConfigItem, AppConfigPayload, BatchOptions, HealthResponse } from '../types'
import { BatchControls, BatchProgress, defaults, validBatch } from './BatchControls'
import { AutopilotReview, PendingReview } from './AutopilotReview'
import { formatTime } from './DataSource'
import { ReportPanel, outcomeLabels } from './RunMonitor'
import { hasEventRotation } from './EventRotationSettings'
import { activityScope, incomeScope, medicineScope, openingWindow } from './growthPolicy'
import { dailyStepName, dailySteps, hasCertRotation, rewards, stepLabel, type useAutopilot } from './useAutopilot'

interface Props {
  reportTarget: { day: string } | null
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
  health, monitor, onEmergencyChanged, onNavigate, onOpenSettings, reportTarget,
}: Props) {
  const { status, running, unavailable, refresh } = monitor
  const [config, setConfig] = useState<AppConfigPayload | null>(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [submitted, setSubmitted] = useState<string | null>(null)
  const locked = useRef(false)
  const plan = status?.last_plan
  const timer = status?.rotation_timer
  const growthActive = timer?.armed && timer.growth
  const rotationActive = timer?.armed && !timer.growth
  const checkpoint = status?.checkpoint
  const [continuous, setContinuous] = useState(false)
  const [options, setOptions] = useState(defaults)
  const invalid = continuous && !validBatch(options)
  const changed = !!plan?.batch !== continuous || (continuous &&
    (Object.keys(defaults) as (keyof BatchOptions)[]).some(k => plan?.batch?.[k] !== options[k]))
  const pending = status?.pending ?? []
  const accounts = config?.accounts.filter(a => a.enabled && !a.archived) ?? []
  const growthAccount = growthActive ? accounts.find(a => a.id === timer.accounts[0]) : undefined
  const queue = accounts.filter(a => a.autopilot.enabled && a.autopilot.rotate &&
    (a.autopilot.reward_claims.length || hasCertRotation(a.autopilot) || hasEventRotation(a.autopilot) || dailySteps.some(r => a.autopilot.daily[r.id])))
    .sort((a, b) => a.autopilot.rotation_order - b.autopilot.rotation_order)
  const demo = health.forced_demo || health.demo_mode || health.account_count === 0
  const readOnly = health.read_only_mode || status?.read_only_mode || config?.safety.read_only_mode
  const stopped = health.emergency_stop || status?.emergency_stop
  const disabled = busy || running || unavailable || !status
  const blocked = disabled ? '等待当前操作结束并核对状态。'
    : demo ? '样例模式不能实际执行。'
    : stopped ? '已急停，请先核实任务状态。'
    : __LOCAL_EDITION__ ? '本地版只提供策略演练。'
    : readOnly ? '只读模式仅可演练。需要实机执行时，请在设置向导中关闭只读并重新演练。'
    : pending.length ? '请先核实上次执行结果。'
    : timer?.armed && (plan?.growth || plan?.rotation?.mode === 'timed') ? '已有定时轮换或跨天培养授权，取消后才能启用新计划。'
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

  async function perform(job: () => Promise<string>, cancelTimer = false) {
    if (locked.current || (running && !cancelTimer)) return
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

  const run = (id: string, spend: boolean, growthConfirmed: boolean) => {
    if (__LOCAL_EDITION__) return
    if (blocked || !id || plan?.plan_id !== id || locked.current) return
    if (!!plan.growth !== growthConfirmed) return
    setSubmitted(id)
    void perform(async () => {
      const result = await request('/api/autopilot/run', { plan_id: id, confirm: true, confirm_spend: spend,
        confirm_batch: !!plan.batch, confirm_rotation: !!plan.rotation, confirm_growth: growthConfirmed })
      if (plan.growth && result.state === 'armed') return '已提交本号跨天培养授权，请核对下方状态并保持后台运行。'
      return result.state === 'armed' ? '定时轮换已启用。请保持客户端后台运行。' : '执行请求已受理。请查看下方逐项核验结果。'
    })
  }

  const previewAccount = (account: AccountConfigItem, scope: 'reward' | 'daily' | 'growth') => perform(async () => {
    const url = '/api/autopilot/dry-run?' + scope + '_account_id=' + encodeURIComponent(account.id)
    const data = await request(url)
    if (scope === 'growth') return account.name + ' · 已生成跨天培养演练，未操作游戏。'
    return account.name + ' · 已单独演练 ' + data.plan.total_actions + (scope === 'daily' ? ' 项日常' : ' 项领奖') + '，未操作游戏。'
  })

  const previewRotation = (mode: 'now' | 'timed' | 'resume') => perform(async () => {
    const data = await request('/api/autopilot/dry-run?rotation=' + mode)
    return '已演练 ' + data.plan.rotation.queue.length + ' 个账号、' + data.plan.total_actions + ' 项日常，未启动设备。'
  })

  const cancelTimer = () => perform(async () => {
    const data = await request('/api/autopilot/rotation/cancel')
    return data.timer.message
  }, true)

  const resolve = (id: string, applied: boolean) => {
    if (health.demo_mode || health.forced_demo || disabled || !pending.some(record => record.id === id)) return
    void perform(async () => {
      await request('/api/autopilot/resolve', { id, applied, confirm: true })
      return '已记录人工核对结果。请重新演练以核实最新安排。'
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
      {status?.monitor && <ReportPanel status={status} data={status.monitor} target={reportTarget}
        accounts={accounts} offline={unavailable} refresh={refresh} />}
      <section className="card">
        <div className="card-head">
          <div>
            <h2>策略演练</h2>
            <p className="muted-small">
              {__LOCAL_EDITION__ ? '仅在本机推演，不会派发任务或消耗游戏资源。' : '中文官服与 B 服 · 仅日常轮换可按授权自动登录，其他计划请先打开游戏首页。'}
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
            {continuous ? '生成连续演练' : '生成全部演练计划'}
          </button>
          <button className="btn" disabled={busy || running || health.forced_demo} onClick={onOpenSettings}>
            设置账号、设备与日常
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
                  <p className="muted-small">日常安排 · {dailySteps.filter(r => acc.autopilot.daily[r.id])
                    .map(r => dailyStepName(r, acc.autopilot.daily)).join('、') || '未启用'}</p>
                  <p className="muted-small">日常领奖 · {rewards.filter(r => acc.autopilot.reward_claims.includes(r.id))
                    .map(r => r.name).join('、') || '未启用'}</p>
                </div>
                {!continuous && acc.autopilot.enabled && (!!acc.autopilot.reward_claims.length || dailySteps.some(r => acc.autopilot.daily[r.id])) &&
                  <button className="btn btn-sm" disabled={disabled} onClick={() => void previewAccount(acc, 'daily')}>
                    仅演练本号日常
                  </button>}
                {!continuous && acc.autopilot.enabled && acc.autopilot.daily.growth_sanity &&
                  <button className="btn btn-sm" disabled={disabled} onClick={() => void previewAccount(acc, 'growth')}>
                    仅演练本号跨天培养
                  </button>}
                {!continuous && acc.autopilot.enabled && !!acc.autopilot.reward_claims.length &&
                  <button className="btn btn-sm" disabled={disabled} onClick={() => void previewAccount(acc, 'reward')}>
                    仅演练本号领奖
                  </button>}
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

      {growthActive && <section className="card rotation-card">
        <div className="card-head">
          <h2>跨天培养 · {growthAccount ? growthAccount.name : timer.accounts[0]}</h2>
          <span className="tag tag-running">{running ? '执行中' : '等待核对'}</span>
        </div>
        <p className="note-line" role="status">{timer.message}</p>
        {growthAccount && <p className="muted-small">{openingWindow(growthAccount.autopilot.daily)}{medicineScope(growthAccount.autopilot.daily)}不使用源石。</p>}
        {growthAccount && growthAccount.autopilot.daily.growth_activity && <p className="muted-small">{activityScope(growthAccount.autopilot.daily)}</p>}
        {growthAccount?.autopilot.daily.growth_penguin && <p className="muted-small">参考企鹅物流国服样本选关，数据不足时沿用原规则。</p>}
        {growthAccount?.autopilot.daily.growth_income && <p className="muted-small">{incomeScope(growthAccount.autopilot.daily)}</p>}
        <p className="muted-small">
          {timer.next_slot && <>下次核对 {formatTime(timer.next_slot)} · </>}
          授权截止 {formatTime(timer.until)}（本地时间）
        </p>
        <p className="muted-small">每次重新核对开放关卡、库存和当日额度。完成目标、授权到期、配置变化或后台退出后停止。取消后不再提交新动作。</p>
        {!__LOCAL_EDITION__ && <button className="btn btn-danger" disabled={busy}
          onClick={() => void cancelTimer()}>取消跨天培养</button>}
      </section>}

      {config && <section className="card rotation-card">
        <div className="card-head">
          <div>
            <h2>日常轮换 · {queue.length} 个账号</h2>
            <p className="muted-small">{config.rotation.times.length
              ? '北京时间 ' + config.rotation.times.join(' / ') + ' · 授权 ' + config.rotation.days + ' 天'
              : '未设置启动时点'} · 每号每轮最多重试 {config.rotation.retry_limit} 次</p>
          </div>
          <span className={'tag ' + (rotationActive ? 'tag-running' : '')}>{rotationActive ? '定时已启用' : '定时未启用'}</span>
        </div>
        {queue.length ? <ol className="rotation-queue">{queue.map(a =>
          <li key={a.id}><strong>{a.name}</strong><span>{a.autopilot.auto_login ? a.autopilot.launch_instance
            ? '启动实例 ' + a.emulator.instance_index + ' 并登录' : '自动登录' : '仅限首页'}
            {hasCertRotation(a.autopilot) && ' · 凭证商店'}
            {!!a.autopilot.reward_claims.length && ' · 领奖 ' + a.autopilot.reward_claims.length + ' 项'}
            {hasEventRotation(a.autopilot) && ' · ' + a.autopilot.event_name}</span></li>)}</ol>
          : <p className="note-line">请在设置向导中加入策略演练和日常轮换，至少勾选一项日常、领奖、凭证商店或限时活动。每号需要独立的 UID 和设备。</p>}
        {rotationActive && <p className="note-line">下次启动（北京时间） {timer.next_slot?.slice(0, 16).replace('T', ' ')} · 剩余 {timer.remaining} 次</p>}
        <p className="muted-small">卡死检测 {config.rotation.stall_seconds} 秒 · 断线重连{config.rotation.reconnect ? '开启' : '关闭'}
          {' · '}闪退重启{config.rotation.restart_crashed ? '仅限自动登录账号' : '关闭'} · 断点保存{config.rotation.resume_tasks ? '开启' : '关闭'}</p>
        {checkpoint && <div className="panel resume-panel">
          <div><strong>轮换断点</strong>
            {checkpoint.available ? <>
              <p>{accounts.find(a => a.id === checkpoint.account_id)?.name || checkpoint.account_id} · {stepLabel(checkpoint.step)}
                {' · '}待复查 {checkpoint.remaining} 项 · 剩余 {checkpoint.budget} 次提交</p>
              <p className="muted-small">{formatTime(checkpoint.updated)} 保存 · 续跑前重新检查回执和额度。新一轮完整轮换开始后将替换此断点。</p>
            </> : <p className="text-warn">{checkpoint.reason}</p>}
          </div>
          {checkpoint.available && <button className="btn btn-primary" disabled={disabled || continuous || !!stopped}
            onClick={() => void previewRotation('resume')}>演练断点续跑</button>}
        </div>}
        <p className="muted-small">{growthActive ? '跨天培养期间无法启用定时轮换。' : timer?.message} {__LOCAL_EDITION__ ? '本地版仅演练。' : '按顺序逐号执行，退出后台或修改配置会撤销定时授权。'}</p>
        <div className="toolbar">
          <button className="btn" disabled={disabled || continuous || !queue.length} onClick={() => void previewRotation('now')}>演练即时轮换</button>
          <button className="btn" disabled={disabled || continuous || !queue.length || !config.rotation.times.length}
            onClick={() => void previewRotation('timed')}>演练定时轮换</button>
          <button className="btn" disabled={busy || running || health.forced_demo} onClick={onOpenSettings}>设置顺序与时点</button>
          {!__LOCAL_EDITION__ && rotationActive && <button className="btn btn-danger" disabled={busy}
            onClick={() => void cancelTimer()}>取消后续轮换</button>}
        </div>
        {continuous && <p className="text-warn">请先关闭连续演练，再单独演练轮换。</p>}
      </section>}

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
          <p className="muted-small">{running ? status.batch?.waiting_until ? '等待下一轮' : [status.current_account, stepLabel(status.current_step)].filter(Boolean).join(' · ') : formatTime(status.last_run_at)}</p>
          <div className="job-list">
            {status.results.map((result, i) => (
              <div className="plan-row" key={i}>
                <div>
                  <strong>{!!result.round && '第 ' + result.round + ' 轮 · '}{result.account_id} · {stepLabel(result.step)}</strong>
                  <p className="muted-small">{result.message}</p>
                </div>
                <span className={'tag ' + (result.outcome === 'verified' && result.verified_count > 0
                  ? 'tag-success' : ['skipped', 'observed', 'already_claimed'].includes(result.outcome) || result.outcome.startsWith('manual_') ? '' : 'tag-error')}>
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
        <h2>{__LOCAL_EDITION__ ? '演练日志' : '托管日志'}</h2>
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
