import { useEffect, useState } from 'react'
import type { LinkStatus } from './SklandDesk'

const actions = {scan:'实机识别',...(__LOCAL_EDITION__ ? {} : {harvest:'收取制造站',orders:'交付赤金订单',rotate:'中枢短测',day:'全天全基建'})}
type Action = keyof typeof actions
type Proposal = {token:string; message:string; request:string}
type RunEvent = {action:Action; count?:number; money?:number; after:string[]|number}
type Cycle={index:number; at:number; full:boolean; verified_at?:number; after?:number[]; events?:RunEvent[]
  cloud_warning?:string; changes?:{room:string;skip?:string}[]
  linkage?:{label:string;operators:string[];observed:number|null;fixed:number;center:number;matched:boolean|null}[]}
type DayStatus={active:boolean;error?:string;report?:{state:string;reason?:string;ends:number;next_at?:number;cycles:Cycle[]}}
const stamp=(at:number)=>new Date(at*1000).toLocaleString()

function DayProgress({link,sequence}:{link:LinkStatus;sequence:number}){
  const [data,update]=useState<DayStatus>()
  const [note,say]=useState('')
  const url='/api/riic/'+encodeURIComponent(link.account_id)+'/day'
  const params='?revision='+encodeURIComponent(link.revision)
  useEffect(()=>{
    const controller=new AbortController()
    const load=async()=>{
      try{
        const result=await fetch(url+params,{signal:controller.signal,cache:'no-store'})
        if(!result.ok)throw Error()
        const next=await result.json()
        if(!controller.signal.aborted)update(next)
      }catch{if(!controller.signal.aborted)say('暂时无法读取测试记录。')}
    }
    void load()
    const timer=setInterval(()=>void load(),15000)
    return ()=>{clearInterval(timer);controller.abort()}
  },[url,params,sequence])
  const stop=async()=>{
    try{
      const response=await fetch(url+'/stop'+params,{method:'POST',headers:{'X-Ark-Local':'skland'}})
      if(!response.ok)throw Error()
      say('已请求停止，请核对最后一次进驻结果。')
    }catch{say('未能请求停止，请使用客户端急停。')}
  }
  const r=data?.report
  if(!r)return <p role="status">{note||data?.error}</p>
  const done=r.cycles.filter(v=>v.verified_at)
  const title=data?.active?(r.state==='waiting'?'等待下一次巡检':'正在运行'):
    r.state==='completed'?'已结束':r.state==='stopped'?'已停止':r.state==='blocked'?'已中止':'本窗口未运行，显示上次记录'
  return <div className="panel">
    <div className="toolbar"><strong>全天测试 · {title} · 已核实 {done.length} 轮</strong>
      {data?.active&&<button className="btn" onClick={()=>void stop()}>停止本次测试</button>}</div>
    <p className="muted-small">{data?.active&&r.next_at&&r.next_at!==r.ends?'下次巡检 '+stamp(r.next_at)+' · ':''}截止 {stamp(r.ends)}</p>
    {(note||r.reason||data?.error)&&<p role="alert">{note||r.reason||data?.error}</p>}
    {[...r.cycles].reverse().map(c=><details key={c.index} open={c.index===done.length}>
      <summary>{stamp(c.at)} · {c.full?'全基建换班':'巡检'} · {c.verified_at?'已核实':'待核实'}</summary>
      {c.cloud_warning&&<p>{c.cloud_warning}</p>}
      <p>换班 {c.changes?.filter(x=>!x.skip).length??0} 间 · 收货 {c.events?.filter(e=>e.action==='harvest').reduce((s,e)=>s+(e.count??0),0)??0} 站 ·
        龙门币 +{c.events?.filter(e=>e.action==='orders').reduce((s,e)=>s+Number(e.after)-Number(e.money),0)??0} · 无人机 {c.after?.join('/')??'待核对'}</p>
      {c.changes?.filter(x=>x.skip).map(x=><p key={x.room}>{x.room} · {x.skip}</p>)}
      {c.linkage?.map(l=><p key={l.label}>{l.label}　{l.operators.join('、')}　实测 {l.observed==null?'未知':l.observed+'%'} · 中枢预估 +{l.center}% ·
        {l.matched==null?'含动态效果或数据不足':l.matched?'与固定加成一致':'与预估不同'}</p>)}
    </details>)}
  </div>
}
export function RiicDevice({link,refresh}:{link:LinkStatus;refresh:()=>void}) {
  const [action,pick]=useState<Action>('scan')
  const [text,set]=useState('')
  const [seconds,delay]=useState(30)
  const [preview,show]=useState<Proposal>()
  const [message,say]=useState('')
  const [busy,wait]=useState(false)
  const [sequence,bump]=useState(0)
  const rooms=link.snapshot?.rooms
  const current=rooms?.find(r=>r.kind==='控制中枢')?.staff?.map(p=>p.name)
  const crews=action==='rotate'?text.trim().split(/\n/).map(row=>row.trim().split(/[、，,\s]+/).filter(Boolean)):[]
  const spec={action,revision:link.revision,crews,interval:action==='rotate'?seconds:30}
  const request=JSON.stringify(spec)
  const proposal=preview?.request===request ? preview : undefined
  const run=async (commit=false)=>{
    if(busy || (commit&&!proposal))return
    wait(true)
    show(undefined)
    say(commit?'正在核对本号并执行，请保持游戏前台。完成后将再次核对进驻名单。':'正在检查请求…')
    try{
      const result=await fetch('/api/riic/'+encodeURIComponent(link.account_id)+'/device',{
        method:'POST',cache:'no-store',headers:{'Content-Type':'application/json','X-Ark-Local':'skland'},
        body:JSON.stringify({...spec,dry_run:!commit,confirm:commit,token:commit?proposal!.token:''})})
      const body=await result.json()
      if(!result.ok)throw Error(typeof body.detail==='string'?body.detail:'请核对名单与间隔。')
      if(body.account_id!==link.account_id || body.dry_run===commit)throw Error('账号或执行状态已变化，请核实。')
      if(!commit){
        show({message:body.message,token:body.token,request})
        say('')
      }else if(!__LOCAL_EDITION__ && body.started){
        bump(n=>n+1)
        say('已提交全天测试，请保持客户端运行和本号游戏前台。')
      }else{
        const events=body.events.map((e:RunEvent)=>Array.isArray(e.after)?'中枢到岗 '+e.after.join('、'):
          e.action==='orders'?'龙门币 +'+(e.after-e.money!):'已收取 '+e.count+' 站')
        say([...events,'已核对 '+body.rooms+' 间房','无人机 '+body.before.join('/')+' → '+body.after.join('/')].join(' · '))
      }
    }catch(e){say((e as Error).message+(commit?' 请先核实游戏结果，勿重复提交。':''))}
    finally{wait(false); if(commit)refresh()}
  }
  return <section className="card">
    <div className="card-head"><h2>{__LOCAL_EDITION__?'实机核对':'实机核对与执行'}</h2><span className="tag">本页操作不使用无人机</span></div>
    <p className="muted-small">日常收菜、换班、无人机和线索交流在「设置向导 → 日常策略与演练 → 基建日常」按账号勾选，可在「任务 → 演练与台账」预览。</p>
    <p className={link.riic_fresh?'muted-small':'text-warn'}>UID 尾号 {link.uid_suffix} · {link.snapshot?.field_at?
      '实机扫描于 '+new Date(link.snapshot.field_at*1000).toLocaleString():
      link.riic_fresh?'森空岛仍可能滞后，可核对在岗与心情。':'基建数据待核实，请先进行实机识别。'}</p>
    <p>请停在本号游戏首页。仅支持 1920×1080、独立 ADB 与 MAA 中文模型。实机操作需关闭只读，不创建系统计划任务。</p>
    {!__LOCAL_EDITION__ && <DayProgress link={link} sequence={sequence}/>}
    {!__LOCAL_EDITION__ && action==='day'&&<p>按实机心情和森空岛布局安排中枢、会客室、制造站、贸易站、发电站、办公室及宿舍。按首屏可核对的候选调整，保留无需替换的岗位。会自动收货并消耗赤金交付龙门币订单。运行期间请保持客户端开启，勿操作该设备。异常会中止，重启不会续跑。</p>}
    {!__LOCAL_EDITION__ && <div className="toolbar">{(Object.keys(actions) as Action[]).map(k=>
      <button key={k} disabled={busy} aria-pressed={action===k} className={'btn '+(action===k?'btn-primary':'')}
        onClick={()=>{pick(k);show(undefined);say('')}}>{actions[k]}</button>)}</div>}
    {!__LOCAL_EDITION__ && action==='rotate'&&<>
      <p>仅测试控制中枢。每行一班，共 2–4 班，姓名用顿号分隔。人数须与当前相同，不得抽调其他房间。候选需在首屏，心情至少 5。最后一班会保留。</p>
      <p className="muted-small">快照中枢　{current?.join('、')||'待核对'}</p>
      <textarea className="input" aria-label="连续班次名单" rows={4} value={text} disabled={busy}
        onChange={e=>{set(e.target.value);show(undefined)}}/>
      <label>核实每班后等待秒数 <input type="number" className="input" min={15} max={300} value={seconds}
        disabled={busy} onChange={e=>{delay(+e.target.value);show(undefined)}}/></label>
    </>}
    <div className="toolbar"><button className="btn" disabled={busy} onClick={()=>void run()}>预览{actions[action]}</button>
      {proposal&&<><span>{proposal.message}</span><button className="btn btn-primary" disabled={busy}
        onClick={()=>void run(true)}>确认本次{actions[action]}</button></>}</div>
    {message&&<p role="status">{message}</p>}
  </section>
}
