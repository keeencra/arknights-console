import { beijingMinute, isOfficialArticle, useGrowthRefresh } from './growthRefresh'
import type { DailyPolicy, GrowthOpeningNotice, MaterialOpening } from '../types'
import { openingError } from './growthPolicy'

const weekly = [
  ['LS 战术演习', '每天'],
  ['CE 货物运送', '周二、四、六、日'],
  ['CA 空中威胁', '周二、三、五、日'],
  ['AP 粉碎防御', '周一、四、六、日'],
  ['PR-A 固若金汤', '周一、四、五、日'],
  ['PR-B 摧枯拉朽', '周一、二、五、六'],
  ['PR-C 势不可挡', '周三、四、六、日'],
  ['PR-D 身先士卒', '周二、三、六、日'],
]

export function OpeningSettings({ p, change, disabled }: {
  p: DailyPolicy; change: (p: DailyPolicy) => void; disabled: boolean
}) {
  const issue = openingError(p)
  const filled = !!(p.growth_open_from || p.growth_open_until)
  const time = (key: 'growth_open_from' | 'growth_open_until', label: string) =>
    <label className="field"><span className="label">{label}</span>
      <input type="datetime-local" className="input" step={60} disabled={disabled}
        value={p[key] ?? ''} onChange={e => change({ ...p, [key]: e.target.value })} />
    </label>
  return <section className="growth-openings">
    <div className="card-head">
      <strong>关卡开放日历</strong>
      <span className="tag">{issue ? '时段待修正' : filled ? '手动时段优先' : p.growth_auto_open ? '官网公告与周表' : '按国服周表'}</span>
    </div>
    <p className="muted-small">北京时间 04:00 切换游戏日。资源关、芯片关和红票关未开放时，先补其他缺口，不为未开放的关卡用药或碎石。主题曲和活动关不受周表限制。</p>
    <details>
      <summary>查看国服开放周表</summary>
      <div className="opening-grid">{weekly.map(([name, days]) =>
        <div key={name}><strong>{name}</strong><span>{days}</span></div>)}</div>
    </details>
    <NoticeSettings enabled={!!p.growth_auto_open} manual={filled} disabled={disabled}
      onChange={value => change({ ...p, growth_auto_open: value })} />
    <p>手动填写全开放时段 · 可选，北京时间</p>
    <p className="muted-small">仅填写已核实的物资筹备与芯片搜索同时全开的时段，包含 AP。手动时段优先，到截止时间恢复周表。清空后可采用自动同步的官网公告。游戏内明确未开放时仍会跳过。</p>
    <div className="form-grid">
      {time('growth_open_from', '全开放开始（含）')}
      {time('growth_open_until', '全开放截止（不含）')}
    </div>
    {issue && <p className="text-warn" role="alert">{issue}</p>}
    <button type="button" className="btn btn-sm" disabled={disabled || !filled}
      onClick={() => change({ ...p, growth_open_from: '', growth_open_until: '' })}>清空全开放时段</button>
  </section>
}

const states = {
  empty: '尚未核对', ready: '已识别开放时段', none: '没有明确的开放时段',
  error: '核对失败', stale: '核对结果已过期',
}
const scopes = { both: '物资筹备与芯片搜索', supplies: '物资筹备（含 AP）', chips: '芯片搜索' }

function validNotice(data: GrowthOpeningNotice | null | undefined): data is GrowthOpeningNotice {
  return !!data && Object.keys(states).includes(data.state) && typeof data.message === 'string'
    && (data.checked_at === null || typeof data.checked_at === 'string') && Array.isArray(data.windows)
    && data.windows.every(w => w && Object.keys(scopes).includes(w.scope) &&
      [w.start, w.end, w.title, w.published, w.url].every(v => typeof v === 'string'))
}

