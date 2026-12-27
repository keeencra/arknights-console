import { useEffect, useState } from 'react'
import type { AppConfigPayload, AutopilotAction, AutopilotPlan, DailyPolicy, PendingAction } from '../types'
import { formatTime } from './DataSource'
import { dailySteps, hasCertRotation, rewards, stepLabel } from './useAutopilot'
import { strategies } from './BatchControls'
import { hasEventRotation } from './EventRotationSettings'
import { ACTIVITY_SHOP_OPTIONS, GREEN_CERT_OPTIONS, MODULE_DEPLOY, MODULE_SKILL_TIMING } from './policyOptions'
import { MaterialGaps } from './MaterialSettings'

interface ReviewProps {
  plan: AutopilotPlan
  config: AppConfigPayload
  blocked: string | null
  onRun: (id: string, spend: boolean) => void
}

function allowed(action: AutopilotAction) {
  return action.supported && !action.blocked_reason
}

function describeTargets(action: AutopilotAction) {
  const options = action.step === 'cert_redeem' ? GREEN_CERT_OPTIONS
    : action.step === 'activity_shop_redeem' ? ACTIVITY_SHOP_OPTIONS : []
  return action.targets.map(target => options.find(opt => opt.id === target)?.label ?? target).join('、')
}

function cameraNotice(p: DailyPolicy) {
  if (!p.module_camera_calibration)
    return p.module_moving_camera ? '跟随移动镜头，视角偏移后暂停按初始坐标下令。' : ''
  const scope = [
    p.module_camera_fractional ? '含非整格位移' : '仅整格位移',
    p.module_camera_vertical ? '上下各限 ' + p.module_camera_max_y + ' 格' : '仅横移',
    p.module_camera_zoom ? '缩放偏差不超过 ' + p.module_camera_zoom_pct + '%' : '不含缩放',
    p.module_camera_height ? '按目标格高度校正' : '限等高格',
  ]
  return '镜头连续稳定 ' + p.module_camera_frames + ' 帧后复核坐标，' + scope.join('、') + '。移动后'
    + (p.module_pan_deploy ? '允许部署' : '不部署') + '、' + (p.module_pan_skill ? '允许释放就绪技能。' : '不释放技能。')
}

function liveBattleNotice(p: DailyPolicy) {
  const field = [p.module_mechanism && '触发机关', p.module_device_card && '部署装置卡', p.module_roadblock && '安排干员拆除路障'].filter(Boolean)
  const actions = [p.module_live_deploy && '部署顺序', p.module_live_skill && '手动技能就绪检查时机'].filter(Boolean)
  const sample = '本地复杂作业按 ' + p.module_live_interval + ' 毫秒间隔识别战况。'
    + (field.length ? '允许' + field.join('、') + '，每场最多 ' + p.module_field_limit + ' 项，保留 ' + p.module_field_reserve + ' 费。范围为' + (p.module_field_stages.join('、') || '全部适用关卡') + '。' : '')
    + (p.module_barless ? '无血条运动阈值 ' + p.module_motion_threshold + (p.module_motion_actions ? '，允许用于选位或拦截。' : '，仅预警。') : '')
    + (p.module_field_terrain ? '允许改变场地、路线及调度固定援军。' : '')
    + (p.module_pan_device ? '镜头移动后可操作已校准的隐蔽矿道。' : '')
    + (p.module_field_supply ? '允许使用战中取得的装置卡。' : '')
    + (field.length && p.module_field_ids.length ? '仅限所选 ' + p.module_field_ids.length + ' 类场地目标。' : '')
    + cameraNotice(p)
    + (p.module_tracking ? '可见敌人连续 ' + p.module_track_frames + ' 帧确认，距防守点 ' + p.module_intercept_distance + ' 格内预警。' : '')
    + (p.module_reposition ? '未部署干员可改用 ' + p.module_shift_radius + ' 格内已核准的备选位。' : '')
    + (p.module_intercept ? '提前拦截每场最多 ' + Math.min(p.module_intercept_limit, p.module_live_limit) + ' 次，计入调整上限。' : '')
  if (!actions.length) return sample + (field.length ? '干员部署与技能按演练计划执行。' : '仅识别，不动态调整作业。')
  return sample + '允许调整' + actions.join('和') + '，击杀停滞阈值 ' + p.module_live_stall
    + ' 秒，每场最多调整 ' + p.module_live_limit + ' 次。'
    + (p.module_live_rescue ? '前后两帧确认生命值下降后可补救，每场最多 ' + Math.min(p.module_live_limit, p.module_rescue_limit)
      + ' 次，计入调整上限。' : '漏怪补救已关闭。')
    + '读数不确定时不追加操作。'
}

