import type { GrowthIncome, GrowthSchedule, GrowthStaff, GrowthWork, WorkshopPlan } from '../types'
import GrowthWorkshop from './GrowthWorkshop'
import { beijingMinute } from './growthRefresh'
import './growth-schedule.css'

const status = {
  ready: '已备齐', planned: '已规划', risk: '有延期风险', overdue: '已逾期', unknown: '待核实',
}
const amount = (n: number | null) => n != null && Number.isFinite(n)
  ? n.toLocaleString('zh-CN', { maximumFractionDigits: 2 }) : '待核实'

const roomState = { unknown: '待核实', idle: '空闲', busy: '占用中' }
const shiftRole = { assistant: '训练协助', factory: '生产', dorm: '休息' }
const taskKind = { mastery: '技能专精', factory: '双芯片制造', mission: '模组任务' }
const taskState = { planned: '已规划', active: '进行中', unknown: '待核实', risk: '有延期风险' }

function stamp(value: string | null) {
  const time = beijingMinute(value)
  const seconds = value?.match(/T\d\d:\d\d:(\d\d)/)?.[1]
  return seconds && time !== '待核实' ? time + ':' + seconds : time
}

function duration(seconds: number | null) {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return '待核实'
  const h = Math.floor(seconds / 3600), m = Math.floor(seconds / 60) % 60, s = seconds % 60
  return [h && h + ' 小时', m && m + ' 分', s && s + ' 秒'].filter(Boolean).join(' ') || '0 秒'
}

function ShiftMorale({ morale, remaining }: GrowthStaff['shifts'][number]) {
  const known = (value: number | null): value is number =>
    value != null && Number.isFinite(value) && value >= 0 && value <= 24
  const start = known(morale) ? morale : null
  const end = known(remaining) ? remaining : null
  return <>
    <div>心情 {amount(start)}{end != null && <> → 预留后 {amount(end)}</>}
      {start != null && <span className="muted-small"> / 24</span>}
    </div>
    {start != null && end != null && <div className="shift-morale" aria-hidden="true">
      <span style={{ width: Math.min(start, end) / 24 * 100 + '%' }} />
      <span className={start > end ? 'shift-cost' : 'shift-gain'} style={{ width: Math.abs(end - start) / 24 * 100 + '%' }} />
    </div>}
  </>
}

function StaffSchedule({ staff }: { staff: GrowthStaff }) {
  return <section className="schedule-staff">
    <div className="card-head">
      <strong>基建排班</strong>
      <span className={'tag' + (staff.linked ? ' tag-running' : '')}>{staff.linked ? '已关联培养' : '仅试算'}</span>
    </div>
    <p className="muted-small">本号基建资料 · {beijingMinute(staff.at)} · 进驻前复核心情、岗位和技能</p>
    {!!staff.notes.length && <ul className="schedule-notes">
      {staff.notes.map((note, i) => <li key={i}>{note}</li>)}
    </ul>}
    {staff.shifts.length ? <details open>
      <summary>协助、生产与休息 · {staff.shifts.length} 项</summary>
      <ul className="schedule-shifts">
        {staff.shifts.map((shift, i) => {
          const from = stamp(shift.start), until = stamp(shift.finish)
          const sameDate = from.length > 10 && from.slice(0, 10) === until.slice(0, 10)
          return <li key={i}>
            <div className="card-head">
              <span>P{shift.priority} · {shift.room}</span>
              <span className="tag">{shiftRole[shift.role]}</span>
            </div>
            <div className="card-head">
              <strong>{shift.name}</strong>
              {shift.role !== 'dorm' && (shift.bonus > 0
                ? <strong className="shift-bonus">{shift.role === 'assistant' ? '训练' : '生产'} +{amount(shift.bonus)}%</strong>
                : <span className="muted-small">未计加速</span>)}
            </div>
            <div className="muted-small">{!shift.start ? '开始时间待核实' : !shift.finish
              ? from + ' 起' : from + ' 至 ' + (sameDate ? until.slice(11) : until)}</div>
            <ShiftMorale {...shift} />
            {shift.skill && <div>基建技能 · {shift.skill}</div>}
            {shift.detail && <div className="muted-small">{shift.detail}</div>}
          </li>
        })}
      </ul>
    </details> : !staff.notes.length && <p className="muted-small">暂无排班安排。</p>}
  </section>
}

