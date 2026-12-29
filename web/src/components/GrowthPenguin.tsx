import type { DailyPolicy, GrowthFeedback, MaterialStage, PenguinStatus, StageEfficiency } from '../types'
import { beijingMinute, useGrowthRefresh } from './growthRefresh'

const states = { empty: '尚未同步', ready: '已同步', none: '暂无可用样本', error: '同步失败', stale: '数据已过期' }
const source = 'https://penguin-stats.io/'
const estimate = (n: number) => n.toLocaleString('zh-CN', { maximumFractionDigits: 1 })

function valid(data: PenguinStatus) {
  return !!data && data.source === source && Object.hasOwn(states, data.state) && typeof data.message === 'string'
    && Number.isInteger(data.stage_count) && data.stage_count >= 0
    && (data.checked_at === null || typeof data.checked_at === 'string')
}

function Credit() {
  return <p className="muted-small">
    国服数据来自 <a href={source} target="_blank" rel="noopener noreferrer">企鹅物流数据统计 / Penguin Statistics ↗</a>，
    依照 <a href="https://creativecommons.org/licenses/by-nc/4.0/" target="_blank" rel="noopener noreferrer">CC BY-NC 4.0</a>（署名、非商业性使用）许可，在本地筛选样本并估算理智消耗。
  </p>
}

function Status({ data }: { data: PenguinStatus }) {
  if (!valid(data)) return <p className="text-warn">无法核对统计数据，沿用原选关规则。</p>
  const ready = data.state === 'ready'
  return <>
    <div className="card-head">
      <strong>国服掉落统计 · {states[data.state]}{ready && ' · 数据覆盖 ' + data.stage_count.toLocaleString() + ' 关'}</strong>
      <span className="muted-small">最近同步 {data.checked_at ? beijingMinute(data.checked_at) + '（北京时间）' : '暂无记录'}</span>
    </div>
    <p>{data.message}</p>
    {data.attempted_at && data.attempted_at !== data.checked_at &&
      <p className="text-warn">最近尝试更新 {beijingMinute(data.attempted_at)}（北京时间）</p>}
    {!ready && <p className="muted-small">本次沿用原选关规则。</p>}
  </>
}

export function PenguinSettings({ p, change, disabled }: {
  p: DailyPolicy; change: (policy: DailyPolicy) => void; disabled: boolean
}) {
  const enabled = p.growth_penguin === true
  const { result, busy, error, refresh } = useGrowthRefresh('penguin', enabled, valid)
  const canEnable = p.material_farm && p.growth_sanity
  return <section className="growth-penguin">
    <div className="card-head">
      <label className="check-row">
        <input type="checkbox" checked={enabled} disabled={disabled || (!enabled && !canEnable)}
          onChange={e => change({ ...p, growth_penguin: e.target.checked })} />
        使用企鹅物流掉落统计选关
      </label>
      <button type="button" className="btn btn-sm" disabled={disabled || !!busy}
        onClick={refresh}>{busy === 'POST' ? '正在刷新…' : '刷新掉落统计'}</button>
    </div>
    {!canEnable && <p className="muted-small">请先勾选「刷材料」和「按培养总预算自动清理智」。</p>}
    <p className="muted-small">默认关闭。勾选并保存后定期同步，只比较已授权且开放的关卡。国服样本不足 100 场或数据不可用时沿用原规则。活动关和兑换仍需另行授权。</p>
    <p className="muted-small">开启后按本号已核实的实收校正估算，取近 30 天内最近的 50 场作战。未开启时不采样，本号样本只保存在本机，不上报。</p>
    <p className="muted-small">估算不保证每场掉落。只按实测库存扣减缺口。手动刷新只更新公开统计，不会开启选关或操作设备。</p>
    <div role="status" aria-busy={!!busy}>
      {busy ? <p>{busy === 'GET' ? '正在读取最近同步结果…' : '正在获取国服掉落统计…'}</p>
        : error ? <p className="text-warn">暂时无法核对掉落统计，请稍后重试。本号设置未变。</p>
          : result && <div className="opening-notice"><Status data={result} /></div>}
    </div>
    <Credit />
  </section>
}

