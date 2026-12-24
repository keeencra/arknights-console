import { useEffect, useState } from 'react'
import { QRCodeSVG } from 'qrcode.react'
import type {AccountOverview} from '../types'
import type {Open} from './Terminal'

type Pair = [number | null, number | null]
type Room = {kind:string; slot:string; level:number|null; product:string; stock:number|null; limit:number|null
  staff:{name:string; mood:number|null; duty:string}[]|null; remaining:number|null}
type Snapshot = {ts:number; riic_ts?:number|null; field_at?:number; field_invalid?:boolean; name:string; rooms:Room[]; ap:Pair; weekly:Pair; drones:Pair; tired:string[]|null
  chars:{id:string; name:string; elite:number; level:number; skill:number|null; trust:number|null
    masteries:(number|null)[]; modules:Record<string,number|null>}[]}
export type LinkStatus = {account_id:string; revision:string; eligible:boolean; uid_suffix:string; available:boolean
  linked:boolean; automatic:boolean; demo?:boolean; fresh:boolean; riic_fresh?:boolean; error?:string; snapshot:Snapshot|null
  checked:number|null; renewed:number|null}
type Ticket = {ticket:string; url:string; expires:number}
const endpoint = (id:string) => '/api/accounts/'+encodeURIComponent(id)+'/skland'
const stamp = (ts?:number|null) => ts ? new Date(ts*1000).toLocaleString() : '—'
const pair = (p:Pair) => (p[0] ?? '—') + ' / ' + (p[1] ?? '—')
async function readResponse(r:Response) {
  const result = await r.json()
  if (!r.ok) throw Error(typeof result.detail==='string' ? result.detail : '无法读取森空岛状态。')
  return result
}
async function get(id:string, signal:AbortSignal):Promise<LinkStatus> {
  const result = await readResponse(await fetch(endpoint(id),{cache:'no-store',signal}))
  if (result.account_id !== id) throw Error('账号不符，请刷新。')
  return result
}
export function useSkland(id:string) {
  const [info,update] = useState<LinkStatus>()
  const [error,fail] = useState('')
  const [seq,reload] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    const read = () => get(id,controller.signal).then(value => {
      if (!controller.signal.aborted) {update(value);fail('')}
    }).catch(e => {if (!controller.signal.aborted) {fail(e.message);update(undefined)}})
    void read()
    const timer = window.setInterval(() => { if (!document.hidden) void read() },60000)
    return () => {controller.abort();window.clearInterval(timer)}
  },[id,seq])
  return {info:info?.account_id===id ? info : undefined,error,refresh:()=>reload(n=>n+1)}
}
async function send(id:string, action:string, body:Record<string,string>) {
  return readResponse(await fetch(endpoint(id),{method:'POST',cache:'no-store',
    headers:{'Content-Type':'application/json','X-Ark-Local':'skland'},body:JSON.stringify({...body,action})}))
}

