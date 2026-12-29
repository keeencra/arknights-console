import { useState } from 'react'
import type {
  AccountConfigItem,
  AccountOverview,
  AppConfigPayload,
  DoctorCheckResponse,
  EmulatorProbeResult,
  HealthResponse,
} from '../types'

interface Props {
  account: AccountOverview
  health: HealthResponse
  onCompleted: () => void
  onMatched: () => void
  onOpenSettings: () => void
}

interface DiscoveryResult {
  maa: Array<{ name: string; dir: string }>
  emulators: Array<{
    type: string
    name: string
    install_dir: string
    default_endpoint: string
  }>
}

interface FirstSyncResult {
  ok: boolean
  stopped?: boolean
  message: string
  steps: Array<{ step: string; status: string; detail: string }>
}

export default function OnboardingPanel({
  account,
  health,
  onCompleted,
  onMatched,
  onOpenSettings,
}: Props) {
  const [discovering, setDiscovering] = useState(false)
  const [discovered, setDiscovered] = useState<DiscoveryResult | null>(null)

  const [doctor, setDoctor] = useState<DoctorCheckResponse | null>(null)
  const [checking, setChecking] = useState(false)
  const [probe, setProbe] = useState<EmulatorProbeResult | null>(null)

  const [probing, setProbing] = useState(false)
  const [probeError, setProbeError] = useState<string | null>(null)
  const [syncing, setSyncing] = useState<'local' | 'live' | null>(null)
  const [syncResult, setSyncResult] = useState<FirstSyncResult | null>(null)

  const [diagCopied, setDiagCopied] = useState(false)
  const [quickMsg, setQuickMsg] = useState<string | null>(null)

  const hasAccount = !health.forced_demo && !health.demo_mode && health.account_count > 0
  const canSync = hasAccount && health.emergency_stop === false && !syncing && !probing && !checking
  const canLaunch = canSync && health.read_only_mode === false

  const loadDoctor = async (external = false) => {
    if (health.forced_demo) return
    setChecking(true)
    setProbeError(null)
    try {
      const res = await fetch(external ? '/api/doctor?check_network=true&check_device=true' : '/api/doctor')
      if (!res.ok) throw new Error()
      setDoctor(await res.json())
    } catch {
      setProbeError('环境自检失败，请检查后台连接后重试。')
    } finally {
      setChecking(false)
    }
  }

  const runDiscovery = async () => {
    if (health.forced_demo) return
    setDiscovering(true)
    setQuickMsg(null)
    try {
      const res = await fetch('/api/onboarding/discover', { method: 'POST' })
      if (res.ok) setDiscovered(await res.json())
    } finally {
      setDiscovering(false)
    }
  }

  const applyDiscovered = async (change: (account: AccountConfigItem) => void, message: string) => {
    if (health.forced_demo) return
    try {
      const current = await fetch('/api/config')
      if (!current.ok) throw new Error()
      const { config }: { config: AppConfigPayload } = await current.json()
      const primary = config.accounts.find((a) => a.enabled && !a.archived && a.id === account.id)
      if (!primary || config.demo_mode) {
        setQuickMsg('请先在「设置向导」中保存并启用当前账号，再应用探测路径。')
        return
      }
      change(primary)
      const res = await fetch('/api/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(config),
      })
      if (!res.ok) {
        const data = await res.json()
        setQuickMsg(typeof data.detail === 'string' ? data.detail : '保存配置失败，请检查设置。')
        return
      }
      setQuickMsg(message)
      onCompleted()
    } catch {
      setQuickMsg('无法确认配置是否保存，请检查后台连接并刷新。')
    }
  }

  const applyDiscoveredMaa = (dir: string) =>
    applyDiscovered((account) => { account.maa_dir = dir }, `已将 MAA 目录设为 ${dir}`)

  const applyDiscoveredEmulator = (emu: DiscoveryResult['emulators'][number]) =>
    applyDiscovered(({ emulator }) => {
      emulator.type = emu.type
      emulator.install_dir = emu.install_dir
      if (!emulator.adb_endpoint) emulator.adb_endpoint = emu.default_endpoint
    }, `已绑定 ${emu.name}（${emu.install_dir}）`)

  const runProbe = async () => {
    const acc = account
    if (!acc || !canLaunch) return
    setProbing(true)
    setProbe(null)
    setProbeError(null)
    try {
      const res = await fetch(
        `/api/emulator/${encodeURIComponent(acc.id)}/probe?auto_launch=true&wait_seconds=35`,
        { method: 'POST' },
      )
      const data = await res.json()
      if (!res.ok) {
        setProbeError(typeof data.detail === 'string' ? data.detail : '模拟器探测失败')
        onCompleted()
        return
      }
      setProbe(data)
    } catch {
      setProbeError('未收到探测结果，请检查后台连接和模拟器状态。')
    } finally {
      setProbing(false)
    }
  }

  const runFirstSync = async (mode: 'local' | 'live') => {
    const launch = mode === 'live'
    if (!canSync || (launch && !canLaunch)) return
    if (launch && !window.confirm(
      `确认对「${account.name} · ${account.id}」启动实机同步？\n\n` +
      '请确认 MAA 已退出，且模拟器没有其他任务。同步期间会临时修改 MAA 配置，' +
      '启动 MAA、模拟器和游戏，并自动点击、滑动和截图。同步结束后会尝试恢复 MAA 配置。',
    )) return
    setSyncing(mode)
    setSyncResult(null)
    try {
      const res = await fetch('/api/onboarding/first-sync', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          account_id: account.id,
          launch_maa: launch,
          launch_emulator: launch,
          wait_seconds: 25,
        }),
      })
      const data = await res.json()
      if (!res.ok) {
        const message = typeof data.detail === 'string' ? data.detail : `首次同步失败（HTTP ${res.status}）`
        setSyncResult({ ok: false, message, steps: [] })
      } else {
        setSyncResult(data)
      }
    } catch {
      setSyncResult({ ok: false, message: '未收到同步结果，请先核实后台和设备状态。', steps: [] })
    } finally {
      setSyncing(null)
      onCompleted()
    }
  }

  const copyDiagnostic = async () => {
    if (health.forced_demo) return
    const res = await fetch('/api/onboarding/diagnostic')
    if (!res.ok) return
    const { text } = await res.json()
    await navigator.clipboard.writeText(text)
    setDiagCopied(true)
    setTimeout(() => setDiagCopied(false), 2000)
  }

  return (
    <div className="stack">
      {/* Step 1: Discovery & Quick Setup */}
      <section className="card">
        <div className="card-head">
          <div>
            <h2>01　连接本号的 MAA</h2>
            <p className="muted-small">
              {health.forced_demo ? '演示期间不扫描本机、不连接设备。可切换到「首页」查看示例。'
                : '可扫描本机常见安装路径，也可在设置向导中手动填写。'}
            </p>
          </div>
          <div className="head-tags">
            <button className="btn btn-primary" disabled={health.forced_demo || discovering} onClick={() => void runDiscovery()}>
              {discovering ? '扫描中...' : '一键探测本机 MAA 与模拟器'}
            </button>
            <button className="btn" disabled={health.forced_demo} onClick={onOpenSettings}>
              设置向导
            </button>
          </div>
        </div>

        {quickMsg && <p className="note-line">{quickMsg}</p>}

        {discovered && (
          <div className="subgrid" style={{ marginTop: 12 }}>
            <div className="panel">
              <h3>发现的 MAA 目录（{discovered.maa.length}）</h3>
              <div className="job-list">
                {discovered.maa.map((m) => (
                  <div className="plan-row" key={m.dir}>
                    <div>
                      <strong>{m.name}</strong>
                      <div className="muted-small">{m.dir}</div>
                    </div>
                    <button className="btn btn-sm btn-primary" onClick={() => void applyDiscoveredMaa(m.dir)}>
                      设为 MAA 目录
                    </button>
                  </div>
                ))}
                {discovered.maa.length === 0 && (
                  <span className="muted-small">未在常见目录发现 MAA，请在「设置向导」手动填写路径</span>
                )}
              </div>
            </div>

            <div className="panel">
              <h3>发现的模拟器（{discovered.emulators.length}）</h3>
              <div className="job-list">
                {discovered.emulators.map((e) => (
                  <div className="plan-row" key={e.install_dir}>
                    <div>
                      <strong>{e.name}</strong>
                      <div className="muted-small">
                        {e.install_dir} · 默认 ADB {e.default_endpoint}
                      </div>
                    </div>
                    <button
                      className="btn btn-sm btn-primary"
                      onClick={() => void applyDiscoveredEmulator(e)}
                    >
                      绑定模拟器
                    </button>
                  </div>
                ))}
                {discovered.emulators.length === 0 && (
                  <span className="muted-small">未发现雷电或 MuMu 12，可选择「通用 ADB」手动填写端口</span>
                )}
              </div>
            </div>
          </div>
        )}
      </section>

      {/* Step 2: Environment Check & Resolution Probe */}
      <section className="card">
        <div className="card-head">
          <div>
            <h2>02　检查配置和导出文件</h2>
            <p className="muted-small">
              本地自检只查配置和导出文件。联网自检访问 PRTS 并检查所有启用账号的 ADB 连接。拉起模拟器仅针对当前账号。
            </p>
          </div>
          <div className="head-tags">
            {doctor && (
              <>
                <span className="tag tag-success">正常 {doctor.summary.ok}</span>
                <span className="tag">提示 {doctor.summary.warn}</span>
                {doctor.summary.error > 0 && (
                  <span className="tag tag-error">异常 {doctor.summary.error}</span>
                )}
              </>
            )}
            <button
              className="btn btn-sm"
              disabled={health.forced_demo || checking || probing || Boolean(syncing) || health.emergency_stop}
              onClick={() => void loadDoctor()}
            >
              {checking ? '检测中...' : '本地自检'}
            </button>
            <button className="btn btn-sm"
              disabled={!canSync}
              onClick={() => void loadDoctor(true)}>联网与 ADB 自检</button>
            {hasAccount && (
              <button
                className="btn btn-sm btn-primary"
                disabled={!canLaunch}
                onClick={() => void runProbe()}
              >
                {probing ? '拉起并探测中...' : '自动拉起并探测分辨率'}
              </button>
            )}
          </div>
        </div>

        {probeError && <p className="text-warn" role="alert">{probeError}</p>}
        {probe && (
          <div className="plan-row" style={{ marginBottom: 10 }}>
            <div>
              <strong>实时分辨率探测结果</strong>
              <div className="muted-small">{probe.message}</div>
            </div>
            <span className={`tag ${probe.ready_for_autopilot ? 'tag-success' : 'tag-error'}`}>
              {probe.ready_for_autopilot ? '符合 16:9 安全基准' : '未就绪'}
            </span>
          </div>
        )}

        <div className="job-list">
          {doctor?.checks.map((c, idx) => (
            <div className="plan-row" key={idx}>
              <div>
                <strong>{c.name}</strong>
                <div className="muted-small">{c.detail}</div>
              </div>
              <span
                className={`tag ${
                  c.status === 'ok' ? 'tag-success' : c.status === 'error' ? 'tag-error' : ''
                }`}
              >
                {c.status.toUpperCase()}
              </span>
            </div>
          ))}
        </div>
      </section>

      {/* Step 3: Local import or explicitly confirmed device sync */}
      <section className="card">
        <div className="card-head">
          <div>
            <h2>03　导入干员和仓库</h2>
            <p className="muted-small">
              推荐先导入已有的 MAA 导出文件和日志。此操作只更新控制台数据，不启动 MAA 或连接模拟器。
            </p>
          </div>
          <button className="btn btn-primary" disabled={!canSync} onClick={() => void runFirstSync('local')}>
            {syncing === 'local' ? '正在导入…' : '导入本地数据'}
          </button>
        </div>

        {!hasAccount ? (
          <p className="note-line">
            {health.forced_demo ? '首次同步仅在正式模式下可用。' : '请先在「设置向导」中保存并启用账号。'}
          </p>
        ) : (
          <div className="plan-row">
            <div>
              <strong>实机同步 · {account.name}</strong>
              <p className="muted-small">请自行下载 MAA 并绑定独立 ADB 地址和完整 UID。先让游戏停在本号首页，关闭弹窗，确认 MAA 已退出、模拟器空闲。同步会临时修改 MAA 配置并在游戏内自动点击、滑动和截图。</p>
              {health.read_only_mode && <p className="muted-small">只读模式下仅可导入本地数据。</p>}
            </div>
            <button className="btn" disabled={!canLaunch} onClick={() => void runFirstSync('live')}>
              {syncing === 'live' ? '正在同步…' : '启动 MAA 和模拟器同步…'}
            </button>
          </div>
        )}

        {syncResult && (
          <div className="panel" style={{ marginTop: 12 }} role={syncResult.ok ? 'status' : 'alert'}>
            <h3 className={syncResult.ok ? '' : 'text-warn'}>
              {syncResult.stopped && '已急停 · '}{syncResult.message}
            </h3>
            {syncResult.ok && account.box.source === 'maa_export' && <button className="btn btn-primary"
              onClick={onMatched}>按本号练度匹配作业 →</button>}
            <div className="job-list">
              {syncResult.steps.map((st, idx) => (
                <div className="plan-row" key={idx}>
                  <div>
                    <strong>{st.step}</strong>
                    <div className="muted-small">{st.detail}</div>
                  </div>
                  <span className={`tag ${st.status === 'ok' ? 'tag-success' : ''}`}>
                    {st.status.toUpperCase()}
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}
      </section>

      <details className="card setup-fold">
        <summary>使用帮助与诊断</summary>
        <div className="card-head">
          <div>
            <p className="muted-small">查看导出和连接方法。遇到问题时可复制脱敏报告。</p>
          </div>
          <button className="btn" disabled={health.forced_demo} onClick={() => void copyDiagnostic()}>
            {diagCopied ? '已复制脱敏诊断报告 ✔' : '复制脱敏诊断报告（提 Issue 专用）'}
          </button>
        </div>

        <div className="subgrid">
          <div className="panel">
            <h3>1. 如何在 MAA 中开启干员与仓库导出</h3>
            <ol className="guide-list">
              <li>打开你的 MAA，进入顶部「实用工具」或「一键长草」任务列表。</li>
              <li>勾选「干员识别」与「仓库识别」（或在每日任务中开启数据导出）。</li>
              <li>运行一次后，本控制台在首次配置、后台每小时巡检及定时任务运行时会自动归档，无需手写批处理脚本。</li>
            </ol>
          </div>

          <div className="panel">
            <h3>2. 模拟器分辨率与 ADB 设置建议</h3>
            <ol className="guide-list">
              <li>将模拟器分辨率设为标准 <strong>16:9</strong>（推荐 <code>1280×720</code> 或 <code>1920×1080</code>），避免非 16:9 画面被安全护栏拦截。</li>
              <li>雷电模拟器默认 ADB 为 <code>127.0.0.1:5555</code>，MuMu 12 默认为 <code>127.0.0.1:16384</code>。</li>
              <li>配置好模拟器安装目录后，控制台会自动探测内置 <code>adb.exe</code>，无需手动配置系统 PATH。</li>
            </ol>
          </div>

          <div className="panel">
            <h3>3. 日常使用工作流 & 安全护栏</h3>
            <ol className="guide-list">
              <li>在「采购」核对凭证，在「作战」查看剿灭、保全和活动。</li>
              <li>在「基建 → 排班与设施」预览排班和定时采集。正式版仅在本地沙盒模拟定时采集。</li>
              <li>打开「任务 → 演练与台账」，选择账号并查看演练结果与拦截原因。</li>
              <li>需要中止时，点击「急停」。已发出的操作无法撤回。请等待操作结束、核实结果，再到「任务 → 演练与台账」解除急停。</li>
            </ol>
          </div>
        </div>
      </details>
    </div>
  )
}
