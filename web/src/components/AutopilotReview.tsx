import { useEffect, useState } from 'react'
import type { AppConfigPayload, AutopilotAction, AutopilotPlan, PendingAction } from '../types'
import { formatTime } from './DataSource'
import { stepLabel } from './useAutopilot'
import { strategies } from './BatchControls'
import { ACTIVITY_SHOP_OPTIONS, GREEN_CERT_OPTIONS } from './policyOptions'

interface ReviewProps {
  plan: AutopilotPlan
  config: AppConfigPayload
  blocked: string | null
  onRun: (id: string, spend: boolean) => void
}

function allowed(action: AutopilotAction) {
  return action.supported && !action.blocked_reason
}

function describeTargets(action: AutopilotAction) {
  const options = action.step === 'cert_redeem' ? GREEN_CERT_OPTIONS
    : action.step === 'activity_shop_redeem' ? ACTIVITY_SHOP_OPTIONS : []
  return action.targets.map(target => options.find(opt => opt.id === target)?.label ?? target).join('、')
}

export function AutopilotReview({ plan, config, blocked, onRun }: ReviewProps) {
  const [confirming, setConfirming] = useState(false)
  const [spend, setSpend] = useState(false)
  const [consent, setConsent] = useState(false)
  const batch = plan.batch
  const deadline = Date.parse(plan.expires_at)
  const [expired, setExpired] = useState(!(deadline > Date.now()))
  useEffect(() => {
    const timer = window.setTimeout(() => setExpired(true), Math.max(0, deadline - Date.now()))
    return () => window.clearTimeout(timer)
  }, [deadline])

  const actions = plan.actions.filter(allowed)
  const usesResources = actions.some(a => a.spends_currency || a.step === 'sss_delegate' || a.step === 'event_farm')
  const ready = (!batch || consent) && (!usesResources || spend)
  const boundAccount = (a: AutopilotAction) => config.accounts.find(account =>
    account.id === a.account_id && account.enabled && !account.archived && account.autopilot.enabled &&
    !!a.expected_uid && a.expected_uid === account.autopilot.expected_uid &&
    !!a.endpoint && a.endpoint === account.emulator.adb_endpoint,
  )
  const invalid = !plan.plan_id || actions.length !== plan.executable_actions ||
    plan.read_only_mode !== config.safety.read_only_mode ||
    plan.allow_spend_currency !== config.safety.allow_spend_currency ||
    plan.max_actions_per_run !== config.safety.max_actions_per_run ||
    actions.some(a => !boundAccount(a) || (a.spends_currency && !config.safety.allow_spend_currency))
  const reason = blocked ||
    (expired ? '演练已过期，请重新生成计划。' : null) ||
    (invalid ? '账号、设备或授权已变化，请刷新设置并重新演练。' : null) ||
    (!actions.length ? '当前没有可执行项，请检查账号与策略设置。' : null)

  useEffect(() => {
    if (reason) {
      setConfirming(false)
      setSpend(false)
      setConsent(false)
    }
  }, [reason])

  const costs = (action: AutopilotAction) => {
    const policy = boundAccount(action)?.autopilot
    if (!policy) return ''
    if (action.step === 'sss_delegate') return '最多消耗 ' + 2 * (batch?.delegations ?? 1) + ' 张常态事务代理卡'
    if (action.step === 'event_farm') return '只用已解锁的代理指挥，按预设理智成本估算，库存更新后才能再次补货。'
    if (action.step === 'event_clear') {
      return action.method === 'copilot' || policy.copilot_dir
        ? '消耗理智，MAA 作业会自动编队，可能更改游戏内当前编队'
        : '消耗理智，仅使用已解锁的代理指挥'
    }
    if (action.step === 'activity_shop_redeem') return '本批最多消耗 ' + policy.max_event_spend + ' 活动代币'
    if (action.step === 'cert_redeem') return [
      policy.green_cert_mode !== 'off' && '绿票最多消耗 ' + policy.max_green_spend + '，至少保留 ' + policy.green_cert_reserve,
      policy.yellow_cert_mode !== 'off' && '黄票最多消耗 258，至少保留 ' + policy.yellow_cert_reserve,
    ].filter(Boolean).join(' · ')
    return ''
  }

  return (
    <section className="card">
      <div className="card-head">
        <div>
          <h2>{batch ? '连续演练' : '本轮演练'} · {actions.length} / {plan.total_actions} 项可执行</h2>
          {batch && <p>{strategies[batch.strategy]} · 最多 {batch.rounds} 轮 · 间隔 {batch.interval_seconds} 秒 · 最长 {batch.duration_minutes} 分钟</p>}
          <p className="muted-small">
            有效至 {formatTime(plan.expires_at)} · 全部账号合计最多提交 {plan.max_actions_per_run} 次
          </p>
        </div>
        <span className="tag">演练未操作游戏</span>
      </div>
      <div className="job-list">
        {plan.actions.map(action => (
          <div className="plan-row" key={action.account_id + ':' + action.step}>
            <div>
              <strong>{action.account_name} · {action.summary}</strong>
              <p className="muted-small">UID {action.expected_uid || '未绑定'} · 设备 {action.endpoint || '未绑定'}</p>
              {!!action.targets?.length && <p className="note-line">目标 {describeTargets(action)}</p>}
              {action.event_scope && <p className="muted-small">本期活动至 {formatTime(action.event_scope.end)}</p>}
              {action.inventory && <div className="muted-small">
                仓库 {formatTime(action.inventory.at)} · 每种目标 {action.inventory.goal} 件
                {Object.entries(action.inventory.items).map(([stage, item]) =>
                  <p key={stage}>{stage} · {item.name} 库存 {item.stock} · 每次约 {item.cost} 理智</p>)}
              </div>}
              {allowed(action)
                ? <p className="note-line text-warn">{costs(action)}</p>
                : <p className="note-line text-warn">{action.blocked_reason || '未满足执行条件'}</p>}
            </div>
            <span className={allowed(action) ? 'tag tag-running' : 'tag'}>
              {allowed(action) ? '条件满足' : '已拦截'}
            </span>
          </div>
        ))}
      </div>
      {__LOCAL_EDITION__ ? <p className="note-line">本地版仅展示演练结果，不执行计划。</p> : reason ? (
        <p className="note-line text-warn">{reason}</p>
      ) : confirming ? (
        <div className="execution-confirm">
          <strong>即将实际操作游戏</strong>
          <p>请核对上方每个账号、UID、设备与目标。游戏须停留在首页，请勿同时操作设备或启动其他助手。</p>
          {batch && <label className="check-row">
            <input type="checkbox" checked={consent} onChange={e => setConsent(e.target.checked)} />
            同意在上述轮数、时限和总额度内按本地策略自动选择并执行下一项，无需逐轮确认。
          </label>}
          {usesResources && (
            <label className="check-row">
              <input type="checkbox" checked={spend} onChange={e => setSpend(e.target.checked)} />
              我已核对各项消耗，同意按上述范围使用理智、代币、凭证或代理卡。
            </label>
          )}
          <div className="actions">
            <button className="btn btn-danger" disabled={!ready}
              onClick={() => {
                if (deadline > Date.now() && ready) onRun(plan.plan_id, usesResources)
              }}>
              {batch ? '确认启动连续托管' : '确认执行本轮 ' + actions.length + ' 项'}
            </button>
            <button className="btn" onClick={() => { setConfirming(false); setSpend(false); setConsent(false) }}>取消</button>
          </div>
        </div>
      ) : (
        <div className="toolbar" style={{ marginTop: 14 }}>
          <button className="btn btn-primary" onClick={() => setConfirming(true)}>核对并执行…</button>
          <span className="muted-small">{batch?.strategy === 'inspect'
            ? '只查看已确认的页面，需实际操作设备导航。'
            : '只提交演练中可执行的目标。确认后可能消耗游戏资源。'}</span>
        </div>
      )}
    </section>
  )
}

