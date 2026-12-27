import { useCallback, useEffect, useRef, useState } from 'react'
import type { AccountConfigItem, AutopilotStatus, HealthResponse } from '../types'

export const hasCertRotation = (p: AccountConfigItem['autopilot']) =>
  p.cert_rotation && p.allow_cert_redeem && (p.green_cert_mode !== 'off' || p.yellow_cert_mode === 'pulls_258')

export const combatSteps = [
  { id: 'annihilation', name: '每周剿灭' },
  { id: 'expiring_medicine', name: '使用临期理智药' },
  { id: 'depot_scan', name: '单独识别仓库' },
  { id: 'material_farm', name: '刷材料' },
  { id: 'material_craft', name: '培养材料自动合成' },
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

export const rewards = [
  { id: 'signin', name: '每日签到', hint: '仅限游戏内当日免费签到' },
  { id: 'mail', name: '邮件附件', hint: '收取全部附件，保留邮件' },
  { id: 'daily', name: '日常任务', hint: '收集当前可领的每日奖励' },
  { id: 'weekly', name: '周常任务', hint: '每日检查本周新增奖励' },
  { id: 'event', name: '活动任务', hint: '仅领指定活动已完成的任务' },
] as const

const stepLabels: Record<string, string> = {
  startup: '核对设备与登录状态',
  ...Object.fromEntries(dailySteps.map(r => [r.id, r.name])),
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
