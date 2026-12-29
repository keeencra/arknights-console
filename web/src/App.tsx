import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { NoticeBar } from './components/RunMonitor'
import Appearance from './components/Appearance'
import Updates from './components/Updates'
import BriefingPanel from './components/BriefingPanel'
import Notebook from './components/Notebook'
import { AccountHandover, Assistance } from './components/Handover'
import { ExportSource, formatTime } from './components/DataSource'
import EventPanel from './components/EventPanel'
import OnboardingPanel from './components/OnboardingPanel'
import PrtsPanel from './components/PrtsPanel'
import RoutinePanel from './components/RoutinePanel'
import { ScheduleOverview } from './components/SchedulerPanel'
import { stepLabel, useAutopilot } from './components/useAutopilot'
import type { GrowthDraft, HealthResponse, OverviewResponse } from './types'

import { Analytics, Board, Navigation, route, path, sections, tabs, type Tab as TabKey } from './components/Terminal'
import { SklandDesk } from './components/SklandDesk'

const SettingsModal = lazy(() => import('./components/SettingsModal'))
const AutopilotPanel = lazy(() => import('./components/AutopilotPanel'))
const GrowthBudget = lazy(() => import('./components/GrowthBudget'))
const Guides = lazy(() => import('./components/Guides'))
const VALID_TABS = Object.keys(tabs) as TabKey[]
const STORAGE_VISITED_KEY = 'ark_console_visited_v1'
const STORAGE_LAST_TAB_KEY = 'ark_console_last_tab_v1'
const ACCOUNT_KEY = 'ark_console_current_account'

function getInitialTab(): TabKey {
  const direct = route()
  if (direct) return direct
  try {
    const visited = window.localStorage.getItem(STORAGE_VISITED_KEY)
    if (!visited) {
      window.localStorage.setItem(STORAGE_VISITED_KEY, '1')
      window.localStorage.setItem(STORAGE_LAST_TAB_KEY, 'onboarding')
      return 'onboarding'
    }
    const saved = window.localStorage.getItem(STORAGE_LAST_TAB_KEY) as TabKey | null
    if (saved && VALID_TABS.includes(saved)) {
      return saved
    }
  } catch {
    return 'onboarding'
  }
  return 'board'
}

const MAA_STATUS_LABEL: Record<string, string> = {
  success: '全部完成',
  running: '有开始记录，结果待核实',
  error: '部分出错',
  stopped: '已停止',
  unknown: '未知',
}