function Connection({info,account,accounts,refresh}: {
  info:LinkStatus;account:AccountOverview;accounts:AccountOverview[];refresh:()=>void
}) {
  const [peer,setPeer]=useState('')
  const [other,setOther]=useState<LinkStatus>()
  const [ticket,setTicket]=useState<Ticket>()
  const [busy,wait]=useState(false)
  const [note,say]=useState('')
  const id=account.id
  const revision=info.revision
  const secondary=other?.account_id===peer && other.eligible ? other.revision : ''
  useEffect(()=>{
    if(!peer) return
    const ctrl=new AbortController()
    get(peer,ctrl.signal).then(s=>{if(!ctrl.signal.aborted) setOther(s)})
      .catch(e=>{if(!ctrl.signal.aborted) say(e.message)})
    return ()=>ctrl.abort()
  },[peer])
  useEffect(()=>{
    if (!ticket) return
    let stopped=false
    let timeout=0
    const body={revision,second:peer,second_revision:secondary,ticket:ticket.ticket}
    async function poll(){
      try{
        const result=await send(id,'poll',body)
        if(stopped)return
        if(result.state==='waiting' || result.state==='scanned'){
          say(result.state==='scanned'?'已扫码，请在手机上确认。':'等待扫码。请勿分享二维码或截图。')
          timeout=window.setTimeout(poll,3000)
          return
        }
        setTicket(undefined)
        say(result.state==='ready' ? '已匹配 '+result.count+' 个角色，快照已更新。' : '二维码已过期，请重新生成。')
        refresh()
      }catch(e){
        if(!stopped){say((e as Error).message);setTicket(undefined)}
      }
    }
    timeout=window.setTimeout(poll,3000)
    return ()=>{stopped=true;window.clearTimeout(timeout);void send(id,'cancel',body).catch(()=>{})}
  },[id,revision,peer,secondary,ticket])
  async function run(action:string){
    if(action==='unlink' && !window.confirm('移除「'+account.name+'」的本机授权和快照？其他已关联角色会保留。')) return
    wait(true);say('')
    try{
      if(action==='start'){
        const qr=await send(id,action,{revision,second:peer,second_revision:secondary})
        setTicket(qr);say('请用森空岛 App 扫码，在手机上核对并确认。')
      }else{
        await send(id,action,{revision})
        say(action==='unlink'?'本机关联已移除。':'已更新。')
        refresh()
      }
    }catch(e){say((e as Error).message);refresh()}finally{wait(false)}
  }
  return <>
    {info.available && info.eligible && accounts.length>1 && <details className="t-secondary"><summary>可选 · 同一森空岛账号下的第二个角色</summary>
      <p>仅用于同一次扫码。将更新两个角色的关联及快照，任一身份不符则全部保留原样。每个角色单独控制自动读取。</p>
      <select aria-label="附加角色" className="input" value={peer} disabled={!!ticket||busy}
        onChange={e=>{setPeer(e.target.value);setOther(undefined);say('')}}>
        <option value="">仅当前角色</option>
        {accounts.filter(a=>a.id!==id).map(a=><option key={a.id} value={a.id}>{a.name} · {a.server}</option>)}
      </select>
      {peer && <span>{!other ? ' 核对中…' : other.eligible?' UID 尾号 '+other.uid_suffix:' 请先设置此角色的完整 UID'}</span>}
    </details>}
    {!ticket && <div className="toolbar">
      <button className="btn btn-primary" disabled={busy||!info.available||!info.eligible||!!peer&&!secondary}
        onClick={()=>void run('start')}>{info.linked?'重新扫码':'生成登录二维码'}{peer?' · 两个角色':''}</button>
      {info.linked && <>
        <button className="btn" disabled={busy||!info.available} onClick={()=>void run('refresh')}>只刷新本号</button>
        <button className="btn" disabled={busy||(!info.automatic&&!info.available)} onClick={()=>void run(info.automatic?'pause':'enable')}>
          {info.automatic?'暂停自动读取':'开启每 10 分钟读取'}</button>
        <button className="btn" disabled={busy} onClick={()=>void run('unlink')}>移除本机关联</button>
      </>}
    </div>}
    {ticket && <div className="t-scan">
      <QRCodeSVG value={ticket.url} marginSize={4} size={202} title="本次森空岛登录二维码" />
      <p>有效至 {stamp(ticket.expires)} · {account.name}{peer?' 和 '+accounts.find(a=>a.id===peer)?.name:''}</p>
      <button className="btn" onClick={()=>{setTicket(undefined);say('已停止轮询。')}}>取消扫码</button>
    </div>}
    <p role="status">{busy?'正在连接，请稍候…':note}</p>
  </>
}