function NoticeReport({ data }: { data: GrowthOpeningNotice }) {
  if (!validNotice(data)) return <p className="text-warn">无法读取官网公告结果，请重新核对。</p>
  return <div className="opening-notice">
    <div className="card-head">
      <strong>明日方舟国服官网</strong>
      <span className={data.state === 'error' || data.state === 'stale' ? 'text-warn' : 'tag'}>{states[data.state]}</span>
    </div>
    <p className="muted-small">最近核对 {data.checked_at ? beijingMinute(data.checked_at) + '（北京时间）' : '暂无记录'}</p>
    <p>{data.message}</p>
    {data.state !== 'ready' && data.windows.length > 0 && <p className="text-warn">以下时段仅供核对，不用于自动选关。</p>}
    {data.windows.map((w, index) => <div className="opening-window" key={index}>
      {isOfficialArticle(w.url)
        ? <a href={w.url} target="_blank" rel="noopener noreferrer">{w.title} ↗</a>
        : <span>{w.title} · 链接未核实</span>}
      <p className="muted-small">{w.published} 发布 · {scopes[w.scope]}</p>
      <p>北京时间 {w.start.replace('T', ' ')} 至 {w.end.replace('T', ' ')}（不含截止时刻）</p>
    </div>)}
  </div>
}

function NoticeSettings({ enabled, manual, disabled, onChange }: {
  enabled: boolean; manual: boolean; disabled: boolean; onChange: (value: boolean) => void
}) {
  const { result: notice, error, busy, refresh } = useGrowthRefresh<GrowthOpeningNotice>('openings', enabled, validNotice)
  return <section className="opening-sync">
    <div className="card-head">
      <label className="check-row">
        <input type="checkbox" disabled={disabled} checked={enabled} onChange={e => onChange(e.target.checked)} />
        自动获取官网全开放公告
      </label>
      <button className="btn btn-sm" type="button" disabled={disabled || !!busy}
        onClick={refresh}>{busy === 'POST' ? '正在刷新…' : '刷新官网公告'}</button>
    </div>
    <p className="muted-small">开启并保存后，客户端后端会定期核对国服官网的公开公告。超时、过期或时段不明确时按周表选关，不增加关卡或消费权限。</p>
    <p className="muted-small">可在保存前联网刷新，仅更新公告数据，不操作设备。{manual
      ? '已填写手动时段，官网结果只供核对。' : !enabled && '当前未开启自动获取，刷新不会启用此设置。'}</p>
    <div role="status" aria-busy={!!busy}>
      {busy ? <p>{busy === 'GET' ? '正在读取上次核对结果…' : '正在联网核对官网公告…'}</p>
        : error ? <p className="text-warn">暂时无法核对官网公告，请稍后重试。未更改本号设置。</p>
          : notice && <NoticeReport data={notice} />}
    </div>
  </section>
}

function weekdays(days: number[]) {
  if (days.length === 7) return '每天'
  return days.length ? '周' + days.map(n => '一二三四五六日'[n - 1]).join('、') : '待核实'
}

export const stageClosed = (row: MaterialOpening) => row.observed_closed || !row.open

export function OpeningReport({ rows, notice }: { rows: MaterialOpening[]; notice?: GrowthOpeningNotice | null }) {
  const closed = rows.filter(stageClosed).length
  return <section className="opening-report">
    <div className="card-head">
      <strong>关卡开放日历</strong>
      <span className="muted-small">北京时间 · 04:00 切换游戏日</span>
    </div>
    {notice && <NoticeReport data={notice} />}
    {!!rows.length && <div className="opening-grid">{rows.map(row => {
      const waiting = stageClosed(row)
      return <div key={row.family}>
        <strong>{row.family} · {row.name}</strong>
        <span className={waiting ? 'text-warn' : 'text-safe'}>
          {row.observed_closed ? '游戏内未开放' : waiting ? '未开放' : row.override ? '手动全开放' : row.official ? '官网公告开放' : '周表开放'}
        </span>
        <small>{weekdays(row.weekdays)} · {row.stages.join('、')}</small>
        {waiting && <small>预计下次开放 {beijingMinute(row.next_at)}</small>}
      </div>
    })}</div>}
    <p className="muted-small">{closed > 0 && '未开放的关卡会跳过，先补其他缺口。'}开放时间根据本号设置估算，执行前仍需核实游戏页面。</p>
  </section>
}
