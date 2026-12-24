import { useEffect, useRef, useState } from 'react'

const themes = [
  ['深空', '#38bdf8', '#0f1218', '#171c26', '#121720'],
  ['松石', '#5eead4', '#091a1d', '#112829', '#0d2022'],
  ['琥珀', '#fbbf24', '#1a1610', '#292118', '#211b13'],
  ['暮紫', '#c4a6ff', '#13101f', '#211c33', '#1b1629'],
  ['蔷薇', '#fda4ba', '#1e1019', '#2c1b28', '#241721'],
  ['远山', '#a3e635', '#111a13', '#1c291e', '#18211a'],
  ['霜蓝', '#93c5fd', '#0c1525', '#152740', '#101e31'],
  ['石墨', '#e2e8f0', '#101114', '#202126', '#17181c'],
  ['战术终端', '#b3a2ff', '#101218', '#1b1e28', '#14171f'],
]
const key = 'ark-console.appearance.v1'
const defaults = { theme: 8, shade: 48, opacity: 96, blur: 8 }
function load() {
  try {
    const saved = JSON.parse(localStorage.getItem(key) || 'null')
    if (saved && [saved.theme, saved.shade, saved.opacity, saved.blur].every(Number.isInteger)
      && themes[saved.theme] && saved.shade >= 0 && saved.shade <= 100
      && saved.opacity >= 65 && saved.opacity <= 100 && saved.blur >= 0 && saved.blur <= 24) return {
      theme: Number(saved.theme), shade: Number(saved.shade), opacity: Number(saved.opacity), blur: Number(saved.blur),
    }
  } catch { /* The current tab still supports live adjustments. */ }
  return defaults
}

export default function Appearance() {
  const [look, setLook] = useState(load)
  const [saved, setSaved] = useState(true)
  const ref = useRef<HTMLDetailsElement>(null)
  useEffect(() => {
    const [, accent, bg, surface, panel] = themes[look.theme]
    const style = document.documentElement.style
    const variables = { accent, bg, surface, panel, border: 'color-mix(in srgb, ' + accent + ' 14%, ' + surface + ')',
      shade: look.shade + '%', opacity: look.opacity + '%', blur: look.blur + 'px' }
    for (const [name, value] of Object.entries(variables)) style.setProperty('--' + name, value)
    try { localStorage.setItem(key, JSON.stringify(look)); setSaved(true) } catch { setSaved(false) }
  }, [look])
  useEffect(() => {
    const outside = (event: Event) => {
      if (ref.current && !ref.current.contains(event.target as Node)) ref.current.open = false
    }
    document.addEventListener('pointerdown', outside)
    document.addEventListener('focusin', outside)
    return () => { document.removeEventListener('pointerdown', outside); document.removeEventListener('focusin', outside) }
  }, [])
  return <details className="appearance" ref={ref} onKeyDown={e => {
    if (e.key === 'Escape' && ref.current) ref.current.open = false
  }}>
    <summary className="btn">外观</summary>
    <div className="panel">
      <div className="card-head"><strong>外观</strong>
        <button className="btn btn-sm" onClick={() => setLook(defaults)}>恢复默认</button>
      </div>
      <div className="swatches">{themes.map(([name, color], theme) =>
        <button key={name} className="btn" aria-pressed={theme === look.theme}
          onClick={() => setLook({ ...look, theme })}><i style={{ background: color }} />{name}</button>)}</div>
      {(['shade', 'opacity', 'blur'] as const).map((field, i) => <label key={field}>
        {['遮罩', '不透明度', '模糊度'][i]}
        <input type="range" min={i === 1 ? 65 : 0} max={i === 2 ? 24 : 100} value={look[field]}
          onChange={e => setLook({ ...look, [field]: Number(e.target.value) })} />
        {look[field]}{i === 2 ? 'px' : '%'}
      </label>)}
      <p className="muted-small">{saved ? '仅保存在此浏览器和站点。' : '浏览器未允许保存，仅本次生效。'}</p>
    </div>
  </details>
}
