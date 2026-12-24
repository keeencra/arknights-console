import { useCallback, useEffect, useRef, useState } from 'react'
import type { AutopilotStatus, HealthResponse } from '../types'

const stepLabels: Record<string, string> = {
  event_scan: '活动进度识别', event_farm: '代理补货', sss_scan: '保全进度识别',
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
  useEffect(() => {
    if (!health || (!viewing && !running && !unavailable)) return
    const timer = window.setInterval(() => {
      if (!active.current) void refresh()
    }, running ? 1500 : 5000)
    return () => window.clearInterval(timer)
  }, [health, viewing, running, unavailable, refresh])

  return { status, running, unavailable, refresh }
}
