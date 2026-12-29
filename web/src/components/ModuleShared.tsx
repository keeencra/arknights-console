import './modules.css'

export function DeadlineField({ name, value, disabled, onChange }: {
  name: string; value?: string | null; disabled?: boolean; onChange: (value: string | null) => void
}) {
  return <div className="target-deadline">
    <label>截止时间（北京时间，选填）
      <input className="input" type="datetime-local" step={60} max="9999-12-31T23:59"
        aria-label={name + ' 截止时间（北京时间）'} disabled={disabled} value={value?.slice(0, 16) ?? ''}
        onChange={e => onChange(e.target.value || null)} />
    </label>
    <button type="button" className="btn btn-sm" aria-label={name + ' 清空截止时间'}
      disabled={disabled || !value} onClick={() => onChange(null)}>清空</button>
  </div>
}

export function DeadlineHint() {
  return <p className="muted-small">先按 P1 至 P4 分配。同档截止时间早的优先，未设截止的排在同档最后。时间相同或都未设置时，沿用同档偏好和手动顺序。逾期后仍按已有授权继续。</p>
}

export type Material = {
  id: string; name: string; required: number; available: number | null; gap: number | null
}
export function ModulePrerequisites({ stages = [], cross = [] }: { stages?: string[]; cross?: string[] }) {
  const count = stages.length + cross.length
  if (!count) return null
  if (!cross.length && count <= 3) {
    return <span className="muted-small module-prerequisites">前置路线 · {stages.join(' → ')}</span>
  }
  return <details className="muted-small module-prerequisites">
    <summary>前置路线 · {count} 关{cross.length > 0 && '，含跨章 ' + cross.length + ' 关'}</summary>
    {cross.length > 0 && <div>跨章 · {cross.join(' → ')}</div>}
    {stages.length > 0 && <div>本章 · {stages.join(' → ')}</div>}
  </details>
}

export const fmt = (n: number) => n.toLocaleString('zh-CN')
export const gapText = (m: Material) => m.gap == null ? '库存未知' : m.gap ? '缺 ' + fmt(m.gap) : '够用'
export function Totals({ rows }: { rows: Material[] }) {
  if (!rows.length) return <p className="muted-small">当前计划没有新增用料。</p>
  const gaps = rows.filter(m => m.gap).length
  const unknown = rows.filter(m => m.gap == null).length
  return <aside className="panel module-cost">
    <div className="card-head"><h3>材料总计</h3><span>{gaps} 种不足 · {unknown} 种待核实</span></div>
    <p className="muted-small">可用量已扣除计划保留额。仓库缺项显示「—」。</p>
    <table>
      <thead><tr><th>材料</th><th>需要</th><th>可用</th><th>缺口</th></tr></thead>
      <tbody>{rows.map(m => <tr key={m.id}>
        <td>{m.name}</td><td>{fmt(m.required)}</td><td>{m.available == null ? '—' : fmt(m.available)}</td>
        <td className={m.gap == null ? 'muted-small' : m.gap ? 'text-warn' : 'module-ok'}>
          {m.gap == null ? '待核实' : m.gap ? fmt(m.gap) : '够用'}
        </td>
      </tr>)}</tbody>
    </table>
  </aside>
}
