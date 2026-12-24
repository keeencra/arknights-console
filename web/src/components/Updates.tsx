import { useCallback, useEffect, useRef, useState } from 'react'

type Mode = 'automatic' | 'confirm' | 'check'
type Status = {
  current: string
  latest: string | null
  available: boolean
  automatic: boolean
  mode: Mode
  checked: number
  failed: boolean
  supported: boolean
  signed: boolean
  release: string
  download: string | null
  checksum: string | null
  target: string | null
  phase: 'idle' | 'downloading' | 'ready' | 'waiting' | 'installing' | 'rollback' | 'failed'
  last_result?: { version: string; succeeded: boolean } | null
}

const modes: Record<Mode, [string, string]> = {
  automatic: ['全自动更新', '自动下载并验签，待任务结束后备份档案，安装并重启。'],
  confirm: ['确认后更新', '自动下载并验签，等你确认版本后再备份、安装和重启。'],
  check: ['仅检查更新', '只提示新版本。下载、校验和安装由你自行完成。'],
}

export default function Updates() {
  const ref = useRef<HTMLDetailsElement>(null)
  const busy = useRef(false)
  const current = useRef('')
  const [waiting, setWaiting] = useState(false)
  const [state, setState] = useState<Status>()
  const [error, setError] = useState('')
  const request = useCallback(async (action: Mode | 'auto' | 'manual' | 'enable' | 'disable' | 'status' | 'install', target?: string) => {
    if (busy.current) return
    busy.current = true
    if (action !== 'status') setWaiting(true)
    try {
      const query = new URLSearchParams({ action })
      if (target) query.set('version', target)
      const response = await fetch('/api/updates?' + query, {
        method: 'POST', cache: 'no-store', headers: { 'X-Ark-Update': '1' },
      })
      if (!response.ok) throw new Error()
      const next: Status = await response.json()
      if (current.current && next.current !== current.current) {
        window.location.reload()
        return
      }
      current.current = next.current
      setState(next)
      setError('')
    } catch {
      setError('暂时无法读取更新状态。若正在重启，页面将在恢复后自动刷新。')
    } finally {
      busy.current = false
      setWaiting(false)
    }
  }, [])

  useEffect(() => {
    const close = (e: Event) => {
      if (ref.current && !ref.current.contains(e.target as Node)) ref.current.open = false
    }
    const refresh = () => { if (!document.hidden) void request('auto') }
    document.addEventListener('pointerdown', close)
    document.addEventListener('focusin', close)
    document.addEventListener('visibilitychange', refresh)
    void request('auto')
    return () => {
      document.removeEventListener('pointerdown', close)
      document.removeEventListener('focusin', close)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [request])

  const phase = state?.phase
  const restarting = phase === 'waiting' || phase === 'installing'
  const available = state?.available
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (!document.hidden || restarting) void request('status')
    }, available || restarting || error ? 2200 : 10000)
    return () => window.clearInterval(timer)
  }, [request, available, restarting, error])

  const rollback = state?.last_result && !state.last_result.succeeded
  const confirmInstall = () => {
    if (state?.target && window.confirm('安装 v' + state.target + ' 并重启客户端？会自动备份本机档案，请先保存未提交的编辑。')) {
      void request('install', state.target)
    }
  }
  const title = restarting ? '等待重启' : phase === 'downloading' ? '正在下载'
    : phase === 'ready' ? '确认安装' : rollback ? '已回退'
    : available ? '发现新版 v' + state.latest : '版本更新'

  return <details ref={ref} className="client-updates" onKeyDown={e => {
    if (e.key === 'Escape' && ref.current) ref.current.open = false
  }}>
    <summary className={available || rollback ? 'btn btn-primary' : 'btn'}>{title}</summary>
    <div className="panel">
      <div className="card-head"><strong>客户端更新</strong>
        <button className="btn btn-sm" disabled={waiting || restarting} onClick={() => void request('manual')}>
          {waiting ? '处理中…' : '立即检查'}
        </button>
      </div>
      {state && <>
        {state.supported && <fieldset disabled={waiting || phase === 'installing'}>
          <legend>更新方式</legend>
          {(Object.keys(modes) as Mode[]).map(mode => <label key={mode}>
            <input name="client-update-mode" type="radio" checked={state.mode === mode}
              onChange={() => void request(mode)} /> {modes[mode][0]}
          </label>)}
          <p className="muted-small">{state.automatic ? modes[state.mode][1] : '自动检查已关闭。手动查询只显示结果，不会下载或安装。'}</p>
        </fieldset>}
        <label><input type="checkbox" checked={state.automatic} disabled={waiting || phase === 'installing'}
          onChange={e => void request(e.target.checked ? 'enable' : 'disable')} /> 每天自动检查正式版</label>
      </>}
      <div role="status" aria-live="polite">
        {error && <p className="text-warn">{error}</p>}
        {state?.failed && <p className="text-warn">暂时无法查询 GitHub，可继续使用本地功能。{state.checked ? '以下为上次检查结果。' : ''}</p>}
        {rollback && <p className="text-warn">v{state.last_result?.version} 更新失败，已回退并保留原档案。请检查磁盘和目录权限，点「立即检查」重试。</p>}
        {state?.last_result?.succeeded && state.last_result.version === state.current && <p>已更新到 v{state.current}，原档案已保留。</p>}
        {state?.latest && <>
          <p>本机 v{state.current}　·　GitHub v{state.latest}</p>
          {!available && <p>没有更高的正式版本</p>}
          {phase === 'downloading' && <p>正在下载并核对 SHA-256 和发行签名…</p>}
          {phase === 'ready' && <button className="btn btn-primary" disabled={waiting} onClick={confirmInstall}>安装 v{state.target} 并重启</button>}
          {restarting && <p className="text-warn">更新已就绪，请先保存编辑。任务结束后将自动重启，请勿关闭后台。</p>}
          {phase === 'failed' && <p className="text-warn">下载或验证失败，已保留当前版本。请检查网络和磁盘后重试。</p>}
          {available && !state.download && <p>发布附件尚未齐全，请稍后再试。</p>}
          {state.download && !state.signed && <p className="text-warn">缺少发行签名，已暂停自动安装。</p>}
          <div className="toolbar">
            <a href={state.release} target="_blank" rel="noreferrer">更新说明</a>
            {state.download && state.checksum && <>
              <a href={state.download} target="_blank" rel="noreferrer">手动下载</a>
              <a href={state.checksum} target="_blank" rel="noreferrer">SHA-256 校验</a>
            </>}
          </div>
          <p className="muted-small">上次成功检查 {new Date(state.checked * 1000).toLocaleString()}</p>
        </>}
      </div>
      <p className="muted-small">仅从 GitHub 获取正式版本，不上传游戏资料。更新失败时自动回退。MAA 请单独下载和维护。</p>
    </div>
  </details>
}
