import { useEffect, useRef, useState } from 'react'
import type {
  AccountConfigItem, AccountOperationsState, AppConfigPayload,
  HealthResponse, OperationsOverviewResponse,
} from '../types'

export async function saveOperations(accountId: string, draft: AccountOperationsState, policy: AccountConfigItem['autopilot'] | null) {
  const id = encodeURIComponent(accountId)
  const put = (path: string, body: unknown) => fetch(path, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  // A stale period or evidence conflict must stop before modifying authorizations.
  const result = await put('/api/operations/' + id, draft)
  if (!result.ok) {
    const body = await result.json()
    return typeof body.detail === 'string' ? body.detail : '运营记录保存失败，请检查输入，托管策略未修改。'
  }
  if (policy && !(await put('/api/accounts/' + id + '/autopilot-policy', policy)).ok) {
    return '运营记录已保存，托管策略未更新。请刷新并核对权限及输入。'
  }
  return null
}

// Both planning tabs follow the refreshed dashboard. Keep edits separate from server observations.
export function useOperations(health: HealthResponse, accountId: string) {
  const [opsData, setOpsData] = useState<OperationsOverviewResponse | null>(null)
  const [policy, setPolicy] = useState<AccountConfigItem['autopilot'] | null>(null)
  const [editedOps, setOpsDraft] = useState<AccountOperationsState | null>(null)
  const [editedPolicy, setEditedPolicy] = useState<AccountConfigItem['autopilot'] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const pending = useRef<AbortController | null>(null)
  const baseline = useRef<string | null>(null)

  function setPolicyDraft(next: AccountConfigItem['autopilot']) {
    baseline.current ??= JSON.stringify(policy)
    setEditedPolicy(next)
  }

  async function load(afterSave = false) {
    pending.current?.abort()
    const controller = new AbortController()
    pending.current = controller
    const { signal } = controller
    try {
      const [operations, config] = await Promise.all([
        fetch('/api/operations', { signal }), fetch('/api/config', { signal }),
      ])
      if (!operations.ok || !config.ok) throw new Error()
      const data: OperationsOverviewResponse = await operations.json()
      const settings: { config: AppConfigPayload } = await config.json()
      if (signal.aborted) return
      const primary = data.accounts.find(row => row.account_id === accountId)
      const account = settings.config.accounts.find(
        a => a.enabled && !a.archived && a.id === primary?.account_id,
      )
      if (!primary || (data.mode !== 'demo' && !account)) throw new Error()
      setOpsData(data)
      setPolicy(data.mode === 'demo' ? null : account?.autopilot ?? null)
      if (afterSave) {
        setOpsDraft(null)
        setEditedPolicy(null)
        baseline.current = null
      }
      setError(null)
    } catch {
      if (!signal.aborted) setError('未能刷新运营数据，请检查后台连接后重试。')
    }
  }

  useEffect(() => {
    void load()
    return () => pending.current?.abort()
  }, [health, accountId])

  const current = opsData?.accounts.find(row => row.account_id === accountId)
  // Refresh the saved observations at rollover. A dirty draft keeps its old
  // period identifiers so the server can reject stale submissions.
  useEffect(() => {
    if (!current || opsData?.mode === 'demo') return
    const week = current.state.weekly
    const day = 86400000
    const nextGameDay = (Math.floor((Date.now() + 14400000) / day) + 1) * day - 14400000
    const next = [week.week_until, week.sss_until, current.computed.materials?.end]
      .reduce((target, at) => at && Date.parse(at) > Date.now() ? Math.min(target, Date.parse(at)) : target, nextGameDay)
    const timer = window.setTimeout(() => { void load() }, Math.max(next - Date.now() + 1000, 1000))
    return () => window.clearTimeout(timer)
  }, [current, accountId])
  const crossedReset = editedOps && current && (
    editedOps.weekly.week_until !== current.state.weekly.week_until ||
    editedOps.weekly.sss_until !== current.state.weekly.sss_until ||
    editedOps.certs.period !== current.state.certs.period
  )
  const stale = editedPolicy && baseline.current !== JSON.stringify(policy)
  return {
    opsData, current,
    error: crossedReset ? '运营周期已重置。请重新打开此页再编辑。'
      : stale ? '账号授权或策略已改变。请重新打开此页再编辑，避免覆盖新设置。' : error,
    opsDraft: editedOps ?? current?.state, setOpsDraft,
    policyDraft: editedPolicy ?? policy, setPolicyDraft,
    reload: () => load(true),
  }
}
