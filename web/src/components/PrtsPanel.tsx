import { useEffect, useRef, useState } from 'react'
import { shiftAt, useShift } from './ShiftLine'
import { formatTime } from './DataSource'
import type { AccountOverview, PrtsJobItem, PrtsRecommendResponse } from '../types'

interface Props {
  account: AccountOverview
  demo: boolean
}

export default function PrtsPanel({ account, demo }: Props) {
  const hint = useShift(account.shift, demo)?.stage
  const suggested = hint?.battle ? hint.code : ''
  const [manual, setStage] = useState<string | null>(null)
  const stage = manual ?? suggested
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [result, setResult] = useState<PrtsRecommendResponse | null>(null)
  const [copiedId, setCopiedId] = useState<string | null>(null)

  const [exporting, setExporting] = useState('')
  const [notice, setNotice] = useState('')
  const request = useRef<AbortController | null>(null)
  const busy = loading || !!exporting
  useEffect(() => () => request.current?.abort(), [])

  const search = async () => {
    if (busy || !stage.trim()) return
    const controller = new AbortController()
    request.current = controller
    setNotice('')
    setCopiedId(null)
    setStage(stage.trim())
    setError('')
    setResult(null)
    setLoading(true)
    try {
      const params = new URLSearchParams({
        stage: stage.trim(),
        account_id: account.id,
      })
      const res = await fetch(`/api/prts/recommend?${params.toString()}`, { signal: controller.signal })
      const data = await res.json()
      if (controller.signal.aborted) return
      if (!res.ok || data.account_id !== account.id || data.stage_input !== stage.trim()) throw new Error()
      setResult(data)
    } catch {
      setError('无法取得当前账号的作业，请刷新后检查账号与网络。')
    } finally {
      setLoading(false)
    }
  }

  const exportJob = async (row: PrtsJobItem) => {
    const code = result?.stage?.code
    if (demo || !code || busy || !row.revision || !/^[0-9]+$/.test(row.id)) return
    const controller = new AbortController()
    request.current = controller
    setNotice('')
    setError('')
    setExporting(row.id)
    try {
      const response = await fetch('/api/accounts/' + encodeURIComponent(account.id) + '/prts/export', {
        method: 'POST', signal: controller.signal, headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ stage: code, job_id: Number(row.id), revision: row.revision }),
      })
      const data = await response.json()
      if (controller.signal.aborted) return
      if (!response.ok && typeof data.detail === 'string') { setError(data.detail); return }
      if (!response.ok || data.account_id !== account.id || data.stage !== code || String(data.job_id) !== row.id
          || !data.job?.actions?.length || !Array.isArray(data.job.opers)) throw new Error()
      const blob = new Blob([JSON.stringify(data.job, null, 2)], { type: 'application/json' })
      const link = document.createElement('a')
      link.href = URL.createObjectURL(blob)
      link.download = 'MAA-' + code + '-' + row.id + '.json'
      link.click()
      window.setTimeout(() => URL.revokeObjectURL(link.href), 30_000)
      setNotice('已请求保存 ' + link.download + '。在 MAA「自动战斗」中导入此文件，再核对编队和关卡。')
    } catch {
      if (!controller.signal.aborted) setError('下载失败，请刷新档案和作业列表后重试。')
    } finally {
      setExporting('')
    }
  }

  const copyCode = async (code: string, id: string) => {
    try {
      await navigator.clipboard.writeText(code)
    } catch {
      setError('无法使用剪贴板，请手动复制 ' + code)
      return
    }
    setCopiedId(id)
    setTimeout(() => setCopiedId(null), 1500)
  }

  return (
    <section className="card">
      <div className="card-head">
        <div>
          <h2>按干员练度匹配作业</h2>
          <p className="muted-small">
            {demo ? '使用内置作业样例演示匹配结果，不会联网查询。' : '点击查询会联网访问 prts.maa.plus，干员与练度比对在本地完成。'}
          </p>
        </div>
      </div>

      <div className="toolbar">
        <input
          className="input"
          aria-label="关卡代号" disabled={busy} value={stage}
          placeholder="输入关卡代号，如 2-1"
          onChange={e => { setStage(e.target.value); setResult(null); setError(''); setNotice('') }}
          onKeyDown={(e) => {
            if (e.key === 'Enter') void search()
          }}
        />
        <button className="btn btn-primary" disabled={busy || !stage.trim()} onClick={() => void search()}>
          {loading ? '查询中...' : '匹配作业'}
        </button>
      </div>

      <p className="muted-small">
        {suggested
          ? (demo ? '示例主线 ' : '森空岛记录的主线 ') + suggested + '，可手动更换关卡。'
          : hint ? hint.code + ' 是特殊关卡，请核对游戏进度后输入普通作战关卡。'
            : '暂无有效主线记录。可在「接入与帮助 → 森空岛」刷新进度，或手动输入关卡。'}
      </p>

      {notice && <p className="note-line" role="status">{notice}</p>}
      {(error || result?.error) && <div className="alert" role="alert">{error || result?.error}</div>}

      {result && !result.error && (
        <div className="job-list">
          <p className="muted-small">
            {result.stage?.code} {result.stage?.name} · 评估 {result.total} 份，编队符合摘要 <b>{result.feasible_count}</b> 份
          </p>
          {!demo && <p className="muted-small">MAA 档案 {result.synced_at ? formatTime(result.synced_at) : '时间待核实'}
            {result.skland_at && <>　·　森空岛 {shiftAt(result.skland_at)} 核对 {result.supplemented} 人</>}
            <br />下载前会重新核对编队并校验战斗指令。仅保存 JSON，不会启动游戏。通关仍受实际练度与操作时机影响。
          </p>}
          {!result.total && <p>暂未收录这关的公开作业，可更换关卡后重试。</p>}
          {result.items.map((job) => {
            const ok = job.missing_count === 0 && job.unverified_count === 0
            return (
              <div className="panel job-card" key={job.id}>
                <div className="job-top">
                  <div>
                    <strong>{job.title}</strong>
                    <div className="muted-small">
                      #{job.id} · 作者 {job.uploader || '未知'} · 评分 {job.rating.toFixed(1)} · 赞{' '}
                      {job.like} · 浏览 {job.views}
                    </div>
                  </div>
                  <div className="head-tags">
                    <span className={`tag ${ok ? 'tag-success' : 'tag-error'}`}>
                      {ok
                        ? '编队符合摘要'
                        : job.missing_count > 0
                          ? `缺 ${job.missing_count} 个位置`
                          : `待核实 ${job.unverified_count} 项`}
                    </span>
                    {!demo && ok && job.revision && <button className="btn btn-sm btn-primary" disabled={busy}
                      onClick={() => void exportJob(job)}>{exporting === job.id ? '核对中…' : '下载 MAA 作业'}</button>}
                    {!demo && <button className="btn btn-sm" disabled={busy} onClick={() => void copyCode(job.id, job.id)}>
                      {copiedId === job.id ? '已复制' : '复制作业编号'}
                    </button>}
                  </div>
                </div>
                {ok && job.team?.length ? <p className="note-line">本号编队　{job.team.join('、')}</p> : null}
                {job.missing.length > 0 && (
                  <p className="note-line text-warn">缺失：{job.missing.join('；')}</p>
                )}
                {job.unverified.length > 0 && (
                  <p className="note-line">待核实：{job.unverified.join('；')}</p>
                )}
              </div>
            )
          })}
        </div>
      )}
    </section>
  )
}
