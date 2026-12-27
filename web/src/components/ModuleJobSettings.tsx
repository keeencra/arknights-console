import { useEffect, useState, type ReactNode } from 'react'
import type { DailyPolicy } from '../types'
import { MODULE_DEPLOY, MODULE_SKILL_TIMING } from './policyOptions'

type JobLimit = 'module_low_rarity' | 'module_substitute_limit' | 'module_support_limit'
  | 'module_generate_team' | 'module_generate_limit'
  | 'module_lane_limit' | 'module_wave_limit' | 'module_skill_lead' | 'module_optimize_limit'
  | 'module_live_interval' | 'module_live_stall' | 'module_live_limit' | 'module_rescue_limit'
  | 'module_track_frames' | 'module_shift_radius' | 'module_intercept_distance' | 'module_intercept_limit'
  | 'module_motion_threshold' | 'module_field_limit' | 'module_field_reserve'
  | 'module_camera_frames' | 'module_camera_max_y' | 'module_camera_zoom_pct'

const cameraOptions = [
  ['module_camera_fractional', '非整格位移'],
  ['module_camera_vertical', '纵向移动'],
  ['module_camera_zoom', '镜头缩放'],
  ['module_camera_height', '按目标格高度校正'],
] as const

interface Props {
  p: DailyPolicy
  disabled: boolean
  number: (key: JobLimit) => ReactNode
  change: (value: DailyPolicy) => void
}

export function requiresJobChecks(p: DailyPolicy) {
  return p.module_push || p.module_low_cost || p.module_substitute !== 'off' || p.module_support || p.module_generate
}

export function moduleJobError(p: DailyPolicy) {
  if (p.module_complex && (!p.module_generate || !p.module_wave_analysis))
    return '生成复杂关卡作业需要同时开启自动生成和敌人路线与波次识别。'
  if (!p.module_complex && (p.module_allow_air || p.module_optimize))
    return '请先开启复杂关卡作业生成，再允许空中路线或战败优化。'
  if (p.module_live && !p.module_complex) return '实战画面识别需要先开启复杂关卡作业生成。'
  if (p.module_special && !p.module_complex) return '特殊关卡作业需要先开启复杂关卡作业生成。'
  if (p.module_tracking && !p.module_live) return '敌人实时追踪需要实战画面识别。'
  if ((p.module_barless || p.module_moving_camera) && !p.module_tracking)
    return '无血条识别和移动镜头追踪需要先开启敌人实时追踪。'
  if (p.module_camera_calibration && !(p.module_moving_camera && p.module_special))
    return '坐标自动校准需要开启移动镜头追踪和特殊关卡作业。'
  if (!p.module_camera_calibration && cameraOptions.some(([key]) => p[key]))
    return '非整格位移、纵向移动、镜头缩放和高度校正需要先开启坐标自动校准。'
  if (p.module_pan_deploy && !(p.module_camera_calibration && p.module_live_deploy))
    return '镜头移动后部署需要开启坐标校准和动态部署。'
  if (p.module_pan_skill && !(p.module_camera_calibration && p.module_live_skill))
    return '镜头移动后释放技能需要开启坐标校准和动态技能。'
  if (p.module_pan_device && !(p.module_camera_calibration && p.module_mechanism))
    return '镜头移动后操作矿道需要开启坐标校准和场地机关。'
  if (p.module_field_supply && !p.module_device_card) return '使用战中取得的装置卡需要开启装置卡自动部署。'
  if (p.module_field_terrain && !(p.module_device_card || p.module_mechanism))
    return '改变场地或路线需要允许机关或装置卡。'
  if (p.module_motion_actions && (!p.module_barless || !(p.module_intercept || p.module_reposition)))
    return '无血条轨迹用于下令需要开启无血条识别，并允许动态选位或提前拦截。'
  if (fieldEnabled(p) && (!p.module_special || !p.module_live))
    return '场地操作需要开启特殊关卡作业和实战画面识别。'
  if (p.module_field_stages.length > 32 || new Set(p.module_field_stages).size !== p.module_field_stages.length
    || p.module_field_stages.some(s => !/^[A-Z0-9]+(?:-[A-Z0-9]+)+$/.test(s)))
    return '场地操作范围最多 32 个不同的内置关卡编号，例如 R8-8、MB-3。'
  if (p.module_reposition && (!p.module_tracking || !p.module_live_deploy)) return '动态选位需要实时追踪和动态部署。'
  if (p.module_intercept && (!p.module_tracking || !(p.module_live_deploy || p.module_live_skill)))
    return '提前拦截需要实时追踪，并允许调整部署或技能。'
  if (!p.module_live && (p.module_live_deploy || p.module_live_skill || p.module_live_rescue))
    return '请先开启实战画面识别，再允许动态调整或漏怪补救。'
  if (p.module_live_skill && p.module_skill_timing === 'off')
    return '动态技能需要允许主动释放，请先调整技能释放时机。'
  if (p.module_live_rescue && !p.module_live_deploy && !p.module_live_skill)
    return '漏怪补救需要允许动态调整部署顺序或技能时机。'
  const rules = p.module_substitutions
  if (p.module_substitute === 'manual' && !rules.length) return '仅手动替换时请至少添加一条替换规则。'
  if (rules.length > 24) return '最多填写 24 条干员替换规则。'
  const invalidName = (name: string) => !name.trim() || name.length > 40
  if (rules.some(r => invalidName(r.source) || invalidName(r.replacement) || r.source === r.replacement))
    return '请在替换规则中填写两个不同的图鉴干员名，每个最多 40 字，或移除该规则。'
  if (new Set(rules.map(r => JSON.stringify([r.source, r.replacement]))).size !== rules.length)
    return '请移除重复的干员替换规则。'
  const names = p.module_support_names
  if (names.length > 24 || new Set(names).size !== names.length || names.some(invalidName))
    return '助战白名单最多填写 24 个不重复的图鉴干员名，每个最多 40 字。'
}