function TrainingTarget({ text }: { text: string }) {
  const [title, ...plans] = text.split('\n\n')
  return <li>{title}{plans.map((plan, i) => {
    const [heading, ...details] = plan.split('\n')
    return <div key={i} className="tactic-preview">
      <strong>{heading}</strong>
      {details.map((row, j) => <div key={j}>{row}</div>)}
    </div>
  })}</li>
}

export function AutopilotReview({ plan, config, blocked, onRun }: ReviewProps) {
  const [confirming, setConfirming] = useState(false)
  const [spend, setSpend] = useState(false)
  const [consent, setConsent] = useState(false)
  const batch = plan.batch
  const rotation = plan.rotation
  const timed = rotation?.mode === 'timed'
  const resume = rotation?.mode === 'resume'
  const deadline = Date.parse(plan.expires_at)
  const [expired, setExpired] = useState(!(deadline > Date.now()))
  useEffect(() => {
    const timer = window.setTimeout(() => setExpired(true), Math.max(0, deadline - Date.now()))
    return () => window.clearTimeout(timer)
  }, [deadline])

  const actions = plan.actions.filter(allowed)
  const usesResources = actions.some(a => a.spends_currency || a.uses_resources || ['sss_delegate', 'event_farm', 'recruit'].includes(a.step))
  const ready = (!(batch || rotation) || consent) && (!usesResources || spend)
  const boundAccount = (a: AutopilotAction) => config.accounts.find(account =>
    account.id === a.account_id && account.enabled && !account.archived && account.autopilot.enabled &&
    !!a.expected_uid && a.expected_uid === account.autopilot.expected_uid &&
    !!a.endpoint && a.endpoint === account.emulator.adb_endpoint,
  )
  const invalidReward = (a: AutopilotAction) => {
    if (!a.step.startsWith('claim_')) return false
    const p = boundAccount(a)?.autopilot
    if (!p || a.spends_currency || a.uses_resources ||
        !rewards.some(r => a.step === 'claim_' + r.id && p.reward_claims.includes(r.id))) return true
    if (a.step !== 'claim_event') return false
    const event = a.reward_event
    return !event || event.name !== p.reward_event.name || event.starts_at !== p.reward_event.starts_at ||
      event.ends_at !== p.reward_event.ends_at || (timed && !a.reward_slots?.length)
  }
  const invalid = !plan.plan_id || actions.length !== plan.executable_actions || actions.some(invalidReward) ||
    (resume && (!rotation.checkpoint || !rotation.resume_tasks || rotation.checkpoint.budget < 1)) ||
    (rotation && (!!batch || !!plan.daily_account_id || !!plan.reward_account_id || plan.actions.some(a =>
      !rotation.queue.some(member => member.id === a.account_id) ||
      !(dailySteps.some(d => d.id === a.step) || a.step.startsWith('claim_') ||
        (a.step === 'cert_redeem' && a.cert_months?.length && a.spends_currency &&
          config.accounts.some(acc => acc.id === a.account_id && acc.autopilot.rotate && hasCertRotation(acc.autopilot))) ||
        (['event_clear', 'event_farm', 'activity_shop_redeem'].includes(a.step) && a.event_window &&
          config.accounts.some(acc => acc.id === a.account_id && acc.autopilot.rotate && hasEventRotation(acc.autopilot))))))) ||
    plan.read_only_mode !== config.safety.read_only_mode ||
    plan.allow_spend_currency !== config.safety.allow_spend_currency ||
    plan.max_actions_per_run !== config.safety.max_actions_per_run ||
    (plan.daily_account_id != null && (!!batch || plan.reward_account_id != null || plan.actions.some(a =>
      a.account_id !== plan.daily_account_id || !(dailySteps.some(d => d.id === a.step) || a.step.startsWith('claim_'))))) ||
    (plan.reward_account_id != null && (!!batch || plan.actions.some(a =>
      a.account_id !== plan.reward_account_id || !a.step.startsWith('claim_')))) ||
    actions.some(a => !boundAccount(a) || (a.spends_currency && !config.safety.allow_spend_currency))
  const reason = blocked ||
    (expired ? '演练已过期，请重新生成计划。' : null) ||
    (timed && !rotation.slots.length ? '请先设置轮换时点。' : null) ||
    (rotation && plan.actions.some(a => a.blocked_reason && a.blocked_code !== 'already_claimed') ? '请先处理轮换中被拦截的任务。' : null) ||
    (invalid ? '账号、设备或授权已变化，请刷新设置并重新演练。' : null) ||
    (!actions.length ? '当前没有可执行项，请检查账号与策略设置。' : null)

  useEffect(() => {
    if (reason) {
      setConfirming(false)
      setSpend(false)
      setConsent(false)
    }
  }, [reason])

  const costs = (action: AutopilotAction) => {
    const policy = boundAccount(action)?.autopilot
    if (!policy) return ''
    if (action.step === 'recruit') return '聘用和新开各占一次额度。新开会使用招聘许可，可能不选标签。'
    if (action.step === 'base_collect') return policy.daily.deliver_orders ? '制造站收货、龙门商法交付各占一次额度。交付会消耗赤金。' : '仅收取制造站产物，不交付订单。'
    if (action.step === 'base_shift') return '每间换班占用一次额度，将改变实际在岗和宿舍名单。'
    if (action.step === 'base_drone') return '核对产物和确认用量，实际扣减必须相符。'
    if (action.step === 'base_clue') return '收取和放入线索，集齐后开启交流。不会自动赠送。'
    if (action.step === 'visit_friends') return '每访一人占一次额度，看到上限提示即停止。'
    if (action.step === 'collect_credit') return '以收取按钮失效和余额增加为准。'
    if (action.step === 'annihilation') return '先核对合成玉进度，逐次委托。不会改用普通代理。'
    if (action.step === 'expiring_medicine') return '仅使用核实过有效期的单瓶预选药剂，绝不使用源石。'
    if (action.step === 'depot_scan') return '只进入仓库识别目标材料，不消耗理智。'
    if (action.step === 'material_craft') return '按培养计划逐件加工，消耗原料和龙门币。每件占一次提交额度，结果不明时停止。'
    if (action.step === 'operator_training') return '下列为授权顺序，执行受每日步数和龙门币额度限制。逐步消耗作战记录、龙门币或材料，专精启动后等待后续轮换结训。'
    if (action.step === 'module_training') {
      if (action.summary === '恢复阿米娅原职业') return '只核对并恢复原职业。若玩家已改为其他职业，将停止恢复。'
      const p = policy.daily
      const missions = p.module_actions.includes('mission')
      const roles = p.module_unlock_roles.map(r => r === 'WARRIOR' ? '近卫' : '医疗')
      const prts = missions && p.module_routes.some(r => r.mode !== 'proxy')
      const push = p.module_push && (roles.length > 0 || prts)
      return [
        missions && '请核对关卡和分区、主备作业、编队栏位及代理覆盖权限。',
        prts && p.module_low_cost && '低配匹配优先选用 ' + p.module_low_rarity + ' 星及以下干员。',
        prts && p.module_substitute !== 'off' && '每场最多替换 ' + p.module_substitute_limit + ' 人，请核对技能和部署顺序。',
        prts && p.module_support && '每天最多借助战 ' + p.module_support_limit + ' 场，助战可能不可用，借用后无法保存代理。',
        prts && p.module_generate && '未指定编号且无可用作业时允许本地生成，每天最多 ' + p.module_generate_limit + ' 场。生成作业未经通关验证，尝试会消耗理智。',
        prts && p.module_wave_analysis && '路线和波次依据公开关卡资料推算，实际出敌进度可能不同。',
        prts && p.module_complex && '复杂作业最多规划 ' + p.module_lane_limit + ' 条防线、' + p.module_wave_limit + ' 波敌人，'
          + (p.module_allow_air ? '允许空中路线' : '仅地面路线') + '。首轮' + MODULE_DEPLOY[p.module_deploy] + '，技能'
          + MODULE_SKILL_TIMING[p.module_skill_timing] + (p.module_skill_timing === 'burst' ? '，提前 ' + p.module_skill_lead + ' 次击杀' : '') + '。',
        prts && p.module_special && '允许按特殊机制生成作业。受限干员、预设单位和关卡装置需在演练中核对。',
        prts && p.module_live && liveBattleNotice(p),
        prts && p.module_optimize && '确认本地复杂作业战败后，每天最多按同关优化方案重试 ' + p.module_optimize_limit
          + ' 次。每次计入模组、PRTS 和生成作业场次。',
        missions && action.spends_currency && p.module_unlock_kinds.length > 0 && '章节解锁每章使用 1 个事相结晶。',
        push && '前置作战计入模组总场次，使用 PRTS 时另计 PRTS 场次。前置关不覆盖已有代理。',
        push && p.module_push_story && '允许跳过前置剧情。',
        push && p.module_tutorial && '教学引导每关最多 ' + p.module_tutorial_steps + ' 步。',
        push && p.module_fixed && '固定编队关使用预设队伍。',
        push && p.module_cross_chapter && '每日跨章最多 ' + p.module_cross_limit + ' 次，含剧情。',
        roles.length > 0 && '允许按模组目标推进阿米娅' + roles.join('、') + '解锁关，可能消耗理智并改写第 ' + p.module_prts_slot + ' 编队。',
        p.module_switch_form && (p.module_restore_form ? '阿米娅切换后将在本轮正常结束前恢复原职业。' : '阿米娅切换后将保留目标职业。'),
        p.module_actions.some(k => k !== 'mission') && '模组解锁或升级会消耗龙门币和材料。',
        '结果不明时暂停核实。',
      ].filter(Boolean).join('')
    }
    if (action.step === 'material_farm' && action.materials) return '仅在演练列出的候选关中选关，每场使用理智并占一次提交额度。每场后重查库存，缺少读数即停。'
    if (action.step === 'material_farm' || action.step === 'sanity_clear') return '每场单独消耗理智并占一次提交额度。只刷指定关卡，不自动补理智。'
    if (action.step === 'credit_shop') return '每笔仅购买一个货位，支付前核对名称、信用余额和实付价。'
    if (action.step.startsWith('claim_')) return '仅核对可领奖励，提交一次占用一次额度，不消费货币。'
    if (action.step === 'sss_delegate') return '最多消耗 ' + 2 * (batch?.delegations ?? 1) + ' 张常态事务代理卡'
    if (action.step === 'event_farm') return rotation
      ? '仅代理本号本期已核实三星的普通关卡。按场次执行，与推图共用活动作战上限。'
      : '只用已解锁的代理指挥，按预设理智成本估算，库存更新后才能再次补货。'
    if (action.step === 'event_clear') {
      return action.method === 'copilot' || policy.copilot_dir
        ? '消耗理智，MAA 作业会自动编队，可能更改游戏内当前编队'
        : '消耗理智，仅使用已解锁的代理指挥'
    }
    if (action.step === 'activity_shop_redeem') return rotation
      ? '本游戏日最多再用 ' + action.event_budget + ' 活动币。核实全店售罄后' +
        (policy.post_shop_clear_action === 'restore_normal' ? '下轮恢复常规刷图。' : '继续活动作战至关卡关闭。')
      : '本批最多消耗 ' + policy.max_event_spend + ' 活动代币'
    if (action.cert_months) return '按上列游戏月分别核算，支付前核对当前余额与保底，黄票只在能完成剩余全部档位时开始。'
    if (action.step === 'cert_redeem') return [
      policy.green_cert_mode !== 'off' && '绿票最多消耗 ' + policy.max_green_spend + '，至少保留 ' + policy.green_cert_reserve,
      policy.yellow_cert_mode !== 'off' && '黄票最多消耗 258，至少保留 ' + policy.yellow_cert_reserve,
    ].filter(Boolean).join(' · ')
    return ''
  }

  return (
    <section className="card">
      <div className="card-head">
        <div>
          <h2>{resume ? '断点续跑演练' : rotation ? timed ? '定时轮换演练' : '即时轮换演练' : batch ? '连续演练' : plan.daily_account_id ? '单号日常演练' : plan.reward_account_id ? '单号领奖演练' : '本轮演练'} · {actions.length} / {plan.total_actions} 项可执行</h2>
          {rotation && <>
            <p>{rotation.queue.map(a => a.name + (a.auto_login ? a.launch_instance ? '（实例 ' + a.instance + ' 自动登录）' : '（自动登录）' : '（首页）')).join(' → ')}</p>
            <p className="muted-small">仅处理已勾选的日常、凭证兑换、限时活动和领奖。每号连接、读取及异常恢复合计最多重试 {rotation.retry_limit} 次，首次等待 {rotation.retry_delay_seconds} 秒，按次数递增。</p>
            <p className="muted-small">卡死检测 {rotation.stall_seconds} 秒 · 断线重连{rotation.reconnect ? '开启' : '关闭'}
              {' · '}闪退重启{rotation.restart_crashed ? '仅限自动登录账号，每号最多一次' : '关闭'} · 断点保存{rotation.resume_tasks ? '开启' : '关闭'}。恢复时重新核对首页 UID，待核实操作不重放。</p>
            {rotation.checkpoint && <p className="note-line">从 {formatTime(rotation.checkpoint.updated)} 的断点继续一次，已按当前回执排除完成项，不恢复原定时授权。</p>}
            {timed && <p className="note-line">北京时间 {rotation.times.join(' / ')} · {rotation.days} 天共 {rotation.slots.length} 次 · 首次 {rotation.slots[0]?.slice(0, 16).replace('T', ' ')} · 最后 {rotation.slots.at(-1)?.slice(0, 16).replace('T', ' ')}。下方显示完整额度，到点按当时回执扣除已用部分。</p>}
          </>}
          {plan.daily_account_id && <p>仅限 {plan.daily_account_id} 勾选的日常作战、仓库、加工站、干员与模组养成、用药、公招、基建、好友、信用与领奖项目。</p>}
          {plan.reward_account_id && <p>仅限 {plan.reward_account_id} 的勾选奖励，不含作战、兑换或其他账号。</p>}
          {batch && <p>{strategies[batch.strategy]} · 最多 {batch.rounds} 轮 · 间隔 {batch.interval_seconds} 秒 · 最长 {batch.duration_minutes} 分钟</p>}
          <p className="muted-small">
            演练有效至 {formatTime(plan.expires_at)} · 全部账号合计最多提交 {rotation?.checkpoint?.budget ?? plan.max_actions_per_run} 次
          </p>
        </div>
        <span className="tag">演练未操作游戏</span>
      </div>
      <div className="job-list">
        {plan.actions.map(action => (
          <div className="plan-row" key={action.account_id + ':' + action.step}>
            <div>
              <strong>{action.account_name} · {action.summary}</strong>
              <p className="muted-small">UID {action.expected_uid || '未绑定'} · 设备 {action.endpoint || '未绑定'}</p>
              {!!action.targets?.length && (['operator_training', 'module_training'].includes(action.step)
                ? <div className="operator-review">
                    {action.targets.slice(0, 3).map(t => <p className="muted-small" key={t}>{t}</p>)}
                    {action.targets.length > 3 && <ol>{action.targets.slice(3).map((t,i) => <TrainingTarget key={i} text={t} />)}</ol>}
                  </div>
                : <p className="note-line">目标 {describeTargets(action)}</p>)}
              {action.materials && <MaterialGaps report={action.materials} />}
              {action.cert_months?.map(m => <p className="muted-small" key={m.period}>
                <strong>{m.period} 游戏月</strong> · 北京时间 {m.resets_at.slice(0, 16).replace('T', ' ')} 重置
                <br />绿票已用 {m.green_spent}，最多再用 {m.green_left}，保留 {m.green_reserve}
                {' · '}黄票 {m.yellow_tiers}/5 档，已换 {m.yellow_pulls} 抽
                {m.yellow_manual ? '，含人工确认，本月暂停补档' : m.yellow_left
                  ? '，需再用 ' + m.yellow_left + '，含保底需余额 ≥ ' + (m.yellow_left + m.yellow_reserve)
                  : '，本月无待兑档位'}
              </p>)}
              {action.reward_event && <p className="muted-small">领奖期（北京时间）{action.reward_event.starts_at.replace('T', ' ')}
                {' 至 '}{action.reward_event.ends_at.replace('T', ' ')}
                {action.reward_slots && ' · 可检查 ' + action.reward_slots.length + ' 个时点'}
              </p>}
              {action.event_scope && <p className="muted-small">本期活动至 {formatTime(action.event_scope.end)}</p>}
              {action.event_window && <p className="muted-small">{action.event_window.name} · 北京时间
                {' '}{action.event_window.start.slice(0, 16).replace('T', ' ')} 开始
                {' · '}{action.event_window.end.slice(0, 16).replace('T', ' ')} 关卡关闭
                {' · '}{action.event_window.shop_end.slice(0, 16).replace('T', ' ')} 关店
                {action.sold_out && ' · 已核实全店售罄'}
                {action.event_slots && ' · 计划时点 ' + action.event_slots.length + ' 次'}
                {!!action.restore_slots?.length && ' · 另有 ' + action.restore_slots.length + ' 次仅在提前售罄后恢复'}
              </p>}
              {action.inventory && <div className="muted-small">
                仓库 {formatTime(action.inventory.at)} · 每种目标 {action.inventory.goal} 件
                {Object.entries(action.inventory.items).map(([stage, item]) =>
                  <p key={stage}>{stage} · {item.name} 库存 {item.stock} · 每次约 {item.cost} 理智</p>)}
              </div>}
              {allowed(action)
                ? <p className="note-line text-warn">{costs(action)}</p>
                : <p className="note-line text-warn">{action.blocked_reason || '未满足执行条件'}</p>}
            </div>
            <span className={allowed(action) ? 'tag tag-running' : 'tag'}>
              {allowed(action) ? '条件满足' : action.blocked_code === 'already_claimed' ? action.event_window || action.reward_event ? '本轮跳过' : '已完成或达限' : '已拦截'}
            </span>
          </div>
        ))}
      </div>
      {__LOCAL_EDITION__ ? <p className="note-line">本地版仅展示演练结果，不执行计划。</p> : reason ? (
        <p className="note-line text-warn">{reason}</p>
      ) : confirming ? (
        <div className="execution-confirm">
          <strong>{timed ? '确认后将在上述时点实际操作游戏' : '即将实际操作游戏'}</strong>
          <p>请核对上方每个账号、UID、设备与目标。未授权自动登录的游戏须停留在首页，请勿同时操作设备或启动其他助手。</p>
          {rotation && <label className="check-row">
            <input type="checkbox" checked={consent} onChange={e => setConsent(e.target.checked)} />
            同意按上述顺序、启动权限和恢复策略{timed ? '在全部所列时点执行日常，无需逐次确认。' : resume ? '仅续跑剩余任务一次。' : '立即轮换一次。'}
          </label>}
          {batch && <label className="check-row">
            <input type="checkbox" checked={consent} onChange={e => setConsent(e.target.checked)} />
            同意在上述轮数、时限和总额度内按本地策略自动选择并执行下一项，无需逐轮确认。
          </label>}
          {usesResources && (
            <label className="check-row">
              <input type="checkbox" checked={spend} onChange={e => setSpend(e.target.checked)} />
              我已核对各项消耗，同意仅按上述范围使用理智、理智药、委托卡、代币、凭证、代理卡、招聘许可、信用、龙门币、作战记录、养成材料、事相结晶、模组数据块、数据增补条与增补仪、赤金、无人机或线索。
            </label>
          )}
          <div className="actions">
            <button className="btn btn-danger" disabled={!ready}
              onClick={() => {
                if (deadline > Date.now() && ready) onRun(plan.plan_id, usesResources)
              }}>
              {timed ? '确认启用定时轮换' : resume ? '确认续跑剩余任务' : rotation ? '确认立即轮换' : batch ? '确认启动连续托管' : '确认执行本轮 ' + actions.length + ' 项'}
            </button>
            <button className="btn" onClick={() => { setConfirming(false); setSpend(false); setConsent(false) }}>取消</button>
          </div>
        </div>
      ) : (
        <div className="toolbar" style={{ marginTop: 14 }}>
          <button className="btn btn-primary" onClick={() => setConfirming(true)}>核对并执行…</button>
          <span className="muted-small">{batch?.strategy === 'inspect'
            ? '只查看已确认的页面，需实际操作设备导航。'
            : plan.reward_account_id ? '只提交本号已勾选的领奖项，不消费游戏货币。'
            : '只提交演练中可执行的目标。确认后可能消耗游戏资源。'}</span>
        </div>
      )}
    </section>
  )
}

