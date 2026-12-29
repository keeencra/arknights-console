import { useEffect, useState } from 'react'
import { saveOperations, useOperations } from './useOperations'
import { GREEN_CERT_OPTIONS } from './policyOptions'
import { ExportSource, formatTime } from './DataSource'
import { SchedulerPanel } from './SchedulerPanel'
import { RiicReview, type RiicResult } from './RiicReview'
import { Changes, Mastery, RosterFile } from './RiicTools'
import { useSkland } from './SklandDesk'
import { RiicDevice } from './RiicDevice'
import type { Open } from './Terminal'
import type {
  AccountConfigItem,
  HealthResponse,
  ScheduledTasks,
  ScheduleTime,
} from '../types'

function ResetTime({ until }: { until?: string }) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [])
  if (!until) return null
  const seconds = Math.ceil((Date.parse(until) - now) / 1000)
  const minutes = Math.floor(seconds / 60)
  return <div className={minutes <= 1440 ? 'text-warn' : 'muted-small'}>
    {seconds > 0 ? '重置还剩 ' + Math.floor(minutes / 1440) + ' 天 ' + Math.floor(minutes % 1440 / 60)
      + ' 小时 ' + minutes % 60 + ' 分 ' + seconds % 60 + ' 秒' : '周期已重置，刷新后核对进度'}
  </div>
}

type Policy = AccountConfigItem['autopilot']
const firstTier = GREEN_CERT_OPTIONS.filter(x => x.id.startsWith('tier1_')).map(x => x.id)
const GREEN_PRESETS: Record<string, string[]> = {
  off: [],
  draws: ['tier1_headhunt', 'tier1_orundum'],
  permits: ['tier1_headhunt', 'tier1_orundum', 'tier1_recruit'],
  tier1: firstTier,
  tier1_tier2: [...firstTier, 'tier2_headhunt', 'tier2_recruit'],
  materials: [...firstTier, 'tier2_headhunt', 'tier2_recruit', 'tier2_t3_materials'],
  all: GREEN_CERT_OPTIONS.map((x) => x.id),
}

function lastTier(p: Policy) {
  return Math.min(p.green_cert_max_tier, p.green_cert_mode === 'tier1' ? 1 : p.green_cert_mode === 'tier1_tier2' ? 2 : 3)
}

function activeGreen(p: Policy) {
  return GREEN_CERT_OPTIONS.filter(x => p.green_cert_mode !== 'off' &&
    Number(x.id[4]) <= lastTier(p) && p.green_cert_items.includes(x.id))
}

function GreenControls({ p, change }: { p: Policy; change: (p: Policy) => void }) {
  const tier = lastTier(p)
  const enabled = p.green_cert_mode !== 'off'
  const selected = activeGreen(p)
  const preset = enabled ? Object.keys(GREEN_PRESETS).find(key => {
    const items = GREEN_PRESETS[key]
    return items.length && items.length === p.green_cert_items.length &&
      items.every(id => p.green_cert_items.includes(id)) && Math.max(...items.map(id => Number(id[4]))) === tier
  }) ?? 'custom' : 'off'
  function choose(key: string) {
    const items = key === 'custom' ? [] : GREEN_PRESETS[key]
    const mode = key === 'off' || key === 'tier1' || key === 'tier1_tier2' || key === 'all' ? key : 'custom'
    change({ ...p, green_cert_mode: mode, green_cert_items: items,
      green_cert_max_tier: key === 'custom' || key === 'off' ? tier : Math.max(...items.map(id => Number(id[4]))) })
  }
  return <div className="green-controls">
    <div className="card-head"><h3>绿票 · 兑换范围</h3><span className="tag">{enabled ? '范围内已选 ' + selected.length + ' 类' : '不自动买'}</span></div>
    <div className="form-grid">
      <label className="field"><span className="label">绿票商店快捷预设</span>
        <select className="input" value={preset} onChange={e => choose(e.target.value)}>
          <option value="off">不自动买</option>
          <option value="draws">一层只换寻访和合成玉</option>
          <option value="permits">一层寻访、合成玉和公招</option>
          <option value="tier1">一层支持品类全选</option>
          <option value="tier1_tier2">一层全选＋二层寻访和公招</option>
          <option value="materials">以上再加二层蓝材料</option>
          <option value="all">一至三层支持品类全选</option>
          <option value="custom">{preset === 'custom' ? '自定义逐项勾选' : '清空后逐项勾选'}</option>
        </select></label>
      <label className="field"><span className="label">最高兑换层</span>
        <select className="input" value={tier} disabled={!enabled}
          onChange={e => change({ ...p, green_cert_max_tier: Number(e.target.value), green_cert_mode: 'custom' })}>
          <option value={1}>只到一层</option><option value={2}>最多到二层</option><option value={3}>最多到三层</option>
        </select></label>
      <label className="field"><span className="label">每种商品换多少</span>
        <select className="input" value={p.green_cert_quantity} disabled={!enabled}
          onChange={e => change({ ...p, green_cert_quantity: e.target.value as Policy['green_cert_quantity'] })}>
          <option value="stock">预算内优先换完限量库存</option><option value="single">每种只换一份</option>
        </select></label>
      <label className="field"><span className="label">{p.cert_rotation ? '每游戏月' : '每批'}最多几种（0 不限）</span>
        <input className="input" type="number" min={0} max={100} value={p.green_cert_count_limit} disabled={!enabled}
          onChange={e => change({ ...p, green_cert_count_limit: Number(e.target.value) })} /></label>
    </div>
    {enabled && <>
      <p className="muted-small">同层同名计一种，只下一单。限量库存无法核实、整单超预算或位于三层时最多换一份。只买已解锁且勾选的商品。</p>
      <div className="green-tiers">
        {['一层', '二层', '三层'].map((name, index) => {
          const outside = index + 1 > tier
          const options = GREEN_CERT_OPTIONS.filter(x => x.id.startsWith('tier' + (index + 1) + '_'))
          const count = options.filter(x => p.green_cert_items.includes(x.id)).length
          return <fieldset key={name} disabled={outside}>
            <legend>{name} <span>{outside ? '已暂停' : '已选 ' + count + ' / ' + options.length}</span></legend>
            <div className="form-checks">
              {options.map(({ id, label }) => <label className="check-row" key={id}>
                <input type="checkbox" checked={p.green_cert_items.includes(id)}
                  onChange={e => change({ ...p, green_cert_mode: 'custom', green_cert_max_tier: tier,
                    green_cert_items: e.target.checked ? [...p.green_cert_items, id] : p.green_cert_items.filter(x => x !== id) })} />
                {label.split('·')[1]}
              </label>)}
            </div>
          </fieldset>
        })}
      </div>
      {!selected.length && <p className="text-warn">当前层数内没有已选商品。</p>}
    </>}
  </div>
}