export function SklandDesk({account,accounts,open,settings}:{
  account:AccountOverview; accounts:AccountOverview[];open:Open;settings?:()=>void
}) {
  const {info,error,refresh}=useSkland(account.id)
  const [filter,search]=useState('')
  const [limit,more]=useState(12)
  const snap=info?.snapshot
  const rows=snap?.chars.filter(c=>c.name.includes(filter.trim()))??[]
  return <main className="stack t-cloud">
    <section className="card">
      <div className="card-head"><h2>角色关联　<span className="tag">{info?.demo?'演示':info?.linked?'已关联':info?'未关联':'待核实'}</span></h2>
        <button className="btn" onClick={()=>open('sklandGuide')}>森空岛接入教程　→</button></div>
      {error && <p role="alert">{error} <button className="btn" onClick={refresh}>重新读取本机状态</button></p>}
      {info && <><p>{account.name} · {account.server} · {info.eligible?'UID 尾号 '+info.uid_suffix:'需要国服账号和完整 UID'}</p>
        {info.demo ? <p>下方为虚构示例。演示时不生成二维码。</p> : <>
          <p className="muted-small">生成二维码将联网访问鹰角、森空岛和设备识别服务。仅查询角色与游戏数据。授权由当前 Windows 用户加密保存，不随备份导出。自动读取仅在客户端运行时生效。</p>
          {!info.available && <p className="text-warn">缺少 Windows 扫码组件。请使用含 Node 运行时的便携包，或检查本机 Node 与服务端构建。</p>}
          {!info.eligible && <button className="btn" onClick={settings} disabled={!settings}>打开设置向导</button>}
          <Connection key={info.revision} info={info} account={account} accounts={accounts} refresh={refresh}/>
          {info.linked && <p className="muted-small">自动读取{info.automatic?'已开启':'已关闭'} · 最近尝试 {stamp(info.checked)} · 授权更新 {stamp(info.renewed)}</p>}
          {info.error && <p role="alert" className="text-warn">{info.error} 以下为上次快照。</p>}
        </>}
      </>}
    </section>
    {snap && <><section className="card"><div className="card-head"><h2>{snap.name} · 角色快照</h2>
      <span className="tag">{stamp(snap.ts)} · {info?.demo?'示例':info?.fresh?'15 分钟内':'已过期，仅供参考'}</span></div>
      <div className="t-stock">{[['理智',pair(snap.ap)],['无人机',pair(snap.drones)],['周剿灭',pair(snap.weekly)],['疲劳人数',snap.tired?.length??'—']].map(([k,v])=><div key={k}>{k}<b>{v}</b></div>)}</div>
      {!!snap.tired?.length && <p className="text-warn">疲劳 · {snap.tired.join('、')}</p>}
      <div className="card-head"><h3>进驻与心情 · {snap.field_at?'实机识别':'森空岛'}</h3><button className="btn btn-sm" onClick={()=>open('riicDesk')}>实机核对与排班　→</button></div>
      {!info?.demo && <p className={info?.riic_fresh?'muted-small':'text-warn'}>
        森空岛产线最早更新 {stamp(snap.riic_ts)} · {snap.field_at?'实机扫描 '+stamp(snap.field_at)+'，库存与倒计时待云端同步':
          info?.riic_fresh?'仍可能有延迟，换班后请核对名单':'数据待核实。可在排班页用实机识别，勿重复换班。'}
      </p>}
      {snap.rooms.map((r,i)=><div key={i} className="t-row"><b>{r.kind}　{r.slot}　Lv.{r.level??'?'}</b>
        <span>{r.product} {r.stock!=null?pair([r.stock,r.limit]):''}{r.remaining!=null?' 剩余 '+Math.ceil(r.remaining/60)+' 分':''}</span>
        <span>{r.staff?.map(s=>s.duty+' '+s.name+' ('+(s.mood??'?')+')').join('、') || (r.staff?'空房':'人员未知')}</span></div>)}
      {!snap.rooms.length && '未返回基建明细。'}
    </section>
    <section className="card"><div className="card-head"><h2>干员详情 · {rows.length} 名</h2>
      <input aria-label="查找角色" className="input" placeholder="输入干员名" value={filter} onChange={e=>{search(e.target.value);more(12)}}/></div>
      <p className="muted-small">同角色的最新快照与 MAA 姓名、ID、精英阶段及等级一致时，可补充当前信赖、技能、专精与模组。问号表示未知。</p>
      {rows.slice(0,limit).map((c,i)=><div className="t-row" key={i}><b>{c.name}　E{c.elite??'?'} L{c.level??'?'}</b>
        <span>信赖 {c.trust??'?'}% · 技能 {c.skill??'?'}</span>
        <span>专精 {c.masteries.map(n=>n??'?').join('/')||'—'}　{Object.entries(c.modules).map(([k,v])=>k+' Lv.'+(v??'?')).join('、') || '无已核实模组'}</span></div>)}
      {limit<rows.length && <button className="btn" onClick={()=>more(limit+24)}>加载更多</button>}
    </section></>}
  </main>
}