function updatePlanning(p: DailyPolicy, patch: Partial<DailyPolicy>) {
  const next = { ...p, ...patch }
  if (!next.module_generate || !next.module_wave_analysis) next.module_complex = false
  if (!next.module_complex) {
    next.module_special = false
    next.module_allow_air = false
    next.module_optimize = false
    next.module_live = false
  }
  if (!next.module_live) next.module_live_deploy = false
  if (!next.module_live || next.module_skill_timing === 'off') next.module_live_skill = false
  if (!next.module_live_deploy && !next.module_live_skill) next.module_live_rescue = false
  if (!next.module_live) next.module_tracking = false
  if (!next.module_live || !next.module_special) {
    next.module_mechanism = false
    next.module_device_card = false
    next.module_roadblock = false
  }
  if (!next.module_tracking) {
    next.module_barless = false
    next.module_moving_camera = false
  }
  if (!next.module_tracking || !next.module_live_deploy) next.module_reposition = false
  if (!next.module_device_card) next.module_field_supply = false
  if (!next.module_device_card && !next.module_mechanism) next.module_field_terrain = false
  if (!next.module_special || !next.module_moving_camera) next.module_camera_calibration = false
  if (!next.module_camera_calibration) {
    for (const [key] of cameraOptions) next[key] = false
  }
  if (!next.module_camera_calibration || !next.module_live_deploy) next.module_pan_deploy = false
  if (!next.module_camera_calibration || !next.module_live_skill) next.module_pan_skill = false
  if (!next.module_camera_calibration || !next.module_mechanism) next.module_pan_device = false
  if (!next.module_tracking || !(next.module_live_deploy || next.module_live_skill)) next.module_intercept = false
  if (!next.module_barless || !(next.module_reposition || next.module_intercept)) next.module_motion_actions = false
  return next
}

function fieldEnabled(p: DailyPolicy) {
  return p.module_mechanism || p.module_device_card || p.module_roadblock
}

type FieldOption = { id: string; name: string; kinds: string[] }
const fieldGroups = [['device', '主动机关'], ['assist', '干员配合'], ['card', '装置卡'], ['barrier', '道路障碍物']]

