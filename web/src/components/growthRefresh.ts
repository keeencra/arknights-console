import { useCallback, useEffect, useRef, useState } from 'react'

const beijing = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})

export function beijingMinute(value: string | null) {
  if (!value) return '待核实'
  const date = new Date(/(?:Z|[+-]\d\d:?\d\d)$/i.test(value) ? value : value + '+08:00')
  return Number.isFinite(date.getTime()) ? beijing.format(date) : '待核实'
}

export const isOfficialArticle = (url: string) => /^https:\/\/ak\.hypergryph\.com\/news\/[0-9]+$/.test(url)

export function useGrowthRefresh<T>(path: 'openings' | 'activities' | 'penguin', enabled: boolean, validate: (data: T) => boolean) {
  const request = useRef<AbortController | null>(null)
  const [busy, setBusy] = useState<'GET' | 'POST' | null>(null)
  const [result, setResult] = useState<T>()
  const [error, setError] = useState(false)
  const load = useCallback(async (method: 'GET' | 'POST') => {
    if (request.current) return
    const controller = new AbortController()
    request.current = controller
    setBusy(method)
    setError(false)
    const timer = window.setTimeout(() => controller.abort(), 45000)
    try {
      const url = '/api/growth/' + path + (method === 'POST' ? '/refresh' : '')
      const response = await fetch(url, { method, cache: 'no-store', signal: controller.signal })
      const data = await response.json()
      if (!response.ok || !validate(data)) throw new Error()
      if (request.current === controller) setResult(data)
    } catch {
      if (request.current === controller) setError(true)
    } finally {
      window.clearTimeout(timer)
      if (request.current === controller) {
        request.current = null
        setBusy(null)
      }
    }
  }, [path, validate])
  useEffect(() => () => {
    request.current?.abort()
    request.current = null
  }, [])
  useEffect(() => {
    if (enabled) void load('GET')
  }, [enabled, load])
  return { result, error, busy, refresh: () => void load('POST') }
}
