import { useState } from 'react'
import { saveOperations, useOperations } from './useOperations'
import { ACTIVITY_SHOP_OPTIONS } from './policyOptions'
import ShopComparison from './ShopComparison'
import { EventRotationSettings, eventError } from './EventRotationSettings'
import { activityShop, independentShop, shopConflict } from './growthPolicy'
import { formatTime } from './DataSource'
import type {
  HealthResponse,
  ScannedShopItem,
} from '../types'

const ACTIVITY_PRESETS: Record<string, string[]> = {
  off: [],
  priority_only: [
    'headhunt',
    'operator_tokens',
    'module_blocks',
    't5_materials',
    't4_materials',
    't3_materials',
    'lmd_exp_books',
  ],
  clear_all: ACTIVITY_SHOP_OPTIONS.map((x) => x.id),
}

const T5_MATERIALS = [
  'D32钢',
  '双极纳米片',
  '聚合剂',
  '晶体电子单元',
  '烧结核凝晶',
  '重相位对映体',
]

const T4_MATERIALS = [
  '提纯源岩',
  '糖聚块',
  '聚酸酯块',
  '异铁块',
  '酮阵列',
  '改量装置',
  '白马醇',
  '三水锰矿',
  '五水研磨石',
  'RMA70-24',
  '聚合凝胶',
  '炽合金块',
  '晶体电路',
  '精炼溶剂',
  '切削原液',
  '转质盐聚块',
  '固化纤维板',
  '环烃预制体',
  '手性屈光体',
  '液化醚吸聚体',
  '聚能动力单元',
]