function FieldTypes({ p, disabled, change }: Omit<Props, 'number'>) {
  const [options, setOptions] = useState<FieldOption[]>()
  useEffect(() => {
    const ctrl = new AbortController()
    fetch('/api/module-field-options', { signal: ctrl.signal, mode: 'same-origin', redirect: 'error' })
      .then(r => r.ok ? r.json() : Promise.reject())
      .then(data => setOptions(data.options))
      .catch(() => { if (!ctrl.signal.aborted) setOptions([]) })
    return () => ctrl.abort()
  }, [])
  const ids = p.module_field_ids
  const toggle = (id: string) => change({ ...p, module_field_ids: ids.includes(id) ? ids.filter(v => v !== id) : [...ids, id] })
  return <details className="module-field-types">
    <summary>限定场地类型 <span>{ids.length ? '已选 ' + ids.length + ' 类' : '全部已授权类型'}</span></summary>
    <p className="muted-small">只选需要的机关或装置。清空选择后恢复全部已授权类型。这里的勾选不会开启上方权限。</p>
    {!options ? <p>正在读取本地目录…</p> : !options.length
      ? <p role="alert">场地目录读取失败，保留原有选择。</p>
      : fieldGroups.map(([kind, title]) => <div key={kind}>
          <strong>{title}</strong>
          <div className="field-type-options">
            {options.filter(o => o.kinds.includes(kind)).map(o =>
              <label key={o.id} className="check-row">
                <input type="checkbox" checked={ids.includes(o.id)} disabled={disabled} onChange={() => toggle(o.id)} />{o.name}
              </label>)}
          </div>
        </div>)}
  </details>
}

function FieldSettings({ p, disabled, number, change }: Props) {
  const enabled = p.module_special && !disabled
  return <section className="module-tracking module-field" aria-label="场地操作">
    <strong>场地操作</strong>
    <div className="form-checks">
      <label className="check-row"><input type="checkbox" disabled={!enabled} checked={p.module_mechanism}
        onChange={e => change(updatePlanning(p, { module_mechanism: e.target.checked }))} />场地机关自动操作</label>
      <label className="check-row"><input type="checkbox" disabled={!enabled} checked={p.module_device_card}
        onChange={e => change(updatePlanning(p, { module_device_card: e.target.checked }))} />装置卡自动部署</label>
      <label className="check-row"><input type="checkbox" disabled={!enabled} checked={p.module_roadblock}
        onChange={e => change(updatePlanning(p, { module_roadblock: e.target.checked }))} />道路障碍物自动拆除</label>
    </div>
    {!p.module_special && <p className="muted-small">请先开启「自动生成特殊关卡作业」。</p>}
    {fieldEnabled(p) && <>
      {(p.module_mechanism || p.module_device_card) && <div className="form-checks">
        <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_field_terrain}
          onChange={e => change(updatePlanning(p, { module_field_terrain: e.target.checked }))} />允许场地变化与固定援军</label>
        {p.module_device_card && <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_field_supply}
          onChange={e => change(updatePlanning(p, { module_field_supply: e.target.checked }))} />使用战中取得的装置卡</label>}
      </div>}
      {p.module_field_terrain && <p className="muted-small">障碍物、倒柱、车道、水流和紧急部署信标可能改变防线。请核对演练中的格位、朝向和援军。</p>}
      {p.module_mechanism && p.module_camera_calibration && <>
        <label className="check-row">
          <input type="checkbox" disabled={disabled} checked={p.module_pan_device}
            onChange={e => change(updatePlanning(p, { module_pan_device: e.target.checked }))} />允许在镜头移动后操作已校准的隐蔽矿道</label>
        {p.module_pan_device && <p className="muted-small">16-16 右侧矿道 (26,3) 与对应格高度不同。
          {p.module_camera_height ? '按矿道所在格的实际高度重新计算位置。' : '当前跳过该矿道。要纳入规划，请在镜头校准中勾选「按目标格高度校正」。'}</p>}
      </>}
      {p.module_field_supply && <p className="muted-small">开场没有库存时，等待卡片出现并核对职业标记、可用状态和费用。</p>}
      <div className="form-grid">
        {number('module_field_limit')}{number('module_field_reserve')}
        <label className="field"><span className="label">仅限关卡（可选）</span>
          <input className="input" value={p.module_field_stages.join('、')} disabled={disabled}
            maxLength={320} placeholder="留空适用全部关卡"
            onChange={e => change({ ...p, module_field_stages: e.target.value
              ? e.target.value.toUpperCase().split(/[,，、\s]+/) : [] })}
            onBlur={() => change({ ...p, module_field_stages: p.module_field_stages.filter(Boolean) })} />
        </label>
      </div>
      <p className="muted-small">关卡用顿号分隔，例如 R8-8、MB-3。三类目标共用上限。只操作演练中核准的格位，无法确认结果时不重复下令。</p>
      {p.module_roadblock && <p className="muted-small">通过干员射程覆盖可击毁的路障，保留原有防线。是否清除需看战场变化。</p>}
      <FieldTypes p={p} disabled={disabled} change={change} />
    </>}
  </section>
}

