import { useEffect, useId, useState } from 'react'
import './module-stage.css'

type Route = {
  id: number; air: boolean; path: number[][]; count: number; jumps: number[]; waypoints?: number[][]
  static: boolean; safe_from: number; conditions: string[]; harmless: boolean; delay?: number; interval?: number
}
type Wave = {
  index: number; count: number; start: number; routes: number[]
  sections: { start: number; count: number }[]
}
type FieldTarget = {
  id: string; name: string; kind: string; costs: number | null; location?: number[]; count?: number
  available: boolean; reason: string
}
type Stage = {
  stage: string; width: number; height: number; analysis_only: string; total: number; conditional_count: number
  ground: number[][]; ranged: number[][]; starts: number[][]; ends: number[][]
  routes: Route[]; waves: Wave[]
  branches: { phase: number; start: number; routes: Route[] }[]
  dynamic_camera: boolean
  field: { devices: FieldTarget[]; cards: FieldTarget[] }
  special?: {
    tags: string[]; reserved: number[][]; excluded: string[]; blocked_edges?: number[][][]
    hostile_total: number; normal_total: number; dp_cap: number
  }
}

// Remount on selection changes. No account or device parameters belong to the stage library.
function useLibrary<T>(path: string) {
  const [data, setData] = useState<T>()
  const [failed, setFailed] = useState(false)
  const [version, setVersion] = useState(0)
  useEffect(() => {
    const ctrl = new AbortController()
    fetch('/api/module-stages' + path, { signal: ctrl.signal, mode: 'same-origin', redirect: 'error' })
      .then(response => {
        if (!response.ok) throw Error()
        return response.json()
      })
      .then(value => { if (!ctrl.signal.aborted) setData(value) })
      .catch(() => { if (!ctrl.signal.aborted) setFailed(true) })
    return () => ctrl.abort()
  }, [path, version])
  const status = failed
    ? <p role="alert">本地关卡资料读取失败。 <button className="btn btn-sm" type="button"
        onClick={() => { setFailed(false); setVersion(n => n + 1) }}>重新读取</button></p>
    : <p role="status">正在读取关卡资料…</p>
  return { data, status }
}

function routeLabel(r: Route) {
  return '路线 ' + (r.id + 1) + ' · ' + (r.static ? '固定点' : r.air ? '空中' : '地面') + (r.jumps.length ? ' · 传送' : '')
}

function Trace({ route, select, active }: { route: Route; select: () => void; active?: boolean }) {
  const { path, jumps, air } = route
  if (!path.length) return <g onClick={select} className="stage-trace">
    <title>{routeLabel(route) + ' · 仅显示脚本路点'}</title>
    {route.waypoints?.map(([x, y], i) => <circle key={i} cx={x} cy={y} r={active ? '.19' : '.13'}
      fill={air ? '#64d9ff' : '#ffbd63'} stroke="#101621" strokeWidth=".05" />)}
  </g>
  // A jump index refers to the first cell *after* teleporting, never a walkable link.
  const trace = path.map(([x, y], i) => (i && !jumps.includes(i) ? 'L' : 'M') + x + ',' + y).join('')
  return <g onClick={select} className="stage-trace">
    <title>{routeLabel(route) + ' · 合计出场 ' + route.count + ' 次'}</title>
    <path d={trace} stroke="transparent" strokeWidth=".35" />
    <path d={trace} stroke={air ? '#64d9ff' : '#ffbd63'} strokeWidth={active ? '.14' : '.085'}
      strokeDasharray={air ? '.32 .16' : undefined} />
    {jumps.map(i => i > 0 && i < path.length && <line key={i} x1={path[i - 1][0]} y1={path[i - 1][1]}
      x2={path[i][0]} y2={path[i][1]} stroke="#dd9aff" strokeWidth=".14" strokeDasharray=".02 .24" />)}
    {(active || route.static || path.length === 1) && <circle cx={path[0][0]} cy={path[0][1]} r=".15" fill={active ? '#fff' : '#f6a9ca'} />}
  </g>
}

