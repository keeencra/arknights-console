import type { AccountConfigItem, RotationSettings } from '../types'

function within(n: number, min: number, max: number) {
  return Number.isInteger(n) && n >= min && n <= max
}

export function rotationError(s: RotationSettings, account?: AccountConfigItem) {
  if (s.times.some(t => !/^([01]\d|2[0-3]):[0-5]\d$/.test(t)) || new Set(s.times).size !== s.times.length)
    return '请填写不重复的轮换时点，或移除空时点。'
  if (!within(s.days, 1, 7) || !within(s.retry_limit, 0, 3) || !within(s.retry_delay_seconds, 5, 120))
    return '请核对授权天数（1–7）、重试次数（0–3）和首次等待秒数（5–120）。'
  if (!within(s.stall_seconds, 20, 300)) return '卡死检测时间应为 20 至 300 秒的整数。'
  if (account) {
    const { autopilot: p, emulator: e } = account
    if (!within(p.rotation_order, 1, 999)) return '轮换顺序应是 1 至 999 的整数。'
    if (p.rotate && p.launch_instance && (!p.auto_login || !['ldplayer', 'mumu12'].includes(e.type)
      || !e.install_dir?.trim() || e.instance_index == null || !within(e.instance_index, 0, 9999))) {
      return '启动模拟器需要选择 MuMu 12 或雷电，填写安装目录与实例编号，并开启自动登录。'
    }
  }
}

export function RotationAccount({ account, update }: {
  account: AccountConfigItem
  update: (patch: Partial<AccountConfigItem>) => void
}) {
  const { autopilot: p, emulator: e } = account
  const disabled = !account.enabled || account.archived || !p.enabled
  const launchable = ['mumu12', 'ldplayer'].includes(e.type)
  const change = (patch: Partial<typeof p>) => update({ autopilot: { ...p, ...patch } })
  return <section className="rotation-account">
    <h3>日常轮换 · {account.name}</h3>
    <div className="form-checks">
      <label className="check-row">
        <input type="checkbox" checked={p.rotate} disabled={disabled}
          onChange={ev => change({ rotate: ev.target.checked })} />加入日常轮换
      </label>
      {p.rotate && <label className="check-row">
        <input type="checkbox" checked={p.auto_login} disabled={disabled}
          onChange={ev => change({ auto_login: ev.target.checked, launch_instance: false })} />启动游戏并自动登录
      </label>}
      {p.rotate && p.auto_login && (launchable || p.launch_instance) && <label className="check-row">
        <input type="checkbox" checked={p.launch_instance} disabled={disabled}
          onChange={ev => change({ launch_instance: ev.target.checked })} />离线时启动指定模拟器
      </label>}
    </div>
    {p.rotate && <div className="form-grid">
      <label className="field"><span className="label">轮换顺序（数字小的在前）</span>
        <input type="number" className="input" min={1} max={999} disabled={disabled} value={p.rotation_order || ''}
          onChange={ev => change({ rotation_order: ev.target.valueAsNumber })} />
      </label>
      {p.launch_instance && <>
        <label className="field"><span className="label">模拟器安装目录</span>
          <input className="input" value={e.install_dir ?? ''} disabled={disabled} placeholder="安装目录绝对路径"
            onChange={ev => update({ emulator: { ...e, install_dir: ev.target.value.trim() || null } })} />
        </label>
        <label className="field"><span className="label">实例编号</span>
          <input className="input" type="number" min={0} max={9999} disabled={disabled} value={e.instance_index ?? ''}
            onChange={ev => update({ emulator: { ...e, instance_index: ev.target.value === '' ? null : ev.target.valueAsNumber } })} />
        </label>
      </>}
    </div>}
    <p className="muted-small">{disabled ? '先将本号加入策略演练。' : '请勾选日常、领奖，或在凭证商店和限时活动中设置轮换。顺序相同时按账号列表排列。'}
      {p.rotate && (p.auto_login ? ' 仅复用绑定设备上的登录状态，不输入密码或切号。遇到验证或 UID 不符即停。' : ' 执行时须停留在绑定角色的游戏首页。')}</p>
  </section>
}