interface Props {
  open: Open
  area: 'riicDesk'|'modeDesk'|'routine'
  accountId: string
  health: HealthResponse
  tasks?: ScheduledTasks
  onTasksChanged: () => void
}

export default function RoutinePanel({ health, accountId, tasks, onTasksChanged, area, open }: Props) {
  const {
    opsData, current, opsDraft, setOpsDraft, policyDraft, setPolicyDraft, error, reload,
  } = useOperations(health, accountId)
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)

  const [layoutOverride, setRiicLayout] = useState<string | null>(null)
  const {info: link,refresh:refreshLink} = useSkland(accountId)
  const rooms = link?.riic_fresh && (link.snapshot?.field_at || (link.fresh && !link.error)) && !link.demo ? link.snapshot?.rooms : undefined
  const layoutHint = rooms && ['贸易站','制造站','发电站'].map(k=>rooms.filter(r=>r.kind===k).length).join('')
  const knownLayout = layoutHint && ['132','153','243','252'].includes(layoutHint) ? layoutHint : null
  const riicLayout = layoutOverride ?? opsData?.auto_collect?.accounts?.[current?.account_id ?? '']?.riic_layout ?? '243'
  const [riicShift, setRiicShift] = useState('2shift')
  const [riicTime, setRiicTime] = useState('08:10')
  const [riicResult, setRiicResult] = useState<RiicResult | null>(null)
  const [baseline, setBaseline] = useState<RiicResult | null>(null)
  const [external, setExternal] = useState<{raw:object; preview:RiicResult} | null>(null)
  const [schedMsg, setSchedMsg] = useState<string | null>(null)
  const [schedTimes, setSchedTimes] = useState<ScheduleTime[]>([])
  const [planning, setPlanning] = useState(false)
  const [recognizing, setRecognizing] = useState(false)
  const demo = health.forced_demo || health.demo_mode || opsData?.mode === 'demo'

  const saveAll = async () => {
    if (!current || !opsDraft) return
    if (demo || error) return
    if (area === 'modeDesk' && policyDraft && (!Number.isInteger(policyDraft.green_cert_count_limit) ||
        policyDraft.green_cert_count_limit < 0 || policyDraft.green_cert_count_limit > 100)) {
      setNotice('绿票商品种数请填 0 到 100 的整数。')
      return
    }
    if (area === 'modeDesk' && policyDraft?.allow_cert_redeem && policyDraft.green_cert_mode !== 'off' &&
        policyDraft.max_green_spend && !activeGreen(policyDraft).length) {
      setNotice('请在最高兑换层以内勾选绿票商品，或选择不自动买。')
      return
    }
    if (area === 'modeDesk' && policyDraft?.cert_rotation && policyDraft.allow_cert_redeem &&
      policyDraft.yellow_cert_mode === 'off' && (policyDraft.green_cert_mode === 'off' ||
      !policyDraft.green_cert_items.length || !policyDraft.max_green_spend)) {
      setNotice('加入轮换前请勾选绿票商品并设置额度，或开启黄票整套兑换。')
      return
    }
    setSaving(true)
    setNotice(null)
    try {
      const failure = await saveOperations(current.account_id, opsDraft, area === 'routine' && policyDraft ? { ...policyDraft, sss_map: policyDraft.sss_map.trim() } : policyDraft)
      if (failure) {
        setNotice(failure)
        return
      }
      const monthly = area === 'modeDesk' && policyDraft?.rotate && policyDraft.cert_rotation && policyDraft.allow_cert_redeem
      const preview = await fetch('/api/autopilot/dry-run' + (monthly ? '?rotation=now' : ''), { method: 'POST' })
      setNotice(preview.ok ? '已保存常驻配置并刷新演练计划，未操作游戏。' : '已保存常驻配置，演练计划刷新失败。')
      await reload()
    } catch {
      setNotice('未收到保存或演练结果，请刷新核对配置。')
    } finally {
      setSaving(false)
    }
  }

  const autoRecognizeRoutine = async () => {
    if (!current || demo || health.emergency_stop) return
    setRecognizing(true)
    setNotice(null)
    try {
      const res = await fetch(
        `/api/vision/${encodeURIComponent(current.account_id)}/sync-routine`,
        { method: 'POST' },
      )
      const json = await res.json()
      if (!res.ok || !json.ok) {
        setNotice(typeof json.detail === 'string' ? json.detail : json.message || '识别失败，请检查配置后重试。')
        return
      }
      setNotice(json.updated_fields?.length ? json.message : '未识别到可更新的字段，请核实本地记录。')
      await reload()
    } catch {
      setNotice('无法确认识别结果，请检查后台连接。')
    } finally {
      setRecognizing(false)
    }
  }

  const resetSchedule = (keep = false) => {
    if (!keep) setBaseline(null)
    setExternal(null)
    setRiicResult(null)
    setSchedTimes([])
    setSchedMsg(null)
  }

  const autoDetectLayout = async () => {
    if (!current || demo || health.emergency_stop) return
    setPlanning(true)
    setSchedMsg(null)
    try {
      const res = await fetch(
        `/api/vision/${encodeURIComponent(current.account_id)}/detect-riic-layout`,
        { method: 'POST' },
      )
      const json = await res.json()
      if (json.ok && json.layout && json.layout !== riicLayout) {
        resetSchedule()
        setRiicLayout(json.layout)
      }
      setSchedMsg(res.ok && !json.ok && health.read_only_mode
        ? '未从 MAA 排班文件中读取到布局，请手动选择。'
        : json.message ?? (typeof json.detail === 'string' ? json.detail : '布局待核实，请手动选择。'))
    } catch {
      setSchedMsg('布局检测失败，请手动选择。')
    } finally {
      setPlanning(false)
    }
  }

  const generateRiic = async () => {
    if (!current) return
    resetSchedule()
    setPlanning(true)
    const params = new URLSearchParams({
      layout: riicLayout,
      shift_mode: riicShift,
      first_shift_time: riicTime,
      preview_only: 'true',
    })
    try {
      const res = await fetch(
        `/api/riic/${encodeURIComponent(current.account_id)}/generate?${params.toString()}`,
        { method: 'POST' },
      )
      if (!res.ok) throw new Error()
      const json: RiicResult = await res.json()
      if (json.account_id !== current.account_id) throw new Error()
      setBaseline(json)
      setRiicResult(json)
      setSchedTimes(json.recommended_tasks)
    } catch {
      setSchedMsg('无法生成排班，请检查配置后重试。')
    } finally {
      setPlanning(false)
    }
  }

  const adjustPlan = async (raw: object, preview: RiicResult) => {
    if (!current || !link || link.demo || link.account_id !== current.account_id ||
      preview.account_id !== current.account_id) return
    setPlanning(true)
    setSchedTimes([])
    try {
      const params = new URLSearchParams({first_shift_time:riicTime, revision:link.revision})
      const res = await fetch(`/api/riic/${encodeURIComponent(current.account_id)}/adjust?${params}`, {
        method: 'POST', cache:'no-store', headers:{'Content-Type':'application/json','X-Ark-Local':'skland'},
        body: JSON.stringify(raw),
      })
      const result = await res.json()
      if (!res.ok) throw Error(typeof result.detail === 'string' ? result.detail : '请检查文件和本号快照。')
      if (result.account_id !== current.account_id || !result.adjustment) throw Error('请重新选择账号。')
      setRiicResult(result)
      setSchedMsg('已按本号快照生成静态班表。原文件保留，未写入 MAA 或操作游戏。')
    } catch (e) {
      setRiicResult(preview)
      setSchedMsg('未调整，当前显示原方案。' + (e as Error).message)
    } finally { setPlanning(false) }
  }

  const importRiicFile = async (file: File | null) => {
    if (!file || !current) return
    resetSchedule(true)
    setPlanning(true)
    try {
      if (file.size > 512 * 1024) {
        setSchedMsg('请选用不超过 512 KiB 的 JSON 文件。')
        return
      }
      const parsed = JSON.parse((await file.text()).replace(/^\uFEFF/, ''))
      const res = await fetch(`/api/riic/${encodeURIComponent(current.account_id)}/import?first_shift_time=${encodeURIComponent(riicTime)}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(parsed),
      })
      const json = await res.json()
      if (!res.ok) {
        setSchedMsg(`导入失败：${json.detail ?? 'JSON 格式不合法'}`)
        return
      }
      if (json.account_id !== current.account_id) throw new Error('账号已变化，请重新选择文件。')
      setExternal({raw:parsed,preview:json})
      setRiicResult(json)
      setSchedTimes(json.recommended_tasks)
      setSchedMsg('预览外部原件。关联并刷新本号森空岛后，可按布局和心情调整。')
      if (link?.linked && !link.demo) await adjustPlan(parsed, json)
    } catch (e) {
      setSchedMsg(`读取 JSON 失败：${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setPlanning(false)
    }
  }

  if (error && !opsData) return <p role="alert" className="alert">{error}</p>
  if (!opsData || !current || !opsDraft) {
    return (
      <section className="card">
        <p className="muted-small">正在加载本号数据...</p>
      </section>
    )
  }

  const { pulls, depot, sss_rewards: rewards, depot_certs: balances } = current.computed
  const yellowCost = 258 + (policyDraft?.yellow_cert_reserve ?? 0)
  const progress = current.computed.cert_progress
  const monthly = progress && !('issue' in progress) ? progress : null
  const paidYellow = policyDraft?.cert_rotation ? monthly?.yellow_spent ?? 0 : 0
  const plannedTickets = opsDraft.plan.extra_tickets
  const withStone = pulls.orundum != null && pulls.originite_prime != null
    ? Math.floor((pulls.orundum + pulls.originite_prime * 180) / 600) + pulls.known_tickets + plannedTickets
    : null
  const collected = opsData.auto_collect?.accounts?.[current.account_id]

  return (
    <div className="stack">
      {error && <p role="alert" className="alert">{error}当前显示上次读取的记录。</p>}
      {area !== 'riicDesk' && <section className="card">
        <div className="card-head">
          <div>
            <h2>{area === 'routine' ? '剿灭、保全与寻访计划' : '凭证与兑换计划'}</h2>
            <p className="muted-small">
              {demo ? '演示样例，可试填规划，不会保存。' : (
                <>
                  凭证与周常取自本地规划记录，可能包含手动填写或历史识别的数值。
                  {collected?.collected_at
                    ? `本账号上次采集于 ${formatTime(collected.collected_at)}。`
                    : '暂无该账号的采集时间。'}
                </>
              )}
            </p>
          </div>
          <div className="head-tags">
            <span className="tag">{current.account_name}</span>
            <button className="btn" onClick={() => open(area === 'routine' ? 'modeDesk' : 'routine')}>
              {area === 'routine' ? '查看凭证商店' : '查看剿灭与保全'}
            </button>
            <button
              className="btn"
              disabled={demo || health.emergency_stop || recognizing}
              onClick={() => void autoRecognizeRoutine()}
            >
              {recognizing ? '识别中...' : health.read_only_mode ? '从本地日志填入' : '自动识别填入（日志 + 画面）'}
            </button>
            <button className="btn btn-primary" disabled={demo || saving || !!error} onClick={() => void saveAll()}>
              {saving ? '保存中...' : '保存常驻配置'}
            </button>
          </div>
        </div>

        {notice && <p className="note-line">{notice}</p>}

        {area === 'routine' && <>
        <div className="metrics" style={{ marginTop: 14 }}>
          <div className="metric-box">
            <span className="label">仓库可用抽数 · 不含源石与计划券</span>
            <strong>{pulls.available != null ? `${pulls.available} 抽` : '暂无法估算'}</strong>
            <div className="muted-small">
              {pulls.orundum != null ? `合成玉 ${pulls.orundum.toLocaleString()} · 已知券折合 ${pulls.known_tickets} 抽` : '缺少合成玉记录'}
            </div>
            <ExportSource data={depot} demo={demo} />
          </div>
          <div className="metric-box">
            <span className="label">计划试算 · 加上额外寻访券</span>
            <strong>{pulls.available != null ? `${pulls.available + plannedTickets} 抽` : '暂无法估算'}</strong>
            <div className="muted-small">
              {withStone != null ? `另将 ${pulls.originite_prime} 颗源石全部折算后共 ${withStone} 抽` : '源石或合成玉待核实，无法试算折算结果。'}
            </div>
          </div>
          <div className="metric-box">
            <span className="label">剿灭 · 每周一 04:00（北京）</span>
            <strong>
              {demo || current.state.weekly.annihilation_at ? current.state.weekly.annihilation_orundum + ' / ' + (current.state.weekly.annihilation_limit ?? 1800) + ' 玉' : '本周待核实'}
            </strong>
            <ResetTime until={current.state.weekly.week_until} />
            {current.state.weekly.annihilation_at && <p className="muted-small">{current.state.weekly.annihilation_source} · {formatTime(current.state.weekly.annihilation_at)}</p>}
          </div>
          <div className="metric-box">
            <span className="label">保全派驻 · 每月 16 日 04:00（北京）</span>
            <strong>{rewards ? rewards.strip + '/60 条 · ' + rewards.device + '/24 仪'
              : current.state.weekly.sss_completed ? '手动标记完成' : '本期待核实'}</strong>
            <ResetTime until={current.state.weekly.sss_until} />
            <p className="muted-small">{rewards ? (rewards.complete ? '回执已满' : '最近回执') + ' · ' + formatTime(rewards.at)
              : current.state.weekly.sss_at ? formatTime(current.state.weekly.sss_at) : '单次任务结束不计为报酬已满。'}</p>
          </div>
        </div>


          <div className="panel">
            <h3>周常进度与寻访目标</h3>
            <div className="form-grid">
              <label className="field">
                <span className="label">剿灭手动备注 · 不覆盖实测</span>
                <input
                  className="input"
                  type="number"
                  min={0}
                  max={opsDraft.weekly.annihilation_limit ?? 1800}
                  placeholder={'0 ~ ' + (opsDraft.weekly.annihilation_limit ?? 1800)}
                  value={opsDraft.weekly.annihilation_note ?? ''}
                  onChange={(e) =>
                    setOpsDraft({
                      ...opsDraft,
                      weekly: {
                        ...opsDraft.weekly,
                        annihilation_note: e.target.value === '' ? null : Math.min(opsDraft.weekly.annihilation_limit ?? 1800, Math.max(0, Number(e.target.value) || 0)),
                      },
                    })
                  }
                />
              </label>
              <label className="field">
                <span className="label">下次目标卡池</span>
                <input
                  className="input"
                  placeholder="例如：周年限定池"
                  value={opsDraft.plan.target_banner}
                  onChange={(e) =>
                    setOpsDraft({
                      ...opsDraft,
                      plan: { ...opsDraft.plan, target_banner: e.target.value },
                    })
                  }
                />
              </label>
              <label className="field">
                <span className="label">额外未导出寻访券</span>
                <input
                  className="input"
                  type="number"
                  min={0}
                  value={opsDraft.plan.extra_tickets}
                  onChange={(e) =>
                    setOpsDraft({
                      ...opsDraft,
                      plan: { ...opsDraft.plan, extra_tickets: Number(e.target.value) || 0 },
                    })
                  }
                />
              </label>
              <label className="field">
                <span className="label">肉鸽 / 生息演算备注</span>
                <input
                  className="input"
                  placeholder="例如：月度小队已完成"
                  value={opsDraft.weekly.rogue_note}
                  onChange={(e) =>
                    setOpsDraft({
                      ...opsDraft,
                      weekly: { ...opsDraft.weekly, rogue_note: e.target.value },
                    })
                  }
                />
              </label>
            </div>
            <div className="form-checks">
              <label className="check-row">
                <input
                  type="checkbox"
                  checked={opsDraft.weekly.sss_completed}
                  onChange={(e) =>
                    setOpsDraft({
                      ...opsDraft,
                      weekly: { ...opsDraft.weekly, sss_completed: e.target.checked },
                    })
                  }
                />
                备注本期保全已完成
              </label>
              {policyDraft && (
                <label className="check-row">
                  <input
                    type="checkbox"
                    checked={policyDraft.allow_sss}
                    onChange={(e) =>
                      setPolicyDraft({ ...policyDraft, allow_sss: e.target.checked })
                    }
                  />
                  {__LOCAL_EDITION__ ? '演练保全派驻' : '允许托管保全派驻'}
                </label>
              )}
            </div>
            {policyDraft?.allow_sss && (
              <label className="field">
                <span className="label">保全目标地图（一次全权委托需 2 张常态事务代理卡）</span>
                <input className="input" maxLength={64} value={policyDraft.sss_map}
                  placeholder="请按游戏内地图名称准确填写"
                  onChange={e => setPolicyDraft({ ...policyDraft, sss_map: e.target.value })} />
              </label>
            )}
          </div>
        </>}

        {area === 'modeDesk' && <>
          <div className="panel">
            <h3>凭证规划 · 可手动修改</h3>
            <p className="muted-small">仓库记录 · 绿票 {balances.green ?? '未知'} · 黄票 {balances.yellow ?? '未知'} · 红票 {balances.red ?? '未知'}</p>
            {policyDraft && paidYellow < 258 && <p className="muted-small">
              {paidYellow ? '剩余档位需 ' + (258 - paidYellow) : '整套兑换需 258'} 张黄票，另留 {policyDraft.yellow_cert_reserve} 张。
              {balances.yellow == null ? '未读到仓库余额。' : balances.yellow < yellowCost - paidYellow
                ? '按仓库记录还差 ' + (yellowCost - paidYellow - balances.yellow) + ' 张。' : '按仓库记录可保留 ' + (balances.yellow - 258 + paidYellow) + ' 张。'}
              兑换前仍须核对游戏余额和档位。
            </p>}
            <div className="form-grid">
              <label className="field">
                <span className="label">绿票（资质凭证）</span>
                <input
                  className="input"
                  type="number"
                  min={0}
                  value={opsDraft.certs.green_certs}
                  onChange={(e) =>
                    setOpsDraft({
                      ...opsDraft,
                      certs: { ...opsDraft.certs, green_certs: Number(e.target.value) || 0 },
                    })
                  }
                />
              </label>
              <label className="field">
                <span className="label">黄票（高级凭证）</span>
                <input
                  className="input"
                  type="number"
                  min={0}
                  value={opsDraft.certs.yellow_certs}
                  onChange={(e) =>
                    setOpsDraft({
                      ...opsDraft,
                      certs: { ...opsDraft.certs, yellow_certs: Number(e.target.value) || 0 },
                    })
                  }
                />
              </label>
              <label className="field">
                <span className="label">红票（采购凭证）</span>
                <input
                  className="input"
                  type="number"
                  min={0}
                  value={opsDraft.certs.red_certs}
                  onChange={(e) =>
                    setOpsDraft({
                      ...opsDraft,
                      certs: { ...opsDraft.certs, red_certs: Number(e.target.value) || 0 },
                    })
                  }
                />
              </label>
            </div>
            <div className="form-checks">
              <label className="check-row">
                <input
                  type="checkbox"
                  checked={opsDraft.certs.green_tier1_done}
                  onChange={(e) =>
                    setOpsDraft({
                      ...opsDraft,
                      certs: { ...opsDraft.certs, green_tier1_done: e.target.checked },
                    })
                  }
                />
                本月绿票一层已搬空
              </label>
              <label className="check-row">
                <input
                  type="checkbox"
                  checked={opsDraft.certs.green_tier2_done}
                  onChange={(e) =>
                    setOpsDraft({
                      ...opsDraft,
                      certs: { ...opsDraft.certs, green_tier2_done: e.target.checked },
                    })
                  }
                />
                本月绿票二层已搬空
              </label>
              <label className="check-row">
                <input
                  type="checkbox"
                  checked={opsDraft.certs.yellow_258_ready}
                  onChange={(e) =>
                    setOpsDraft({
                      ...opsDraft,
                      certs: { ...opsDraft.certs, yellow_258_ready: e.target.checked },
                    })
                  }
                />
                黄票整套兑换已核对（手动）
              </label>
            </div>
          </div>


        {policyDraft && (
          <div className="panel cert-shop" style={{ marginTop: 12 }}>
            <div className="card-head" style={{ marginBottom: 8 }}>
              <h3>凭证商店 · 自动兑换</h3>
              <div className="form-checks">
              <label className="check-row" style={{ margin: 0 }}>
                <input
                  type="checkbox"
                  checked={policyDraft.allow_cert_redeem}
                  onChange={(e) =>
                    setPolicyDraft({ ...policyDraft, allow_cert_redeem: e.target.checked })
                  }
                />
                <strong>{__LOCAL_EDITION__ ? '演练凭证商品兑换' : '允许托管兑换凭证商品'}</strong>
              </label>
              <label className="check-row" style={{ margin: 0 }}>
                <input type="checkbox" checked={policyDraft.cert_rotation}
                  onChange={e => setPolicyDraft({ ...policyDraft, cert_rotation: e.target.checked })} />
                加入日常轮换
              </label>
              </div>
            </div>
            {policyDraft.cert_rotation && <>
              <div className="cert-overview">
                <div><span className="label">商店周期 · 北京时间</span>
                  <strong>{monthly?.period || opsDraft.certs.period || '本'} 游戏月</strong>
                  <p>每月 1 日 04:00 重置</p>
                  {monthly && <ResetTime until={monthly.resets_at} />}
                </div>
                <div><span className="label">绿票 · 本月已用 / 上限</span>
                  <strong>{monthly?.green_spent ?? '待核实'} / {policyDraft.max_green_spend}</strong>
                  <p>始终保留 {policyDraft.green_cert_reserve} 绿票</p>
                  {monthly && <p>本月已兑 {monthly.green_paid.length}{policyDraft.green_cert_count_limit > 0 && ' / ' + policyDraft.green_cert_count_limit} 种，同层同名限一笔</p>}
                </div>
                <div><span className="label">黄票 · 五档共 38 抽</span>
                  <strong>{monthly?.yellow_spent ?? '待核实'} / 258</strong>
                  <p>{monthly ? '已换 ' + monthly.yellow_pulls + ' 抽 · ' + monthly.yellow_tiers + '/5 档' : '尚无本月回执数据'}</p>
                  <div className="cert-tiers" aria-label="黄票各档价格">{[10, 18, 40, 70, 120].map((price,i) =>
                    <span className={monthly && i < monthly.yellow_tiers ? 'paid' : ''} key={price}>
                      {monthly && i < monthly.yellow_tiers ? '✓ ' : ''}{price}
                    </span>)}</div>
                </div>
              </div>
              <p className="muted-small">数据来自本号客户端兑换回执，{!monthly ? '本月记录待核实' : monthly.last_receipt
                ? '最近一笔 ' + formatTime(monthly.last_receipt) : '暂无本月已核实扣款'}。仓库和手填记录仅供规划，实际兑换前检查游戏余额。</p>
              {progress && 'issue' in progress && <p className="text-warn">{progress.issue}</p>}
              {monthly?.pending && <p className="text-warn">有扣款待核实，已暂停提交。请先在「任务 → 演练与台账」中核对。</p>}
              {monthly?.yellow_manual && <p className="text-warn">黄票含人工确认的扣款，本月不再自动补档。</p>}
              {(!policyDraft.rotate || !policyDraft.enabled) && <p className="text-warn">请先在设置向导中将本号加入策略演练与日常轮换。</p>}
              {!policyDraft.allow_cert_redeem && <p className="text-warn">凭证兑换尚未开启，当前不会加入轮换。</p>}
              <p className="note-line">开启后，轮换、单轮和连续托管共享本月凭证额度。重置后按新月份重新核对，保底和商品清单保持不变。</p>
            </>}
            <div className="form-grid">
              <label className="field">
                <span className="label">{policyDraft.cert_rotation ? '每游戏月' : '每批'}绿票上限（0 不兑换）</span>
                <input className="input" type="number" min={0} max={50000}
                  value={policyDraft.max_green_spend}
                  onChange={e => setPolicyDraft({ ...policyDraft, max_green_spend: Number(e.target.value) })} />
              </label>
              <label className="field">
                <span className="label">绿票保底留存数量</span>
                <input
                  className="input"
                  type="number"
                  min={0}
                  max={50000}
                  value={policyDraft.green_cert_reserve}
                  onChange={(e) =>
                    setPolicyDraft({
                      ...policyDraft,
                      green_cert_reserve: Number(e.target.value) || 0,
                    })
                  }
                />
              </label>
              <label className="field">
                <span className="label">黄票商店策略</span>
                <select
                  className="input"
                  value={policyDraft.yellow_cert_mode}
                  onChange={(e) =>
                    setPolicyDraft({
                      ...policyDraft,
                      yellow_cert_mode: e.target.value as 'off' | 'pulls_258',
                    })
                  }
                >
                  <option value="off">不自动兑换</option>
                  <option value="pulls_258">保底后 258 黄票换 38 抽</option>
                </select>
              </label>
              <label className="field">
                <span className="label">黄票保底留存数量</span>
                <input
                  className="input"
                  type="number"
                  min={0}
                  max={2000}
                  value={policyDraft.yellow_cert_reserve}
                  onChange={(e) =>
                    setPolicyDraft({
                      ...policyDraft,
                      yellow_cert_reserve: Number(e.target.value) || 0,
                    })
                  }
                />
              </label>
            </div>
            {policyDraft.yellow_cert_mode === 'pulls_258' && (
              <p className="muted-small">
                首次兑换需要 {yellowCost} 黄票和 5 次提交额度。先留足保底，再逐档核实实付金额。
                {policyDraft.cert_rotation && monthly && !monthly.yellow_manual && monthly.yellow_tiers > 0 && monthly.yellow_tiers < 5 &&
                  ' 本月剩余 ' + (5 - monthly.yellow_tiers) + ' 档，续兑需持有至少 ' + (yellowCost - monthly.yellow_spent) + ' 黄票。'}
              </p>
            )}
            <GreenControls p={policyDraft} change={setPolicyDraft} />
          </div>
        )}
        </>}
      </section>}
      {area === 'riicDesk' && <>
      <section className="card" id="riic-plan" style={{ scrollMarginTop: 90 }}>
        <div className="card-head">
          <div>
            <h2>本地排班</h2>
            <p className="muted-small">选择布局和时间，用本号干员试排一天。预览不会改变游戏内的岗位。</p>
          </div>
          <button className="btn" onClick={()=>open('sklandDesk')}>森空岛实况</button>
        </div>
        {knownLayout && <div className="toolbar">
          <span className="muted-small">森空岛布局 {knownLayout} · {link?.snapshot?.field_at?'实机核对':'产线更新'} {new Date((link!.snapshot!.field_at??link!.snapshot!.riic_ts!)*1000).toLocaleString()}</span>
          {knownLayout!==riicLayout && <button className="btn btn-sm" disabled={planning}
            onClick={()=>{resetSchedule();setRiicLayout(knownLayout)}}>填入森空岛布局</button>}
          {knownLayout!==riicLayout && <span className="text-warn">当前选择 {riicLayout}，与实况不符</span>}
        </div>}
        <fieldset className="shift-inputs" aria-label="本地排班" disabled={planning}>
          <label>基建布局<select className="input" value={riicLayout} onChange={(e) => {
            resetSchedule()
            setRiicLayout(e.target.value)
          }}>
            <option value="243">243 布局（2贸 4制 3电）</option>
            <option value="252">252 布局（2贸 5制 2电）</option>
            <option value="153">153 布局（1贸 5制 3电）</option>
            <option value="132">132 发展中（1贸 3制 2电）</option>
          </select></label>
          <label>换班方式<select className="input" value={riicShift} onChange={(e) => {
            resetSchedule()
            setRiicShift(e.target.value)
          }}>
            <option value="2shift">两班倒（每 12 小时换班）</option>
            <option value="3shift">三班倒（每 8 小时换班）</option>
          </select></label>
          <label>首班时间
            <input
              className="input"
              style={{ minWidth: 110 }}
              type="time"
              value={riicTime}
              onChange={(e) => {
                resetSchedule()
                setRiicTime(e.target.value || '08:10')
              }}
            />
          </label>
          <button className="btn btn-primary" onClick={() => void generateRiic()}>
            {planning ? '正在核对…' : '生成本地班表'}
          </button>
        </fieldset>
        <div className="shift-aids">
          <button className="btn" disabled={planning || demo || health.emergency_stop} onClick={() => void autoDetectLayout()}>
            {health.read_only_mode ? '读取 MAA 排班布局' : '自动识别布局'}
          </button>
          <span className="muted-small">布局数字依次是贸易站、制造站、发电站的数量。</span>
        </div>
        <details className="setup-fold shift-exchange">
          <summary>可露希尔与 MAA<small>导出练度 · 导入班表</small></summary>
          <p className="muted-small">先生成本地班表，再导入外部班表，就能逐房比较。练度文件包含个人游戏信息，请自行选择是否在外站导入。</p>
          <RosterFile id={accountId}/>
          <fieldset className="toolbar" aria-label="外部班表" disabled={planning} style={{ border: 0, padding: 0, margin: 0 }}>
            <label className="btn shift-import">
              导入班表 JSON
              <input
                type="file"
                accept=".json"
                aria-label="导入班表 JSON"
                onChange={(e) => {
                  void importRiicFile(e.target.files?.[0] ?? null)
                  e.target.value = ''
                }}
              />
            </label>
            <a
              className="btn"
              href="https://riic.autos"
              target="_blank"
              rel="noopener noreferrer"
              style={{ textDecoration: 'none' }}
            >
              打开可露希尔 ↗
            </a>
            <button className="btn" onClick={()=>open('closureGuide')}>文件交接教程 →</button>
          </fieldset>
        </details>
        <details className="setup-fold">
          <summary>定时采集<small>{tasks?.sandbox ? '本地沙盒' : '更新档案'}</small></summary>
          {health && tasks ? (
            <SchedulerPanel
              key={JSON.stringify([tasks.sandbox, tasks.prefix, tasks.enabled, health.emergency_stop, health.read_only_mode])}
              tasks={tasks}
              health={health}
              times={schedTimes}
              onChanged={onTasksChanged}
            />
          ) : <p className="note-line">尚未获取任务目标，请刷新数据。</p>}
        </details>

        {riicLayout === '132' && !riicResult?.title && <p className="note-line">
          132 模板按中枢 3 人、贸易站 1 人、制造站 2 / 1 / 1 人预览，默认两站赤金、一站作战记录。请核对实际站级和产物。
        </p>}
        {schedMsg && <p className="note-line" role="status">{schedMsg}</p>}
        {riicResult && knownLayout && riicResult.review.shifts.some(s =>
          ['trading','manufacture','power'].map(k=>s.rooms.filter(r=>r.kind===k).length).join('')!==knownLayout) &&
          <p role="alert" className="text-warn">班表房间数与本号森空岛布局不一致，请先核对。</p>}

        {link?.linked && !demo && <div className="toolbar">
          {external && external.preview.account_id === current.account_id && <>
            <button className="btn" disabled={planning} onClick={()=>void adjustPlan(external.raw,external.preview)}>按最新快照重新调整</button>
            <button className="btn" disabled={planning} onClick={()=>{
              setRiicResult(external.preview); setSchedTimes([]); setSchedMsg('正在对照原件，未应用自动调整。')
            }}>查看外部原件</button>
          </>}
          {baseline?.schedule && baseline.account_id === current.account_id &&
            <button className="btn" disabled={planning} onClick={()=>void adjustPlan(baseline.schedule!,baseline)}>调整本地基线</button>}
        </div>}
        {baseline && riicResult !== baseline && <button className="btn" onClick={()=>{
          setRiicResult(baseline); setSchedTimes(baseline.recommended_tasks); setSchedMsg('已返回本地基线。')
        }} disabled={planning}>返回本地基线</button>}
        {baseline && riicResult && riicResult !== baseline && <Changes baseline={baseline} data={riicResult}/>}
        {riicResult?.account_id === current.account_id && <RiicReview key={riicResult.adjustment ?
          'adjusted'+riicResult.adjustment.at+riicResult.title : riicResult===baseline?'local':'external'} data={riicResult} />}
        <Mastery id={accountId} data={riicResult}/>
      </section>
      {!demo && link?.linked && !link.demo && link.snapshot && <RiicDevice key={link.revision} link={link} refresh={refreshLink}/>}
      </>}
    </div>
  )
}
