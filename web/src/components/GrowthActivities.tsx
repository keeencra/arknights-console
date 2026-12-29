import type { DailyPolicy, GrowthActivityReport, MaterialStage } from '../types'
import { activityShop, eventDefaults, manualActivity } from './growthPolicy'
import { beijingMinute, isOfficialArticle, useGrowthRefresh } from './growthRefresh'

const states = {
  empty: '尚未核对', ready: '已获取活动资料', none: '暂无可用活动',
  error: '核对失败', stale: '结果已过期',
}

function validReport(data: GrowthActivityReport) {
  return !!data && Object.hasOwn(states, data.state) && typeof data.message === 'string'
    && Array.isArray(data.events) && data.events.every(e => e && typeof e.name === 'string')
}

function wikiLink(page: string) {
  if (!page || /[:?#\\\p{C}]/u.test(page) || page === '.' || page === '..') return
  return 'https://prts.wiki/w/' + encodeURIComponent(page)
}

export function ActivityReport({ data, choice }: { data: GrowthActivityReport; choice?: MaterialStage | null }) {
  if (!validReport(data)) return <p className="text-warn">限时活动资料不完整，请重新核对。</p>
  const ready = data.state === 'ready'
  const cached = data.attempted_at && data.attempted_at !== data.checked_at
  return <section className="opening-notice activity-report">
    <div className="card-head">
      <strong>限时活动 · {states[data.state]}</strong>
      <span className="muted-small">北京时间 · 最近核实 {beijingMinute(data.checked_at)}</span>
    </div>
    <p>{data.message}</p>
    {cached && <p className="text-warn">{beijingMinute(data.attempted_at ?? null)} 刷新未成功。{ready && '暂用有效期内的上次核实结果。'}</p>}
    {(!ready || !data.events.length) && <p className="muted-small">
      暂不采用活动候选，按原有授权补缺。下方如有历史资料，仅供核对。
    </p>}
    {data.events.map(event => {
      const wiki = wikiLink(event.wiki)
      const battle = ready && event.battle_open
      const shop = ready && event.shop_open
      const selected = battle && choice && choice.event === event.name && (!choice.activity_id || choice.activity_id === event.id)
      return <div className="opening-window" key={event.id || event.name}>
        <div className="card-head">
          <strong>{event.name}{event.rerun && ' · 复刻'}</strong>
          <span>
            {isOfficialArticle(event.url) && <a href={event.url} target="_blank" rel="noopener noreferrer">官网公告 ↗</a>}
            {wiki && <>　<a href={wiki} target="_blank" rel="noopener noreferrer">PRTS 资料 ↗</a></>}
          </span>
        </div>
        <p><b>{battle ? '作战开放' : '作战不可用'}</b> · {beijingMinute(event.start)} 至 {beijingMinute(event.end)}</p>
        <p><b>{shop ? '商店开放' : '商店不可用'}</b> · {event.shop || '店名待核实'} · {event.currency || '币种待核实'} · 截止 {beijingMinute(event.shop_end)}</p>
        {selected && choice && <p className="note-line">本轮优先 {choice.stage} · {choice.cost} 理智</p>}
        {event.stages?.length ? <details>
          <summary>普通活动关 · {event.stages.length} 关</summary>
          {event.stages.map(s => <p key={s.stage}>{s.zone && s.zone + ' · '}{s.stage} · {s.cost > 0 ? s.cost + ' 理智' : '费用待核实'}
            {' · '}{s.drops?.join('、') || '常规掉落待核实'}
            {' · '}{s.gain > 0 ? '预计 ' + s.gain + ' 活动币' : '不用于补币'}
            {s.start && s.end && (s.start !== event.start || s.end !== event.end) &&
              <span className="muted-small"> · 分区开放 {beijingMinute(s.start)} 至 {beijingMinute(s.end)}</span>}
          </p>)}
        </details> : <p className="muted-small">暂无可核实的普通关掉落。</p>}
        {event.offers?.length ? <details>
          <summary>限量商品 · {event.offers.length} 项</summary>
          {event.offers.map((o, index) => <p key={index}>{o.name}
            {' · '}每份 {o.pack || '—'} 件 · 单价 {o.price || '—'} · 限量 {o.stock ?? '—'} 份</p>)}
        </details> : <p className="muted-small">暂无可核实的限量商品。</p>}
      </div>
    })}
    {!!data.events.length && <p className="muted-small">公开资料仅供选关与核价。分区未开或距截止仅剩 10 分钟以内时不安排作战。缺少关卡或店铺信息时跳过对应来源。实际掉落、库存、价格和余额均以游戏内核实结果为准。</p>}
  </section>
}

export function ActivitySettings({ p, disabled, update }: {
  p: DailyPolicy; disabled: boolean; update: (patch: Partial<DailyPolicy>) => void
}) {
  const active = !!p.growth_activity
  const { result, busy, error, refresh } = useGrowthRefresh<GrowthActivityReport>('activities', active, validReport)
  const issue = manualActivity(p) ? '请先取消手填的活动商品和关卡，自动与手动活动补缺不能同时开启。'
    : !p.growth_sanity || !p.material_farm ? '请先勾选「刷材料」和「按培养总预算自动清理智」。' : ''
  return <div className="special-source">
    <div className="card-head">
      <label className="check-row">
        <input type="checkbox" checked={active} disabled={disabled || (!active && !!issue)}
          onChange={e => update({ ...eventDefaults(), growth_activity: e.target.checked })} />
        自动获取限时活动并按培养缺口补缺
      </label>
      <button type="button" className="btn btn-sm" disabled={disabled || !!busy}
        onClick={refresh}>{busy === 'POST' ? '正在刷新…' : '刷新限时活动'}</button>
    </div>
    {issue && <p className="muted-small">{issue}</p>}
    <p className="muted-small">可先联网预览国服活动时段、普通关掉落和商店资料。刷新只更新公开资料，不操作设备。</p>
    <p className="muted-small">勾选并保存后定期更新，另行授权符合条件的活动普通关。只用已解锁代理，按实际材料缺口选关。活动关不受常规候选清单限制，原清单保持不变。资料过期后回到常规补缺。</p>
    {active && <p className="note-line">与常规材料共用每日 {p.material_runs} 场，计入每日总计 {p.sanity_runs} 场，单场最多 {p.sanity_cost_limit} 理智。
      {activityShop(p) ? '已设置自动兑换额度。' : '默认只刷材料，不自动兑换。'}关闭此项会清空自动活动的额度和补币场次。</p>}
    <div role="status" aria-busy={!!busy}>
      {busy ? <p>{busy === 'GET' ? '正在读取最近核对结果…' : '正在联网核对限时活动…'}</p>
        : error ? <p className="text-warn">暂时无法核对活动资料，请稍后重试。未修改本号设置。</p>
          : result && <ActivityReport data={result} />}
    </div>
  </div>
}