export function RotationSchedule({ value: s, change }: {
  value: RotationSettings; change: (v: RotationSettings) => void
}) {
  const number = (key: 'days' | 'retry_limit' | 'retry_delay_seconds' | 'stall_seconds', label: string, min: number, max: number) =>
    <label className="field"><span className="label">{label}</span>
      <input className="input" type="number" min={min} max={max}
        value={Number.isFinite(s[key]) ? s[key] : ''}
        onChange={ev => change({ ...s, [key]: ev.target.valueAsNumber })} />
    </label>
  return <section className="panel rotation-settings">
    <h3>定时启动与重试 · 全部轮换账号</h3>
    <p className="muted-small">按北京时间设置每天的启动时点，最多 6 个。留空只做即时轮换。保存不会自动启动或修改 Windows 计划任务。</p>
    <div className="rotation-times">
      {s.times.map((time, i) => <div key={i}>
        <input aria-label={'启动时点 ' + (i + 1)} type="time" className="input" value={time}
          onChange={ev => change({ ...s, times: s.times.map((t, j) => j === i ? ev.target.value : t) })} />
        <button className="btn btn-sm" aria-label={'移除时点 ' + (i + 1)}
          onClick={() => change({ ...s, times: s.times.filter((_, j) => j !== i) })}>移除</button>
      </div>)}
      <button className="btn btn-sm" disabled={s.times.length >= 6}
        onClick={() => change({ ...s, times: [...s.times, ''] })}>添加时点</button>
    </div>
    <div className="form-grid">
      {number('days', '授权天数（1–7）', 1, 7)}
      {number('retry_limit', '每号每轮重试次数（0–3）', 0, 3)}
      {number('retry_delay_seconds', '首次等待秒数（5–120）', 5, 120)}
      {number('stall_seconds', '卡死检测秒数（20–300）', 20, 300)}
    </div>
    <h3>异常恢复与断点</h3>
    <div className="form-checks">
      <label className="check-row"><input type="checkbox" checked={s.reconnect}
        onChange={e => change({ ...s, reconnect: e.target.checked })} />断线后重连绑定设备或游戏</label>
      <label className="check-row"><input type="checkbox" checked={s.restart_crashed}
        onChange={e => change({ ...s, restart_crashed: e.target.checked })} />闪退后重启游戏</label>
      <label className="check-row"><input type="checkbox" checked={s.resume_tasks}
        onChange={e => change({ ...s, resume_tasks: e.target.checked })} />保存未完成任务，支持断点续跑</label>
    </div>
    <p className="muted-small">闪退重启仅限已授权自动登录的账号，每号每轮至多一次。只在桌面确认游戏已退出时启动，不强制关闭卡死的应用。</p>
    <p className="muted-small">连接、读取、重连与重启共用重试次数。{s.retry_limit > 0 && s.retry_limit <= 3 && Number.isFinite(s.retry_delay_seconds) &&
      '依次等待 ' + Array.from({ length: s.retry_limit }, (_, i) => (i + 1) * s.retry_delay_seconds).join('、') + ' 秒。'}结果待核实的操作不会重放。</p>
    {(s.reconnect || s.restart_crashed) && s.retry_limit === 0 && <p className="text-warn">重试次数为 0，无法自动重连或重启。</p>}
    {s.resume_tasks && <p className="muted-small">只保留最近一次轮换的断点。任务中断后，在台账中重新演练并确认，沿用原批次剩余额度。</p>}
    <p className="note-line">{__LOCAL_EDITION__ ? '本地版仅生成轮换演练。' : '保存后到「任务 → 演练与台账」单独演练并确认。后台需保持运行，重启后须重新授权。'}</p>
    {rotationError(s) && <p className="text-warn">{rotationError(s)}</p>}
  </section>
}
