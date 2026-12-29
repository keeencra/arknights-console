import type { WorkshopBatch, WorkshopDorm, WorkshopMeter, WorkshopPlan, WorkshopRelay } from '../types'
import { beijingMinute } from './growthRefresh'
import './growth-schedule.css'

const amount = (value: number | null, suffix = '') =>
  value != null && Number.isFinite(value) && value >= 0
    ? value.toLocaleString('zh-CN', { maximumFractionDigits: 2 }) + suffix : '待核实'

function Recipe({ batch, count = 1 }: { batch: WorkshopBatch; count?: number }) {
  if (!batch.category && !batch.padding) return null
  const parts = Object.entries(batch.parts ?? {}).map(([name, n]) => name + ' × ' + amount(n)).join('、')
  const operation = batch.category === 'building' ? '基建加工' : batch.category === 'chip' ? '转换' : '合成'
  return <>
    {batch.padding && <div className="text-warn">额外垫刀 · 为{batch.padding.target}积累因果</div>}
    <div className="muted-small">
      {operation} {count} 批 · 每批 {parts || '原料待核实'} → {amount(batch.category ? batch.output ?? null : 1, ' 件')}
      {batch.padding && <div>至少保留 {Object.entries(batch.padding.reserve).map(([name, n]) => name + ' × ' + amount(n)).join('、')}</div>}
    </div>
  </>
}

const relayActions = {
  rest: '安排休息', wait: '等待复核', assist: '安排恢复干员', probe: '核对当班计数',
  pad: '先垫刀', craft: '按缺口加工', normal: '常规加工',
}

function DormPlan({ dorm, next }: { dorm: WorkshopDorm; next: string | null }) {
  const { room, goal, helper, helpers, source, measured, base, comfort, bonus, rate, options } = dorm
  const residentHelpers = helpers.filter(name => name !== helper)
  return <section className="schedule-multi">
    <div className="card-head">
      <strong>多宿舍协同恢复 · {room}</strong>
      <span className="shift-bonus">返岗目标 {amount(goal)} / 24</span>
    </div>
    <div className="schedule-flows">
      <strong>预计每小时恢复 {amount(rate)} 点心情</strong>
      {next && <span>预计复核 · 北京时间 {beijingMinute(next)}</span>}
    </div>
    <div className="schedule-flows">
      {helper && <strong>拟派恢复干员 · {helper}</strong>}
      {!!residentHelpers.length && <span>在室协助 · {residentHelpers.join('、')}</span>}
      {!helper && !residentHelpers.length && <span>无需增派</span>}
    </div>
    <div className="schedule-flows muted-small">
      <span>等级基础 {amount(base, ' 点/小时')}</span>
      <span>氛围 {amount(comfort)}</span>
      <span>技能加成 {amount(bonus, ' 点/小时')}</span>
      <span>{measured == null ? '暂无实测速率' : '实测 ' + amount(measured, ' 点/小时')}</span>
    </div>
    <p className="muted-small">{source || '来源待核实'} · 到时复核，心情够用再返岗。</p>
    {!!options.length && <details>
      <summary>可选床位 · {options.length} 个方案</summary>
      <div className="schedule-rooms dorm-options">
        {options.map((row, i) => {
          const chosen = row.room === room && row.helper === helper
          return <div key={i} className={chosen ? 'dorm-chosen' : ''}>
            <strong>{row.room} · 空床 {amount(row.free)}</strong>
            {chosen && <span className="shift-bonus"> · 已选</span>}
            <div>{row.helper ? '拟派 ' + row.helper : '不增派干员'}</div>
            <div className="muted-small">{amount(row.rate, ' 点/小时')} · 约 {amount(row.minutes, ' 分钟')}</div>
          </div>
        })}
      </div>
    </details>}
  </section>
}