function MapView({ stage, routes, active, select, focus }: {
  stage: Stage; routes: Route[]; active?: Route; select: (id: number) => void; focus?: FieldTarget
}) {
  const grid = useId()
  const { width, height } = stage
  if (!width || !height) return <p>本关没有可用的地图尺寸。</p>
  return <figure className="stage-map">
    <svg role="img" aria-label={stage.stage + ' 敌人路线图 · ' + (active ? routeLabel(active) : '本波全部路线')}
      viewBox={[-1.1, -1.1, width + .8, height + .8].join(' ')}>
      <defs>
        <pattern id={grid} width="1" height="1" patternUnits="userSpaceOnUse" x="-.5" y="-.5">
          <rect width="1" height="1" fill="none" stroke="#3b4659" strokeWidth=".025" />
        </pattern>
      </defs>
      {stage.ground.map(([x, y]) => <rect key={'g' + x + ',' + y} x={x - .5} y={y - .5} width="1" height="1" fill="#253044" />)}
      {stage.ranged.map(([x, y]) => <rect key={'r' + x + ',' + y} x={x - .5} y={y - .5} width="1" height="1" fill="#41516a" />)}
      <rect x="-.5" y="-.5" width={width} height={height} fill={'url(#' + grid + ')'} />
      {stage.special?.reserved.map(([x, y], i) => <path key={'reserved' + i} transform={'translate(' + x + ' ' + y + ')'}
        stroke="#fa8caf" strokeWidth=".08" d="M-.22-.22L.22.22M-.22.22L.22-.22"><title>预置或禁用格 ({x}, {y})</title></path>)}
      {stage.special?.blocked_edges?.map(([[x, y], [a, b]], i) =>
        <path key={'edge' + i} transform={'translate(' + (x+a)/2 + ' ' + (y+b)/2 + ')'} stroke="#ff6576" strokeWidth=".1"
          d={x === a ? 'M-.44 0H.44' : 'M0-.44V.44'} />)}
      <g fill="#bac6d7" fontSize=".32" textAnchor="middle">
        {Array.from({ length: width }, (_, x) => <text key={'x' + x} x={x} y="-.69">{x}</text>)}
        {Array.from({ length: height }, (_, y) => <text key={'y' + y} x="-.8" y={y + .11}>{y}</text>)}
      </g>
      {stage.starts.map(([x, y], i) => <path key={'in' + i} d="M-.25-.28L.28 0L-.25 .28Z"
        transform={'translate(' + x + ' ' + y + ')'} fill="#ff777d" />)}
      {stage.ends.map(([x, y], i) => <rect key={'out' + i} x={x - .31} y={y - .31} width=".62" height=".62"
        fill="#183b69" stroke="#529dff" strokeWidth=".1" />)}
      <g fill="none" strokeLinecap="round" strokeLinejoin="round">
        <g opacity={active ? .18 : .85}>{routes.map(r =>
          <Trace key={r.id} route={r} select={() => select(r.id)} />)}</g>
        {active && <Trace active route={active} select={() => select(active.id)} />}
      </g>
      {focus?.location && <g transform={'translate(' + focus.location.join(' ') + ')'} pointerEvents="none">
        <title>{focus.name} · {focus.location.join(', ')}</title>
        <rect x="-.43" y="-.43" width=".86" height=".86" rx=".13" fill="#62f1c433" stroke="#62f1c4" strokeWidth=".075" />
        <circle r=".115" fill="#62f1c4" />
      </g>}
    </svg>
    <figcaption>
      <span><i className="ground" />地面</span><span><i className="air" />空中</span><span><i className="jump" />传送</span>
      <span><b style={{ color: '#ff777d' }}>▶</b> 出敌点</span><span><b style={{ color: '#529dff' }}>▣</b> 防守点</span>
      {(stage.ground.length > 0 || stage.ranged.length > 0) && <span>深灰近战格 · 浅灰高台格</span>}
      {!!stage.special?.reserved.length && <span style={{ color: '#fa8caf' }}>× 预置或禁用格</span>}
      {!!stage.special?.blocked_edges?.length && <span style={{ color: '#ff6576' }}>━ 封锁边</span>}
      {focus?.location && <span style={{ color: '#62f1c4' }}>◉ {focus.name} ({focus.location.join(', ')})</span>}
      {routes.some(r => r.static) && <span style={{ color: '#f6a9ca' }}>● 固定点</span>}
      {routes.some(r => !r.path.length && r.waypoints?.length) && <span>● 脚本路点，未推算连接路径</span>}
    </figcaption>
  </figure>
}

