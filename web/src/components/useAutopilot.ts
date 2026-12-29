import { useCallback, useEffect, useRef, useState } from 'react'
import type { AccountConfigItem, AutopilotStatus, DailyPolicy, HealthResponse } from '../types'

export const hasCertRotation = (p: AccountConfigItem['autopilot']) =>
  p.cert_rotation && p.allow_cert_redeem && (p.green_cert_mode !== 'off' || p.yellow_cert_mode === 'pulls_258')

export const combatSteps = [
  { id: 'annihilation', name: '每周剿灭' },
  { id: 'expiring_medicine', name: '使用临期理智药' },
  { id: 'depot_scan', name: '单独识别仓库' },
  { id: 'material_farm', name: '刷材料' },
  { id: 'material_craft', name: '培养材料自动合成' },
  { id: 'growth_special', name: '双芯片生产与专项兑换' },
  { id: 'operator_training', name: '按目标培养干员' },
  { id: 'module_training', name: '按目标培养模组' },
  { id: 'sanity_clear', name: '自动清理智' },
] as const

export const dailySteps = [
  { id: 'recruit', name: '自动公招' },
  { id: 'base_collect', name: '基建收菜' },
  { id: 'base_shift', name: '基建自动换班' },
  { id: 'base_drone', name: '无人机加速' },
  { id: 'base_clue', name: '线索交流' },
  { id: 'visit_friends', name: '好友访问' },
  { id: 'collect_credit', name: '信用收取' },
  { id: 'credit_shop', name: '信用商店购买' },
  ...combatSteps,
] as const

export function materialFarmName(policy: DailyPolicy, fixed = '刷材料', demand = '按需刷材料') {
  switch (policy.material_mode) {
    case 'growth': return policy.growth_resources ? '按总预算刷材料与资源' : '按培养总预算刷取'
    case 'modules': return '按模组目标刷取'
    case 'training': return '按培养目标刷取'
    case 'demand': return demand
    default: return fixed
  }
}

export function dailyStepName(step: typeof dailySteps[number], policy: DailyPolicy) {
  if (step.id === 'material_farm') return materialFarmName(policy)
  if (step.id === 'sanity_clear' && policy.growth_sanity) return '按培养总预算清理智'
  if (step.id === 'expiring_medicine' && policy.growth_sanity) return '培养缺理智时用药'
  if (policy.material_mode === 'growth') {
    if (step.id === 'base_shift' && policy.growth_workshop) return policy.growth_staff ? '培养与加工站排班' : '加工站与宿舍换班'
    if (step.id === 'base_collect' && policy.growth_multi) return policy.deliver_orders ? '多站排产、收货与交付' : '多站排产与收货'
    if (step.id === 'base_drone' && policy.growth_multi) return '按缺口跨站分配无人机'
    if (step.id === 'base_collect' && policy.growth_income) return policy.deliver_orders ? '按培养缺口收货与交付' : '按培养缺口收货'
    if (step.id === 'base_drone' && policy.growth_income) return '按培养缺口加速' + policy.drone_product
    if (step.id === 'depot_scan') return '按培养总预算核对仓库'
    if (step.id === 'material_craft') return policy.growth_workshop ? '按培养缺口安排加工' : '按培养总预算合成'
    if (step.id === 'growth_special') return [
      policy.growth_factory && '双芯片生产',
      !!policy.growth_red_items?.length && (policy.growth_red_runs ? '红票刷取与兑换' : '红票按需兑换'),
      !!policy.growth_event_items?.length && (policy.growth_event_runs ? '活动币刷取与兑换' : '活动币按需兑换'),
      policy.growth_activity && (policy.growth_event_limit ? '活动掉落与自动兑换' : '自动跟随活动掉落'),
    ].filter(Boolean).join('、') || step.name
    if (policy.growth_auto_train && step.id === 'operator_training') return '按总预算培养干员'
    if (policy.growth_auto_train && step.id === 'module_training') return '按总预算培养模组'
  }
  return step.name
}

export const rewards = [
  { id: 'signin', name: '每日签到', hint: '仅限游戏内当日免费签到' },
  { id: 'mail', name: '邮件附件', hint: '收取全部附件，保留邮件' },
  { id: 'daily', name: '日常任务', hint: '收集当前可领的每日奖励' },
  { id: 'weekly', name: '周常任务', hint: '每日检查本周新增奖励' },
  { id: 'event', name: '活动任务', hint: '仅领指定活动已完成的任务' },
] as const

const stepLabels: Record<string, string> = {
  startup: '核对设备与登录状态',
  growth_auto_train: '按总预算优先级培养',
  growth_sanity: '按培养总预算分配理智',
  ...Object.fromEntries(dailySteps.map(r => [r.id, r.name])),
  expiring_medicine: '使用理智药',
  ...Object.fromEntries(rewards.map(r => ['claim_' + r.id, r.name + '领取'])),
  claim_signin: '游戏内自动签到',
  event_scan: '活动进度识别', event_farm: '活动刷材料', sss_scan: '保全进度识别',
  event_clear: '活动推图', activity_shop_redeem: '活动商店兑换',
  cert_redeem: '凭证兑换', sss_delegate: '保全派驻',
}

export function stepLabel(step: string | null) {
  return step ? stepLabels[step] ?? step : '正在核对设备与账号'
}

// Poll only for observations. Never retry a run or a manual resolution.
export function useAutopilot(health: HealthResponse | null, viewing: boolean) {
  const [status, setStatus] = useState<AutopilotStatus | null>(null)
  const [unavailable, setUnavailable] = useState(false)
  const active = useRef<AbortController | null>(null)
  const refresh = useCallback(async () => {
    active.current?.abort()
    const controller = new AbortController()
    active.current = controller
    const timeout = window.setTimeout(() => controller.abort(), 10000)
    try {
      const response = await fetch('/api/autopilot/status', {
        signal: controller.signal, cache: 'no-store',
      })
      if (!response.ok) throw new Error()
      const next: AutopilotStatus = await response.json()
      if (!next.state || !Array.isArray(next.pending) || !Array.isArray(next.results)) throw new Error()
      if (controller === active.current) {
        setStatus(next)
        setUnavailable(false)
      }
    } catch {
      if (controller === active.current) setUnavailable(true)
    } finally {
      window.clearTimeout(timeout)
      if (controller === active.current) active.current = null
    }
  }, [])

  useEffect(() => {
    if (health) void refresh()
    return () => {
      active.current?.abort()
      active.current = null
    }
  }, [health, viewing, refresh])

  const running = status?.state === 'running'
  const armed = status?.rotation_timer?.armed
  useEffect(() => {
    if (!health || (!viewing && !running && !unavailable && !armed && (__LOCAL_EDITION__ || health.demo_mode))) return
    const timer = window.setInterval(() => {
      if (!active.current) void refresh()
    }, running ? 1500 : viewing || armed || unavailable ? 5000 : 15000)
    return () => window.clearInterval(timer)
  }, [health, viewing, running, unavailable, armed, refresh])

  return { status, running, unavailable, refresh }
}
