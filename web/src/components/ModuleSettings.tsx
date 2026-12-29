import { useEffect, useState } from 'react'
import { requiresJobChecks } from './ModuleJobSettings'
import type { DailyPolicy } from '../types'
import type { ModuleReport } from './ModulePanel'
import { ModulePrerequisites } from './ModuleShared'
import { formatTime } from './DataSource'
import { missingNavigation, navigationText } from './moduleNavigation'

interface Props {
  id: string
  p: DailyPolicy
  disabled: boolean
  change: (policy: DailyPolicy) => void
}

export function ModuleSettings({ id, p, disabled, change }: Props) {
  const [report, setReport] = useState<ModuleReport | null>()
  useEffect(() => {
    const abort = new AbortController()
    setReport(undefined)
    fetch('/api/accounts/' + encodeURIComponent(id) + '/modules', { signal: abort.signal })
      .then(async response => response.ok ? response.json() : null)
      .then(data => { if (!abort.signal.aborted) setReport(data?.account_id === id ? data : null) })
      .catch(() => { if (!abort.signal.aborted) setReport(null) })
    return () => abort.abort()
  }, [id])
  if (report === undefined) return <p role="status">正在读取本号模组计划…</p>
  if (!report || report.account_id !== id || !report.saved_at || !report.plan.targets.length)
    return <p className="text-warn">请先在「作战规划 → 模组培养」为本号保存目标，并核对当前等级。</p>
  const goals = report.plan.targets.filter(t => t.priority <= p.module_priority)
  const unique = [...new Set(goals.map(t => t.module))]
  const active = p.module_training && p.module_actions.includes('mission')
  const stages = (mid: string, mission: number) =>
    p.module_routes.filter(r => r.module !== mid || r.mission !== mission)
  const obsolete = p.module_routes.filter(r => !report.plan.targets.some(t => t.module === r.module))
  return <div className="module-source">
    <div className="card-head"><strong>本号模组计划 · {unique.length} 个型号</strong>
      <span className="muted-small">已保存 {formatTime(report.saved_at)}</span></div>
    <p className="muted-small">计划保留 {report.plan.reserve.toLocaleString()} 龙门币。等级以导出或补录为准，演练会再扣除本号已核实的进度。</p>
    {!goals.length && <p className="text-warn">当前优先级范围内没有目标。</p>}
    {unique.map(mid => {
      const o = report.options[mid]
      const current = o.current ?? report.plan.confirmed[mid]
      const targets = goals.filter(t => t.module === mid)
      const target = Math.min(p.module_max_level, targets[targets.length - 1].level)
      const ready = o.owned && o.elite === 2 && (o.op_level ?? 0) >= o.level
      return <div className="module-route" key={mid}>
        <div className="card-head">
          <strong>P{targets[0].priority} · {o.name} · {o.code}</strong>
          <span className="tag">{current == null ? '等级待核实' : current === 0 ? '未解锁' : 'Lv.' + current}
            {current != null && current >= target ? ' · 已达标' : ' → Lv.' + target}</span>
        </div>
        {targets.some(t => t.deadline) && <p className="muted-small">计划截止（北京时间） · {targets.map(t =>
          'P' + t.priority + ' Lv.' + t.level + ' ' + (t.deadline?.slice(0, 16).replace('T', ' ') || '未设置')).join('、')}</p>}
        {!ready && <p className="text-warn">需要持有干员并达到精二 {o.level} 级才能执行模组操作。</p>}
        {current == null && <p className="text-warn">请在模组培养补录实测等级，确认尚未解锁时填 0。</p>}
        {active && current === 0 && Array.from({ length: o.missions }, (_, j) => j + 1).map(mission => {
          const route = p.module_routes.find(r => r.module === mid && r.mission === mission)
          const prefix = o.name + ' ' + o.code + ' 任务 ' + mission
          const prts = route && route.mode !== 'proxy'
          const smart = route?.stage === 'AUTO'
          const condition = o.conditions[mission - 1]
          const nav = condition?.navigation
          const missing = nav && missingNavigation(nav, p)
          const mapLabel = smart ? condition?.stage || '本次选中关卡' : route?.stage
          const enforce = smart || !!nav || (prts && (!!condition?.profession || p.module_check_conditions || requiresJobChecks(p)))
          const update = (patch: Partial<DailyPolicy['module_routes'][number]>) => {
            const next = { module: mid, mission, stage: '', mode: 'proxy' as const, skill: 0, job_id: 0, ...route, ...patch }
            const routes = stages(mid, mission)
            if (next.stage) routes.push(next)
            change({ ...p, module_routes: routes })
          }
          return <div className="module-mission" key={mission}>
            <div className="module-rule">
              <strong>任务 {mission}</strong>
              <span>{condition?.summary || '条件待核实'}</span>
              {nav && <span className="muted-small module-path">{navigationText(nav)}</span>}
              <ModulePrerequisites stages={condition?.prerequisites} cross={condition?.cross_prerequisites} />
            </div>
            <label className="check-row"><input type="checkbox" aria-label={prefix + ' 智能选关'}
              disabled={disabled || !condition} checked={smart}
              onChange={e => update({ stage: e.target.checked ? 'AUTO' : '', mode: 'prts', skill: 0, job_id: 0 })} />
              智能选关并匹配 PRTS 作业</label>
            <div className="form-grid">
              {smart ? <label className="field"><span className="label">智能选关</span>
                <input className="input" readOnly value={condition?.stage ? '限定 ' + condition.stage
                  : p.module_stage_pool.length ? '从 ' + p.module_stage_pool.length + ' 关中匹配' : '待填写候选关卡'} /></label>
                : <label className="field"><span className="label">指定关卡</span>
                <input className="input" aria-label={prefix + ' 关卡'} disabled={disabled} maxLength={9}
                  placeholder={nav ? '限定 ' + condition.stage : '留空不执行'} value={route?.stage ?? ''}
                  onChange={e => {
                    const stage = e.target.value.trim().toUpperCase()
                    update({ stage, mode: stage === 'AUTO' ? 'prts' : 'proxy', skill: 0, job_id: 0 })
                  }} />
              </label>}
              <label className="field"><span className="label">作战方式</span>
                <select className="input" aria-label={prefix + ' 作战方式'} disabled={disabled || !route || smart}
                  value={prts ? 'prts' : 'proxy'}
                  onChange={e => update({ mode: e.target.value === 'prts' ? 'prts' : 'proxy', skill: 0, job_id: 0 })}>
                  <option value="proxy">仅用已有代理</option>
                  <option value="prts">PRTS 自动编队作战</option>
                </select></label>
              {prts && <>
                <label className="field"><span className="label">{o.name} · 携带技能</span>
                  <select className="input" aria-label={prefix + ' 携带技能'} disabled={disabled} value={route.skill}
                    onChange={e => update({ skill: Number(e.target.value), mode: 'prts' })}>
                    <option value={0}>{enforce && condition?.skills ? '按任务要求' : '由作业决定'}</option>
                    {[1,2,3].map(n => <option key={n} value={n} disabled={!!(enforce && condition?.skills && !condition.skills.includes(n))}>{n} 技能</option>)}
                  </select></label>
                <label className="field"><span className="label">限定作业编号</span>
                  <input className="input" aria-label={prefix + ' 作业编号'} type="number" min={1} max={2147483647}
                    disabled={disabled} placeholder="留空自动匹配" value={route.job_id || ''}
                    onChange={e => update({ job_id: Number(e.target.value), mode: 'prts' })} /></label>
              </>}
            </div>
            {route && !smart && enforce && condition?.stage && condition.stage !== route.stage &&
              <p className="text-warn">本任务限定 {condition.stage}，请核对关卡。</p>}
            {route && !smart && !nav && /^(?:R8|[A-Z]{2})-/.test(route.stage) &&
              <p className="text-warn">本任务未指定扩展关卡，请改用普通主题曲关卡。</p>}
            {route && missing && <p className="text-warn">请在「扩展关卡导航」勾选{missing}。</p>}
            {route && nav && nav.cost > p.sanity_cost_limit &&
              <p className="text-warn">本关需 {nav.cost} 理智，超过单场上限。</p>}
            {p.module_push && route?.mode === 'proxy' && (!!condition?.prerequisites?.length || !!condition?.cross_prerequisites?.length) &&
              <p className="muted-small">目标关仅用已有代理，跳过该关的前置路线。</p>}
            {p.module_push && prts && !p.module_cross_chapter && !!condition?.cross_prerequisites?.length &&
              <p className="muted-small">仅推进本章。若目标依赖未通关的前一章节，请开启「跨章节推图」。</p>}
            {prts && <>
              <label className="check-row"><input type="checkbox" checked={route.mode === 'replace'} disabled={disabled}
                onChange={e => update({ mode: e.target.checked ? 'replace' : 'prts' })} />
                允许覆盖 {mapLabel} 已有的代理记录</label>
              <p className={route.mode === 'replace' ? 'text-warn' : 'muted-small'}>
                {route.mode === 'replace' ? '原代理可能丢失。' : '仅在确认没有代理记录时新建，已有记录时停止。'}
                {p.module_support ? '借助战时无法保存代理。' : '三星后核实新代理，后续复用。'}
                {route.job_id ? '已指定作业，不自动切换或生成。' : '指定编号须在查询范围内。'}</p>
            </>}
          </div>
        })}
      </div>
    })}
    {active && <p className="muted-small">任务条件和前置路线来自国服离线资料，实际进度以游戏回查为准。可勾选智能选关或手填关卡，留空跳过。未配置备用作业时，进度不变会暂停当天的任务。</p>}
    {active && obsolete.length > 0 && <button type="button" disabled={disabled} className="btn btn-sm"
      onClick={() => change({ ...p, module_routes: p.module_routes.filter(r => !obsolete.includes(r)) })}>
      清理计划外的 {obsolete.length} 条代理设置</button>}
  </div>
}
