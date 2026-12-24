import { useCallback, useEffect, useRef, useState } from 'react'

type Status = {
  current: string
  latest: string | null
  available: boolean
  automatic: boolean
  checked: number
  failed: boolean
  release: string
  download: string | null
  checksum: string | null
}

export default function Updates() {
  const ref = useRef<HTMLDetailsElement>(null)
  const busy = useRef(false)
  const [waiting, setWaiting] = useState(false)
  const [state, setState] = useState<Status>()
  const [error, setError] = useState('')
  const request = useCallback(async (action: 'auto' | 'manual' | 'enable' | 'disable' | 'status') => {
    if (busy.current) return
    busy.current = true
    setWaiting(true)
    try {
      const response = await fetch('/api/updates?action=' + action, { method: 'POST', cache: 'no-store' })
      if (!response.ok) throw new Error()
      const next: Status = await response.json()
      setState(next)
      setError('')
    } catch {
      setError('未能读取或保存更新设置，请检查本机后台和数据目录。')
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
    const timer = window.setInterval(refresh, 60 * 60 * 1000)
    void request('auto')
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('pointerdown', close)
      document.removeEventListener('focusin', close)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [request])

  return <details ref={ref} className="client-updates" onKeyDown={e => {
    if (e.key === 'Escape' && ref.current) ref.current.open = false
  }}>
    <summary className={state?.available ? 'btn btn-primary' : 'btn'}>
      {state?.available ? '发现新版 v' + state.latest : '版本更新'}
    </summary>
    <div className="panel">
      <div className="card-head"><strong>客户端更新</strong>
        <button className="btn btn-sm" disabled={waiting} onClick={() => void request('manual')}>
          {waiting ? '检查中…' : '立即检查'}
        </button>
      </div>
      <div role="status">
        {error && <p className="text-warn">{error}</p>}
        {state?.failed && <p className="text-warn">暂时无法查询 GitHub，可继续使用本地功能。{state.checked ? '下方为上次成功检查的结果。' : ''}</p>}
        {state?.latest && <>
          <p>本机 v{state.current}　·　GitHub v{state.latest}</p>
          <p>{state.available ? '发现新正式版' : '没有更高的正式版本'}</p>
          <div className="toolbar">
            <a href={state.release} target="_blank" rel="noreferrer">更新说明</a>
            {state.download && state.checksum && <>
              <a href={state.download} target="_blank" rel="noreferrer">下载 Windows x64</a>
              <a href={state.checksum} target="_blank" rel="noreferrer">SHA-256 校验</a>
            </>}
          </div>
          {state.available && <p className="muted-small">{state.download
            ? '核对校验值并备份档案，退出旧版后解压到新目录。'
            : '缺少完整的客户端和校验文件，请等待发布完成。'}</p>}
          <p className="muted-small">上次成功检查 {new Date(state.checked * 1000).toLocaleString()}</p>
        </>}
      </div>
      {state && <label><input type="checkbox" checked={state.automatic} disabled={waiting}
        onChange={e => void request(e.target.checked ? 'enable' : 'disable')} /> 每天自动检查正式版</label>}
      <p className="muted-small">仅查询 GitHub 公开版本，不上传游戏资料，不自动安装。</p>
    </div>
  </details>
}