function Relay({ plan }: { plan: WorkshopRelay }) {
  const { worker, action, target, counter, mood, required, extra, shifts, room, rate, next_at, meters, note } = plan
  return <section className="schedule-work">
    <div className="card-head">
      <strong>{worker || '九色鹿'} · 双保底与跨班加工</strong>
      <span className="shift-bonus">{relayActions[action]}</span>
    </div>
    <div className="schedule-flows">
      {target && <strong>{counter || '加工'}目标 · {target}</strong>}
      <span>当前心情 {amount(mood)} / 24</span>
      {required > 0 && <span>下一段至少需要 {amount(required)} 点心情</span>}
      {extra > 0 && <span>预计额外垫刀 {amount(extra)} 批</span>}
      {shifts > 0 && <span>预计休息 {amount(shifts)} 次</span>}
    </div>
    {plan.dorm ? <DormPlan dorm={plan.dorm} next={next_at} /> : (room || next_at || rate != null) && <div className="schedule-flows">
      {room && <strong>{room}</strong>}
      {rate != null && <span>预计每小时恢复 {amount(rate)} 点心情</span>}
      {next_at && <span>预计复核 · 北京时间 {beijingMinute(next_at)}</span>}
    </div>}
    {note && <p>{note}</p>}
    {!!meters.length && <ul className="schedule-shifts">
      {meters.map(row => <li key={row.name}>
        <div className="card-head">
          <strong>{row.name} {amount(row.before)} / {amount(row.limit)}</strong>
          <span className={row.live ? 'shift-bonus' : 'muted-small'}>
            {row.before == null ? '等待实读' : row.live ? '当班实读' : '历史回执'}
          </span>
        </div>
        {row.before != null && <div className="workshop-meter">
          <meter aria-label={row.name + '累计进度'} value={row.before} min={0} max={row.limit} />
        </div>}
        {row.target ? <>
          <div>目标配方 · {row.target} · 心情 {amount(row.use)}</div>
          {row.before != null && row.need != null && <span className="shift-bonus">
            {!row.live && '预计'}{row.need ? '开工前还需积累 ' + amount(row.need) + ' 点' : '目标批次可触发保底'}
          </span>}
          {!!row.hits.length && <div>副产品可补 · {row.hits.join('、')}</div>}
          {row.value != null && <div className="muted-small">出副产品时预计节省 {amount(row.value)} 理智</div>}
        </> : <span className="muted-small">暂无可安排的保底目标</span>}
      </li>)}
    </ul>}
    <p className="muted-small">双计数独立，返岗复核心情、计数和库存。保底副产品随机，回仓后抵扣缺口。</p>
  </section>
}

function Padding({ plan, compact }: { plan: NonNullable<WorkshopPlan['padding']>; compact: boolean }) {
  const { worker, target, used, limit, before, need, note, sources } = plan
  return <section className="schedule-multi">
    <div className="card-head">
      <strong>{compact ? '因果垫刀额度与余料' : (worker || '九色鹿') + ' · 因果保底'}</strong>
      <span>今日额外垫刀 {amount(used)} / {amount(limit)} 批</span>
    </div>
    {!compact && <div className="schedule-flows">
      <span>{before == null ? '因果待核实' : (plan.live ? '当班因果 ' : '历史因果 ') + amount(before) + ' / 40'}</span>
      {target && <strong>目标配方 · {target}</strong>}
      {target && before != null && <span>{!plan.live && '预计'}{need ? '目标加工前还需 ' + amount(need, ' 点') : '目标批次可触发保底'}</span>}
    </div>}
    {!compact && note && <p>{note}</p>}
    {!!sources?.length && <details>
      <summary>垫刀原料 · {sources.length} 种</summary>
      <p className="muted-small">可用量已扣除培养用料及保留量。库存待核实时不动用该原料。</p>
      {sources.map(item => <div key={item.name} className="schedule-flows">
        <strong>{item.name}</strong>
        <span>库存 {amount(item.stock)}</span>
        <span>保留 {amount(item.reserve)}</span>
        <span>可用 {amount(item.free)}</span>
      </div>)}
    </details>}
  </section>
}

function Meter({ meter, after, guaranteed }: { meter: WorkshopMeter; after?: number | null; guaranteed?: boolean }) {
  const { name, before, limit, gain } = meter
  const current = after === undefined ? before : after
  return <div className="workshop-meter">
    <div className="schedule-flows">
      <strong>{name} {amount(before)}{after !== undefined && ' → ' + amount(after)} / {amount(limit)}</strong>
      {after === undefined && (before == null ? <span>当班复核</span> : guaranteed
        ? <span className="shift-bonus">预计本批保底</span>
        : <span>未出副产品时 +{amount(gain)}</span>)}
    </div>
    {current != null && limit > 0 && <meter aria-label={name + '进度'} value={current} min={0} max={limit} />}
  </div>
}

function Job({ job, order }: { job: WorkshopPlan['jobs'][number]; order: number }) {
  return <li>
    <div className="card-head">
      <strong><span className="shift-bonus">{order} · </span>{job.name} × {amount(job.count * (job.output ?? 1))}</strong>
      <span className={job.ready ? 'tag tag-running' : 'tag'}>{job.ready ? '可安排' : '待准备'}</span>
    </div>
    <span className="muted-small">P{job.priority} · {job.deadline ? beijingMinute(job.deadline) + ' 截止' : '未设截止时间'}</span>
    <Recipe batch={job} count={job.count} />
    <div>{job.worker || '加工干员待复核'}{job.skill && ' · ' + job.skill}</div>
    <div>心情 {amount(job.mood)} · 每批消耗 {amount(job.use)}</div>
    <div className="schedule-flows">
      <span>每批 {amount(job.cost, ' 龙门币')}</span>
      <span className="shift-bonus">预计副产品概率 {amount(job.rate, '%')}</span>
    </div>
    {job.meter && <Meter meter={job.meter} guaranteed={job.rate === 100} />}
    {job.detail && <div className="muted-small">{job.detail}</div>}
  </li>
}

