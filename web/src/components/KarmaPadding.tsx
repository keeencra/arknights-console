import type { DailyPolicy } from '../types'
import { disablePadding, paddingSources } from './growthPolicy'

export default function KarmaPadding({ policy: p, disabled, change }: {
  policy: DailyPolicy; disabled: boolean; change: (policy: DailyPolicy) => void
}) {
  const { karma_pad_limit: limit = 0, karma_pad_reserves: reserves = {} } = p
  const setReserve = (name: string, input: HTMLInputElement) => {
    const next = { ...reserves }
    // Clearing a field revokes access. Zero explicitly permits all surplus.
    if (input.value === '' && !input.validity.badInput) delete next[name]
    else next[name] = input.valueAsNumber
    change({ ...p, karma_pad_reserves: next })
  }
  return <div className="growth-multi karma-padding">
    <label className="check-row">
      <input type="checkbox" checked={!!p.growth_karma_pad} disabled={disabled}
        onChange={e => change(e.target.checked ? { ...p, growth_karma_pad: true } : disablePadding(p))} />
      九色鹿自动垫刀
    </label>
    <p className="muted-small">允许消耗富余原料、心情和加工费积累因果，优先把保底留给能补高价值缺口的配方。保底无法指定副产品，垫刀时若自然掉落，因果不增加。</p>
    {p.growth_karma_shifts && <p className="muted-small">{p.growth_karma_pad
      ? '跨班垫刀沿用下方的原料和每日额度。预留时间不足时跳过额外垫刀，优先完成培养。'
      : '当前只安排培养所需加工。要在休息前后额外消耗余料，请另勾选「九色鹿自动垫刀」。'}</p>}
    {p.growth_karma_pad && <>
      <div className="form-grid">
        <label className="field">
          <span className="label">每日额外垫刀上限（批）</span>
          <input className="input" type="number" min={1} max={50} placeholder="1 至 50" disabled={disabled}
            value={limit && Number.isFinite(limit) ? limit : ''}
            onChange={e => change({ ...p, karma_pad_limit: e.target.valueAsNumber })} />
        </label>
        <p className="muted-small">与培养合成共用每日 {Number.isFinite(p.craft_limit) ? p.craft_limit : '—'} 批额度，需为目标配方留出批次。达标即停，不会为垫刀专门刷取原料。</p>
      </div>
      {p.craft_limit === 1 && <p className="text-warn">每日只能加工 1 批时，无法同时安排垫刀和目标配方。请先核对上方的每日加工批次上限。</p>}
      <strong>允许垫刀的原料与保留量</strong>
      <p className="muted-small">填写保留件数即允许垫刀，留空禁止。填 0 允许用完培养所需以外的余量。保留量只限制额外垫刀。碳系材料和建材可能被分解成家具零件。</p>
      {Object.entries(paddingSources).map(([group, names]) => <fieldset key={group} disabled={disabled}>
        <legend>{group} · 已选 {names.filter(name => Object.hasOwn(reserves, name)).length} 种</legend>
        <div className="form-grid">
          {names.map(name => <label className="field" key={name}>
            <span className="label">{name}</span>
            <input className="input" type="number" min={0} max={999999} placeholder="禁用" aria-label={name + '保留量'}
              value={Number.isFinite(reserves[name]) ? reserves[name] : ''}
              onChange={e => setReserve(name, e.target)} />
          </label>)}
        </div>
      </fieldset>)}
    </>}
  </div>
}
