import { useState } from 'react'
import type { AutopilotStatus, BatchDecision, BatchOptions } from '../types'
import { formatTime } from './DataSource'
import { dailySteps, rewards, stepLabel } from './useAutopilot'

export const defaults: BatchOptions = {
  rounds: 4, interval_seconds: 60, duration_minutes: 60, strategy: 'progress',
  scan_event: false, delegations: 1, farm_limit: 0,
}
export const strategies = { progress: '任务进度优先', materials: '材料缺口优先', ordered: '按配置顺序', inspect: '仅识别进度' }
const fields = [
  ['rounds', '最多轮数', 2, 24], ['interval_seconds', '轮间等待（秒）', 5, 3600],
  ['duration_minutes', '最长时间（分钟）', 1, 360],
  ['delegations', '每号保全委托上限', 1, 12], ['farm_limit', '每号代理补货上限', 0, 24],
] as const

export function validBatch(options: BatchOptions) {
  return fields.every(([key, , min, max]) => Number.isInteger(options[key]) && options[key] >= min && options[key] <= max)
}

function Decisions({ rows }: { rows: BatchDecision[] }) {
  if (!rows.length) return null
  return <div className="table-scroll"><table className="shop-table">
    <thead><tr><th>轮次</th><th>账号</th><th>操作</th><th>目标</th><th>选择依据</th></tr></thead>
    <tbody>{rows.map((d, i) => <tr key={i}>
      <td>{d.round}</td><td>{d.account_id}</td><td>{stepLabel(d.step)}</td><td>{d.target}</td><td>{d.reason}</td>
    </tr>)}</tbody>
  </table></div>
}

export function BatchControls({ enabled, onToggle, value, change, disabled }: {
  enabled: boolean; onToggle: (enabled: boolean) => void; value: BatchOptions
  change: (options: BatchOptions) => void; disabled: boolean
}) {
  const [sample, setSample] = useState<{ options: BatchOptions; rows: BatchDecision[] } | null>(null)
  const [error, setError] = useState(false)
  const [loading, setLoading] = useState(false)
  const inspect = value.strategy === 'inspect'
  async function simulate() {
    setError(false)
    setLoading(true)
    setSample(null)
    try {
      const res = await fetch('/api/autopilot/simulate', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value),
      })
      if (!res.ok) throw new Error()
      const data = await res.json()
      setSample({ options: value, rows: data.decisions })
    } catch { setError(true) }
    finally { setLoading(false) }
  }

  return <div className="batch-options">
    <label className="check-row"><input type="checkbox" checked={enabled} disabled={disabled}
      onChange={e => onToggle(e.target.checked)} /><strong>连续演练</strong></label>
    <span className="muted-small">{enabled ? '比较多轮策略，查看预计消耗与停止条件。' : '默认演练一轮'}</span>
    {enabled && <>
      <div className="form-grid">
        <label className="field">本地策略
          <select className="input" disabled={disabled} value={value.strategy}
            onChange={e => {
              const strategy = e.target.value as BatchOptions['strategy']
              change(strategy === 'inspect'
                ? { ...value, strategy, farm_limit: 0, delegations: 1, scan_event: false }
                : { ...value, strategy })
            }}>
            {Object.entries(strategies).map(([id, label]) => <option value={id} key={id}>{label}</option>)}
          </select>
        </label>
        {fields.filter(([key]) => !inspect || (key !== 'delegations' && key !== 'farm_limit')).map(([key, label, min, max]) => <label className="field" key={key}>{label}
          <input type="number" className="input" min={min} max={max} disabled={disabled}
            value={Number.isFinite(value[key]) ? value[key] : ''}
            onChange={e => change({ ...value, [key]: e.target.valueAsNumber })} />
        </label>)}
      </div>
      {inspect ? <p className="muted-small">只进入已授权的活动和保全页面，每号各查看一次，读完即停。需要操作设备导航，不推图、不兑换、不委托。结果见「作战档案 → 游戏进度」。</p> : <>
      <label className="check-row"><input type="checkbox" checked={value.scan_event} disabled={disabled}
        onChange={e => change({ ...value, scan_event: e.target.checked })} />首轮查看活动任务和蚀刻章，不领取奖励</label>
      <p className="muted-small">每轮每号最多执行一项，兑换清单只执行一次。保全每次需 2 张代理卡，补货填 0 即关闭。缺少排序依据时按原顺序推图。{value.strategy === 'progress' && '进度优先会跳过普通任务已完成或详情明确已通关的关卡。'}
        {value.strategy !== 'ordered' && '保全重置前 24 小时优先复核报酬。'}
        每批每项日常最多检查一次。含作战和领奖全部独立执行至少需要 {dailySteps.length + rewards.length} 轮。按总预算培养时，干员和模组合并为一项。每场战斗单独占用提交额度。</p>
      {value.farm_limit > 0 && <p className="note-line text-warn">补货消耗理智。仅限演练时已核实三星的普通关，每次作战后需更新仓库才能继续补货。</p>}
      </>}
      {!validBatch(value) && <p role="alert" className="text-warn">请填写范围内的整数。{fields.map(([, label, min, max]) => label + ' ' + min + '–' + max).join('，')}</p>}
      <div className="toolbar">
        <button className="btn btn-sm" disabled={disabled || loading || !validBatch(value)} onClick={simulate}>
          {loading ? '推演中…' : '用模拟数据推演'}</button>
        <span className="muted-small">只展示模拟顺序，不连接设备或生成执行授权。</span>
      </div>
      {error && <p role="alert" className="text-warn">推演失败，请核对参数与后台连接。</p>}
      {sample?.options === value && <>
        <p className="note-line">{inspect ? '模拟号 · 已启用活动与保全页面查看。' : '模拟号 · AB-1 至 AB-3 分别缺 20、49、80 件。假定每关一次通过，忽略战斗耗时。'}</p>
        <Decisions rows={sample.rows} />
      </>}
    </>}
  </div>
}

export function BatchProgress({ batch, running, refresh }: {
  batch: NonNullable<AutopilotStatus['batch']>; running: boolean; refresh: () => Promise<void>
}) {
  const [error, setError] = useState(false)
  const [busy, setBusy] = useState(false)
  async function finish() {
    setBusy(true)
    setError(false)
    try {
      const response = await fetch('/api/autopilot/finish', { method: 'POST' })
      if (!response.ok) throw new Error()
    } catch { setError(true) }
    finally { await refresh(); setBusy(false) }
  }
  return <section className="card">
    <div className="card-head">
      <div><h2>{running ? '连续托管' : '上次连续托管'} · 第 {batch.round} / {batch.rounds} 轮</h2>
        <p className="muted-small">{strategies[batch.strategy]} · 剩余 {batch.remaining} 次提交 · 时限 {formatTime(batch.ends_at)}</p>
      </div>
      {running && <button className="btn" onClick={finish} disabled={busy || batch.finishing}>
        {batch.finishing ? '正在收尾' : '完成当前项后结束'}</button>}
    </div>
    {running && batch.waiting_until && <p>下一轮预计 {formatTime(batch.waiting_until)} 开始</p>}
    {error && running && <p role="alert" className="text-warn">停止请求待核实，请刷新状态。</p>}
    {batch.reason && <p>{batch.reason}</p>}
    <Decisions rows={batch.decisions} />
  </section>
}