function FieldPanel({ items, focus, select }: { items: FieldTarget[]; focus?: FieldTarget; select: (item: FieldTarget) => void }) {
  if (!items.length) return null
  const candidates = items.filter(t => t.available).length
  return <section className="stage-field" aria-label="场地机关与装置卡">
    <div className="stage-field-title"><strong>场地机关与装置卡</strong><span>可参与规划 {candidates} / {items.length}</span></div>
    <div className="stage-targets">
      {items.map((t, i) => <button type="button" key={i} aria-pressed={focus === t}
        onClick={() => select(t)}><span>{t.name}</span>
        <small>{t.location ? '(' + t.location.join(', ') + ')' : '装置卡' + (t.count ? ' × ' + t.count : '')}</small>
      </button>)}
    </div>
    {focus && <p className="muted-small" role="status">
      <strong className={focus.available ? 'field-ok' : ''}>{focus.available ? '可参与规划' : '仅供查看'}</strong>
      {focus.kind === 'assist' && ' · 干员配合'}
      {focus.costs != null && ['device','card'].includes(focus.kind) && ' · ' + focus.costs + ' 费'}
      {focus.kind === 'card' && !focus.count && focus.available && ' · 战中取得后核对卡槽'} · {focus.reason}
    </p>}
  </section>
}

function StageDetail({ code }: { code: string }) {
  const { data, status } = useLibrary<Stage>('/' + encodeURIComponent(code))
  const [waveNumber, setWave] = useState(0)
  const [route, setRoute] = useState<number>()
  const [target, setTarget] = useState<FieldTarget>()
  if (!data) return status
  if (data.stage !== code) return <p role="alert">资料与关卡编号不符，未显示路线图。</p>
  const wave = data.waves[waveNumber]
  const branch = data.branches[waveNumber - data.waves.length]
  const routes = branch?.routes ?? (wave ? data.routes.filter(r => wave.routes.includes(r.id)) : data.routes)
  const active = routes.find(r => r.id === route)
  const peak = Math.max(1, ...(wave?.sections ?? []).map(s => s.count))
  const countLabel = (n: number) => data.analysis_only ? n + ' 次出场' : n + ' 敌'
  const targets = [...data.field.devices, ...data.field.cards]
  const focus = target ?? targets.find(t => t.available) ?? targets[0]
  return <>
    <div className="stage-heading">
      <strong>{code}</strong>
      <span>{data.analysis_only ? '主流程脚本 ' : '全关 '}{countLabel(data.total)} · {data.waves.length} 波 · {data.routes.length} 条路线</span>
      {data.conditional_count > 0 && <span>另有 {data.conditional_count} 条条件出场指令</span>}
      {data.analysis_only && !data.special && <span className="text-warn">仅供分析 · {data.analysis_only}</span>}
    </div>
    {data.special && <div className="stage-special">
      <strong>特殊机制</strong>
      {data.special.tags.map(t => <span className="tag" key={t}>{t}</span>)}
      <p>普通难度主流程 {data.special.normal_total} 次出场，其中敌方 {data.special.hostile_total} 次 · 初始费用上限 {data.special.dp_cap} · 预留 {data.special.reserved.length} 格
        {data.special.excluded.length > 0 && ' · 排除 ' + data.special.excluded.length + ' 名干员'}
        {data.dynamic_camera && ' · 可按需校准非整格位移、纵向移动和缩放。镜头移动后的部署与技能需单独授权。'}</p>
      {data.dynamic_camera && data.stage === '16-16' && <p>第二画面的矿道 (26,3) 需同时开启「按目标格高度校正」和移镜后的隐蔽矿道操作。</p>}
    </div>}
    <div className="stage-body">
      <MapView stage={data} routes={routes} active={active} select={setRoute} focus={focus} />
      <div className="stage-controls">
        <label>敌人波次
          <select className="input" disabled={!wave && !branch} value={waveNumber}
            onChange={e => { setWave(Number(e.target.value)); setRoute(undefined) }}>
            {!wave && !branch && <option value={0}>暂无波次资料</option>}
            {data.waves.map((w, i) => <option value={i} key={w.index}>第 {w.index} 波 · {countLabel(w.count)} · 约 {w.start} 秒起</option>)}
            {data.branches.map((b, i) => <option value={i + data.waves.length} key={'branch' + i}>条件出场 {i + 1} · 阶段 {b.phase} · {b.routes.length} 条指令</option>)}
          </select>
        </label>
        <label>高亮路线
          <select className="input" value={route ?? ''} disabled={!routes.length}
            onChange={e => setRoute(e.target.value === '' ? undefined : Number(e.target.value))}>
            <option value="">{routes.length ? '全部路线 · ' + routes.length + ' 条' : '暂无可绘制的路线'}</option>
            {routes.map(r => <option key={r.id} value={r.id}>{routeLabel(r)} · 合计 {countLabel(r.count)}</option>)}
          </select>
        </label>
        {active && <p className="muted-small" role="status">{active.path.length
          ? '起点 (' + active.path[0].join(', ') + ') → 终点 (' + active.path[active.path.length - 1].join(', ') + ') · 传送 ' + active.jumps.length + ' 次'
          : active.waypoints?.length ? '仅标出 ' + active.waypoints.length + ' 个脚本路点。' : '此路线没有可用的路点。'}</p>}
        {active && (active.conditions.length > 0 || active.safe_from > 0 || active.harmless) && <p className="text-warn">
          {active.conditions.join(' · ')} {active.harmless && '不计作威胁。'}
          {active.safe_from > 0 && (active.safe_from >= active.path.length ? '全段仅作参考。' : '前 ' + active.safe_from + ' 个点不用于布防。')}
        </p>}
        {branch && <div><strong>触发后延迟 {branch.start} 秒</strong>
          <p className="muted-small">按触发条件单独计时，可能跳过或重复触发。{active && '此指令再等待 ' + active.delay + ' 秒，出场间隔 ' + active.interval + ' 秒。'}</p>
        </div>}
        {wave && <div>
          <strong>本波出敌分段 · {wave.sections.length} 段</strong>
          {wave.sections.length ? <ol className="stage-bars">
            {wave.sections.map((s, i) => <li key={i}>
              <span>约 {s.start} 秒</span>
              <span><i style={{ width: (100 * s.count / peak) + '%' }} /></span>
              <span>{countLabel(s.count)}</span>
            </li>)}
          </ol> : <p className="muted-small">暂无出敌分段资料。</p>}
        </div>}
      </div>
    </div>
    <FieldPanel items={targets} focus={focus} select={setTarget} />
    <p className="muted-small">点击图中路线或从列表选择。时间从开战起估算，实际出敌受清场和关卡机制影响。路线图仅作参考，能否生成作业以演练为准。</p>
  </>
}

