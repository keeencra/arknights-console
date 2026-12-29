import type { AccountConfigItem } from '../types'
import { materialFarmName } from './useAutopilot'
import { activityShop, independentShop, shopConflict } from './growthPolicy'

type Policy = AccountConfigItem['autopilot']
type Schedule = Policy['event_rotation']

export const hasEventRotation = (p: Policy) => p.event_rotation.enabled && (
  (p.allow_event_clear && p.event_clear_mode !== 'off') ||
  (p.allow_activity_shop && p.activity_shop_mode !== 'off')
)

export function eventError(p: Policy, stages: string[]) {
  if ((p.daily.growth_event_items?.length || activityShop(p.daily)) && independentShop(p)) return shopConflict
  if (p.daily.growth_event_items?.some(name => p.activity_shop_excluded?.some(
    item => item.normalize('NFKC').replace(/\s/g, '') === name)))
    return '专项兑换商品在活动商店排除名单中，请核对授权。'
  const s = p.event_rotation
  if (!s.enabled) return
  if (!p.event_name.trim() || !hasEventRotation(p)) return '请填写活动名称，并开启活动推图或活动商店兑换。'
  if (!s.starts_at || !(s.starts_at < s.stages_end && s.stages_end <= s.shop_end))
    return '请按北京时间填写三个时间。关卡关闭须晚于活动开始，关店时间不能早于关卡关闭。'
  if (p.allow_event_clear && p.event_clear_mode !== 'off') {
    if (!stages.length || stages.some(stage => !/^[A-Z][A-Z0-9]{0,7}-(?:(?:S|EX)-)?[0-9]{1,3}$/.test(stage)))
      return '请按顺序填写完整的活动关卡编号，例如 AB-1、AB-EX-1。'
    if (p.event_clear_mode === 'daily_cap' && !p.max_auto_stages_per_day)
      return '请填写每日活动作战上限，或关闭活动推图。'
  }
  if (p.allow_activity_shop && p.activity_shop_mode !== 'off' && (!p.max_event_spend || !p.activity_shop_items.length))
    return '活动兑换需要选择商品品类，并填写活动币上限。'
  if (s.farm_runs && (!p.allow_event_clear || p.event_clear_mode === 'off' ||
    !p.event_clear_tiers.includes('normal') || !stages.includes(s.farm_stage) ||
    !/^[A-Z][A-Z0-9]{0,7}-[0-9]{1,3}$/.test(s.farm_stage)))
    return '刷材料需要开启推图、勾选普通区，并从推图清单中指定一个普通关卡。'
  if (!Number.isInteger(s.farm_runs) || s.farm_runs < 0 || s.farm_runs > 50)
    return '每日活动刷材料场次请填 0 至 50 的整数。'
}

function beijing(iso: string) {
  return new Date(Date.parse(iso) + 8 * 3600000).toISOString().slice(0, 16)
}

export function EventRotationSettings({ policy: p, update, preset }: {
  policy: Policy
  update: (p: Policy) => void
  preset?: { name?: string; start?: string; end?: string; rows: { stage: string; name: string }[] }
}) {
  const s = p.event_rotation
  const change = (next: Partial<Schedule>) => update({ ...p, event_rotation: { ...s, ...next } })
  const time = (key: 'starts_at' | 'stages_end' | 'shop_end', label: string) =>
    <label className="field"><span className="label">{label}</span>
      <input className="input" type="datetime-local" value={s[key]} onChange={e => change({ [key]: e.target.value })} />
    </label>
  const match = preset?.name && preset.name === p.event_name.trim() ? preset : undefined
  const battles = p.allow_event_clear && p.event_clear_mode !== 'off'
  const shop = p.allow_activity_shop && p.activity_shop_mode !== 'off'
  const normal = [p.daily.material_farm && materialFarmName(p.daily, p.daily.material_stage),
    p.daily.sanity_clear && p.daily.sanity_stage].filter(Boolean)
  return <div className="panel rotation-settings event-rotation">
    <div className="card-head">
      <h3>日常轮换 · 限时活动</h3>
      <label className="check-row">
        <input type="checkbox" checked={s.enabled} onChange={e => change({ enabled: e.target.checked })} />
        本期活动加入日常轮换
      </label>
    </div>
    {!s.enabled ? <p className="muted-small">开启后，可按活动时间推图、代理刷材料和兑换商品。关卡关闭后恢复本号常规刷图。</p> : <>
      <p className="muted-small">按北京时间填写，独立于上方的进度记录。请核对游戏内公告，兑换时会比对关店时间。</p>
      {match?.start && match.end && <button type="button" className="btn btn-sm"
        onClick={() => change({ starts_at: beijing(match.start!), stages_end: beijing(match.end!) })}>
        从本地 MAA 预设填入作战时间
      </button>}
      <div className="form-grid">
        {time('starts_at', '活动开始')}
        {time('stages_end', '关卡关闭')}
        {time('shop_end', '商店关闭')}
      </div>
      {(battles || s.farm_runs > 0) && <div className="form-grid">
        <label className="field"><span className="label">材料关卡 · 普通区</span>
          <input className="input" list="event-farm-stages" value={s.farm_stage} maxLength={12} placeholder="例如 AB-1"
            onChange={e => change({ farm_stage: e.target.value.trim().toUpperCase() })} />
          <datalist id="event-farm-stages">{match?.rows.map(r => <option key={r.stage} value={r.stage}>{r.name}</option>)}</datalist>
        </label>
        <label className="field"><span className="label">每日代理场次 · 0 关闭</span>
          <input className="input" type="number" min={0} max={50} value={s.farm_runs}
            onChange={e => change({ farm_runs: Number(e.target.value) })} />
        </label>
      </div>}
      <div className="event-routing">
        <div><strong>活动作战</strong><span>{battles ? <>
          按清单推图{s.farm_runs > 0 && '，再代理本期已核实三星的指定关卡'}。
          {p.event_clear_mode === 'daily_cap' && '合计每天最多 ' + p.max_auto_stages_per_day + ' 场。'}
          每场最多 {p.daily.sanity_cost_limit} 理智，保留 {p.daily.sanity_reserve}。
        </> : '未开启推图，常规刷图照常执行。'}</span></div>
        <div><strong>商店兑换</strong><span>{shop ? '持续至关店。每游戏日最多用 ' + p.max_event_spend + ' 活动币，同名商品限一笔。' : '未开启活动商品兑换。'}</span></div>
        {battles && <div><strong>常规刷图</strong><span>活动作战期间暂停。{normal.length
          ? '关卡关闭' + (shop && p.post_shop_clear_action === 'restore_normal' ? '或确认全店售罄' : '') + '后，下一轮恢复 ' + normal.join('、') + '。'
          : '本号尚未设置要恢复的常规关卡。'}</span></div>}
      </div>
      {(!p.enabled || !p.rotate) && <p className="text-warn">本号尚未加入日常轮换，请在设置向导中开启。</p>}
    </>}
  </div>
}