function CameraSettings({ p, disabled, number, change }: Props) {
  const pct = p.module_camera_zoom_pct
  return <section className="module-pan" aria-label="镜头校准">
    <label className="check-row"><input type="checkbox" disabled={disabled || !p.module_special} checked={p.module_camera_calibration}
      onChange={e => change(updatePlanning(p, { module_camera_calibration: e.target.checked }))} />移动镜头坐标自动校准</label>
    {p.module_camera_calibration ? <>
      <p className="muted-small">默认仅校准水平整格位移。按需勾选额外变化，超出所选范围或地标与背景仍在移动时等待。</p>
      <div className="form-checks">
        {cameraOptions.map(([key, label]) => <label key={key} className="check-row">
          <input type="checkbox" disabled={disabled} checked={p[key]}
            onChange={e => change(updatePlanning(p, { [key]: e.target.checked }))} />{label}
        </label>)}
      </div>
      <div className="form-grid">
        {number('module_camera_frames')}
        {p.module_camera_vertical && number('module_camera_max_y')}
        {p.module_camera_zoom && number('module_camera_zoom_pct')}
      </div>
      {p.module_camera_zoom && Number.isInteger(pct) && pct >= 5 && pct <= 30 &&
        <p className="muted-small">允许画面缩小至初始比例的 {100 - pct}%，或放大至 {100 + pct}%。</p>}
      {p.module_camera_height && <p className="muted-small">目标格与对应格高度不同时，按目标格实际高度重新计算落点。无法核实高度时跳过。</p>}
      <div className="form-checks pan-actions">
        <label className="check-row"><input type="checkbox" disabled={disabled || !p.module_live_deploy} checked={p.module_pan_deploy}
          onChange={e => change(updatePlanning(p, { module_pan_deploy: e.target.checked }))} />镜头移动后动态部署</label>
        <label className="check-row"><input type="checkbox" disabled={disabled || !p.module_live_skill} checked={p.module_pan_skill}
          onChange={e => change(updatePlanning(p, { module_pan_skill: e.target.checked }))} />镜头移动后释放技能</label>
      </div>
      {(!p.module_live_deploy || !p.module_live_skill) && <p className="muted-small">部署和技能分别需要先开启上方的动态部署顺序和技能时机调整。</p>}
    </> : <p className="muted-small">偏离初始视角时仅跟踪和预警。{!p.module_special && '请先开启「自动生成特殊关卡作业」再校准。'}</p>}
  </section>
}