const incomeResources = { lmd: '龙门币', xp: '作战记录经验', gold: '赤金' }
const incomeAction = {
  harvest: '收货', orders: '交付', accelerate: '加速', produce: '生产', check: '复核',
  switch: '切换配方', restore: '恢复原配方', staff: '换班',
}

function MultiSchedule({ multi }: { multi: NonNullable<GrowthIncome['multi']> }) {
  return <section className="schedule-multi">
    <div className="card-head">
      <strong>多站排产</strong>
      <span className={multi.restore.length ? 'text-warn' : 'muted-small'}>
        {multi.restore.length ? '待恢复原计划 ' + multi.restore.length + ' 间' : '暂无待恢复记录'}
      </span>
    </div>
    <div className="schedule-flows">
      <span>制造站 {multi.factories.join('、') || '未选'}</span>
      <span>贸易站 {multi.trades.join('、') || '未选'}</span>
    </div>
    <p className="muted-small">允许切换到的常规配方 · {multi.products.join('、') || '未选择'}</p>
    {!!multi.restore.length && <>
      <div className="schedule-rooms">
        {multi.restore.map(row => <div key={row.room}>
          <strong>{row.room}</strong>
          <div>当前 · {row.current || '待核实'}</div>
          <div>原计划 · {row.original || '待核实'}</div>
        </div>)}
      </div>
      <p className="muted-small">全部达标后，在授权内复核并恢复登记的配方与生产班组。队列未清空、现场与记录不符、结果待核实或授权到期时保留记录并暂停。</p>
    </>}
    {!!multi.notes.length && <ul className="schedule-notes">{multi.notes.map((note, i) => <li key={i}>{note}</li>)}</ul>}
  </section>
}

function IncomeSchedule({ income }: { income: GrowthIncome }) {
  const { drones, gaps, projected, actions, rooms, multi } = income
  return <section className="schedule-income">
    <div className="card-head">
      <strong>基建产出</strong>
      <span className={'tag' + (income.linked ? ' tag-running' : '')}>{income.linked ? '已关联培养' : '仅试算'}</span>
    </div>
    <p className="muted-small">{income.source || '来源待核实'} · 北京时间 {beijingMinute(income.at)}</p>
    <dl className="schedule-amounts">
      {(['lmd', 'xp', 'gold'] as const).map(key => <div key={key}>
        <dt>{incomeResources[key]}</dt>
        <dd>缺口 {amount(gaps[key])}</dd>
        <dd className="income-projected">预计回仓 {amount(projected[key])}</dd>
      </div>)}
    </dl>
    <p className="muted-small">预计回仓量未计入库存。赤金按收货总数显示，未扣除订单消耗。核实到账后再调整刷取与培养。</p>
    <div className="schedule-flows">
      <strong>无人机 {amount(drones.count)} / {amount(drones.capacity)}</strong>
      <span>{drones.seconds_per_unit ? '约每 ' + duration(drones.seconds_per_unit) + ' 恢复 1 架' : '恢复速度待核实'}</span>
      <span>今日已用 {amount(drones.used)}{drones.limit > 0 ? ' / ' + amount(drones.limit) + ' 架' : ' 架 · 未授权加速'}</span>
      {drones.limit > 0 && <span>保留 {amount(drones.reserve)} 架</span>}
      {!!multi && drones.limit > 0 && <span>各站共用额度</span>}
    </div>
    {multi && <MultiSchedule multi={multi} />}
    {!!income.notes.length && <ul className="schedule-notes">
      {income.notes.map((note, i) => <li key={i}>{note}</li>)}
    </ul>}
    {!!actions.length && <details>
      <summary>基建行动计划 · {actions.length} 项</summary>
      {actions.map((action, i) => <article key={i}>
        <div className="card-head">
          <strong>{action.priority > 0 && 'P' + action.priority + ' · '}{action.room} · {incomeAction[action.kind]}</strong>
          <span>{stamp(action.at)}</span>
        </div>
        <div>{action.detail || <>{action.product} {action.quantity > 0 && ['accelerate', 'orders', 'harvest', 'produce'].includes(action.kind)
          && amount(action.quantity) + (action.kind === 'accelerate' ? ' 架无人机' : action.kind === 'orders' ? ' 笔' : ' 件')}</>}</div>
      </article>)}
    </details>}
    {!!rooms.length && <details>
      <summary>制造站与贸易站 · {rooms.length} 间</summary>
      <div className="schedule-rooms">
        {rooms.map((room, i) => {
          const trade = room.product === '龙门商法'
          const firstOrder = room.orders?.[0]
          return <div key={i}>
            <strong>{room.room} · {room.product || '产物待核实'}</strong>
            {room.original && room.original !== room.product && <div>原配方 · {room.original}</div>}
            {room.crew && <div>进驻 · {room.crew.join('、') || '待核实'}</div>}
            {room.morale !== undefined && <div>最低心情 {amount(room.morale)}{room.morale != null && ' / 24'}</div>}
            {trade ? <>
              <div>待交付 {amount(room.ready)} 笔</div>
              {firstOrder && <div>首单 {amount(firstOrder.gold)} 赤金 → {amount(firstOrder.lmd)} 龙门币</div>}
            </> : <div>待收货 {amount(room.ready)} · 队列 {amount(room.queued)}</div>}
            {(!trade || room.efficiency != null) &&
              <div>效率加成 {room.efficiency == null ? '待核实' : amount(room.efficiency) + '%'}</div>}
            <div className="muted-small">
              {(!trade || room.seconds_per_unit != null) && (trade ? '每单 ' : '每件 ') + duration(room.seconds_per_unit) + ' · '}
              {room.idle ? '当前空闲' : (trade ? '下一单剩余 ' : '下一件剩余 ') + duration(room.remaining)}
            </div>
          </div>
        })}
      </div>
    </details>}
  </section>
}