interface PendingProps {
  record: PendingAction
  disabled: boolean
  onResolve: (id: string, applied: boolean) => void
}

export function PendingReview({ record, disabled, onResolve }: PendingProps) {
  const [applied, setApplied] = useState<boolean | null>(null)
  return (
    <div className="panel">
      <strong>{record.account_id} · {stepLabel(record.step)} · {record.target}</strong>
      <p className="muted-small">提交时的区服与 UID {record.owner} · {formatTime(record.created_at)}</p>
      <details>
        <summary>查看提交时记录</summary>
        <pre>{JSON.stringify(record.facts, null, 2)}</pre>
      </details>
      {applied === null ? (
        <div className="actions">
          <button className="btn" disabled={disabled} onClick={() => setApplied(true)}>游戏中已生效</button>
          <button className="btn" disabled={disabled} onClick={() => setApplied(false)}>游戏中未生效</button>
        </div>
      ) : (
        <div className="execution-confirm">
          <p>{applied
            ? '已核实游戏内的结果。将按已生效记录，解除本项锁定。'
            : '确认本项完全未生效。解除锁定后，后续托管可能再次执行该操作。'}</p>
          <div className="actions">
            <button className="btn btn-danger" disabled={disabled}
              onClick={() => onResolve(record.id, applied)}>
              确认记录为{applied ? '已生效' : '未生效'}
            </button>
            <button className="btn" disabled={disabled} onClick={() => setApplied(null)}>返回</button>
          </div>
        </div>
      )}
    </div>
  )
}