function LiveBattleSettings({ p, disabled, number, change }: Props) {
  const adjust = p.module_live_deploy || p.module_live_skill
  const noSkills = p.module_skill_timing === 'off'
  return <div className="module-live">
    <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_live}
      onChange={e => change(updatePlanning(p, { module_live: e.target.checked }))} />实战画面实时识别</label>
    <p className="muted-small">仅用于本号自有干员的本地复杂作业。作战中读取歼敌数、可用部署费用和关卡生命值，读数不确定时不追加操作。</p>
    {p.module_live && <>
      <div className="form-checks">
        <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_live_deploy}
          onChange={e => change(updatePlanning(p, { module_live_deploy: e.target.checked }))} />动态调整部署顺序</label>
        <label className="check-row"><input type="checkbox" disabled={disabled || noSkills} checked={p.module_live_skill}
          onChange={e => change(updatePlanning(p, { module_live_skill: e.target.checked }))} />动态优化技能释放时机</label>
        <label className="check-row"><input type="checkbox" disabled={disabled || !adjust} checked={p.module_live_rescue}
          onChange={e => change(updatePlanning(p, { module_live_rescue: e.target.checked }))} />漏怪自动补救</label>
      </div>
      <div className="form-grid">
        {number('module_live_interval')}
        {adjust && <>{number('module_live_stall')}{number('module_live_limit')}</>}
        {p.module_live_rescue && number('module_rescue_limit')}
      </div>
      {noSkills && <p className="muted-small">已选择「不主动释放」，动态技能已关闭。</p>}
      {p.module_live_skill && <p className="muted-small">按战况调整手动技能的就绪检查时机。技能就绪后才能释放。</p>}
      <p className="muted-small">{!adjust
        ? (fieldEnabled(p) ? '部署与技能沿用演练顺序，可执行单独授权的场地操作。' : '当前只识别画面，按原作业执行。允许动态部署或技能后，才能开启漏怪补救。')
        : p.module_live_rescue
          ? '前后两帧确认关卡生命值下降后，按授权优先提前布防或开启手动技能就绪检查。补救计入每场动态调整上限，无法追回已漏掉的敌人。'
          : '按实战进度和可用费用调整作业。漏怪补救需单独开启。'}</p>
      <div className="module-tracking">
        <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_tracking}
          onChange={e => change(updatePlanning(p, { module_tracking: e.target.checked }))} />敌人实时追踪</label>
        <p className="muted-small">按连续位移匹配敌人路线。默认只跟踪可见血条，无法核对路线或镜头时不依据轨迹下令。</p>
        {p.module_tracking && <>
          <div className="form-checks">
            <label className="check-row"><input type="checkbox" disabled={disabled || !p.module_live_deploy} checked={p.module_reposition}
              onChange={e => change(updatePlanning(p, { module_reposition: e.target.checked }))} />动态调整部署位置</label>
            <label className="check-row"><input type="checkbox" disabled={disabled || !adjust} checked={p.module_intercept}
              onChange={e => change(updatePlanning(p, { module_intercept: e.target.checked }))} />漏怪提前拦截</label>
            <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_barless}
              onChange={e => change(updatePlanning(p, { module_barless: e.target.checked }))} />无血条敌人识别</label>
            <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_moving_camera}
              onChange={e => change(updatePlanning(p, { module_moving_camera: e.target.checked }))} />移动镜头下实时追踪</label>
          </div>
          <div className="form-grid">
            {number('module_track_frames')}{number('module_intercept_distance')}
            {p.module_reposition && number('module_shift_radius')}
            {p.module_intercept && number('module_intercept_limit')}
            {p.module_barless && number('module_motion_threshold')}
          </div>
          <p className="muted-small">按当前间隔，连续确认至少需要 {((p.module_track_frames - 1) * p.module_live_interval / 1000).toLocaleString()} 秒。
            {!p.module_live_deploy ? '允许动态部署后可开启选位。' : p.module_reposition && '只为未上场干员选择演练核准的备选格，保留指定首发。'}
            {!adjust ? '提前拦截需允许动态部署或技能。' : p.module_intercept
              ? '敌人接近防守点时，优先布防或检查射程内的技能。改位与拦截共用动态调整额度。'
              : '提前拦截已关闭。'}</p>
          {p.module_barless && <>
            <label className="check-row"><input type="checkbox" checked={p.module_motion_actions}
              disabled={disabled || !(p.module_reposition || p.module_intercept)}
              onChange={e => change(updatePlanning(p, { module_motion_actions: e.target.checked }))} />允许无血条轨迹触发已授权的选位或拦截</label>
            <p className="muted-small">默认只预警。无血条目标至少需 3 帧确认。降低阈值更灵敏，也更容易把特效当成敌人。</p>
          </>}
          {p.module_moving_camera && <CameraSettings p={p} disabled={disabled} number={number} change={change} />}
        </>}
      </div>
      <FieldSettings p={p} disabled={disabled} number={number} change={change} />
    </>}
  </div>
}

