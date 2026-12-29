import type { DailyPolicy } from '../types'
import CurrencyRoutes from './CurrencyRoutes'
import { ActivitySettings } from './GrowthActivities'
import { activityShop, eventDefaults, farmsCurrency, redPrices, specialDefaults, specialError, specialEventItems, specialLimits } from './growthPolicy'

interface Props {
  p: DailyPolicy
  disabled: boolean
  spending: boolean
  shopEnabled: boolean
  change: (policy: DailyPolicy) => void
}

export default function GrowthSpecialSettings({ p, disabled, spending, shopEnabled, change }: Props) {
  const update = (patch: Partial<DailyPolicy>) => change({ ...p, ...patch })
  const red = p.growth_red_items
  const event = p.growth_event_items
  const automaticShop = activityShop(p)
  const issue = specialError(p, shopEnabled)
  const number = (key: keyof typeof specialLimits) => {
    const [label, min, max] = specialLimits[key]
    return <label className="field">
      <span className="label">{label}</span>
      <input className="input" type="number" min={min} max={max}
        disabled={disabled || (p.growth_activity && key.startsWith('growth_event_') && shopEnabled)}
        value={Number.isFinite(p[key]) ? p[key] : ''} onChange={e => update({ [key]: e.target.valueAsNumber })} />
    </label>
  }
  const nameField = (key: 'growth_event_name' | 'growth_shop_name', label: string) =>
    <label className="field"><span className="label">{label}</span>
      <input className="input" maxLength={40} disabled={disabled} value={p[key]} placeholder="填写完整名称"
        onChange={e => update({ [key]: e.target.value })} onBlur={() => update({ [key]: p[key].trim() })} />
    </label>
  const item = (name: string, isRed: boolean) => {
    const selected = isRed ? red : event
    const other = (isRed ? event : red).includes(name)
    const checked = selected.includes(name)
    const toggle = () => {
      const next = checked ? selected.filter(x => x !== name) : [...selected, name]
      if (isRed) update({
        growth_red_items: next,
        ...(!next.length && { growth_red_limit: 0, growth_red_reserve: 0, growth_red_stages: [], growth_red_runs: 0 }),
      })
      else update(next.length ? { growth_event_items: next } : eventDefaults())
    }
    return <label key={name} className="check-row">
      <input type="checkbox" checked={checked} aria-label={(isRed ? '采购凭证兑换' : '活动商店兑换') + name}
        disabled={disabled || (!checked && (other || (!isRed && shopEnabled)))} onChange={toggle} />
      {name}{isRed && ' · ' + redPrices[name] + ' 红票'}{other && '（已选另一区）'}
    </label>
  }
  return <section className="growth-special">
    <label className="check-row">
      <input type="checkbox" disabled={disabled} checked={p.growth_special ?? false}
        onChange={e => update({ ...specialDefaults(), growth_special: e.target.checked })} />
      双芯片生产与专项兑换
    </label>
    {!p.growth_special ? <p className="muted-small">未开启时，双芯片、芯片助剂及模组专属材料需手动补齐。</p> : <>
      <p className="muted-small">加工后核对仓库。每次生产 1 件或兑换 1 份，整包超过缺口不买。读数不全暂停，够用即停，接着执行已授权的养成。同一商品只能选一个兑换区。</p>
      <div className="special-source">
        <label className="check-row">
          <input type="checkbox" checked={p.growth_factory} disabled={disabled}
            onChange={e => update(e.target.checked ? { growth_factory: true }
              : { growth_factory: false, growth_station: 1, growth_factory_limit: 1 })} />
          制造站生产双芯片
        </label>
        {p.growth_factory && <>
          <div className="form-grid">{number('growth_station')}{number('growth_factory_limit')}</div>
          {p.growth_multi && <p className={(p.growth_factories ?? []).includes(p.growth_station) ? 'muted-small' : 'text-warn'}>
            多站排产时，所选制造站都可安排双芯片，合计受专项件数限制。请在上方制造站名单中包含此编号。
          </p>}
          <p className="muted-small">编号以详情页标注为准，例如「制造站1」。只用有干员进驻、空闲且已关闭自动补货的授权站点，不覆盖已有订单。每件消耗同职业芯片组 2 个和芯片助剂 1 个。</p>
        </>}
      </div>
      <div className="special-source">
        <strong>采购凭证区 · 红票</strong>
        <div className="form-checks">{Object.keys(redPrices).map(name => item(name, true))}</div>
        {!!red.length && <>
          <div className="form-grid">{number('growth_red_limit')}{number('growth_red_reserve')}</div>
          {red.some(name => redPrices[name] > p.growth_red_limit) &&
            <p className="text-warn">每日上限不足的商品不会兑换，请核对单价。</p>}
          <CurrencyRoutes p={p} kind="red" update={update} disabled={disabled} />
        </>}
      </div>
      <ActivitySettings p={p} update={update} disabled={disabled} />
      {p.growth_activity ? <div className="special-source">
        <strong>自动活动商店 · 按缺口兑换限量商品</strong>
        <p className="muted-small">每日支出与单份上限同时填 0 时不买，同时大于 0 才允许兑换。补币场次填 0 时只用已有活动币。补币与刷材料分别计次，共用每日刷取总上限。</p>
        <p className="muted-small">活动停战后，商店仍开放时可用余币兑换。扣除保留额后余额不足或已售罄时，回仓再核对其他缺口。</p>
        {shopEnabled && <p className="text-warn">本号已开启独立活动商店兑换，仅可按掉落刷材料。需自动兑换时请先关闭独立兑换并保存。</p>}
        <div className="form-grid">
          {number('growth_event_limit')}{number('growth_event_price')}
          {number('growth_event_reserve')}{number('growth_event_runs')}
        </div>
        <p className="muted-small">支持 T3 至 T5 材料、技巧概要、龙门币、作战记录、芯片助剂和模组专用材料。已指定红票兑换的商品保留给红票。沿用独立商店的排除清单、商品名称和高阶材料白名单。</p>
        <button className="btn btn-sm" type="button" disabled={disabled}
          onClick={() => update({ ...eventDefaults(), growth_activity: true })}>清空自动兑换和补币额度</button>
      </div> : <div className="special-source">
        <strong>活动商店 · 限量商品</strong>
        <div className="form-checks">{specialEventItems.map(name => item(name, false))}</div>
        {shopEnabled && <p className="text-warn">同号已开启独立活动商店兑换。如要按总预算兑换，请先到「限时活动」关闭独立兑换并保存。</p>}
        {!!event.length && <>
          <div className="form-grid">
            {nameField('growth_event_name', '专项兑换活动名')}{nameField('growth_shop_name', '专项兑换商店名')}
          </div>
          <div className="form-grid">
            {number('growth_event_limit')}{number('growth_event_reserve')}{number('growth_event_price')}
          </div>
          <p className="muted-small">两项名称需与游戏页面一致，独立于「限时活动」设置。只按核实的有限库存和实际单份价格兑换。</p>
          <CurrencyRoutes p={p} kind="event" update={update} disabled={disabled} />
        </>}
      </div>}
      {farmsCurrency(p) && <p className="note-line">补币独立于「刷材料」。只为可兑换的下一份商品刷取，先扣除保留额再核对可用余额。每场都回店复核，足够即兑换。单场作战、单次兑换各占一次提交额度。</p>}
      {issue && <p role="status" className="text-warn">{issue}</p>}
      {!__LOCAL_EDITION__ && !spending && !!(red.length || event.length || automaticShop) &&
        <p className="text-warn">已选兑换，整项专项补缺需开启全局货币支出。无需兑换时请取消相关商品并清空自动兑换额度。</p>}
      <p className="muted-small">关闭专项或上方资源补缺会清空本组设置。取消某个兑换区最后一项时清空该区设置。</p>
    </>}
  </section>
}
