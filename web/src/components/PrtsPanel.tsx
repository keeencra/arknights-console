import { useState } from 'react'
import type { AccountOverview, PrtsRecommendResponse } from '../types'

interface Props {
  account: AccountOverview
  demo: boolean
}

export default function PrtsPanel({ account, demo }: Props) {
  const [stage, setStage] = useState(account.maa.default_stage ?? '1-7')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [result, setResult] = useState<PrtsRecommendResponse | null>(null)
  const [copiedId, setCopiedId] = useState<string | null>(null)

  const search = async () => {
    if (loading) return
    setError('')
    setResult(null)
    setLoading(true)
    try {
      const params = new URLSearchParams({
        stage: stage.trim(),
        account_id: account.id,
      })
      const res = await fetch(`/api/prts/recommend?${params.toString()}`)
      const data = await res.json()
      if (!res.ok || data.account_id !== account.id) throw new Error()
      setResult(data)
    } catch {
      setError('无法取得当前账号的作业，请刷新后检查账号与网络。')
    } finally {
      setLoading(false)
    }
  }

  const copyCode = async (code: string, id: string) => {
    await navigator.clipboard.writeText(code)
    setCopiedId(id)
    setTimeout(() => setCopiedId(null), 1500)
  }

  return (
    <section className="card">
      <div className="card-head">
        <div>
          <h2>PRTS 作业挑选与缺口比对</h2>
          <p className="muted-small">
            {demo ? '使用内置作业样例演示匹配结果，不会联网查询。' : '点击查询会联网访问 prts.maa.plus，干员与练度比对在本地完成。'}
          </p>
        </div>
      </div>

      <div className="toolbar">
        <input
          className="input"
          value={stage}
          placeholder="输入关卡代号，如 1-7、EX-8"
          onChange={(e) => setStage(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') void search()
          }}
        />
        <button className="btn btn-primary" disabled={loading} onClick={() => void search()}>
          {loading ? '查询中...' : '匹配作业'}
        </button>
      </div>

      {(error || result?.error) && <div className="alert">{error || result?.error}</div>}

      {result && !result.error && (
        <div className="job-list">
          <p className="muted-small">
            关卡：{result.stage?.code} {result.stage?.name} · 共评估 {result.total} 份，完全可用{' '}
            <b>{result.feasible_count}</b> 份
          </p>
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
                        ? 'Box 完全满足'
                        : job.missing_count > 0
                          ? `缺 ${job.missing_count} 名`
                          : `待核实 ${job.unverified_count} 项`}
                    </span>
                    <button className="btn btn-sm" onClick={() => void copyCode(job.code, job.id)}>
                      {copiedId === job.id ? '已复制' : `复制 ${job.code}`}
                    </button>
                  </div>
                </div>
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