export function ModuleTacticsSettings({ p, disabled, number, change }: Props) {
  const ready = p.module_generate && p.module_wave_analysis
  const attempts = Math.min(p.module_generate_limit, p.module_mission_runs, p.module_prts_runs)
  const retries = Math.min(p.module_optimize_limit, Math.max(0, attempts - 1)) || 0
  return <div className="module-source module-tactics">
    <div className="card-head"><strong>复杂关卡作业与战败优化</strong><span className="tag">实验性</span></div>
    <div className="module-preparation module-jobs">
      <div>
        <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_wave_analysis}
          onChange={e => change(updatePlanning(p, { module_wave_analysis: e.target.checked }))} />自动识别敌人路线与波次</label>
        <p className="muted-small">内置 592 关资料。可在「模组培养」查看路线图和特殊机制。演练缺少资料时仅按关卡路径联网查询公开数据。</p>
      </div>
      <div>
        <label className="check-row"><input type="checkbox" disabled={disabled || !ready} checked={p.module_complex}
          onChange={e => change(updatePlanning(p, { module_complex: e.target.checked }))} />自动生成复杂关卡作业</label>
        <p className="muted-small">{ready
          ? '仅当没有可用的 PRTS 作业时，根据已识别的路线与波次规划本号编队。'
          : '请先勾选「无可用作业时自动生成」和「自动识别敌人路线与波次」。'}</p>
      </div>
      {p.module_complex && <>
        <div>
          <strong>关卡范围</strong>
          <div className="form-grid">{number('module_lane_limit')}{number('module_wave_limit')}</div>
          <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_allow_air}
            onChange={e => change({ ...p, module_allow_air: e.target.checked })} />允许含空中路线的关卡</label>
          <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_special}
            onChange={e => change(updatePlanning(p, { module_special: e.target.checked }))} />自动生成特殊关卡作业</label>
          {p.module_special && <p className="muted-small">按特殊费用、预设单位和条件出敌安排防线。避开占用格，无法核实约束时跳过生成。</p>}
          <p className="muted-small">可共用拦截点的路线合并计算。地面和对空防线均计入上限。资料不明或超出上限时跳过复杂作业生成。</p>
        </div>
        <div>
          <strong>部署与技能</strong>
          <div className="form-grid">
            <label className="field"><span className="label">首轮部署策略</span>
              <select className="input" value={p.module_deploy} disabled={disabled}
                onChange={e => change({ ...p, module_deploy: e.target.value as DailyPolicy['module_deploy'] })}>
                {Object.entries(MODULE_DEPLOY).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </label>
            <label className="field"><span className="label">技能释放时机</span>
              <select className="input" value={p.module_skill_timing} disabled={disabled}
                onChange={e => change(updatePlanning(p, { module_skill_timing: e.target.value as DailyPolicy['module_skill_timing'] }))}>
                {Object.entries(MODULE_SKILL_TIMING).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </label>
            {p.module_skill_timing === 'burst' && number('module_skill_lead')}
          </div>
          {p.module_skill_timing === 'burst' && <p className="muted-small">按预计高压波次的累计击杀数提前触发。实际释放还需技能就绪。</p>}
        </div>
        <LiveBattleSettings p={p} disabled={disabled} number={number} change={change} />
        <div className="module-optimization">
          <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_optimize}
            onChange={e => change({ ...p, module_optimize: e.target.checked })} />战败后自动优化作业并重试</label>
          {p.module_optimize && <div className="form-grid">
            {number('module_optimize_limit')}
            <p className={retries ? 'muted-small' : 'text-warn'}>
              {retries ? '额度充足时，首战后当天最多可再尝试 ' + retries + ' 场。每次重试都会占用场次并可能消耗理智。'
                : '当前场次不足以重试。请将每日模组作战、PRTS 和生成作业三项上限均设为至少 2 场。'}
            </p>
          </div>}
          <p className="muted-small">核实战败后只尝试演练过的同关方案。歼敌不足一半优先加强防守，达到一半优先输出，读不到歼敌数时按演练顺序选择。结算不明时暂停。</p>
        </div>
      </>}
    </div>
  </div>
}

