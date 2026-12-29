import { useEffect, useRef, useState, type ReactNode } from 'react'
import type { AccountConfigItem, AppConfigPayload, GrowthDraft } from '../types'
import { RewardSettings, rewardError } from './RewardSettings'
import DailySettings, { dailyError } from './DailySettings'
import { changeMaterialMode, independentShop, multiDefaults, specialDefaults } from './growthPolicy'
import { RotationAccount, RotationSchedule, rotationError } from './RotationSettings'

interface Props {
  open: boolean
  accountId?: string
  budgetDraft?: GrowthDraft
  onClose: () => void
  onSaved: (firstAccount?: string) => void
}

function SettingsFrame({ children, close, saving }: { children: ReactNode; close: () => void; saving?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])
  return <dialog className="settings-frame" aria-label="设置向导" ref={ref}
    onCancel={e => { e.preventDefault(); if (!saving) close() }}>{children}</dialog>
}

function defaultPrimaryAccount(): AccountConfigItem {
  return {
    id: 'main',
    name: '主账号',
    server: 'official',
    enabled: true,
    archived: false,
    maa_dir: '',
    maa_profile: null,
    maa_export_dir: null,
    emulator: {
      type: 'none',
      adb_path: 'adb',
      adb_endpoint: null,
      install_dir: null,
      instance_index: 0,
      expected_resolution: [1280, 720],
    },
    monthly_card: {
      enabled: false,
      observed_on: new Date().toISOString().slice(0, 10),
      remaining_days: 30,
      alert_days: [7, 3, 1, 0],
    },
    autopilot: {
      enabled: false,
      rotate: false, rotation_order: 1, auto_login: false, launch_instance: false,
      daily: {
        base_collect: false, deliver_orders: false, base_shift: false, full_rotation: false,
        base_drone: false, drone_product: '赤金', drone_limit: 0, drone_reserve: 0, base_clue: false,
        recruit: false, recruit_limit: 3, permit_reserve: 0, visit_friends: false, visit_limit: 10,
        collect_credit: false, credit_shop: false, credit_items: [], credit_excluded: [],
        credit_limit: 0, credit_reserve: 0, max_price: 300, min_discount: 1,
        annihilation: false, annihilation_limit: 5, expiring_medicine: false, expiry_hours: 48,
        material_farm: false, material_stage: '', material_runs: 1,
        depot_scan: false, material_mode: 'fixed', material_goals: [], material_stages: [],
        growth_priority: 4, growth_first: 'training', growth_expand: false,
        growth_resources: false, growth_sanity: false, growth_penguin: false, growth_days: 2,
        growth_auto_train: false, growth_staff: false, growth_workshop: false,
        growth_chip_convert: false, growth_book_craft: false, growth_karma: false, growth_karma_shifts: false, growth_dorms: false,
        growth_karma_pad: false, karma_pad_limit: 0, karma_pad_reserves: {},
        growth_income: false, growth_production_limit: 0, growth_gold_reserve: 0,
        ...multiDefaults(),
        growth_auto_open: false, growth_open_from: '', growth_open_until: '',
        growth_medicine_limit: 1, growth_medicine_fallback: false,
        ...specialDefaults(),
        material_craft: false, craft_limit: 1, craft_lmd_limit: 0,
        operator_training: false, training_actions: [], training_priority: 4,
        training_limit: 1, training_lmd_limit: 0,
        module_training: false, module_actions: [], module_priority: 4, module_max_level: 3,
        module_limit: 1, module_lmd_limit: 0, module_block_reserve: 0,
        module_mission_runs: 1, module_routes: [], module_expand: true,
        module_prts_runs: 1, module_prts_pages: 2, module_prts_verified: true,
        module_prts_team: 12, module_prts_slot: 4,
        module_low_cost: false, module_low_rarity: 4,
        module_substitute: 'off', module_substitutions: [], module_substitute_limit: 2,
        module_support: false, module_support_names: [], module_support_limit: 1,
        module_generate: false, module_generate_team: 6, module_generate_limit: 1,
        module_wave_analysis: false, module_complex: false, module_lane_limit: 4, module_wave_limit: 8,
        module_allow_air: false, module_deploy: 'balanced', module_skill_timing: 'auto', module_skill_lead: 2,
        module_live: false, module_live_deploy: false, module_live_skill: false, module_live_rescue: false,
        module_live_interval: 1000, module_live_stall: 15, module_live_limit: 4, module_rescue_limit: 1,
        module_special: false, module_tracking: false, module_track_frames: 3,
        module_reposition: false, module_shift_radius: 2, module_intercept: false,
        module_intercept_distance: 3, module_intercept_limit: 2,
        module_barless: false, module_motion_threshold: 32, module_motion_actions: false,
        module_moving_camera: false, module_mechanism: false, module_device_card: false,
        module_camera_calibration: false, module_camera_frames: 3, module_camera_fractional: false,
        module_camera_vertical: false, module_camera_max_y: 2, module_camera_zoom: false,
        module_camera_zoom_pct: 15, module_camera_height: false,
        module_pan_deploy: false, module_pan_skill: false, module_pan_device: false,
        module_field_supply: false, module_field_terrain: false, module_field_ids: [],
        module_roadblock: false, module_field_limit: 3, module_field_reserve: 10, module_field_stages: [],
        module_optimize: false, module_optimize_limit: 1,
        module_stage_pool: ['1-7'], module_stage_order: 'cost', module_check_conditions: false,
        module_stage_kinds: [], module_allow_ex: false, module_allow_zero_cost: false,
        module_nav_swipes: 12, module_nav_recent: false, module_fill_role: false,
        module_unlock_kinds: [], module_chapter_limit: 1, module_crystal_reserve: 0,
        module_push: false, module_push_limit: 3, module_push_story: false,
        module_tutorial: false, module_tutorial_steps: 30, module_fixed: false,
        module_cross_chapter: false, module_cross_limit: 1,
        module_switch_form: false, module_restore_form: true, module_unlock_roles: [],
        module_switch_failure: false, module_switch_stalled: false, module_switch_limit: 1,
        sanity_clear: false, sanity_stage: '', sanity_runs: 10, sanity_reserve: 0, sanity_cost_limit: 36,
      },
      reward_claims: [],
      reward_event: { name: '', starts_at: '', ends_at: '' },
      expected_uid: '',
      event_name: '',
      event_rotation: { enabled: false, starts_at: '', stages_end: '', shop_end: '', farm_stage: '', farm_runs: 0 },
      event_stages: [],
      event_sections: {},
      copilot_dir: '',
      sss_map: '',
      activity_shop_name: '',
      max_event_spend: 0,
      max_green_spend: 0,
      allow_activity_shop: false,
      allow_cert_redeem: false,
      cert_rotation: false,
      allow_sss: false,
      allow_event_clear: false,
      max_auto_stages_per_day: 2,
      event_clear_mode: 'daily_cap',
      event_clear_tiers: ['normal', 'ex'],
      green_cert_mode: 'tier1_tier2',
      green_cert_reserve: 0,
      green_cert_max_tier: 3, green_cert_quantity: 'stock', green_cert_count_limit: 0,
      green_cert_items: [
        'tier1_headhunt',
        'tier1_orundum',
        'tier1_recruit',
        'tier2_headhunt',
        'tier2_orundum',
        'tier2_t3_materials',
      ],
      yellow_cert_mode: 'off',
      yellow_cert_reserve: 180,
      activity_shop_mode: 'priority_only',
      activity_shop_items: [
        'headhunt',
        'operator_tokens',
        'module_blocks',
        't5_materials',
        't4_materials',
        't3_materials',
        'lmd_exp_books',
      ],
      activity_shop_t4t5_whitelist: [],
      activity_shop_names: [],
      activity_shop_excluded: [],
      post_shop_clear_action: 'restore_normal',
    },
  }
}

