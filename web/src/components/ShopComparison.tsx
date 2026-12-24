import { useEffect, useState } from 'react'
import type { CollectedAccount, ExportInfo, HealthResponse, ScannedShopItem, ShopScan } from '../types'
import { ExportSource, formatTime } from './DataSource'

interface Props {
  accountId: string
  demo: boolean
  health: HealthResponse
  collected?: CollectedAccount
  depot?: ExportInfo
  onApply?: (items: ScannedShopItem[]) => void
}

function hasScreenData(scan?: ShopScan) {
  return scan?.ok && (scan.source === 'game_ocr' || scan.source === 'game_ocr_nav') &&
    !!scan.items?.length
}

function inventory(item: ScannedShopItem) {
  if (item.category === 'furniture') {
    if (item.owned == null) return '拥有状态未知'
    return item.owned ? '已拥有' : '未拥有'
  }
  return item.depot_qty == null ? '库存未知' : item.depot_qty.toLocaleString()
}

export default function ShopComparison({ accountId, health, demo, collected, depot, onApply }: Props) {
  const [scanning, setScanning] = useState(false)
  const [result, setResult] = useState<ShopScan | null>(null)
  const [example, setExample] = useState<ShopScan | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [selection, setSelection] = useState<Record<string, boolean>>({})
  // A refreshed snapshot already includes the most recent saved scan and updated depot counts.
  useEffect(() => {
    if (collected) {
      setResult(null)
      setExample(null)
      setError(null)
    }
  }, [collected])
  const shop = example ?? result ?? collected?.activity_shop
  const items = shop?.ok && Array.isArray(shop.items) ? shop.items : []
  const measured = !demo && hasScreenData(shop)
  const scannedAt = result ? result.scanned_at : collected?.activity_shop_scanned_at ?? shop?.scanned_at
  const warning = error || (!result && (collected?.activity_shop_error || (shop && !shop.ok && shop.message)))
  const cached = !result && collected?.activity_shop_cached
  const editable = measured && !!onApply && !!result && !!scannedAt && !warning && !scanning
  const rows = items.map(item => ({ ...item, selected: selection[item.id] ?? false }))

  const scan = async () => {
    if (example) {
      setExample(null)
      return
    }
    if (scanning || health.emergency_stop) return
    setScanning(true)
    setError(null)
    try {
      const res = await fetch(`/api/vision/${encodeURIComponent(accountId)}/scan-activity-shop`, {
        method: 'POST',
      })
      const json: ShopScan & { detail?: string } = await res.json()
      if (!res.ok || !json.ok || !Array.isArray(json.items)) {
        setError(typeof json.detail === 'string' ? json.detail : json.message || '读取失败。')
        return
      }
      if (measured && !hasScreenData(json)) {
        if (health.read_only_mode) setExample(json)
        else setError('本次仅获取示例目录，已保留上次画面识别结果。')
        return
      }
      setResult(json)
      setSelection({})
    } catch {
      setError('未收到有效结果，请检查后台连接。')
    } finally {
      setScanning(false)
    }
  }

  return (
    <div style={{ marginBottom: 14 }}>
      <div className="card-head" style={{ marginBottom: 8 }}>
        <div>
          {measured ? (
            <>
              <span className="tag tag-running">{result && !error ? '游戏画面识别' : '上次画面识别'}</span>
              <span className="muted-small"> · 识别时间 {formatTime(scannedAt)}</span>
              {(cached || warning || !scannedAt || !result) && <p className="muted-small text-warn">历史货架仅供查看，请重新扫描并核实本期商品后再选择。</p>}
            </>
          ) : (
            <span className="muted-small">
              {demo ? '演示样例 · 商品与数量均为示例。' : items.length
                ? '示例商品目录 · 仅对照本地仓库记录，实际商品和可换数量待核实。'
                : '暂无活动商店识别记录。'}
            </span>
          )}
          {!demo && items.length > 0 && (
            <div className="muted-small">库存来源 <ExportSource data={depot} demo={false} /></div>
          )}
          {warning && <p className="muted-small text-warn" role="alert">{warning}</p>}
        </div>
        <div className="head-tags">
          <button className="btn btn-sm" disabled={scanning || health.emergency_stop} onClick={() => void scan()}>
            {scanning ? '读取中…' : example ? '返回上次画面识别' : demo ? '查看示例商店' : health.read_only_mode ? '查看仓库对照示例' : '扫描活动商店并对比仓库'}
          </button>
          {measured && onApply && (
            <button className="btn btn-sm btn-primary" disabled={!editable} onClick={() => onApply(rows)}>
              仅允许勾选的商品名称
            </button>
          )}
        </div>
      </div>
      {rows.length > 0 && (
        <div style={{ overflowX: 'auto' }}>
          <table className="shop-table">
            <thead>
              <tr>
                {measured && onApply && <th>选择</th>}
                <th>商品名称</th>
                <th>类型</th>
                <th>{demo ? '示例数量' : '可换数量'}</th>
                <th>仓库库存 / 拥有状态</th>
                {measured && <th>建议</th>}
              </tr>
            </thead>
            <tbody>
              {rows.map(item => (
                <tr key={item.id}>
                  {measured && onApply && (
                    <td>
                      <input type="checkbox" aria-label={item.name} checked={item.selected}
                        disabled={!editable || item.category === 'furniture' || item.exchangeable_qty === 0}
                        onChange={e => setSelection({ ...selection, [item.id]: e.target.checked })} />
                    </td>
                  )}
                  <td><strong>{item.name}</strong></td>
                  <td><span className="tag">{item.category}</span></td>
                  <td>{demo || measured ? item.exchangeable_qty ?? '未知' : '未知'}</td>
                  <td>{inventory(item)}</td>
                  {measured && <td className="muted-small">{item.category === 'furniture'
                    ? '汇总缺少完整名称，仅供核对。' : item.recommendation}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
