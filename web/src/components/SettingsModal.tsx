import { useEffect, useState } from 'react'
import type { AccountConfigItem, AppConfigPayload } from '../types'

interface Props {
  open: boolean
  accountId?: string
  onClose: () => void
  onSaved: () => void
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
      expected_uid: '',
      event_name: '',
      event_stages: [],
      event_sections: {},
      copilot_dir: '',
      sss_map: '',
      activity_shop_name: '',
      max_event_spend: 0,
      max_green_spend: 0,
      allow_activity_shop: false,
      allow_cert_redeem: false,
      allow_sss: false,
      allow_event_clear: false,
      max_auto_stages_per_day: 2,
      event_clear_mode: 'daily_cap',
      event_clear_tiers: ['normal', 'ex'],
      green_cert_mode: 'tier1_tier2',
      green_cert_reserve: 0,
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

export default function SettingsModal({ open, accountId, onClose, onSaved }: Props) {
  const [cfg, setCfg] = useState<AppConfigPayload | null>(null)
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
    setEditing(accountId ?? '')
    setEdited(new Set())
    setErr(null)
    fetch('/api/config', { signal: controller.signal })
      .then((r) => {
        if (!r.ok) throw new Error('无法读取当前配置，请稍后重试。')
        return r.json()
      })
      .then((d: { config: AppConfigPayload }) => setCfg(d.config))
      .catch((e) => { if (!controller.signal.aborted) setErr(String(e)) })
    return () => controller.abort()
  }, [open, accountId])

  if (!open) return null
  if (!cfg) return (
    <div className="modal-backdrop">
      <div className="modal">
        <div className="plan-row">
          <span role="status">{err ?? '正在读取设置…'}</span>
          <button className="btn" onClick={onClose}>关闭</button>
        </div>
      </div>
    </div>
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
    for (const a of cfg.accounts) {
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
      onSaved()
      onClose()
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="modal-backdrop">
      <div className="modal">
        <div className="card-head">
          <div>
            <h2>设置向导 · 账号与安全护栏</h2>
            <p className="muted-small">
              各账号独立绑定 MAA、设备和 UID。保存时会备份原配置。
            </p>
          </div>
          <button className="btn btn-sm" onClick={onClose}>
            关闭
          </button>
        </div>

        {err && <div className="alert" role="alert">{err}</div>}

        <div className="panel" style={{ marginTop: 12 }}>
          <h3>全局安全护栏</h3>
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
            允许全托管按策略消耗游戏内货币（仍需在执行前单独确认）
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
            <h3>账号与 MAA / 模拟器连接</h3>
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
          <div className="form-grid">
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
          </div>
          <p className="muted-small">
            实机同步支持中文官服和 B 服，需 Windows 简体中文 OCR。请填写独立设备的 ADB 地址与当前账号 UID。
            请按设备实际分辨率填写宽高。保存设置不会操作设备。
          </p>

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
        </div>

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
            保存设置不会创建或删除任务。请在「常驻运营」预览并确认。沙盒仅保存模拟记录，Windows 任务只定时采集数据。
          </p>
          <p className="note-line">
            <span className="text-warn">切换目标、停用管理或修改前缀不会删除已有的 Windows 任务。如需删除，请先用原设置预览并清除。</span>
          </p>
          </>}
        </div>

        <div className="modal-footer">
          <button className="btn" onClick={onClose}>
            取消
          </button>
          <button className="btn btn-primary" disabled={saving} onClick={() => void save()}>
            {saving ? '保存中...' : '保存配置并生效'}
          </button>
        </div>
      </div>
    </div>
  )
}