function WorkSchedule({ work }: { work: GrowthWork }) {
  const { rooms, tasks } = work
  const active = tasks.filter(task => task.status === 'active').length
  return <section className="schedule-work">
    <strong>设施与工序</strong>
    <dl className="schedule-amounts">
      <div><dt>材料最晚备齐</dt><dd>{tasks.every(t => t.status === 'active') ? '已支付' : stamp(work.latest_supply)}</dd></div>
      <div><dt>工序预计完成</dt><dd>{stamp(work.finish)}</dd></div>
    </dl>
    {!!rooms.length && <div className="schedule-rooms">
      {rooms.map(room => <div key={room.name}>
        <div className="card-head">
          <strong>{room.name}</strong>
          <span className={'tag ' + (room.state === 'idle' ? 'tag-success' : room.state === 'busy' ? 'tag-running' : '')}>
            {roomState[room.state]}
          </span>
        </div>
        <div className="muted-small">核对时间 {beijingMinute(room.at)}</div>
        {room.state !== 'idle' && <div>预计空闲 {stamp(room.free_at)}</div>}
      </div>)}
    </div>}
    {work.staff && <StaffSchedule staff={work.staff} />}
    {!!tasks.length && <details open>
      <summary>工序进度 · {tasks.length} 项{active > 0 && ' · 进行中 ' + active + ' 项'}</summary>
      {tasks.map((task, i) => <article key={i}>
        <div className="card-head">
          <strong>P{task.priority} · {taskKind[task.kind]} · {task.name}{task.count > 1 && ' × ' + task.count}</strong>
          <span className={'tag ' + (task.status === 'risk' ? 'tag-warn' : task.status === 'active' ? 'tag-running' : '')}>
            {taskState[task.status]}
          </span>
        </div>
        <div className="schedule-flows">
          <span>{task.status === 'active' ? '开始' : '最迟开始'} {stamp(task.start)}</span>
          <span>预计完成 {stamp(task.finish)}</span>
          <span className={task.status === 'risk' ? 'text-warn' : 'muted-small'}>
            {task.deadline ? '目标截止 ' + beijingMinute(task.deadline) : '未设截止'}
          </span>
        </div>
        <div className="muted-small">耗时 {duration(task.seconds)} · 依据 {task.source || '待核实'}</div>
      </article>)}
    </details>}
    <p className="muted-small">预计时间会随设施占用和任务进度调整。完成后仍需核对实际结果。</p>
  </section>
}