export default function EventPanel({ health, accountId }: { health: HealthResponse; accountId: string }) {
  const {
    opsData, current, opsDraft, setOpsDraft, policyDraft, setPolicyDraft, error, reload,
  } = useOperations(health, accountId)
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const [stageText, setStageText] = useState<string | null>(null)
  const [excluded, setExcluded] = useState<string | null>(null)
  const parseNames = (text: string) => [...new Set(text.split(/[,，、\n]/).map(s => s.trim()).filter(Boolean))]
  const demo = health.forced_demo || health.demo_mode || opsData?.mode === 'demo'

  const toggleItem = (list: string[], item: string): string[] =>
    list.includes(item) ? list.filter((x) => x !== item) : [...list, item]

  const toggleTier = (tier: 'normal' | 'ex' | 's') => {
    if (!policyDraft) return
    const exists = policyDraft.event_clear_tiers.includes(tier)
    const next = exists
      ? policyDraft.event_clear_tiers.filter((t) => t !== tier)
      : [...policyDraft.event_clear_tiers, tier]
    setPolicyDraft({ ...policyDraft, event_clear_tiers: next.length ? next : ['normal'] })
  }

  const setSection = (tier: 'normal' | 'ex' | 's', name: string) => {
    if (!policyDraft) return
    const event_sections = { ...policyDraft.event_sections }
    if (name.trim()) event_sections[tier] = name
    else delete event_sections[tier]
    setPolicyDraft({ ...policyDraft, event_sections })
  }

  const saveAll = async () => {
    if (!current || !opsDraft) return
    if (demo || error) return
    const stages = (stageText ?? policyDraft?.event_stages.join(' ') ?? '')
      .split(/[\s,，、]+/).filter(Boolean).map(code => code.toUpperCase())
    if (stages.length > 80 || stages.some(code => !/^[A-Z0-9]{1,12}-(?:(?:S|EX)-)?[0-9]{1,3}$/.test(code))) {
      setNotice('最多填写 80 个关卡编号，用逗号或空格分隔。例如 AB-1、AB-EX-1、AB-S-1。')
      return
    }
    const issue = policyDraft && eventError(policyDraft, stages)
    if (issue) {
      setNotice(issue)
      return
    }
    setSaving(true)
    setNotice(null)
    try {
      const failure = await saveOperations(current.account_id, opsDraft, policyDraft && {
        ...policyDraft,
        event_name: policyDraft.event_name.trim(),
        event_stages: [...new Set(stages)],
        copilot_dir: policyDraft.copilot_dir.trim(),
        activity_shop_name: policyDraft.activity_shop_name.trim(),
        activity_shop_excluded: excluded == null ? policyDraft.activity_shop_excluded : parseNames(excluded),
      })
      if (failure) {
        setNotice(failure)
        return
      }
      const rotate = policyDraft?.rotate && policyDraft.event_rotation.enabled
      const preview = await fetch('/api/autopilot/dry-run' + (rotate ? '?rotation=now' : ''), { method: 'POST' })
      setNotice(preview.ok ? '已保存活动配置并刷新演练计划，未操作游戏。' : '已保存活动配置，演练计划刷新失败。')
      await reload()
      setStageText(null)
      setExcluded(null)
    } catch {
      setNotice('未收到保存或演练结果，请刷新核对配置。')
    } finally {
      setSaving(false)
    }
  }

  const applyScannedSelection = (scannedItems: ScannedShopItem[]) => {
    if (demo || !policyDraft || scannedItems.length === 0) return
    const nextItems = new Set<string>()
    const chosenT4T5: string[] = []
    const names = scannedItems.filter(row => row.selected).map(row => row.name)
    if (!names.length) {
      setNotice('请至少选择一个商品，或在下方关闭活动商店。')
      return
    }
    for (const item of scannedItems.filter(row => row.selected)) {
      if (item.category === 'T5' || item.category === 'T4') {
        nextItems.add(item.category === 'T5' ? 't5_materials' : 't4_materials')
        chosenT4T5.push(item.name)
      } else if (item.category === 'material' && item.id.endsWith('3')) nextItems.add('t3_materials')
      else if (item.category === 'record' || item.category === 'book' || item.name === '龙门币') nextItems.add('lmd_exp_books')
      else if (item.name === '芯片助剂' || item.name === '家具零件') nextItems.add('chips_and_parts')
      else if (item.category === 'operator') nextItems.add('operator_tokens')
      else if (item.category === 'mod') nextItems.add('module_blocks')
      else if (item.category === 'ticket' || item.id === '7003' || item.id === '7004') nextItems.add('headhunt')
      else {
        setNotice(`无法确定「${item.name}」的兑换品类，请取消此项并在下方手动选择品类。当前策略未改动。`)
        return
      }
    }
    setPolicyDraft({
      ...policyDraft,
      activity_shop_mode: 'custom',
      activity_shop_items: Array.from(nextItems),
      activity_shop_names: [...new Set(names)],
      activity_shop_t4t5_whitelist: chosenT4T5,
    })
    setNotice('已按勾选商品的完整名称限定兑换范围。排除清单仍生效，请核实后再保存。')
  }

  if (error && !opsData) return <p role="alert" className="alert">{error}</p>
  if (!opsData || !current || !opsDraft) {
    return (
      <section className="card">
        <p className="muted-small">正在加载限时活动配置...</p>
      </section>
    )
  }

  const plan = current.computed.materials
  const goal = opsDraft.event.material_target ?? 0
  const issue = error ? '数据已失效，请刷新。'
    : opsDraft.event.end_date !== current.state.event.end_date ? '请保存日期后重新核对预设。'
    : plan?.name && plan.name !== opsDraft.event.active_event.trim() ? '请保存活动名称后重新核对预设。'
    : !demo && plan?.end && Date.parse(plan.end) <= Date.now() ? '活动已结束。' : plan?.issue
  const ranked = !issue && goal ? plan?.rows.filter(r => r.stock != null && r.stock < goal)
    .sort((a, b) => a.stock! - b.stock!) : []
  const showT4T5Picker =
    policyDraft &&
    (policyDraft.activity_shop_items.includes('t4_materials') ||
      policyDraft.activity_shop_items.includes('t5_materials'))
  const shop = (
    <ShopComparison
      key={current.account_id}
      accountId={current.account_id}
      demo={demo}
      health={health}
      collected={opsData.auto_collect?.accounts?.[current.account_id]}
      depot={current.computed.depot}
      onApply={policyDraft && !demo ? applyScannedSelection : undefined}
    />
  )

  return (
    <div className="stack">
      {error && <p role="alert" className="alert">{error}当前显示上次读取的记录。</p>}
      <section className="card">
        <div className="card-head">
          <div>
            <h2>限时活动专属中心：周期 · 推图节奏 · 活动商店</h2>
            <p className="muted-small">
              {demo ? '演示样例，可试填规划，不会保存。' : '代币与商店进度采用本地规划记录，请按实际活动更新。'}
            </p>
          </div>
          <div className="head-tags">
            <span className="tag">{current.account_name}</span>
            <button className="btn btn-primary" disabled={demo || saving || !!error} onClick={() => void saveAll()}>
              {saving ? '保存中...' : '保存活动配置'}
            </button>
          </div>
        </div>

        {notice && <p className="note-line">{notice}</p>}

        <div className="metrics" style={{ marginTop: 14 }}>
          <div className="metric-box">
            <span className="label">当前活动</span>
            <strong>{opsDraft.event.active_event || '未填写活动名称'}</strong>
            <div className="muted-small">结束日期：{opsDraft.event.end_date || '未设置'}</div>
          </div>
          <div className="metric-box">
            <span className="label">活动倒计时</span>
            <strong>
              {current.computed.event_days_left !== null
                ? current.computed.event_days_left >= 0
                  ? `剩余 ${current.computed.event_days_left} 天`
                  : '已结束'
                : '未设置日期'}
            </strong>
            <div className="muted-small">
              {opsDraft.event.shop_cleared ? '本地已标记搬空' : '尚未标记搬空'}
            </div>
          </div>
          <div className="metric-box">
            <span className="label">活动代币进度</span>
            <strong>
              {opsDraft.event.currency_balance} / {opsDraft.event.currency_target || '-'}
            </strong>
            <div className="muted-small">
              {opsDraft.event.currency_target > 0
                ? `已完成 ${Math.min(100, Math.round((opsDraft.event.currency_balance / opsDraft.event.currency_target) * 100))}%`
                : '可填写目标代币数追踪进度'}
            </div>
          </div>
        </div>

        {plan && <div className="panel" style={{ marginTop: 14 }}>
          <div className="card-head"><div><h3>活动材料补货</h3>
            <p className="muted-small">{demo ? '示例' : '本地 MAA 预设'} · {plan.name || '暂无对应期次'}
              {plan.end && ' · 截至 ' + formatTime(plan.end)} · 仓库同步 {formatTime(plan.synced_at)}</p>
          </div>
          <label className="field"><span className="label">每种材料目标库存 · 0 关闭建议</span>
            <input className="input" type="number" min={0} max={999999} value={goal}
              onChange={e => setOpsDraft({ ...opsDraft, event: { ...opsDraft.event,
                material_target: Math.min(999999, Math.max(0, Math.floor(Number(e.target.value)))) } })} />
          </label></div>
          <div className="metrics">{plan.rows.map(r => <div className="metric-box" key={r.stage}>
            <span className="label">{r.stage} · {r.cost == null ? '理智未知' : r.cost + ' 理智 / 次'}</span>
            <strong>{r.name} × {r.stock ?? '待核实'}</strong>
            <div className="muted-small">{goal && !issue && r.stock != null
              ? r.stock >= goal ? <span className="tag tag-success">已达标</span>
              : <span className="text-warn">还缺 {goal - r.stock}</span>
              : '仅展示已有记录'}</div>
          </div>)}</div>
          <p className={issue ? 'text-warn' : 'note-line'}>{issue || (!goal ? '设置目标后，按库存缺口排序。'
            : ranked?.length ? '优先刷 ' + ranked[0].stage + ' 补充' + ranked[0].name + '。仅供规划，不会修改 MAA 任务。'
            : '材料均已达标，可转回常驻目标。')}</p>
        </div>}
        <div className="panel" style={{ marginTop: 14 }}>
          <h3>1. 当前活动周期与代币进度</h3>
          <div className="form-grid">
            <label className="field">
              <span className="label">当前活动名称</span>
              <input
                className="input"
                placeholder="例如：未许之地"
                value={opsDraft.event.active_event}
                onChange={(e) =>
                  setOpsDraft({
                    ...opsDraft,
                    event: { ...opsDraft.event, active_event: e.target.value },
                  })
                }
              />
            </label>
            <label className="field">
              <span className="label">活动结束日期</span>
              <input
                className="input"
                type="date"
                value={opsDraft.event.end_date}
                onChange={(e) =>
                  setOpsDraft({
                    ...opsDraft,
                    event: { ...opsDraft.event, end_date: e.target.value },
                  })
                }
              />
            </label>
            <label className="field">
              <span className="label">当前活动代币余额</span>
              <input
                className="input"
                type="number"
                min={0}
                value={opsDraft.event.currency_balance}
                onChange={(e) =>
                  setOpsDraft({
                    ...opsDraft,
                    event: { ...opsDraft.event, currency_balance: Number(e.target.value) || 0 },
                  })
                }
              />
            </label>
            <label className="field">
              <span className="label">商店搬空目标代币</span>
              <input
                className="input"
                type="number"
                min={0}
                value={opsDraft.event.currency_target}
                onChange={(e) =>
                  setOpsDraft({
                    ...opsDraft,
                    event: { ...opsDraft.event, currency_target: Number(e.target.value) || 0 },
                  })
                }
              />
            </label>
          </div>
          <label className="check-row">
            <input
              type="checkbox"
              checked={opsDraft.event.shop_cleared}
              onChange={(e) =>
                setOpsDraft({
                  ...opsDraft,
                  event: { ...opsDraft.event, shop_cleared: e.target.checked },
                })
              }
            />
            活动商店核心奖励已搬空
          </label>
        </div>

        {!policyDraft && (
          <div className="panel" style={{ marginTop: 12 }}>
            <h3>2. 活动商店与仓库对照</h3>
            {shop}
          </div>
        )}
        {policyDraft && (
          <>
            <div className="panel" style={{ marginTop: 12 }}>
              <div className="card-head" style={{ marginBottom: 8 }}>
                <h3>2. 活动绑定与{__LOCAL_EDITION__ ? '推图演练' : '自动推图'}</h3>
                <label className="check-row" style={{ margin: 0 }}>
                  <input
                    type="checkbox"
                    checked={policyDraft.allow_event_clear}
                    onChange={(e) =>
                      setPolicyDraft({ ...policyDraft, allow_event_clear: e.target.checked })
                    }
                  />
                  <strong>{__LOCAL_EDITION__ ? '演练推图策略' : '允许托管推图'}</strong>
                </label>
              </div>
              <div className="form-grid">
                <label className="field">
                  <span className="label">游戏内活动名称（推图和兑换共用）</span>
                  <input className="input" maxLength={64} value={policyDraft.event_name}
                    placeholder="请按游戏内名称准确填写"
                    onChange={e => setPolicyDraft({ ...policyDraft, event_name: e.target.value })} />
                </label>
                <label className="field">
                  <span className="label">允许推图的关卡编号（按顺序）</span>
                  <input className="input" value={stageText ?? policyDraft.event_stages.join(', ')}
                    placeholder="AB-1, AB-2, AB-EX-1"
                    onChange={e => setStageText(e.target.value)} />
                </label>
                <label className="field">
                  <span className="label">本地 MAA 作业目录（可选）</span>
                  <input className="input" value={policyDraft.copilot_dir}
                    placeholder="留空仅使用已解锁的代理指挥"
                    onChange={e => setPolicyDraft({ ...policyDraft, copilot_dir: e.target.value })} />
                </label>
              </div>
              <p className="muted-small">
                仅考虑绑定活动与关卡的普通难度，不含突袭。首通需提供与关卡编号同名的作业，如 AB-1.json。
                使用本地作业时，MAA 会自动编队，可能改变当前编队。
              </p>
              <div className="form-grid">
                <label className="field">
                  <span className="label">推图模式</span>
                  <select
                    className="input"
                    value={policyDraft.event_clear_mode}
                    onChange={(e) =>
                      setPolicyDraft({
                        ...policyDraft,
                        event_clear_mode: e.target.value as 'off' | 'daily_cap' | 'rush_all',
                      })
                    }
                  >
                    <option value="rush_all">尽快全部打完</option>
                    <option value="daily_cap">每天打固定关数</option>
                    <option value="off">仅手动（不排入计划）</option>
                  </select>
                </label>
                {policyDraft.event_clear_mode === 'daily_cap' && (
                  <label className="field">
                    <span className="label">每日活动作战上限（推图与刷材料合计）</span>
                    <input
                      className="input"
                      type="number"
                      min={0}
                      max={20}
                      value={policyDraft.max_auto_stages_per_day}
                      onChange={(e) =>
                        setPolicyDraft({
                          ...policyDraft,
                          max_auto_stages_per_day: Number(e.target.value),
                        })
                      }
                    />
                  </label>
                )}
              </div>
              <div className="form-checks">
                <label className="check-row">
                  <input
                    type="checkbox"
                    checked={policyDraft.event_clear_tiers.includes('normal')}
                    onChange={() => toggleTier('normal')}
                  />
                  普通关
                </label>
                <label className="check-row">
                  <input
                    type="checkbox"
                    checked={policyDraft.event_clear_tiers.includes('ex')}
                    onChange={() => toggleTier('ex')}
                  />
                  EX 关
                </label>
                <label className="check-row">
                  <input
                    type="checkbox"
                    checked={policyDraft.event_clear_tiers.includes('s')}
                    onChange={() => toggleTier('s')}
                  />
                  S 关（不含突袭）
                </label>
              </div>
              <details>
                <summary className="label">自定义活动分区入口（可选）</summary>
                <div className="form-grid">
                  {(['normal', 'ex', 's'] as const).map(tier => (
                    <label className="field" key={tier}>
                      <span className="label">{{ normal: '普通关', ex: 'EX 关', s: 'S 关' }[tier]}入口原文</span>
                      <input className="input" value={policyDraft.event_sections?.[tier] ?? ''}
                        placeholder="留空使用标准名称" onChange={e => setSection(tier, e.target.value)} />
                    </label>
                  ))}
                </div>
              </details>
            </div>

            <EventRotationSettings policy={policyDraft} update={setPolicyDraft} preset={demo ? undefined : plan} />

            <div className="panel" style={{ marginTop: 12 }}>
              <div className="card-head" style={{ marginBottom: 8 }}>
                <h3>3. 活动商店与仓库对照</h3>
                <div className="head-tags">
                  <label className="check-row" style={{ margin: 0 }}>
                    <input
                      type="checkbox"
                      checked={policyDraft.allow_activity_shop}
                      onChange={(e) =>
                        setPolicyDraft({ ...policyDraft, allow_activity_shop: e.target.checked })
                      }
                    />
                    <strong>{__LOCAL_EDITION__ ? '演练活动商品兑换' : '允许托管兑换活动商品'}</strong>
                  </label>
                </div>
              </div>

              {activityShop(policyDraft.daily) && <p className={independentShop(policyDraft) ? 'text-warn' : 'note-line'}>
                {independentShop(policyDraft) && shopConflict}
                本号已设置按培养缺口兑换活动商品。要启用独立兑换，请先在设置向导中清空自动兑换和补币额度并保存。
              </p>}
              {!!policyDraft.daily.growth_event_items?.length && <p className={independentShop(policyDraft) ? 'text-warn' : 'note-line'}>
                {independentShop(policyDraft) && shopConflict}
                本号已在培养总预算中选择「{policyDraft.daily.growth_event_name} · {policyDraft.daily.growth_shop_name}」按缺口兑换
                {policyDraft.daily.growth_event_items.join('、')}。如需开启此处独立兑换，请先在设置向导中取消专项活动商品并保存。
              </p>}
              {shop}
              <div className="form-grid">
                <label className="field">
                  <span className="label">游戏内活动商店名称</span>
                  <input className="input" maxLength={64} value={policyDraft.activity_shop_name}
                    placeholder="留空沿用上方绑定的活动名称"
                    onChange={e => setPolicyDraft({ ...policyDraft, activity_shop_name: e.target.value })} />
                </label>
                <label className="field">
                  <span className="label">活动币上限（轮换按游戏日，其他计划按批，0 不兑换）</span>
                  <input className="input" type="number" min={0} max={1000000}
                    value={policyDraft.max_event_spend}
                    onChange={e => setPolicyDraft({ ...policyDraft, max_event_spend: Number(e.target.value) })} />
                </label>
              </div>
              <div className="form-grid">
                <label className="field">
                  <span className="label">活动商店快捷预设</span>
                  <select
                    className="input"
                    value={policyDraft.activity_shop_mode}
                    onChange={(e) => {
                      const mode = e.target.value as 'off' | 'priority_only' | 'clear_all' | 'custom'
                      setPolicyDraft({
                        ...policyDraft,
                        activity_shop_mode: mode,
                        activity_shop_items:
                          mode in ACTIVITY_PRESETS
                            ? ACTIVITY_PRESETS[mode]
                            : policyDraft.activity_shop_items,
                      })
                    }}
                  >
                    <option value="off">不自动兑换</option>
                    <option value="priority_only">高优先级预设（不含家具/无限池）</option>
                    <option value="clear_all">兑换全部已支持品类（含家具，无限池限一份）</option>
                    <option value="custom">自定义逐项勾选</option>
                  </select>
                </label>
                <label className="field">
                  <span className="label">核实全店售罄后的安排（轮换生效，其他计划仅建议）</span>
                  <select
                    className="input"
                    value={policyDraft.post_shop_clear_action}
                    onChange={(e) =>
                      setPolicyDraft({
                        ...policyDraft,
                        post_shop_clear_action: e.target.value as
                          | 'restore_normal'
                          | 'keep_farming_event',
                      })
                    }
                  >
                    <option value="restore_normal">下轮恢复原常规刷图计划</option>
                    <option value="keep_farming_event">继续刷活动材料关</option>
                  </select>
                </label>
              </div>

              <label className="field">
                <span className="label">禁止兑换的商品 · 完整名称用顿号分隔，优先于所有勾选</span>
                <input className="input" value={excluded ?? policyDraft.activity_shop_excluded.join('、')}
                  placeholder="例如 龙门币、家具零件" onChange={e => {
                    setExcluded(e.target.value)
                    setPolicyDraft({ ...policyDraft, activity_shop_excluded: parseNames(e.target.value) })
                  }} />
              </label>
              {policyDraft.activity_shop_names.length > 0 && <p className="note-line">
                仅限商品 · {policyDraft.activity_shop_names.join('、')} · 同时受品类和排除清单限制。
                <button className="btn btn-sm" onClick={() => {
                  if (window.confirm('清除商品名称限制将扩大到下方勾选的品类。确认清除？')) {
                    setPolicyDraft({ ...policyDraft, activity_shop_names: [] })
                  }
                }}>清除名称限制</button>
              </p>}
              <span className="label" style={{ marginTop: 8 }}>
                活动商店品类勾选（已选 {policyDraft.activity_shop_items.length} 项）
              </span>
              <div className="form-checks">
                {ACTIVITY_SHOP_OPTIONS.map((opt) => (
                  <label className="check-row" key={opt.id}>
                    <input
                      type="checkbox"
                      checked={policyDraft.activity_shop_items.includes(opt.id)}
                      onChange={() =>
                        setPolicyDraft({
                          ...policyDraft,
                          activity_shop_mode: 'custom',
                          activity_shop_items: toggleItem(policyDraft.activity_shop_items, opt.id),
                        })
                      }
                    />
                    {opt.label}
                  </label>
                ))}
              </div>

              {showT4T5Picker && (
                <div style={{ marginTop: 12, paddingTop: 10, borderTop: '1px solid var(--border)' }}>
                  <div className="card-head" style={{ marginBottom: 8 }}>
                    <span className="label" style={{ marginBottom: 0 }}>
                      仅在上方勾选的 T5 / T4 品类中兑换指定材料（留空则不限制材料名称，当前已指定{' '}
                      {policyDraft.activity_shop_t4t5_whitelist.length} 种）
                    </span>
                    {policyDraft.activity_shop_t4t5_whitelist.length > 0 && (
                      <button
                        className="btn btn-sm"
                        onClick={() =>
                          setPolicyDraft({ ...policyDraft, activity_shop_t4t5_whitelist: [] })
                        }
                      >
                        清空（恢复全换）
                      </button>
                    )}
                  </div>
                  <div className="chip-list" style={{ marginBottom: 8 }}>
                    {T5_MATERIALS.map((mat) => {
                      const active = policyDraft.activity_shop_t4t5_whitelist.includes(mat)
                      return (
                        <button
                          type="button"
                          key={mat}
                          className={`chip ${active ? 'chip-selected' : ''}`}
                          onClick={() =>
                            setPolicyDraft({
                              ...policyDraft,
                              activity_shop_mode: 'custom',
                              activity_shop_t4t5_whitelist: toggleItem(
                                policyDraft.activity_shop_t4t5_whitelist,
                                mat,
                              ),
                            })
                          }
                        >
                          [T5] {mat}
                        </button>
                      )
                    })}
                  </div>
                  <div className="chip-list">
                    {T4_MATERIALS.map((mat) => {
                      const active = policyDraft.activity_shop_t4t5_whitelist.includes(mat)
                      return (
                        <button
                          type="button"
                          key={mat}
                          className={`chip ${active ? 'chip-selected' : ''}`}
                          onClick={() =>
                            setPolicyDraft({
                              ...policyDraft,
                              activity_shop_mode: 'custom',
                              activity_shop_t4t5_whitelist: toggleItem(
                                policyDraft.activity_shop_t4t5_whitelist,
                                mat,
                              ),
                            })
                          }
                        >
                          [T4] {mat}
                        </button>
                      )
                    })}
                  </div>
                </div>
              )}
            </div>
          </>
        )}
      </section>
    </div>
  )
}