interface PendingProps {
  record: PendingAction
  disabled: boolean
  onResolve: (id: string, applied: boolean) => void
}

export function PendingReview({ record, disabled, onResolve }: PendingProps) {
  const [applied, setApplied] = useState<boolean | null>(null)
  return (
    <div className="panel">
      <strong>{record.account_id} · {stepLabel(record.step)} · {record.target}</strong>
      <p className="muted-small">提交时的区服与 UID {record.owner} · {formatTime(record.created_at)}</p>
      <details>
        <summary>查看提交时记录</summary>
        <pre>{JSON.stringify(record.facts, null, 2)}</pre>
      </details>
      {applied === null ? (
        <div className="actions">
          <button className="btn" disabled={disabled} onClick={() => setApplied(true)}>游戏中已生效</button>
          <button className="btn" disabled={disabled} onClick={() => setApplied(false)}>游戏中未生效</button>
        </div>
      ) : (
        <div className="execution-confirm">
          <p>{applied
            ? '已核实游戏内的结果。将按已生效记录，解除本项锁定。'
            : '确认本项完全未生效。解除锁定后，后续托管可能再次执行该操作。'}</p>
          <div className="actions">
            <button className="btn btn-danger" disabled={disabled}
              onClick={() => onResolve(record.id, applied)}>
              确认记录为{applied ? '已生效' : '未生效'}
            </button>
            <button className="btn" disabled={disabled} onClick={() => setApplied(null)}>返回</button>
          </div>
        </div>
      )}
    </div>
  )
}
