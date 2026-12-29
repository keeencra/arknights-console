import type { MaterialReport, MaterialStage } from '../types'
import { formatTime } from './DataSource'
import { ActivityReport } from './GrowthActivities'
import { OpeningReport, stageClosed } from './GrowthOpenings'
import { PenguinFeedback, PenguinReport } from './GrowthPenguin'
import Schedule from './GrowthSchedule'
import { beijingMinute } from './growthRefresh'
import { priorityRange as range, specialSources } from './growthPolicy'

export default function MaterialGaps({ report }: { report: MaterialReport }) {
  const plan = report.training
  const growth = plan?.mode === 'growth'
  const scheduled = report.workshop?.jobs ?? report.schedule?.workshop?.jobs
  const next = report.next_craft
  const batch = scheduled?.find(job => job.name === next?.name && job.padding?.target === next?.padding?.target)
  const openings = report.openings ?? []
  const closed = new Set(openings.filter(stageClosed).flatMap(r => r.stages))
  const activity = report.activity
  const available = (c: MaterialStage) => !c.event ? !closed.has(c.stage) : activity?.state === 'ready' &&
    activity.events?.some(e => e.battle_open && e.name === c.event && (!c.activity_id || e.id === c.activity_id)
      && e.stages?.some(s => s.stage === c.stage && s.cost === c.cost && s.drops?.length))
  const choices = report.choices.filter(available)
  const amounts = (items: Record<string, number>) =>
    Object.entries(items).map(([name, n]) => name + ' × ' + n.toLocaleString()).join('、')
  return <section className="material-report">
    <div className="card-head">
      <strong>{growth ? plan.resources ? '培养总预算 · 材料与资源' : '培养总预算 · 备料与合成' : plan ? '培养用料与合成' : '材料缺口'}</strong>
      <span className="muted-small">{report.source}{report.at && ' · ' + formatTime(report.at)}
        {report.at && !report.current_day && ' · 非本游戏日有效读数'}</span>
    </div>
    {plan && <>
      {growth && <p className="muted-small">
        {plan.priority && '总预算 ' + range(plan.priority)}
        {plan.training_priority && ' · 常规 ' + range(plan.training_priority)}
        {plan.module_priority && ' · 模组 ' + range(plan.module_priority)}
        {plan.module_max_level && '，最高 ' + plan.module_max_level + ' 级'}
        {plan.first && ' · 同档先按截止时间，再按' + (plan.first === 'modules' ? '模组优先' : '常规优先')}
        {plan.expand ? ' · 已展开配方' : ' · 按成品备料'}
      </p>}
      {plan.resources && <p className="muted-small">龙门币和经验目标含保留额。四种作战记录合计保留 {plan.exp_reserve?.toLocaleString() ?? '待核实'} 经验。缺少本级经验回执时按整级估算。双芯片需在制造站生产并核对成品。</p>}
      <p className="muted-small">练度同步 {formatTime(plan.synced_at)} · 按优先级分配库存</p>
      <details className="supply-orders">
        <summary>{Array.from(new Set(plan.orders.map(r => r.operator))).join('、')} · {plan.orders.length} 步培养用料</summary>
        {plan.orders.map((r, i) => <div key={i}>
          <strong>P{r.priority} · {r.kind && (r.kind === 'modules' ? '模组 · ' : '常规 · ')}{r.operator} · {r.step}</strong>
          {r.deadline && <span className="muted-small"> · 北京时间 {beijingMinute(r.deadline)} 截止</span>}
          <p>{amounts(r.costs)}</p>
        </div>)}
      </details>
    </>}
    <Schedule plan={report.schedule} income={report.income} workshop={report.workshop} />
    <div className="gap-grid">
      {report.rows.map(r => <div key={r.name}>
        <span>{r.name}</span>
        <strong>{r.stock ?? '—'} / {r.target}</strong>
        <span className={r.gap === 0 ? 'text-safe' : 'text-warn'}>{r.gap == null ? '待核实' : r.gap === 0 ? '已达标' : '缺 ' + r.gap}</span>
      </div>)}
    </div>
    {growth && plan.farm_gaps && report.rows.length > 0 && report.rows.every(r => r.gap != null) &&
      <p>需另行刷取 · <strong>{amounts(plan.farm_gaps) || '无'}</strong></p>}
    {!!plan?.special?.length && <div className="supply-budget">
      <strong>专项补缺 · {plan.special.length} 种</strong>
      {plan.special.map(item => <p key={item.kind + item.name}>
        {specialSources[item.kind]} · {item.name} · 缺 {item.gap.toLocaleString()} 件
        {item.activity && <span> · {item.event} · {item.shop} · 每份 {item.activity.pack} 件，需 {item.activity.price} {item.activity.currency}</span>}
      </p>)}
      <p className="muted-small">缺口按件显示。每次只生产 1 件或兑换 1 份，仍需核实库存、单价和限额。</p>
      {plan.special.some(item => item.kind !== 'factory') &&
        <p className="muted-small">补币需另行授权。按下一份实价加上保留额，再减去店内余额计算缺币数。整包超过缺口时不刷、不买。</p>}
    </div>}
    {plan?.manual_gaps && !!Object.keys(plan.manual_gaps).length &&
      <details><summary className="text-warn">需手动补齐 · {Object.keys(plan.manual_gaps).length} 种</summary>
        <p>{amounts(plan.manual_gaps)}</p></details>}
    {(!!openings.length || !!report.notice) && <OpeningReport rows={openings} notice={report.notice} />}
    {activity && <ActivityReport data={activity} choice={report.choice && available(report.choice) ? report.choice : null} />}
    {report.choice && !available(report.choice)
      ? <p className="text-warn">原建议关卡未开放或资料待核实，执行前将重新核对其他缺口。</p>
      : <p>{report.choice && <b>建议 {report.choice.event && '活动关 '}{report.choice.stage} · </b>}{report.reason}</p>}
    {report.penguin && <PenguinReport data={report.penguin} available={available}
      efficiency={report.choice && !available(report.choice) ? null : report.efficiency} />}
    {report.feedback && <PenguinFeedback data={report.feedback} />}
    {plan && <div className="supply-budget">
      <strong>龙门币预算</strong>
      <p>培养 {plan.lmd.toLocaleString()} · 保留 {plan.reserve.toLocaleString()} · 预计加工 {plan.fees.toLocaleString()}</p>
      {next && <p><b>下一批{next.padding ? '垫刀' : (next.category ?? batch?.category) === 'chip' ? '转换' : '合成'} {next.name} × {next.output ?? batch?.output ?? 1}</b>
        {next.padding && ' · 保底目标 ' + next.padding.target}
        {' · '}{batch && !batch.ready && '待准备 · '}需核对加工费 {next.cost} 龙门币</p>}
      {!!plan.jobs.length && <details><summary>加工用料 · {plan.jobs.length} 项</summary>
        {plan.jobs.map((job, i) => <p key={i}>{job.padding && '垫刀 · '}{job.name} × {job.count * (job.output ?? 1)} · {job.count} 批 · 每批需 {amounts(job.parts)}
          {!scheduled?.length && '、龙门币 × ' + job.cost}</p>)}
      </details>}
    </div>}
    <details>
      <summary>{activity ? '常规' : openings.length > 0 && '本轮'}候选关卡 · {choices.length} 关</summary>
      {choices.map(c => <p key={(c.event || '') + ':' + c.stage}>{c.event && '活动关 '}{c.stage} · {c.cost} 理智 · {c.drops.join('、')}</p>)}
      {!choices.length && <p>{closed.size ? '本轮没有可用的常规材料关，未开放的关卡将在开放后重新核对。' : '请检查本号掉落表、候选清单和单场理智上限。'}</p>}
    </details>
    <p className="muted-small">库存仅供规划。{growth ? '刷取、转换、合成、生产与兑换分别授权，按当场读数重新核算。读数不全暂停，备齐后停止补缺。' : '按需刷取以当场仓库识别为准，普通掉落不保证每场获得。'}</p>
  </section>
}
