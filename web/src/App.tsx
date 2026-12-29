import { Component, lazy, type ReactNode, Suspense, useEffect, useRef, useState } from 'react'
import { NoticeBar } from './components/RunMonitor'
import Appearance from './components/Appearance'
import Updates from './components/Updates'
import BriefingPanel from './components/BriefingPanel'
import Notebook from './components/Notebook'
import { AccountHandover, Assistance } from './components/Handover'
import { ExportSource, formatTime } from './components/DataSource'
import PrtsPanel from './components/PrtsPanel'
import { ScheduleOverview } from './components/SchedulerPanel'
import { stepLabel, useAutopilot } from './components/useAutopilot'
import type { GrowthDraft, HealthResponse, OverviewResponse } from './types'

import { Board } from './components/Home'
import { Analytics, Finder, Glyph, Navigation, SectionLinks, route, path, sections, tabs, type Tab as TabKey } from './components/Terminal'
import { SklandDesk } from './components/SklandDesk'

const EventPanel = lazy(() => import('./components/EventPanel'))
const OnboardingPanel = lazy(() => import('./components/OnboardingPanel'))
const RoutinePanel = lazy(() => import('./components/RoutinePanel'))
const SettingsModal = lazy(() => import('./components/SettingsModal'))
const AutopilotPanel = lazy(() => import('./components/AutopilotPanel'))
const GrowthBudget = lazy(() => import('./components/GrowthBudget'))
const Guides = lazy(() => import('./components/Guides'))
const ACCOUNT_KEY = 'ark_console_current_account'
const pageLessons: Partial<Record<TabKey, string>> = {
  onboarding: 'first', prts: 'battle', briefing: 'battle',
  training: 'plan', modules: 'plan', growthBudget: 'plan',
  riicDesk: 'shift', modeDesk: 'shop', autopilot: 'guard', review: 'guard',
  overview: 'archive', recovery: 'archive',
}

function getInitialTab(): TabKey {
  return route() ?? 'board'
}

const MAA_STATUS_LABEL: Record<string, string> = {
  success: '全部完成',
  running: '有开始记录，结果待核实',
  error: '部分出错',
  stopped: '已停止',
  unknown: '未知',
}

class PanelBoundary extends Component<{
  name: string
  children: ReactNode
  dismiss?: () => void
}, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  render() {
    if (!this.state.failed) return this.props.children
    return <section className="card" role="alert">
      <h2>无法打开{this.props.name}</h2>
      <p>请确认客户端后台仍在运行。若刚更新版本，请刷新页面。刷新会清除未保存的输入。</p>
      <div className="toolbar">
        <button className="btn btn-primary" onClick={() => window.location.reload()}>刷新页面</button>
        {this.props.dismiss && <button className="btn" onClick={this.props.dismiss}>关闭提示</button>}
      </div>
    </section>
  }
}

