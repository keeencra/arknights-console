import { useState } from 'react'
import type { HealthResponse, ScheduledTasks, ScheduleTime, SchedulerResult } from '../types'

type Operation = 'sync' | 'clear'

interface Props {
  health: HealthResponse
  tasks: ScheduledTasks
  times: ScheduleTime[]
  onChanged: () => void
}

function unavailable(tasks: ScheduledTasks) {
  if (!tasks.ok) return tasks.error || '无法读取任务，请检查权限后刷新。'
  if (!tasks.sandbox && !tasks.enabled) return 'Windows 任务管理已停用。请在设置向导中选择任务目标。'
  if (!tasks.supported) return '当前系统不支持 Windows 任务计划程序。可改用本地沙盒。'
  return null
}

function Target({ tasks }: { tasks: ScheduledTasks }) {
  return (
    <div className="head-tags">
      <span className={`tag ${tasks.sandbox ? 'tag-running' : 'text-warn'}`}>
        {tasks.sandbox ? '本地沙盒' : 'Windows 任务计划程序'}
      </span>
      <span className="muted-small">任务前缀 {tasks.prefix}</span>
    </div>
  )
}

export function ScheduleOverview({ tasks, demo }: { tasks: ScheduledTasks; demo: boolean }) {
  const message = demo ? '演示模式不读取已保存的任务。' : unavailable(tasks)
  return (
    <section className="card">
      <div className="card-head">
        <h2>定时采集</h2>
        <Target tasks={tasks} />
      </div>
      {message ? (
        <p className="muted-small">{message}</p>
      ) : tasks.items.length === 0 ? (
        <p className="muted-small">当前前缀下没有采集任务。</p>
      ) : (
        <div className="job-list">
          {tasks.items.map((t) => (
            <div className="plan-row" key={t.name}>
              <div>
                <strong>{t.name}</strong>
                <div className="muted-small">
                  每日 {t.schedule}
                  {tasks.sandbox
                    ? ' · 仅模拟，不会实际运行'
                    : ` · 上次运行 ${t.last_run ?? '-'} · 下次运行 ${t.next_run ?? '-'}`}
                </div>
              </div>
              <div className="head-tags">
                <span className="tag">{t.state}</span>
                {!tasks.sandbox && (
                  <span className={`tag ${t.last_result === '成功' ? 'tag-success' : ''}`}>{t.last_result}</span>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  )
}

export function SchedulerPanel({ tasks, health, times, onChanged }: Props) {
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [plan, setPlan] = useState<{
    operation: Operation
    result: SchedulerResult
    source: ScheduledTasks
    times: ScheduleTime[]
  } | null>(null)

  // Re-importing the same times or refreshing settings still invalidates the preview.
  const preview = plan?.source === tasks && plan.times === times ? plan : null
  const target = tasks.sandbox ? '沙盒' : 'Windows'
  const demo = health.demo_mode || health.account_count === 0
  const blocked = demo && !tasks.sandbox ? '演示模式不读取 Windows 任务。' : unavailable(tasks)
  const previewOnly = demo || health.emergency_stop || (!tasks.sandbox && health.read_only_mode)
  const canApply = !blocked && !previewOnly && !!preview?.result.preview_id &&
    (preview.result.tasks.length > 0 || preview.result.removed.length > 0)

  const request = async (operation: Operation, confirm = false) => {
    if (busy || blocked || (confirm && (!canApply || preview?.operation !== operation))) return
    setBusy(true)
    setPlan(null)
    setMessage(null)
    setError(null)
    try {
      const response = await fetch(`/api/scheduler/${operation}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          prefix: tasks.prefix,
          times: operation === 'sync' ? times : undefined,
          dry_run: !confirm,
          preview_id: confirm ? preview?.result.preview_id : undefined,
        }),
      })
      const result: SchedulerResult & { detail?: string } = await response.json()
      if (result.mode === 'unsupported') throw new Error('当前系统不支持 Windows 定时任务。')
      if (!response.ok || !result.ok) {
        const detail = typeof result.detail === 'string' ? result.detail : result.error
        throw new Error(detail || (response.status === 409 ? '预览已失效，请重新预览。' : '请求失败，请刷新后重新预览。'))
      }
      if (result.sandbox !== tasks.sandbox || result.prefix !== tasks.prefix ||
          !Array.isArray(result.tasks) || !Array.isArray(result.removed)) {
        throw new Error('任务目标或返回内容与预期不符，请刷新并核对任务。')
      }
      if (!confirm) {
        if (result.mode !== (tasks.sandbox ? 'sandbox-dry-run' : 'dry-run')) {
          throw new Error('未收到有效的预览，请刷新并核对任务。')
        }
        setPlan({ operation, result, source: tasks, times })
        return
      }
      if (!preview || result.mode !== (tasks.sandbox ? 'sandbox' : 'apply') || result.verified !== true ||
          result.applied_count !== preview.result.tasks.length ||
          result.removed_count !== preview.result.removed.length ||
          result.tasks.length !== result.applied_count || result.removed.length !== result.removed_count ||
          result.tasks.some((t, i) => t.name !== preview.result.tasks[i].name || t.time !== preview.result.tasks[i].time) ||
          result.removed.some((name, i) => name !== preview.result.removed[i])) {
        throw new Error('变更结果待核实，请先查看总览，避免重复提交。')
      }
      const counts = operation === 'sync'
        ? `已核实 ${result.applied_count} 条采集任务，移除 ${result.removed_count} 条旧任务。`
        : `已核实删除 ${result.removed_count} 条采集任务。`
      setMessage(tasks.sandbox ? `本地沙盒 · ${counts}未更改 Windows 任务。` : `Windows · ${counts}`)
    } catch (e) {
      const unknown = confirm ? '无法确认变更结果，请刷新并核对任务。' : '预览请求失败，请检查后台连接。'
      setError(e instanceof Error && !(e instanceof TypeError || e instanceof SyntaxError) ? e.message : unknown)
    } finally {
      setBusy(false)
      if (confirm) onChanged()
    }
  }

  return (
    <div className="panel" style={{ marginTop: 14 }}>
      <div className="plan-row">
        <Target tasks={tasks} />
        <div className="actions">
          <button className="btn btn-primary" disabled={busy || !!blocked || !times.length}
            onClick={() => void request('sync')}>预览同步</button>
          <button className="btn" disabled={busy || !!blocked}
            onClick={() => void request('clear')}>预览清除</button>
        </div>
      </div>
      <p className="note-line">
        {tasks.sandbox ? '只保存本地模拟记录，不会写入 Windows 或实际运行。' : '按排班时点定时采集数据，不会自动换班、唤醒设备或启动游戏。'}
        {!times.length && '同步前请先生成或导入排班。'}
      </p>
      {blocked ? <p className="note-line">{blocked}</p> : previewOnly && (
        <p className="note-line">{demo ? '演示模式' : health.emergency_stop ? '急停期间' : '只读模式'}仅可预览。</p>
      )}
      {preview && (
        <div className="job-list">
          <strong>{target}{preview.operation === 'sync' ? '同步' : '清除'}预览 · 尚未更改任务</strong>
          {preview.result.tasks.map((task) => (
            <div className="plan-row" key={task.name}>
              <span>{task.name}</span>
              <span className="tag tag-running">
                {preview.result.current?.[task.name] === task.time ? '保留' : '同步'} · 每日 {task.time}
              </span>
            </div>
          ))}
          {preview.result.removed.map((name) => (
            <div className="plan-row" key={name}>
              <span>{name}</span><span className="tag tag-error">将删除</span>
            </div>
          ))}
          {!preview.result.tasks.length && !preview.result.removed.length && (
            <span className="muted-small">没有需要变更的任务。</span>
          )}
          <div className="actions">
            {canApply && (
              <button
                className={`btn ${preview.result.removed.length ? 'btn-danger' : 'btn-primary'}`}
                disabled={busy}
                onClick={() => void request(preview.operation, true)}
              >
                确认{preview.operation === 'sync' ? '同步' : '清除'}{target}任务
              </button>
            )}
            <button className="btn" onClick={() => setPlan(null)}>关闭预览</button>
          </div>
        </div>
      )}
      {busy && <p className="note-line" role="status">正在核对任务…</p>}
      {message && <p className="note-line" role="status">{message}</p>}
      {error && <p className="alert" role="alert">{error}</p>}
    </div>
  )
}