export default function Schedule({ plan, income, workshop }: {
  plan?: GrowthSchedule | null; income?: GrowthIncome | null; workshop?: WorkshopPlan | null
}) {
  const supply = plan?.income ?? income
  const processing = plan?.workshop ?? workshop
  if (!plan) return supply || processing ? <section className="growth-schedule">
    {supply && <IncomeSchedule income={supply} />}
    {processing && <GrowthWorkshop plan={processing} embedded />}
  </section> : null
  const alert = plan.status === 'risk' || plan.status === 'overdue'
  return <section className="growth-schedule">
    <div className="card-head">
      <strong>按日培养计划 · P{plan.priority}</strong>
      <span className={alert ? 'text-warn' : 'tag'}>{status[plan.status]}</span>
    </div>
    <p className="muted-small">北京时间 · 试算于 {beijingMinute(plan.as_of)} · 04:00 切换游戏日</p>
    <p><strong>{plan.targets.join('、')}</strong> · 本档优先目标截止 {beijingMinute(plan.deadline)}</p>
    <p className={alert ? 'text-warn' : undefined}>{plan.message}</p>
    <dl className="schedule-amounts">
      <div><dt>当前估算理智</dt><dd>{amount(plan.available)}</dd></div>
      <div><dt>自然恢复上限</dt><dd>{amount(plan.capacity)}</dd></div>
      <div><dt>保留理智</dt><dd>{amount(plan.reserve)}</dd></div>
      <div><dt>计划合计理智</dt><dd>{amount(plan.expected_sanity)}</dd></div>
      <div><dt>到期预计缺少理智</dt>
        <dd className={plan.shortfall ? 'text-warn' : undefined}>{amount(plan.shortfall)}</dd></div>
    </dl>
    <p className="muted-small">合计包含所有限期目标及其前置缺口。当前余额未扣保留额，未核实读数不按 0 计算。用药按补充的理智计，受授权和有效期限制。</p>
    {supply && <IncomeSchedule income={supply} />}
    {processing && <GrowthWorkshop plan={processing} embedded />}
    {plan.work && <WorkSchedule work={plan.work} />}
    {!!plan.notes.length && <ul className="schedule-notes">
      {plan.notes.map((note, i) => <li key={i}>{note}</li>)}
    </ul>}
    {!!plan.days.length && <details open>
      <summary>每日理智与行动 · {plan.days.length} 个游戏日</summary>
      {plan.days.map(day => <article key={day.day}>
        <div className="card-head">
          <strong>{day.day} · {amount(day.runs)} 场</strong>
          <span className="muted-small">至 {beijingMinute(day.until)}</span>
        </div>
        <div className="schedule-flows">
          <span>自然恢复 {amount(day.natural)} 理智</span>
          <span>用药补充 {amount(day.medicine)} 理智</span>
          <strong>预计消耗 {amount(day.spent)} 理智</strong>
        </div>
        {!!day.stages.length && <p>{day.stages.map(s =>
          s.stage + ' × ' + amount(s.runs) + ' 场（单场 ' + amount(s.cost) + ' 理智）').join('、')}</p>}
        {!!day.actions.length && (plan.work?.staff || supply || processing
          ? <ul className="schedule-notes">{day.actions.map((action, i) => <li key={i}>{action}</li>)}</ul>
          : <p>{day.actions.join(' · ')}</p>)}
      </article>)}
    </details>}
    {!!plan.goals.length && <details>
      <summary>培养目标与截止时间 · {plan.goals.length} 项</summary>
      {plan.goals.map((goal, i) => <p className="card-head" key={i}>
        <strong>P{goal.priority} · {goal.name}</strong>
        <span>{goal.deadline ? beijingMinute(goal.deadline) : '未设截止'}</span>
      </p>)}
    </details>}
    <p className="muted-small">先按 P1 至 P4，同档先看截止时间，再按同档偏好。活动作战和兑换各有期限。试算不会授权作战、兑换或用药，目标逾期后仍在原授权范围内继续。</p>
  </section>
}