export default function GrowthWorkshop({ plan, brief, embedded }: {
  plan: WorkshopPlan; brief?: boolean; embedded?: boolean
}) {
  const { jobs, restore, receipts, relay } = plan
  const beds = Object.entries(plan.beds ?? {})
  const notes = plan.notes.filter(note => note !== plan.padding?.note && note !== relay?.note)
  return <section className={embedded ? 'schedule-income' : 'growth-schedule'}>
    <div className="card-head">
      <strong>{brief ? '加工站回执与排班' : '加工站 · 合成与换班'}</strong>
      {(restore || beds.length > 0) && <span className="text-warn">待恢复原排班</span>}
    </div>
    {restore && <p className="schedule-multi">台账记录 {restore.current || '空岗'} → 原排班 {restore.original || '空岗'}</p>}
    {!!beds.length && <details>
      <summary>待恢复宿舍 · {beds.length} 间</summary>
      {beds.map(([room, bed]) => <article key={room}>
        <strong>{room}</strong>
        {!!bed.helpers?.length && <span className="shift-bonus"> · 临时恢复干员 {bed.helpers.join('、')}</span>}
        <div>当前名单 · {bed.current.join('、') || '空房'}</div>
        <div>原名单 · {bed.original.join('、') || '空房'}</div>
      </article>)}
    </details>}
    {relay && <Relay plan={relay} />}
    {plan.padding && <Padding plan={plan.padding} compact={!!relay} />}
    {!brief && !!jobs.length && <>
      <dl className="schedule-amounts">
        <div><dt>计划加工</dt><dd>{amount(jobs.reduce((n, j) => n + j.count, 0), ' 批')}</dd></div>
        <div><dt>预计总产量</dt><dd>{amount(jobs.reduce((n, j) => n + j.count * (j.output ?? 1), 0), ' 件')}</dd></div>
        <div><dt>预计加工费</dt><dd>{amount(plan.fees, ' 龙门币')}</dd></div>
        <div><dt>预计心情消耗</dt><dd>{amount(plan.morale, ' 点')}</dd></div>
      </dl>
      <p className="muted-small">按顺序逐批核实，截止时间为北京时间。总产量含后续加工要用的中间材料{jobs.some(job => job.padding) && '和垫刀产物'}，不含副产品。回仓后按实际库存重算。</p>
      <ol className="schedule-shifts">
        {jobs.slice(0, 3).map((job, i) => <Job key={i} job={job} order={i + 1} />)}
      </ol>
      {jobs.length > 3 && <details>
        <summary>后续加工 · {jobs.length - 3} 项</summary>
        <ol className="schedule-shifts" start={4}>
          {jobs.slice(3).map((job, i) => <Job key={i} job={job} order={i + 4} />)}
        </ol>
      </details>}
    </>}
    {!!notes.length && <ul className="schedule-notes">
      {notes.map((note, i) => <li key={i}>{note}</li>)}
    </ul>}
    {!!receipts.length && <details open>
      <summary>最近已核实的加工回执 · {receipts.length} 笔</summary>
      {receipts.map((item, i) => {
        const drops = Object.entries(item.drops).map(([name, count]) => name + ' × ' + count)
        return <article key={i}>
          <div className="card-head">
            <strong>{item.worker || '干员待核实'} · {item.name} × {amount(item.output ?? 1)}</strong>
            <span className="muted-small">北京时间 {beijingMinute(item.at)}</span>
          </div>
          <Recipe batch={item} />
          <div className="schedule-flows">
            <span>加工费 {amount(item.cost, ' 龙门币')}</span>
            <span>消耗心情 {amount(item.use)}</span>
            {drops.length ? <strong>副产品 {drops.join('、')}</strong> : <span className="muted-small">无副产品</span>}
          </div>
          {item.meter && <Meter meter={item.meter} after={item.meter_after ?? null} />}
        </article>
      })}
    </details>}
    {!jobs.length && !receipts.length && !restore && !beds.length && !relay && !plan.padding && !notes.length && <p className="muted-small">暂无可核对的加工记录。</p>}
  </section>
}