export function PenguinReport({ data, efficiency, available }: {
  data: PenguinStatus; efficiency?: StageEfficiency | null; available: (c: MaterialStage) => boolean
}) {
  const ready = valid(data) && data.state === 'ready' && data.stage_count > 0
  const rows = ready ? (efficiency?.candidates ?? []).filter(c =>
    c.samples >= 100 && c.expected_sanity > 0 && Number.isFinite(c.expected_sanity)
    && available({ ...c, drops: c.materials })).slice(0, 6) : []
  const choice = rows.find(c => c.stage === efficiency?.stage)
  return <section className="opening-notice penguin-report">
    <Status data={data} />
    {ready && efficiency?.message && <p>{efficiency.message}</p>}
    {choice && <>
      <p><b>首场选 {choice.stage}</b> · 单场 {choice.cost} 理智 · 国服样本 {choice.samples.toLocaleString()} 场</p>
      <p>以此关为首场，补齐本轮参与比较的材料缺口预计共需 {estimate(efficiency?.expected_sanity ?? choice.expected_sanity)} 理智。</p>
      <details>
        <summary>比较首场选关 · {rows.length} 关</summary>
        {rows.map(c => <div key={(c.activity_id || c.event || '') + ':' + c.stage} className="opening-window">
          <div className="card-head">
            <strong>{c.event && c.event + ' · '}{c.stage} · 单场 {c.cost} 理智</strong>
            <span>预计总消耗 {estimate(c.expected_sanity)} 理智</span>
          </div>
          <p className="muted-small">国服样本 {c.samples.toLocaleString()} 场 · {c.materials.join('、')}
            {!!c.shop_credit && c.shop_credit > 0 && ' · 使用活动币兑换预计可省 ' + estimate(c.shop_credit) + ' 理智（已计入总消耗估算）'}</p>
        </div>)}
      </details>
    </>}
    <p className="muted-small">仅比较已授权的候选关。国服样本需满 100 场，估算掉落不计入库存，每场后按实际缺口重算。</p>
    <Credit />
  </section>
}

const rate = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 4 })
const counts = (items: [string, number][]) =>
  items.map(([name, n]) => name + ' × ' + n.toLocaleString()).join('、')

function actualDrops(drops: GrowthFeedback['recent'][number]['drops']) {
  if (drops == null) return <span className="text-warn">缺少成对核仓，材料待核实</span>
  const items = Object.entries(drops)
  return items.some(([, n]) => n > 0) ? counts(items) : '已核仓 · 目标材料实收 0'
}

export function PenguinFeedback({ data }: { data: GrowthFeedback }) {
  const totals = new Map<string, number>()
  const add = (name: string, n: number) => totals.set(name, (totals.get(name) ?? 0) + n)
  for (const row of data.recent) {
    for (const [name, n] of Object.entries(row.drops ?? {})) add(name, n)
    if (row.currency && row.gain != null) add(row.currency, row.gain)
  }
  return <section className="opening-notice penguin-feedback">
    <div className="card-head">
      <strong>本号作战实收 · 近 30 天最多 50 场</strong>
      <b>已核实 {data.runs} 场 · 实付 {data.spent.toLocaleString()} 理智</b>
    </div>
    {!data.runs ? <p className="muted-small">本号暂无已核实的作战样本。</p> : <>
      <p className="muted-small">战前战后核仓配对 {data.matched} 场，未配对 {data.runs - data.matched} 场。未配对场次不按零掉落计算。理智按核实的单场费用累计，不扣除自然恢复。</p>
      <p className="feedback-totals">实收合计 · {totals.size ? counts([...totals])
        : data.matched ? '已核仓的目标材料实收 0' : '暂无可核实数量'}</p>
      {totals.has('活动币') && <p className="muted-small">活动币仅汇总实收，不同活动的余额分开使用。</p>}
      {data.rates.length ? <details>
        <summary>当前候选关 · 本号校正效率 {data.rates.length} 项</summary>
        <p className="muted-small">将参考均值按 20 场计入，再与本号有效样本加权。材料参考国服均值，货币参考原预计收益。同一场可产出多项，各项理智不能相加。</p>
        {data.rates.map((row, i) => {
          const coin = row.name === '活动币' || row.name === '红票'
          return <div className="opening-window" key={i}>
            <div className="card-head">
              <strong>{row.stage} · {row.name}</strong>
              <span>本号 {row.runs} 场 · 实付 {row.spent.toLocaleString()} 理智 · 实收 {row.quantity.toLocaleString()}</span>
            </div>
            <div className="feedback-rates">
              <span>{coin ? '原预计' : '国服均值'} {rate.format(row.public_yield)} / 场</span>
              <span>本号均值 {row.runs ? rate.format(row.quantity / row.runs) : '—'} / 场</span>
              <b>校正后 {rate.format(row.adjusted_yield)} / 场</b>
              <span>预计 {rate.format(row.sanity_per_item)} 理智 / {coin ? '枚' : '件'}</span>
            </div>
          </div>
        })}
      </details> : <p className="muted-small">当前候选关暂无可用于校正的样本。</p>}
      <details>
        <summary>逐场实收 · {data.recent.length} 场 · 北京时间</summary>
        {data.recent.map((row, i) => <div className="opening-window" key={i}>
          <div className="card-head">
            <strong>{row.stage} · 实付 {row.cost} 理智</strong>
            <time className="muted-small" dateTime={row.at}>{beijingMinute(row.at)}</time>
          </div>
          <p>{actualDrops(row.drops)}
            {row.currency && <b> · {row.currency} {row.gain == null ? '待核实' : '× ' + row.gain.toLocaleString()}</b>}
          </p>
        </div>)}
      </details>
    </>}
  </section>
}
