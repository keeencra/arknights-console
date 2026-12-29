import type { AccountOverview, OverviewResponse, ShiftSummary } from '../types'
import { districts, Glyph, path, type Open, type Tab } from './Terminal'
import { phaseLabel, shiftAt, shiftLabel, useShift } from './ShiftLine'
import { formatTime } from './DataSource'

type Props = {
  account: AccountOverview
  overview: OverviewResponse
  open: Open
  pending?: number
  stopped: boolean
  running: boolean
  forcedDemo: boolean
  readOnly: boolean
  configure?: () => void
}

function actionFor(a: AccountOverview, s: ShiftSummary | undefined, o: Props): [Tab, string, string] {
  if (o.pending === undefined) return ['autopilot', '核对台账', '尚未取得本地台账状态']
  if (o.stopped || o.pending) return ['autopilot', '查看执行记录', o.stopped ? '急停已生效' : '有提交结果需要核实']
  if (o.running) return ['autopilot', '查看进度', '正在执行已确认的任务']
  if (o.overview.mode === 'demo') {
    return o.forcedDemo
      ? ['prts', '试用作业匹配', '示例编队可离线试用']
      : ['onboarding', '接入我的账号', '先添加账号，再导入干员与仓库']
  }
  if (!a.box.present || a.box.source !== 'maa_export' || !a.depot.present || a.errors.length) {
    return ['onboarding', '核对本地档案', '需核对 MAA 导出的干员与仓库']
  }
  if (a.maa.result?.kind === 'error' || a.maa.result?.kind === 'stopped') {
    return ['dailyDesk', '查看日常记录', '最近的 MAA 任务未正常结束']
  }
  if (s?.tired) return ['riicDesk', '查看基建排班', '最近记录有 ' + s.tired + ' 名干员疲劳']
  if (s?.phase === 'pioneer' && s.stage) {
    return s.stage.battle ? ['prts', '匹配本关作业', '按本号练度核对 ' + s.stage.code + ' 候选编队']
      : ['briefing', '查看主线进度', s.stage.code + ' 是特殊关卡，请先在游戏内确认进度']
  }
  if (s?.weekly && s.weekly[0] < s.weekly[1]) {
    return ['routine', '核对周常', '本周剿灭合成玉 ' + s.weekly.join(' / ')]
  }
  if (!s || s.status !== 'current') {
    return ['sklandDesk', '核对森空岛', '关联并刷新本号后可核对主线、理智和基建']
  }
  return ['growthBudget', '规划备料', '合并干员与模组计划，查看材料缺口']
}