function StageSearch({ stages }: { stages: string[] }) {
  const list = useId()
  const [code, setCode] = useState(stages.includes('4-7') ? '4-7' : stages[0])
  const [input, setInput] = useState(code)
  const [invalid, setInvalid] = useState(false)
  if (!stages.length) return <p role="status">暂无内置关卡资料。</p>
  return <>
    <form onSubmit={e => {
      e.preventDefault()
      const next = input.trim().toUpperCase()
      if (!stages.includes(next)) return setInvalid(true)
      setCode(next)
      setInput(next)
      setInvalid(false)
    }}>
      <label>关卡编号<input className="input" type="search" list={list} maxLength={32} value={input}
        onChange={e => { setInput(e.target.value); setInvalid(false) }} /></label>
      <datalist id={list}>{stages.map(s => <option value={s} key={s} />)}</datalist>
      <button type="submit" className="btn">查看路线</button>
      <span className="muted-small">本地资料 · {stages.length} 关 · 仅查看，不修改托管设置</span>
    </form>
    {invalid ? <p role="alert" className="text-warn">请输入已收录的关卡编号，例如 {stages[0]}。</p>
      : <StageDetail key={code} code={code} />}
  </>
}

export default function ModuleStageExplorer() {
  const { data, status } = useLibrary<{ stages: string[] }>('')
  return <section className="stage-explorer" aria-label="敌人路线与波次图">
    {data ? <StageSearch stages={data.stages} /> : status}
  </section>
}