export default function App() {
  const [tab, setTabState] = useState<TabKey>(() => getInitialTab())
  const [compact, setCompact] = useState(() => {
    try { return localStorage.getItem('ark_console_compact') === '1' } catch { return false }
  })
  const setTab = (next: TabKey) => {
    if (tab !== next || route() !== next) history.pushState(null, '', path(next))
    setTabState(next)
    window.scrollTo(0, 0)
  }
  useEffect(() => {
    const navigate = () => setTabState(route() ?? 'board')
    window.addEventListener('popstate', navigate)
    window.addEventListener('hashchange', navigate)
    return () => {
      window.removeEventListener('popstate', navigate)
      window.removeEventListener('hashchange', navigate)
    }
  }, [])
  useEffect(() => {
    document.title = tabs[tab] + ' · 明日方舟战术终端 · Arknights Console'
    try {
      localStorage.setItem(STORAGE_VISITED_KEY, '1')
      localStorage.setItem(STORAGE_LAST_TAB_KEY, tab)
      localStorage.setItem('ark_console_compact', compact ? '1' : '0')
    } catch { /* optional */ }
  }, [tab, compact])
  const [settingsOpen, setSettingsOpen] = useState<boolean | GrowthDraft>(false)
  const [health, setHealth] = useState<HealthResponse | null>(null)
  const [overview, setOverview] = useState<OverviewResponse | null>(null)
  const [selectedId, setSelectedId] = useState(() => {
    try { return sessionStorage.getItem(ACCOUNT_KEY) ?? '' } catch { return '' }
  })
  const selectAccount = (id: string) => {
    setSelectedId(id)
    try { sessionStorage.setItem(ACCOUNT_KEY, id) } catch { /* optional across reloads */ }
  }
  const account = overview?.accounts.find(a => a.id === selectedId) ?? overview?.accounts[0]
  const accountName = (key: string) => overview?.accounts.find(a => a.id === key)?.name || key
  const [error, setError] = useState<string | null>(null)
  const [stopError, setStopError] = useState<string | null>(null)
  const refreshId = useRef(0)
  const [expandedSix, setExpandedSix] = useState<Record<string, boolean>>({})
  const [expandedDepot, setExpandedDepot] = useState<Record<string, boolean>>({})
  const [boxFilter, setBoxFilter] = useState<Record<string, string>>({})
  const demo = overview?.mode === 'demo' || health?.demo_mode === true
  const autopilot = useAutopilot(health, tab === 'autopilot')
  const [reportTarget, setReportTarget] = useState<{ day: string } | null>(null)
  useEffect(() => {
    if (tab !== 'autopilot') setReportTarget(null)
  }, [tab])
  const canConfigure = !!health && !health.forced_demo && !autopilot.running

  const refresh = async () => {
    const id = ++refreshId.current
    try {
      setError(null)
      const [hRes, oRes] = await Promise.all([fetch('/api/health'), fetch('/api/overview')])
      if (!hRes.ok || !oRes.ok) throw new Error('后端接口返回异常')
      const hData: HealthResponse = await hRes.json()
      const oData: OverviewResponse = await oRes.json()
      if (id !== refreshId.current) return
      setHealth(hData)
      setOverview(oData)
      setStopError(null)
    } catch (err) {
      if (id !== refreshId.current) return
      setError(`连接本地后端失败：${err instanceof Error ? err.message : String(err)}`)
    }
  }

  useEffect(() => {
    void refresh()
  }, [])

  useEffect(() => {
    if ((tab !== 'overview' && tab !== 'board') || settingsOpen) return
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void refresh()
    }, 300_000)
    return () => window.clearInterval(timer)
  }, [tab, settingsOpen])

  const triggerEmergencyStop = async () => {
    setStopError(null)
    try {
      const res = await fetch('/api/autopilot/stop', { method: 'POST' })
      if (!res.ok || !(await res.json()).emergency_stop) throw new Error()
      // Discard health responses that were requested before the stop was acknowledged.
      refreshId.current += 1
      setHealth((prev) => prev && { ...prev, emergency_stop: true })
      if (!health) void refresh()
    } catch {
      setStopError('无法确认急停是否生效，请检查后台连接和设备状态，再次尝试急停。')
    }
  }

  const shutdownBackend = async () => {
    try {
      const res = await fetch('/api/server/shutdown', { method: 'POST' })
      const data = await res.json()
      if (!res.ok || !data.ok) {
        setError(typeof data.detail === 'string' ? data.detail : '后台暂时无法退出，请稍后重试。')
        return
      }
      setError('后台服务正在退出，可关闭本浏览器标签页。')
    } catch {
      setError('无法确认退出状态，请检查后台连接。')
    }
  }

  const confirmMonthlyCard = async (accountId: string) => {
    if (demo) return
    await fetch(`/api/accounts/${encodeURIComponent(accountId)}/monthly-card/confirm`, {
      method: 'POST',
    })
    await refresh()
  }

  return (
    <div className={'shell terminal' + (compact ? ' t-compact' : '')}>
      <header className="topbar">
        <div className="t-brand">
          <svg viewBox="0 0 48 48" aria-hidden="true"><path fill="none" stroke="currentColor" strokeWidth="2" d="M24 2 46 24 24 46 2 24Z" />
            <path fill="currentColor" d="m12 32 12-23 12 23-7-3-5-10-5 10zm12-7 5 9H19z"/></svg>
          <div><h1>明日方舟战术终端</h1>
          <p className="subtitle">
            ARKNIGHTS CONSOLE · {health ? `v${health.version}` : '连接中...'}
          </p></div>
        </div>
        <div className="actions">
          {demo && <span className="badge badge-demo">{health?.forced_demo ? '独立演示模式' : '样例数据'}</span>}
          {health?.read_only_mode && <span className="badge badge-safe">只读安全模式</span>}
          {health?.emergency_stop && <span className="tag tag-error">已急停</span>}
          {health && !health.demo_mode && !health.forced_demo && <Updates />}
          <Appearance />
          <button className="btn t-toggle" onClick={() => setCompact(!compact)}>{compact ? '侧栏导航' : '横向导航'}</button>
          <button className="btn" disabled={!canConfigure} onClick={() => setSettingsOpen(true)}>
            设置向导
          </button>
          <button className="btn" onClick={() => void refresh()}>
            刷新数据
          </button>
          <button className="btn btn-danger" disabled={!health} onClick={() => void triggerEmergencyStop()}>
            一键急停
          </button>
          <button className="btn" disabled={!health || autopilot.running} onClick={() => void shutdownBackend()}>
            {health?.forced_demo ? '退出演示后台' : '退出后台'}
          </button>
        </div>
      </header>

      <div className="t-layout">
      <Navigation tab={tab} open={setTab} compact={compact} />
      <div className="t-work">
      <div className="t-title"><h2>{tabs[tab]}</h2>
        <div className="toolbar">
          {tab === 'training' || tab === 'modules' || tab === 'growthDesk'
            ? <button className="btn btn-sm" onClick={() => setTab('growthBudget')}>培养总预算</button>
            : <button className="btn btn-sm" onClick={() => setTab('training')}>培养设置</button>}
          <button className="btn btn-sm" onClick={() => setTab('modeDesk')}>兑换设置</button>
          <button className="btn btn-sm" onClick={() => setTab(tab === 'riicDesk' ? 'closureGuide' : tab === 'sklandDesk' ? 'sklandGuide' : 'tutorials')}>使用教程</button>
        </div>
      </div>
      {account && overview && (
        <div className="account-switch">
          {tab === 'autopilot' ? <strong>全部演练包含所有已加入的账号，也可单独演练本号日常或领奖</strong> : (
            <label>当前账号
              <select className="input" value={account.id} onChange={e => selectAccount(e.target.value)}>
                {overview.accounts.map(a => <option key={a.id} value={a.id}>{a.name} · {a.id}</option>)}
              </select>
            </label>
          )}
          <span>{tab === 'prts' && !demo ? '手动联网查询 · 本地匹配'
            : tab === 'autopilot' ? (__LOCAL_EDITION__ ? '本地演练 · 不操作游戏' : '演练不操作游戏 · 实机需另行确认')
            : tab === 'onboarding' ? '本地导入 · 实机同步需确认'
            : tab === 'sklandDesk' || tab === 'sklandGuide' ? '森空岛 · 授权后只读联网'
            : tab === 'closureGuide' ? '文件交接 · 外站单独打开'
            : tab === 'event' || tab === 'routine' || tab === 'modeDesk' || tab === 'riicDesk' ? '本地规划 · 实机识别需设备'
            : '本地处理'}</span>
          {tab !== 'help' && <button className="btn btn-sm" onClick={() => setTab('help')}>查看数据来源</button>}
        </div>
      )}
      {autopilot.status?.monitor && <NoticeBar data={autopilot.status.monitor} name={accountName} show={day => {
        setReportTarget({ day })
        setTab('autopilot')
      }} />}
      {!__LOCAL_EDITION__ && autopilot.running && (
        <aside className="runner-strip" role="status">
          <strong>全托管{health?.emergency_stop || autopilot.status?.emergency_stop ? '正在停止' : '执行中'}</strong>
          <span>{autopilot.status?.current_account && accountName(autopilot.status.current_account)} {autopilot.status?.batch?.waiting_until ? '等待下一轮' : stepLabel(autopilot.status?.current_step ?? null)}
            {autopilot.status?.monitor?.progress && <> · 已处理 {autopilot.status.monitor.progress.processed}
              {autopilot.status.monitor.progress.total != null && '/' + autopilot.status.monitor.progress.total} 项</>}
          </span>
          {tab !== 'autopilot' && (
            <button className="btn" onClick={() => setTab('autopilot')}>查看执行进度</button>
          )}
          <button className="btn btn-danger" onClick={() => void triggerEmergencyStop()}>立即停止托管</button>
        </aside>
      )}
      {!autopilot.running && tab !== 'autopilot' && !!autopilot.status?.pending.length && (
        <p className="note-line text-warn">
          有 {autopilot.status.pending.length} 项托管结果待核实。
          <button className="btn btn-sm" onClick={() => setTab('autopilot')}>核对执行结果</button>
        </p>
      )}
      {autopilot.unavailable && (
        <p className="alert" role="alert">无法读取本地台账，请检查后台连接，避免重复操作。</p>
      )}

      {demo && (
        <p className="demo-notice" role="status">
          {health?.forced_demo
            ? <>仅展示样例，不读取或修改正式配置。要连接自己的账号，请运行 <code>start.bat</code> 并打开「设置向导」。</>
            : '当前展示样例数据。请在「设置向导」中配置并启用账号，查看自己的数据。'}
        </p>
      )}
      {error && <div className="alert" role="alert">{error}</div>}
      {stopError && <div className="alert" role="alert">{stopError}</div>}
      {health?.emergency_stop && (
        <div className="alert" role="status">
          已发出急停。请等待设备操作结束，在「策略演练与台账」核对结果后再解除锁定。
        </div>
      )}

      {tab === 'board' && account && overview && <main className="stack">
        <Board key={account.id} account={account} overview={overview} open={setTab}
          pending={autopilot.status?.pending.filter(p => p.account_id === account.id).length} />
        <AccountHandover accounts={overview.accounts} selected={account.id} monitor={autopilot} demo={demo}
          onSelect={selectAccount} onOpen={setTab} />
        {overview.tasks && <ScheduleOverview tasks={overview.tasks} demo={demo} />}
      </main>}
      {tab === 'overview' && (
        <main className="stack">
          {overview && <AccountHandover accounts={overview.accounts} selected={account?.id}
            monitor={autopilot} demo={demo} onSelect={selectAccount}
            onOpen={next => setTab(next)} />}
          {overview?.accounts.filter(a => a.id === account?.id).map((acc) => {
            const summaryOnly = acc.box.source === 'summary'
            const sixCount = acc.box.rarities.find((r) => r.rarity === 6)?.count ??
              (summaryOnly && !acc.box.six_stars.length ? '待核实' : acc.box.six_stars.length)
            const maaKind = acc.maa.result?.kind ?? 'unknown'
            const q = (boxFilter[acc.id] ?? '').trim().toLowerCase()
            const filteredSix = q
              ? acc.box.six_stars.filter((op) => op.name.toLowerCase().includes(q))
              : acc.box.six_stars
            const isSixOpen = Boolean(expandedSix[acc.id]) || q.length > 0
            const visibleSix = isSixOpen ? filteredSix : filteredSix.slice(0, 12)
            const isDepotOpen = Boolean(expandedDepot[acc.id])

            return (
              <section className="card" key={acc.id}>
                <div className="card-head">
                  <div>
                    <h2>{acc.name}</h2>
                    <span className="muted-small">
                      {acc.server} · {demo ? '演示账号' : `看板生成 ${formatTime(overview.generated_at)}（本机时间）`}
                    </span>
                  </div>
                  <div className="head-tags">
                    {acc.maa.default_stage && (
                      <span className="tag">默认关卡 {acc.maa.default_stage}</span>
                    )}
                    <span className={`tag tag-${maaKind}`}>
                      MAA 日志 · {acc.maa.ok ? (MAA_STATUS_LABEL[maaKind] ?? maaKind) : '暂无可用记录'}
                    </span>
                  </div>
                </div>

                {acc.errors.map((message, i) => <p key={i} className="text-warn">{message}</p>)}
                <div className="metrics">
                  <div className="metric-box">
                    <span className="label">干员总数 / 六星</span>
                    <strong>
                      {acc.box.present ? `${acc.box.total} / ${sixCount}` : acc.box.source === 'error' ? '待核实' : '未导入'}
                    </strong>
                    <ExportSource data={acc.box} demo={demo} />
                  </div>
                  <div className="metric-box">
                    <span className="label">仓库核心资源</span>
                    <div className="inline-list">
                      {acc.depot.currency.slice(0, 4).map((c) => (
                        <span key={c.id}>
                          {c.name} <b>{c.count.toLocaleString()}</b>
                        </span>
                      ))}
                      {acc.depot.currency.length === 0 && (
                        <span>{acc.depot.present ? '没有已记录的核心资源' : '库存未知'}</span>
                      )}
                    </div>
                    {acc.depot.lmd_verified_at && <span className="muted-small">龙门币已按游戏首页核对</span>}
                    <ExportSource data={acc.depot} demo={demo} />
                  </div>
                  <div className="metric-box">
                    <span className="label">月卡状态</span>
                    {acc.monthly_card?.enabled ? (
                      <div className="mcard-row">
                        <span className={acc.monthly_card.alert ? 'text-warn' : ''}>
                          {acc.monthly_card.text ??
                            `剩余 ${acc.monthly_card.remaining_days ?? '-'} 天`}
                        </span>
                        {!acc.monthly_card.confirmed_today && !demo && (
                          <button
                            className="btn btn-sm"
                            onClick={() => void confirmMonthlyCard(acc.id)}
                          >
                            标记今日已领
                          </button>
                        )}
                      </div>
                    ) : (
                      <span className="muted-small">未启用月卡追踪</span>
                    )}
                  </div>
                </div>

                <div className="subgrid">
                  <div className="panel">
                    <div className="card-head" style={{ marginBottom: 8 }}>
                      <h3>六星干员{acc.box.present && `（${sixCount}）`}</h3>
                      <div className="head-tags">
                        <input
                          className="input"
                          style={{ minWidth: 110, padding: '3px 8px', fontSize: 12 }}
                          placeholder="搜索干员..."
                          value={boxFilter[acc.id] ?? ''}
                          onChange={(e) =>
                            setBoxFilter((prev) => ({ ...prev, [acc.id]: e.target.value }))
                          }
                        />
                        {acc.box.six_stars.length > 12 && !q && (
                          <button
                            className="btn btn-sm"
                            onClick={() =>
                              setExpandedSix((prev) => ({ ...prev, [acc.id]: !prev[acc.id] }))
                            }
                          >
                            {isSixOpen ? '收起' : `展开全部`}
                          </button>
                        )}
                      </div>
                    </div>
                    <div className="chip-list">
                      {visibleSix.map((op) => (
                        <span className="chip" key={op.name}>
                          {op.name} <em>E{op.elite}L{op.level}</em>
                        </span>
                      ))}
                      {visibleSix.length === 0 && (
                        <span className="muted-small">
                          {!acc.box.present ? '暂无干员资料' : summaryOnly && !acc.box.six_stars.length
                            ? '摘要未提供六星名单' : '无匹配干员'}
                        </span>
                      )}
                    </div>
                  </div>

                  <div className="panel">
                    <h3>
                      MAA 最近运行
                      {acc.maa.result?.duration ? `（用时 ${acc.maa.result.duration}）` : ''}
                    </h3>
                    <p className="muted-small">
                      {demo || acc.maa.source === 'demo' ? '演示日志' : acc.maa.ok
                        ? `MAA 本地日志 · 文件更新 ${formatTime(acc.maa.updated_at)}`
                        : acc.maa.source === 'error' ? 'MAA 日志读取失败，状态待核实' : '未找到 MAA 日志，状态待核实'}
                    </p>
                    <div className="chip-list">
                      {acc.maa.summary?.items.map((item, i) => (
                        <span className={`chip tone-${item.tone}`} key={i}>
                          {item.text}
                        </span>
                      ))}
                      {(!acc.maa.summary || acc.maa.summary.items.length === 0) && (
                        <span className="muted-small">{acc.maa.error ?? '暂无最近运行记录'}</span>
                      )}
                    </div>
                    {acc.maa.summary?.notes.map((note, i) => (
                      <p className="note-line" key={i}>
                        {note}
                      </p>
                    ))}
                  </div>

                  <div className="panel">
                    <h3>培养计划（OperProgress）</h3>
                    <div className="chip-list">
                      {acc.plans.map((p) => (
                        <span className="chip" key={p.name}>
                          {p.name} <em>E{p.elite} / 技{p.skill_level} / 专{p.mastery.join('-')}</em>
                        </span>
                      ))}
                      {acc.plans.length === 0 && (
                        <span className="muted-small">暂无启用中的培养计划</span>
                      )}
                    </div>
                  </div>
                </div>

                {acc.depot.present && (
                  <div className="panel" style={{ marginTop: 12 }}>
                    <div className="card-head" style={{ marginBottom: isDepotOpen ? 10 : 0 }}>
                      <h3>仓库高阶材料与养成素材（共 {acc.depot.kinds} 种）</h3>
                      <button
                        className="btn btn-sm"
                        onClick={() =>
                          setExpandedDepot((prev) => ({ ...prev, [acc.id]: !prev[acc.id] }))
                        }
                      >
                        {isDepotOpen ? '收起仓库详情' : '展开仓库材料'}
                      </button>
                    </div>
                    {isDepotOpen && (
                      <div className="subgrid" style={{ marginTop: 8 }}>
                        <div>
                          <span className="label">高阶养成材料</span>
                          <div className="chip-list">
                            {acc.depot.materials.map((m) => (
                              <span className="chip" key={m.id}>
                                {m.name} <em>×{m.count}</em>
                              </span>
                            ))}
                          </div>
                        </div>
                        <div>
                          <span className="label">作战记录 / 技巧概要 / 芯片 / 模组</span>
                          <div className="chip-list">
                            {acc.depot.supplies.map((s) => (
                              <span className="chip" key={s.id}>
                                {s.name} <em>×{s.count}</em>
                              </span>
                            ))}
                          </div>
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </section>
            )
          })}

          {overview?.tasks && <ScheduleOverview tasks={overview.tasks} demo={overview.mode === 'demo'} />}
        </main>
      )}

      {tab === 'growthBudget' && account && overview &&
        <Suspense fallback={<p role="status">正在加载培养总预算…</p>}>
          <GrowthBudget key={account.id} account={account} demo={demo} open={setTab}
            onConfigure={canConfigure && !demo ? setSettingsOpen : undefined} />
        </Suspense>}
      {account && overview && sections[tab] != null && (
        <BriefingPanel key={account.id + ':' + tab} account={account} demo={demo} overview={overview}
          initial={sections[tab]} onReview={() => setTab('autopilot')} />
      )}
      {account && overview && tab === 'analytics' && <Analytics key={account.id} account={account} overview={overview} />}
      {account && overview && tab === 'sklandDesk' && <SklandDesk key={account.id + ':' + overview.generated_at}
        account={account} accounts={overview.accounts} open={setTab} settings={canConfigure ? () => setSettingsOpen(true) : undefined} />}
      {account && (tab === 'tutorials' || tab === 'closureGuide' || tab === 'sklandGuide') &&
        <Suspense fallback={<p role="status">正在加载使用教程…</p>}>
          <Guides key={account.server + account.id + tab + demo} id={account.id} demo={demo} tab={tab}
            account={account} open={setTab} settings={canConfigure ? () => setSettingsOpen(true) : undefined} />
        </Suspense>}
      {(tab === 'notebook' || tab === 'recovery' || tab === 'collectionDesk') && account && (
        <Notebook key={account.server + account.id + demo + tab} account={account} demo={demo}
          initial={tab === 'recovery' ? 2 : tab === 'notebook' ? 1 : 0} />
      )}
      {tab === 'help' && account && (
        <Assistance />
      )}
      {(tab === 'routine' || tab === 'modeDesk' || tab === 'riicDesk') && health && account && (
        <div className="stack">
          <RoutinePanel
            key={account.id + tab} accountId={account.id} open={setTab} area={tab}
            health={health}
            tasks={overview?.tasks}
            onTasksChanged={() => void refresh()}
          />
        </div>
      )}

      {tab === 'event' && health && account && (
        <div className="stack">
          <EventPanel key={account.id} accountId={account.id} health={health} />
        </div>
      )}

      {tab === 'prts' && account && (
        <div className="stack">
          <PrtsPanel key={account.id} account={account} demo={demo} />
        </div>
      )}

      {tab === 'autopilot' && health && (
        <Suspense fallback={<p className="muted-small">正在加载托管台账…</p>}>
          <AutopilotPanel
            reportTarget={reportTarget}
            health={health}
            monitor={autopilot}
            onOpenSettings={() => setSettingsOpen(true)}
            onEmergencyChanged={() => void refresh()}
            onNavigate={(next) => setTab(next)}
          />
        </Suspense>
      )}

      {tab === 'onboarding' && account && health && (
        <div className="stack">
          <OnboardingPanel
            key={account.id}
            account={account}
            health={health}
            onCompleted={() => void refresh()}
            onOpenSettings={() => setSettingsOpen(true)}
          />
        </div>
      )}

      </div></div>
      {canConfigure && settingsOpen && (
        <Suspense fallback={<div className="modal-backdrop" role="status">正在加载设置…</div>}>
          <SettingsModal
            accountId={account?.id}
            budgetDraft={typeof settingsOpen === 'object' ? settingsOpen : undefined}
            open
            onClose={() => setSettingsOpen(false)}
            onSaved={() => void refresh()}
          />
        </Suspense>
      )}
    </div>
  )
}