export function Board(props: Props) {
  const { account: a, overview, open, pending } = props
  const demo = overview.mode === 'demo'
  const s = useShift(a.shift, demo)
  const [destination, label, why] = actionFor(a, s, props)
  const money = (id: string) => a.depot.currency.find(c => c.id === id)?.count.toLocaleString() ?? '—'
  const summary = {
    combat: s?.stage ? '主线 ' + s.stage.code + '　/　作业匹配' : '关卡与作业匹配',
    roster: a.box.present ? a.box.total.toLocaleString() + ' 名干员' : '档案与培养',
    base: s?.tired == null ? '排班与设施' : s.tired ? s.tired + ' 人疲劳' : '暂无疲劳记录',
    shop: a.certs.yellow != null ? '黄票 ' + a.certs.yellow.toLocaleString() : '凭证与兑换',
    tasks: pending ? pending + ' 项待核实' : '日常与台账',
    archive: a.depot.present ? '仓库 ' + a.depot.kinds.toLocaleString() + ' 种' : '仓库与统计',
    support: '账号接入',
  }
  const follow = demo && destination === 'onboarding' && props.configure ? props.configure : () => open(destination)
  const inventory = a.depot.synced_at ?? a.depot.updated_at
  return <div className="home-view">
    <div className="resource-bar" aria-label="本号资源">
      <div className="period">
        <span>{demo ? '示例班次' : '当前班次'}</span>
        <strong>{s ? s.period + ' – ' + s.next_period.slice(11, 16) : '待刷新'}</strong>
        <small>{s?.game_day}　北京</small>
      </div>
      <div className="resource-list">
        <button onClick={() => open('sklandDesk')} title={'森空岛 ' + (shiftAt(s?.at) || '待同步')}><i className="r-ap" />理智<b>{s?.ap?.[0] ?? '—'}</b>{s?.ap && <small>/ {s.ap[1]}</small>}</button>
        <button onClick={() => open('overview')}><i className="r-lmd" />龙门币<b>{money('4001')}</b></button>
        <button onClick={() => open('overview')}><i className="r-crystal" />合成玉<b>{a.pulls.orundum?.toLocaleString() ?? '—'}</b></button>
        <button onClick={() => open('overview')}><i className="r-prime" />源石<b>{a.pulls.originite_prime?.toLocaleString() ?? '—'}</b></button>
      </div>
    </div>
    <div className="home-grid">
      <section className="home-scene" aria-label="本号交接">
        <div className="scene-top"><span><i />{demo ? '演示档案' : a.server === 'official' ? '官服' : a.server === 'bilibili' ? 'B 服' : a.server}{!demo && props.readOnly && ' · 只读'}</span>
          <span>{phaseLabel(s)}</span></div>
        <div className="scene-focus">
          <div className="scene-kicker">OPERATIONS　/　{demo ? 'DEMO' : 'LOCAL'}</div>
          <h2>{a.name}</h2>
          <p>{shiftLabel(s)}</p>
          <div className="scene-next">
            <div><small>建议下一步</small><span>{why}</span></div>
            <button onClick={follow}>{label}<Glyph name="arrow" /></button>
          </div>
        </div>
      </section>
      <nav className="launch-grid" aria-label="常用入口">
        {districts.slice(0, 6).map(d => {
          const to = d.id === 'tasks' && pending ? 'autopilot' : d.items[0]
          return <a key={d.id} className={'launch-tile launch-' + d.id} href={path(to)} onClick={e => {
            if (e.ctrlKey || e.shiftKey || e.metaKey || e.altKey) return
            e.preventDefault()
            open(to)
          }}>
            <Glyph name={d.id} />
            <div><small>{d.en}</small><strong>{d.name}</strong><span>{summary[d.id]}</span></div>
            {((d.id === 'tasks' && !!pending) || (d.id === 'base' && !!s?.tired)) && <i className="attention-dot" aria-label="有待核对内容" />}
            <Glyph name="arrow" />
          </a>
        })}
      </nav>
    </div>
    <div className="home-foot">
      <span>{demo ? '样例数据' : '森空岛 ' + (s?.status === 'current' ? shiftAt(s.at) : '待核对')}
        {'　·　'}仓库{demo ? '示例' : inventory ? ' ' + formatTime(inventory) : '待导入'}</span>
      <div><button onClick={() => open('onboarding')}>账号接入</button>
        <button onClick={() => open('sklandDesk')}>森空岛</button>
        <button onClick={() => open('tutorials')}>使用教程</button>
      </div>
    </div>
    {(demo || !a.box.present || !a.depot.present) && <section className="start-path" aria-label="开始使用">
      <h3>{props.forcedDemo ? '演示导览' : demo ? '初次使用' : '补齐档案'}</h3>
      <button onClick={props.forcedDemo ? () => open('tutorials') : props.configure ?? (() => open('onboarding'))}>
        <i>01</i>{props.forcedDemo ? '查看教程' : demo ? '添加账号' : '核对账号'}
      </button>
      <Glyph name="arrow" />
      <button onClick={() => open(props.forcedDemo ? 'growthDesk' : 'onboarding')}>
        <i>02</i>{props.forcedDemo ? '查看干员' : '导入 MAA 档案'}
      </button>
      <Glyph name="arrow" />
      <button onClick={() => open('prts')}><i>03</i>按练度找作业</button>
    </section>}
  </div>
}
