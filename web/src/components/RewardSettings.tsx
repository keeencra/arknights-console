import type { AccountConfigItem, RewardEvent } from '../types'
import { rewards } from './useAutopilot'

type Policy = AccountConfigItem['autopilot']

export function rewardError(policy: Policy) {
  if (!policy.reward_claims.includes('event')) return
  const event = policy.reward_event
  if (!event.name.trim()) return '请填写活动全名，领取前会核对游戏内标题。'
  if (!event.starts_at || !event.ends_at || event.starts_at >= event.ends_at)
    return '请按北京时间填写活动领奖期，开始时间须早于截止时间。'
}

export function RewardSettings({ account, update }: {
  account: AccountConfigItem
  update: (policy: Policy) => void
}) {
  const p = account.autopilot
  const selected = p.reward_claims
  const event = p.reward_event
  const disabled = !account.enabled || account.archived
  const change = (patch: Partial<RewardEvent>) => update({ ...p, reward_event: { ...event, ...patch } })
  const issue = rewardError(p)
  return <section className="reward-settings">
    <div className="card-head">
      <h3>日常领奖 · {account.name}</h3>
      <span className="tag">已选 {new Set(selected).size} / {rewards.length}</span>
    </div>
    <p className="muted-small">托管收尾时按顺序检查。每类每个游戏日最多领取一次，北京时间 04:00 重置。</p>
    <div className="reward-options">
      {rewards.map(({ id, name, hint }) => <label key={id}>
        <input type="checkbox" checked={selected.includes(id)} disabled={disabled}
          onChange={e => update({ ...p, reward_claims: e.target.checked
            ? [...selected, id] : selected.filter(key => key !== id) })} />
        <span><strong>{name}</strong><small>{hint}</small></span>
      </label>)}
    </div>
    {selected.includes('event') && <div className="reward-calendar">
      <div className="card-head">
        <strong>活动领奖期 · 北京时间</strong>
        {p.event_name.trim() && p.event_rotation.starts_at && p.event_rotation.stages_end &&
          <button type="button" className="btn btn-sm" disabled={disabled}
            onClick={() => change({ name: p.event_name.trim(), starts_at: p.event_rotation.starts_at,
              ends_at: p.event_rotation.stages_end })}>填入本号活动作战期</button>}
      </div>
      <div className="form-grid">
        <label className="field"><span className="label">活动全名</span>
          <input className="input" value={event.name} maxLength={64} disabled={disabled}
            placeholder="与游戏内标题一致" onChange={e => change({ name: e.target.value })} />
        </label>
        <label className="field"><span className="label">开放领取</span>
          <input className="input" type="datetime-local" value={event.starts_at} disabled={disabled}
            onChange={e => change({ starts_at: e.target.value })} />
        </label>
        <label className="field"><span className="label">截止领取</span>
          <input className="input" type="datetime-local" value={event.ends_at} disabled={disabled}
            onChange={e => change({ ends_at: e.target.value })} />
        </label>
      </div>
      {issue && <p className="muted-small text-warn" role="status">{issue}</p>}
      <p className="muted-small">请按公告核对领奖截止时间。仅领取免费任务奖励，不会开启推图或兑换。</p>
    </div>}
    <p className="muted-small">
      {!p.enabled ? '加入策略演练后可预览本号领奖。' : p.rotate ? '勾选项已纳入本号即时和定时轮换。' : '加入日常轮换后，勾选项会随本号运行。'}
      {__LOCAL_EDITION__ ? '本地版仅演练。' : '实机需本号独立 MAA 模板和本轮确认。'}
    </p>
  </section>
}