export default function App() {
  const [tab, setTabState] = useState<TabKey>(() => getInitialTab())
  const systemMenu = useRef<HTMLDetailsElement>(null)
  const [moduleSearch, setModuleSearch] = useState<{ id: string; text: string } | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const setTab = (next: TabKey) => {
    if (tab !== next || route() !== next) history.pushState(null, '', path(next))
    if (systemMenu.current) systemMenu.current.open = false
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
    if (tab !== 'modules') setModuleSearch(null)
    if (systemMenu.current) systemMenu.current.open = false
  }, [tab])
  useEffect(() => {
    const close = (event: Event) => {
      const el = systemMenu.current
      if (el?.open && !el.contains(event.target as Node)) el.open = false
    }
    document.addEventListener('pointerdown', close)
    document.addEventListener('focusin', close)
    return () => {
      document.removeEventListener('pointerdown', close)
      document.removeEventListener('focusin', close)
    }
  }, [])
  const [lesson, setLesson] = useState<{ id: string; topic: string } | null>(null)
  useEffect(() => { if (tab !== 'tutorials') setLesson(null) }, [tab])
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
    setRefreshing(true)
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
    } finally {
      if (id === refreshId.current) setRefreshing(false)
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
      setRefreshing(false)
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
    <div className={'shell terminal game-shell' + (tab === 'board' ? ' game-home' : '')}>
      <header className="topbar game-head">
        <button type="button" className="t-brand" aria-label="返回首页" onClick={() => setTab('board')}>
          <svg viewBox="0 0 48 48" aria-hidden="true"><path fill="none" stroke="currentColor" strokeWidth="2" d="M24 2 46 24 24 46 2 24Z" />
            <path fill="currentColor" d="m12 32 12-23 12 23-7-3-5-10-5 10zm12-7 5 9H19z"/></svg>
          <span><strong>明日方舟战术终端</strong>
            <small>ARKNIGHTS CONSOLE　{health ? 'v' + health.version : '连接中'}</small></span>
        </button>
        {account && overview && <label className="game-account">
          <span>{demo ? '示例账号' : '当前账号'}</span>
          <select aria-label="当前账号" value={account.id} onChange={e => selectAccount(e.target.value)}>
            {overview.accounts.map(a => <option key={a.id} value={a.id}>{a.name}{overview.accounts.length > 1 ? ' · ' + a.id : ''}</option>)}
          </select></label>}
        <div className="head-buttons">
          <Finder open={setTab} />
          <button type="button" className="quick" disabled={refreshing} title="刷新本地数据" aria-label="刷新数据" onClick={() => void refresh()}><Glyph name="refresh" /></button>
          <button type="button" className="quick" disabled={!canConfigure} onClick={() => setSettingsOpen(true)} title="设置向导" aria-label="设置向导">
            <Glyph name="settings" /><span>设置</span>
          </button>
          <details className="system-menu" ref={systemMenu} onKeyDown={e => {
            if (e.key === 'Escape' && systemMenu.current) systemMenu.current.open = false
          }}>
            <summary>更多<Glyph name="expand" /></summary>
            <div>
              <button onClick={() => setTab('onboarding')}>账号接入</button>
              <button onClick={() => setTab('sklandDesk')}>森空岛</button>
              <button onClick={() => setTab('tutorials')}>使用教程</button>
              <button onClick={() => setTab('help')}>数据与隐私</button>
              {health && !health.demo_mode && !health.forced_demo && <Updates />}
              <Appearance />
              <button disabled={!health || autopilot.running} onClick={() => void shutdownBackend()}>
                {health?.forced_demo ? '退出演示后台' : '退出后台'}
              </button>
            </div>
          </details>
          <button type="button" aria-label="一键急停" className="quick e-stop" disabled={!health} onClick={() => void triggerEmergencyStop()}>
            <Glyph name="stop" />{health?.emergency_stop ? '已急停' : '急停'}
          </button>
        </div>
      </header>

      <div className="t-layout">
      <Navigation tab={tab} open={setTab} />
      <div className="t-work">
      <SectionLinks tab={tab} open={setTab} />
      <div className="mode-line">
        {demo && <span>{health?.forced_demo ? '独立演示' : '示例数据'}</span>}
        {health?.read_only_mode && <span>只读模式</span>}
        {tab === 'autopilot' ? '全部演练包含已加入账号，仅演练时不会操作游戏'
          : tab === 'prts' && !demo ? '手动联网查询 · 本机匹配'
          : tab === 'sklandDesk' || tab === 'sklandGuide' ? '确认授权后只读联网'
          : tab === 'closureGuide' ? '外部网站单独打开'
          : tab === 'onboarding' && !demo ? '实机同步需要确认'
          : ''}
        {account && pageLessons[tab] ? <button onClick={() => {
          setLesson({ id: account.id, topic: pageLessons[tab]! })
          setTab('tutorials')
        }}>本页教程 →</button>
          : tab !== 'board' && <button onClick={() => setTab('board')}>返回首页</button>}
      </div>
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

      {demo && tab !== 'board' && (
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
          已发出急停。请等待设备操作结束，在「任务 → 演练与台账」核对结果后再解除锁定。
        </div>
      )}

      <PanelBoundary key={tab + ':' + account?.id} name={tabs[tab]}>
      {tab === 'board' && account && overview && <main className="stack">
        <Board key={account.id} account={account} overview={overview} open={setTab}
          pending={autopilot.unavailable ? undefined : autopilot.status?.pending.length}
          stopped={!!health?.emergency_stop} running={autopilot.running} forcedDemo={!!health?.forced_demo}
          readOnly={!!health?.read_only_mode}
          configure={canConfigure ? () => setSettingsOpen(true) : undefined} />
        {overview.accounts.length > 1 && <details className="handover-fold">
          <summary>查看全部 {overview.accounts.length} 个账号的交接记录</summary>
          <AccountHandover accounts={overview.accounts} selected={account.id} monitor={autopilot} demo={demo}
            onSelect={selectAccount} onOpen={setTab} />
        </details>}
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
          initial={sections[tab]} onReview={() => setTab('autopilot')} open={setTab}
          moduleSearch={moduleSearch?.id === account.id ? moduleSearch.text : ''}
          onModules={text => { setModuleSearch({ id: account.id, text }); setTab('modules') }} />
      )}
      {account && overview && tab === 'analytics' && <Analytics key={account.id} account={account} overview={overview} />}
      {account && overview && tab === 'sklandDesk' && <SklandDesk key={account.id + ':' + overview.generated_at}
        account={account} accounts={overview.accounts} open={setTab} settings={canConfigure ? () => setSettingsOpen(true) : undefined} />}
      {account && (tab === 'tutorials' || tab === 'closureGuide' || tab === 'sklandGuide') &&
        <Suspense fallback={<p role="status">正在加载使用教程…</p>}>
          <Guides key={account.server + account.id + tab + demo} id={account.id} demo={demo} tab={tab}
            initialTopic={lesson?.id === account.id ? lesson.topic : undefined}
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
          <Suspense fallback={<p role="status">正在加载{tabs[tab]}…</p>}>
          <RoutinePanel
            key={account.id + tab} accountId={account.id} open={setTab} area={tab}
            health={health}
            tasks={overview?.tasks}
            onTasksChanged={() => void refresh()}
          />
          </Suspense>
        </div>
      )}

      {tab === 'event' && health && account && (
        <div className="stack">
          <Suspense fallback={<p role="status">正在加载限时活动…</p>}>
            <EventPanel key={account.id} accountId={account.id} health={health} />
          </Suspense>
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
          <Suspense fallback={<p role="status">正在加载账号接入…</p>}>
            <OnboardingPanel
              key={account.id}
              account={account}
              health={health}
              onCompleted={() => void refresh()}
              onMatched={() => setTab('prts')}
              onOpenSettings={() => setSettingsOpen(true)}
            />
          </Suspense>
        </div>
      )}

      </PanelBoundary>
      </div></div>
      {canConfigure && settingsOpen && (
        <PanelBoundary name="设置" dismiss={() => setSettingsOpen(false)}>
        <Suspense fallback={<div className="modal-backdrop" role="status">正在加载设置…</div>}>
          <SettingsModal
            accountId={account?.id}
            budgetDraft={typeof settingsOpen === 'object' ? settingsOpen : undefined}
            open
            onClose={() => setSettingsOpen(false)}
            onSaved={firstAccount => {
              if (firstAccount) { selectAccount(firstAccount); setTab('onboarding') }
              void refresh()
            }}
          />
        </Suspense>
        </PanelBoundary>
      )}
    </div>
  )
}