export function ModuleJobSettings({ p, disabled, number, change }: Props) {
  const rules = p.module_substitutions
  const setRule = (index: number, field: 'source' | 'replacement', value: string) =>
    change({ ...p, module_substitutions: rules.map((r, i) => i === index ? { ...r, [field]: value.trim() } : r) })
  return <div className="module-source">
    <strong>低配匹配与缺员处理</strong>
    <p className="muted-small">仅用于模组任务的 PRTS 作战和普通前置关。教学、固定编队、阿米娅解锁关和仅用已有代理的任务不受影响。</p>
    <div className="module-preparation module-jobs">
      <div>
        <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_low_cost}
          onChange={e => change({ ...p, module_low_cost: e.target.checked })} />优先匹配低配作业</label>
        {p.module_low_cost && <div className="form-grid">{number('module_low_rarity')}</div>}
        <p className="muted-small">{p.module_low_cost ? '偏好星级用于排序，仍可选用高星干员。' : '开启后可设置偏好的干员星级。'}</p>
      </div>
      <div>
        <div className="form-grid">
          <label className="field"><span className="label">缺失干员自动替换</span>
            <select className="input" value={p.module_substitute} disabled={disabled}
              onChange={e => change({ ...p, module_substitute: e.target.value as DailyPolicy['module_substitute'],
                  module_substitutions: rules.filter(r => r.source && r.replacement) })}>
              <option value="off">关闭</option>
              <option value="manual">仅手动规则</option>
              <option value="similar">手动优先，其次同分支</option>
            </select>
          </label>
          {p.module_substitute !== 'off' && number('module_substitute_limit')}
        </div>
        <p className="muted-small">只在同职业、同部署位置中选择，保留任务目标和技能限制。替换后部署费用、攻击范围和技能效果可能变化。</p>
      </div>
      {p.module_substitute !== 'off' && <div className="job-swap">
        <strong>手动替换规则</strong>
        <p className="muted-small">{p.module_substitute === 'manual' && '至少添加一条规则。'}请填图鉴全名。同一名缺失干员可以设置多名替补，每条规则写一对。</p>
        {rules.map((r, i) => <div className="swap-row" key={i}>
          <input className="input" disabled={disabled} value={r.source} placeholder="缺失干员" maxLength={40}
            aria-label={'缺失干员 ' + (i + 1)} onChange={e => setRule(i, 'source', e.target.value)} />
          <span aria-hidden="true">→</span>
          <input className="input" disabled={disabled} value={r.replacement} placeholder="替换干员" maxLength={40}
            aria-label={'替换干员 ' + (i + 1)} onChange={e => setRule(i, 'replacement', e.target.value)} />
          <button type="button" className="btn btn-sm" disabled={disabled} aria-label={'移除替换规则 ' + (i + 1)}
            onClick={() => change({ ...p, module_substitutions: rules.filter((_, index) => i !== index) })}>移除</button>
        </div>)}
        <div className="swap-controls">
          <button type="button" className="btn btn-sm" disabled={disabled || rules.length >= 24}
            onClick={() => change({ ...p, module_substitutions: [...rules, { source: '', replacement: '' }] })}>添加替换规则</button>
          <span className="muted-small">{rules.length} / 24 条</span>
        </div>
      </div>}
      <div>
        <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_support}
          onChange={e => change({ ...p, module_support: e.target.checked })} />自动借用助战</label>
        {p.module_support && <>
          <div className="form-grid">
            <label className="field"><span className="label">助战白名单 · 最多 24 人</span>
              <input className="input" disabled={disabled} defaultValue={p.module_support_names.join('、')}
                placeholder="用顿号或逗号分隔" onChange={e => change({ ...p,
                  module_support_names: e.target.value.split(/[,，、]/).map(s => s.trim()).filter(Boolean) })} />
            </label>
            {number('module_support_limit')}
          </div>
          <p className="text-warn">白名单留空时按作业缺员借用。实际能否借到以开战时为准。借助战无法保存代理。</p>
        </>}
        <p className="muted-small">仅补一名缺失干员，不借任务目标。编队须含自有精二干员，无法确认助战满足额外练度要求时跳过。</p>
      </div>
      <div>
        <label className="check-row"><input type="checkbox" disabled={disabled} checked={p.module_generate}
          onChange={e => change(updatePlanning(p, { module_generate: e.target.checked }))} />无可用作业时自动生成（实验性）</label>
        {p.module_generate && <>
          <div className="form-grid">{number('module_generate_team')}{number('module_generate_limit')}</div>
          <p className="text-warn">{p.module_prts_verified && 'PRTS 评价要求不适用于本地生成的作业。'}生成作业未经通关验证，作战会消耗理智。请先演练核对编队与部署，覆盖代理仍需该任务单独授权。</p>
        </>}
        <p className="muted-small">默认仅尝试有共同拦截点的简单地面关卡。复杂关卡需另行开启。只用本号干员，指定作业编号时不生成。</p>
      </div>
    </div>
  </div>
}