export default function SettingsModal({ open, accountId, budgetDraft, onClose, onSaved }: Props) {
  const [cfg, setCfg] = useState<AppConfigPayload | null>(null)
  const [materialNames, setMaterialNames] = useState<string[]>([])
  const [editing, setEditing] = useState('')
  const [edited, setEdited] = useState<Set<string>>(new Set())
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    if (!open) {
      setCfg(null)
      return
    }
    const controller = new AbortController()
    setCfg(null)
    setEditing(accountId ?? '')
    setEdited(new Set())
    setErr(null)
    fetch('/api/config', { signal: controller.signal })
      .then((r) => {
        if (!r.ok) throw new Error('无法读取当前配置，请稍后重试。')
        return r.json()
      })
      .then((d: { config: AppConfigPayload; material_names: string[] }) => {
        if (controller.signal.aborted) return
        if (budgetDraft) {
          const { accountId: id, ...options } = budgetDraft
          const target = d.config.accounts.find(a => a.id === id && a.enabled && !a.archived)
          if (id !== accountId || !target || d.config.demo_mode)
            throw new Error('当前账号与试算不匹配或不可配置，请关闭设置并刷新看板。')
          target.autopilot.daily = {
            ...changeMaterialMode(target.autopilot.daily, 'growth'), ...options,
          }
        }
        setMaterialNames(d.material_names)
        setCfg(d.config)
      })
      .catch((e) => { if (!controller.signal.aborted) setErr(String(e)) })
    return () => controller.abort()
  }, [open, accountId, budgetDraft])

  if (!open) return null
  if (!cfg) return (
    <SettingsFrame close={onClose}>
      <div className="modal">
        <div className="plan-row">
          <span role="status">{err ?? '正在读取设置…'}</span>
          <button className="btn" onClick={onClose}>关闭</button>
        </div>
      </div>
    </SettingsFrame>
  )

  const primaryIndex = Math.max(0, cfg.accounts.findIndex(a => a.id === editing))
  const primary = cfg.accounts[primaryIndex] ?? defaultPrimaryAccount()

  const addAccount = () => {
    let n = cfg.accounts.length + 1
    while (cfg.accounts.some(a => a.id.toLowerCase() === `account-${n}`)) n++
    const added = { ...defaultPrimaryAccount(), id: `account-${n}`, name: `账号 ${n}` }
    setCfg({ ...cfg, accounts: [...cfg.accounts, added] })
    setEditing(added.id)
    setEdited(prev => new Set(prev).add(added.id))
  }

  const updatePrimary = (patch: Partial<AccountConfigItem>) => {
    setEdited(prev => new Set(prev).add(primary.id))
    setCfg((prev) => {
      if (!prev) return prev
      const next = [...prev.accounts]
      next[primaryIndex] = { ...primary, ...patch }
      return { ...prev, accounts: next }
    })
  }

  const save = async () => {
    const rotationProblem = rotationError(cfg.rotation)
    if (rotationProblem) {
      setErr(rotationProblem)
      return
    }
    for (const a of cfg.accounts) {
      const problem = dailyError(a.autopilot.daily, independentShop(a.autopilot)) || rotationError(cfg.rotation, a) || rewardError(a.autopilot)
      if (problem) {
        setEditing(a.id)
        setErr(a.name + ' · ' + problem)
        return
      }
      if (!a.name.trim() || a.emulator.expected_resolution.some(v => !Number.isInteger(v) || v <= 0)
          || (a.autopilot.expected_uid && !/^[0-9]{6,16}$/.test(a.autopilot.expected_uid))) {
        setEditing(a.id)
        setErr(`请检查 ${a.id} 的名称、屏幕宽高与 UID（6 至 16 位数字或留空）。`)
        return
      }
    }
    setSaving(true)
    setErr(null)
    try {
      const normalizedAccounts = cfg.accounts.map(a =>
        edited.has(a.id)
          ? {
              ...a,
              name: a.name.trim(),
              maa_profile: a.maa_profile?.trim() || null,
              maa_dir: a.maa_dir?.trim() || null,
              maa_export_dir: a.maa_export_dir?.trim() || null,
              emulator: {
                ...a.emulator,
                adb_path: a.emulator.adb_path.trim() || 'adb',
                adb_endpoint: a.emulator.adb_endpoint?.trim() || null,
              },
            }
          : a,
      )
      const normalized: AppConfigPayload = {
        ...cfg,
        demo_mode: edited.size ? false : cfg.demo_mode,
        scheduler: {
          ...cfg.scheduler,
          windows_task_prefix: cfg.scheduler.windows_task_prefix.trim(),
        },
        accounts: normalizedAccounts,
      }
      const res = await fetch('/api/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(normalized),
      })
      const data = await res.json()
      if (!res.ok) {
        setErr(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail))
        return
      }
      const first = cfg.demo_mode && edited.size
        ? normalizedAccounts.find(a => a.id === primary.id && a.enabled && !a.archived)
          ?? normalizedAccounts.find(a => a.enabled && !a.archived) : undefined
      onSaved(first?.id)
      onClose()
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }

  return (
    <SettingsFrame close={onClose} saving={saving}>
      <div className="modal">
        <div className="card-head">
          <div>
            <h2>设置向导</h2>
            <p className="muted-small">
              先填账号名、服务器和本号的 MAA 目录，保存后导入本地档案。保存时备份原配置。
            </p>
          </div>
          <button className="btn btn-sm" disabled={saving} onClick={onClose}>
            关闭
          </button>
        </div>

        <div className="panel" style={{ marginTop: 12 }}>
          <h3>安全设置 · 所有账号</h3>
          <label className="check-row">
            <input
              type="checkbox"
              checked={cfg.safety.read_only_mode}
              onChange={(e) =>
                setCfg({ ...cfg, safety: { ...cfg.safety, read_only_mode: e.target.checked } })
              }
            />
            只读安全模式（禁止主动操作设备）
          </label>
          {!__LOCAL_EDITION__ && <>
          <label className="check-row">
            <input
              type="checkbox"
              checked={cfg.safety.allow_spend_currency}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  safety: { ...cfg.safety, allow_spend_currency: e.target.checked },
                })
              }
            />
            允许全托管按策略消耗游戏内货币和事相结晶（执行前仍需单独确认）
          </label>
          <p className="muted-small">首次实机同步和托管始终校验 16:9 横屏。</p>
          <label className="field">
            <span className="label">每批托管提交上限（全部账号、全部轮次合计，1 至 200）</span>
            <input
              className="input"
              type="number"
              min={1}
              max={200}
              value={cfg.safety.max_actions_per_run}
              onChange={e => setCfg({
                ...cfg, safety: { ...cfg.safety, max_actions_per_run: Number(e.target.value) },
              })}
            />
          </label>
          </>}
          {__LOCAL_EDITION__ && <p className="muted-small">本地版只提供策略演练。首次同步和基建识别需核对设备与 UID。</p>}
        </div>

        <div className="panel" style={{ marginTop: 12 }}>
          <div className="card-head">
            <h3>账号与 MAA</h3>
            {cfg.accounts.length > 0 && <div className="toolbar">
              <select className="input" aria-label="编辑账号" value={primary.id} onChange={e => setEditing(e.target.value)}>
                {cfg.accounts.map(a => <option value={a.id} key={a.id}>{a.name} · {a.id}{a.archived ? '（归档）' : !a.enabled ? '（停用）' : ''}</option>)}
              </select>
              <button className="btn" onClick={addAccount}>新增账号</button>
            </div>}
          </div>
          <label className="check-row">
            <input type="checkbox" checked={primary.enabled && !primary.archived}
              onChange={e => updatePrimary({ enabled: e.target.checked, archived: false,
                autopilot: { ...primary.autopilot, enabled: false } })} />
            启用此账号 · {primary.id}（停用保留档案，重新启用需重新加入演练）
          </label>
          {cfg.demo_mode && <p className="muted-small">填写账号并保存后退出样例模式。仅修改全局设置不会创建账号。</p>}
          <div className="form-grid basic-account">
            <label className="field">
              <span className="label">账号展示名称</span>
              <input
                className="input"
                value={primary.name}
                placeholder="例如：官服主号"
                onChange={(e) => updatePrimary({ name: e.target.value })}
              />
            </label>
            <label className="field">
              <span className="label">服务器</span>
              <select
                className="input"
                value={primary.server}
                onChange={(e) => updatePrimary({ server: e.target.value })}
              >
                <option value="official">官服</option>
                <option value="bilibili">B服</option>
                <option value="yostar_en">国际服 (EN)</option>
                <option value="yostar_jp">日服 (JP)</option>
                <option value="yostar_kr">韩服 (KR)</option>
                <option value="txwy_tw">台服 (TW)</option>
              </select>
            </label>
            <label className="field">
              <span className="label">MAA 安装目录</span>
              <input
                className="input"
                value={primary.maa_dir ?? ''}
                placeholder="例如：C:/Games/MAA"
                onChange={(e) => updatePrimary({ maa_dir: e.target.value })}
              />
            </label>
          </div>
          <details className="setup-fold" key={'source-' + primary.id} open={!!(primary.maa_profile || primary.maa_export_dir)}>
            <summary>指定 MAA 配置或导出目录 <small>可选</small></summary>
            <div className="form-grid">
            <label className="field">
              <span className="label">MAA 配置名称（默认使用当前配置）</span>
              <input className="input" value={primary.maa_profile ?? ''}
                onChange={e => updatePrimary({ maa_profile: e.target.value })} />
            </label>
            <label className="field">
              <span className="label">导出数据目录（可选）</span>
              <input
                className="input"
                value={primary.maa_export_dir ?? ''}
                placeholder="独立导出目录，留空则自动查找 MAA 导出"
                onChange={(e) => updatePrimary({ maa_export_dir: e.target.value })}
              />
            </label>
            </div>
          </details>
          <details className="setup-fold" key={'device-' + primary.id} open={!!err}>
            <summary>绑定游戏 UID 与模拟器 <small>{primary.autopilot.expected_uid ? '已填写 UID' : '实机同步时设置'}</small></summary>
            <div className="form-grid">
            <label className="field">
              <span className="label">模拟器类型</span>
              <select
                className="input"
                value={primary.emulator.type}
                onChange={(e) =>
                  updatePrimary({
                    emulator: { ...primary.emulator, type: e.target.value },
                  })
                }
              >
                <option value="generic_adb">通用 ADB</option>
                <option value="mumu12">MuMu 12</option>
                <option value="ldplayer">雷电模拟器</option>
                <option value="none">不连接模拟器</option>
              </select>
            </label>
            <label className="field">
              <span className="label">ADB 程序路径</span>
              <input
                className="input"
                value={primary.emulator.adb_path}
                onChange={e => updatePrimary({
                  emulator: { ...primary.emulator, adb_path: e.target.value },
                })}
              />
            </label>
            <label className="field">
              <span className="label">ADB 连接地址（实机同步必填）</span>
              <input
                className="input"
                value={primary.emulator.adb_endpoint ?? ''}
                placeholder="例如：127.0.0.1:5555 或 127.0.0.1:16384"
                onChange={(e) =>
                  updatePrimary({
                    emulator: { ...primary.emulator, adb_endpoint: e.target.value },
                  })
                }
              />
            </label>
          </div>

          <div className="form-grid">
            {(['屏幕宽度（像素）', '屏幕高度（像素）'] as const).map((label, index) => (
              <label className="field" key={label}>
                <span className="label">{label}</span>
                <input className="input" type="number" min={1}
                  value={primary.emulator.expected_resolution[index] || ''}
                  onChange={e => {
                    const resolution: [number, number] = [...primary.emulator.expected_resolution]
                    resolution[index] = Number(e.target.value)
                    updatePrimary({ emulator: { ...primary.emulator, expected_resolution: resolution } })
                  }} />
              </label>
            ))}
            <label className="field">
              <span className="label">游戏首页 UID（实机同步必填）</span>
              <input
                className="input"
                inputMode="numeric"
                value={primary.autopilot.expected_uid}
                placeholder="6 至 16 位数字"
                onChange={e => updatePrimary({
                  autopilot: { ...primary.autopilot, expected_uid: e.target.value.trim() },
                })}
              />
            </label>
          </div>
          <p className="muted-small">
            实机同步支持中文官服和 B 服，需 Windows 简体中文 OCR。请填写独立设备的 ADB 地址与当前账号 UID。
            请按设备实际分辨率填写宽高。保存设置不会操作设备。
          </p>

          </details>
          <details className="setup-fold" key={'strategy-' + primary.id} open={!!err || budgetDraft?.accountId === primary.id}>
            <summary>{__LOCAL_EDITION__ ? '日常策略与演练' : '日常策略与托管'} <small>{primary.autopilot.enabled ? '已加入' : '未加入'}</small></summary>
            <label className="check-row">
              <input
                type="checkbox"
                checked={primary.autopilot.enabled}
                disabled={!primary.enabled || primary.archived}
                onChange={e => updatePrimary({
                  autopilot: { ...primary.autopilot, enabled: e.target.checked },
                })}
              />
              将此账号加入策略演练
            </label>
          <RotationAccount account={primary} update={updatePrimary} />
          <DailySettings key={primary.id} policy={primary.autopilot.daily}
            shopEnabled={independentShop(primary.autopilot)}
            fromBudget={budgetDraft?.accountId === primary.id}
            readOnly={cfg.safety.read_only_mode} enrolled={primary.autopilot.enabled}
            accountId={primary.id}
            materialNames={materialNames}
            disabled={!primary.enabled || primary.archived} spending={cfg.safety.allow_spend_currency}
            change={daily => updatePrimary({ autopilot: { ...primary.autopilot, daily } })} />

          <RewardSettings account={primary} update={autopilot => updatePrimary({ autopilot })} />

          </details>
          <details className="setup-fold" key={'card-' + primary.id}>
            <summary>月卡核实 <small>{primary.monthly_card.enabled ? '已开启' : '未开启'}</small></summary>
          <div className="form-checks" style={{ marginTop: 10 }}>
            <label className="check-row">
              <input
                type="checkbox"
                checked={primary.monthly_card.enabled}
                onChange={(e) =>
                  updatePrimary({
                    monthly_card: {
                      ...primary.monthly_card,
                      enabled: e.target.checked,
                      observed_on:
                        primary.monthly_card.observed_on || new Date().toISOString().slice(0, 10),
                      remaining_days: primary.monthly_card.remaining_days || 30,
                    },
                  })
                }
              />
              启用月卡自动核实
            </label>
            {primary.monthly_card.enabled && (
              <>
                <input
                  className="input"
                  style={{ width: 130 }}
                  type="date"
                  value={primary.monthly_card.observed_on ?? ''}
                  onChange={(e) =>
                    updatePrimary({
                      monthly_card: { ...primary.monthly_card, observed_on: e.target.value },
                    })
                  }
                />
                <input
                  className="input"
                  style={{ width: 110 }}
                  type="number"
                  min={1}
                  max={365}
                  placeholder="剩余天数"
                  value={primary.monthly_card.remaining_days}
                  onChange={(e) =>
                    updatePrimary({
                      monthly_card: {
                        ...primary.monthly_card,
                        remaining_days: Number(e.target.value) || 1,
                      },
                    })
                  }
                />
              </>
            )}
          </div>
          </details>
        </div>

        <details className="setup-fold setup-global" open={!!err}>
          <summary>{__LOCAL_EDITION__ ? '轮换时间与采集演练' : '轮换时间、通知与采集'} <small>所有账号</small></summary>
        <RotationSchedule value={cfg.rotation} change={rotation => setCfg({ ...cfg, rotation })} />
        {!__LOCAL_EDITION__ && <div className="panel" style={{ marginTop: 12 }}>
          <h3>托管通知</h3>
          {(['desktop_alerts', 'desktop_completed'] as const).map(key =>
            <label className="check-row" key={key}>
              <input type="checkbox" checked={cfg.notifications[key]}
                onChange={e => setCfg({ ...cfg, notifications: { ...cfg.notifications, [key]: e.target.checked } })} />
              {key === 'desktop_alerts' ? '异常时发送 Windows 桌面提醒' : '每轮托管完成时发送 Windows 桌面通知'}
            </label>)}
          <p className="muted-small">仅实跑和定时异常触发。后台运行时可以关闭网页。桌面消息不含账号信息，系统可能静音。演练不发送通知。</p>
        </div>}
        <div className="panel" style={{ marginTop: 12 }}>
          <h3>定时采集</h3>
          {__LOCAL_EDITION__ ? <p className="muted-small">仅在本地沙盒内模拟定时采集，不会创建或修改 Windows 任务。</p> : <>
          <div className="form-grid">
            <label className="field">
              <span className="label">任务目标</span>
              <select
                className="input"
                value={cfg.scheduler.sandbox_mode ? 'sandbox' : cfg.scheduler.enabled ? 'windows' : 'disabled'}
                onChange={(e) => setCfg({
                  ...cfg,
                  scheduler: {
                    ...cfg.scheduler,
                    sandbox_mode: e.target.value === 'sandbox',
                    enabled: e.target.value === 'windows',
                  },
                })}
              >
                <option value="sandbox">本地沙盒（默认，仅模拟）</option>
                <option value="disabled">停用 Windows 任务管理</option>
                <option value="windows">启用 Windows 任务管理（真实系统）</option>
              </select>
            </label>
            <label className="field">
              <span className="label">任务名称前缀（4 至 128 个字符）</span>
              <input
                className="input"
                value={cfg.scheduler.windows_task_prefix}
                onChange={(e) => setCfg({
                  ...cfg,
                  scheduler: { ...cfg.scheduler, windows_task_prefix: e.target.value },
                })}
              />
            </label>
          </div>
          <p className="muted-small">
            保存设置不会创建或删除任务。请在「基建 → 排班与设施」预览并确认。沙盒仅保存模拟记录，Windows 任务只定时采集数据。
          </p>
          <p className="note-line">
            <span className="text-warn">切换目标、停用管理或修改前缀不会删除已有的 Windows 任务。如需删除，请先用原设置预览并清除。</span>
          </p>
          </>}
        </div>

        </details>

        <div className="modal-footer">
          {err && <div className="alert" role="alert">{err}</div>}
          <button className="btn" disabled={saving} onClick={onClose}>
            取消
          </button>
          <button className="btn btn-primary" disabled={saving} onClick={() => void save()}>
            {saving ? '保存中...' : '保存配置并生效'}
          </button>
        </div>
      </div>
    </SettingsFrame>
  )
}
