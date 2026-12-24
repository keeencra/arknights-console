import { useEffect, useState } from 'react'
import type { RiicResult } from './RiicReview'
import { useSkland } from './SklandDesk'

type Entry = {id:string;name:string;level:number;elite:number;potential:number;rarity:number}
type Roster = {entries:Entry[];source:{source:string;synced_at?:string};skipped:number}
export function RosterFile({id}:{id:string}) {
  const [note,say]=useState('')
  const [busy,wait]=useState(false)
  const [diff,compare]=useState<string[]>()
  async function load():Promise<Roster>{
    const response=await fetch('/api/riic/'+encodeURIComponent(id)+'/roster',{cache:'no-store'})
    const data=await response.json()
    if(!response.ok) throw Error(typeof data.detail==='string'?data.detail:'导出失败，请刷新后重试。')
    return data
  }
  async function process(file?:File){
    wait(true);say('');compare(undefined)
    try{
      const {entries,source,skipped}=await load()
      if(file){
        if(file.size>512*1024) throw Error('仅支持 512 KiB 以内的练度 JSON。')
        const rows=JSON.parse((await file.text()).replace(/^\uFEFF/, ''))
        if(!Array.isArray(rows)||!rows.length||rows.some(v=>typeof v?.id!=='string'||typeof v.name!=='string'||
          ![v.level,v.elite,v.potential].every(Number.isInteger))) throw Error('请选择上次下载的本号练度 JSON。')
        const before=new Map<string,Entry>(rows.map(v=>[v.id,v]))
        if(before.size!==rows.length) throw Error('存在重复干员，请核实文件。')
        const changes:string[]=[]
        for(const row of entries){
          const prev=before.get(row.id)
          const summary=(v:Entry)=>'精'+v.elite+' Lv.'+v.level+' 潜'+v.potential
          if(!prev) changes.push(row.name+' · 新检出')
          else if(prev.name!==row.name) throw Error('干员名称与 ID 不符，请核实文件。')
          else if(summary(prev)!==summary(row)){
            const regressed=prev.elite>row.elite||prev.elite===row.elite&&prev.level>row.level||prev.potential>row.potential
            changes.push(row.name+' · '+summary(prev)+' → '+summary(row)+(regressed?' · 读数回落，需核实':' · 可重新试算'))
          }
          before.delete(row.id)
        }
        for(const v of before.values())changes.push(v.name+' · 本次未检出，请核实')
        compare(changes)
      }else{
        const a=document.createElement('a')
        a.href=URL.createObjectURL(new Blob([JSON.stringify(entries,null,2)],{type:'application/json'}))
        a.download='Arknights_OperBox_Export-'+(source.source==='demo'?'demo-':'')+new Date().toISOString().slice(0,10)+'.json'
        a.click();window.setTimeout(()=>URL.revokeObjectURL(a.href),1000)
      }
      say((source.source==='demo'?'虚构练度样例':source.synced_at)+' · '+entries.length+' 名，跳过 '+skipped+' 名。'+(file?'请自行核对旧文件归属。':'仅包含干员资料。'))
    }catch(e){say(e instanceof SyntaxError?'无法解析 JSON 文件。':(e as Error).message)}finally{wait(false)}
  }
  return <div><div className="toolbar">
    <button className="btn" disabled={busy} onClick={()=>void process()}>下载练度 JSON</button>
    <label className="btn t-file">对比旧练度<input aria-label="对比旧练度" type="file" accept=".json" disabled={busy}
      onChange={e=>{const f=e.target.files?.[0];e.target.value='';if(f)void process(f)}}/></label>
  </div><p role="status">{note}</p>{diff && <details open><summary>练度变化 · {diff.length} 项</summary>
    {diff.map((s,i)=><p key={i}>{s}</p>)}</details>}</div>
}

type Shift = RiicResult['review']['shifts'][number]
function flatten(shifts:Shift[]){
  const rows=new Map<string,string>()
  for(const [i,s] of shifts.entries()){
    const prefix='第 '+(i+1)+' 班 · '
    rows.set(prefix+'时间',s.period.map(p=>p.join('–')).join(' / '))
    for(const r of s.rooms) rows.set(prefix+r.name, [r.product,r.operators.join('、')||'空缺',
      r.candidates.length?'候补 '+r.candidates.join('、'):''].filter(Boolean).join(' · '))
  }
  return rows
}
export function Changes({baseline,data}:{baseline:RiicResult;data:RiicResult}){
  const prev=flatten(baseline.review.shifts), next=flatten(data.review.shifts)
  const changes=[...new Set([...prev.keys(),...next.keys()])].filter(k=>prev.get(k)!==next.get(k))
  return <details className="t-diff" open={!data.adjustment}><summary>本地方案 → {data.adjustment?'调整班表':'外部班表'} · {changes.length} 处差异</summary>
    <p className="muted-small">按班次和房间编号比对时段、配方、主选及候补。动态选人另见警告。无人机与执行顺序未比较。</p>
    {changes.map(k=><div key={k} className="t-row"><b>{k}</b><span>{prev.get(k)??'未设置'}</span><span>→ {next.get(k)??'未设置'}</span></div>)}
  </details>
}
export function Duties({id,shift,at}:{id:string;shift:Shift;at?:number}){
  const {info,error}=useSkland(id)
  const rooms=info?.snapshot?.rooms
  if(!rooms || !info?.snapshot || info.demo) return <p className="muted-small">{error||'关联并刷新森空岛后，可对照 15 分钟内的在岗名单。'}</p>
  if(!info.riic_fresh || (!info.snapshot.field_at && (!info.fresh || info.error))) return <p className="text-warn">基建数据待核实，请刷新森空岛或进行实机识别，勿重复换班。</p>
  const stamp=info.snapshot.field_at ?? info.snapshot.ts
  const scheduled=shift.rooms.filter(r=>r.kind!=='dormitory').flatMap(r=>r.operators)
  const tired=info.snapshot?.tired?.filter(name=>scheduled.includes(name))
  if (at) return <details className="t-diff" open>
    <summary>逐间对照在岗 · {info.snapshot.field_at?'实机':'森空岛'} {new Date(stamp*1000).toLocaleString()}</summary>
    {at!==stamp && <p className="text-warn">快照已更新，原班表尚未重算。</p>}
    {shift.rooms.map(r=>{
      const actual=rooms.find(s=>s.slot===r.slot && s.kind===r.name.replace(/ \d+$/,''))?.staff
      const names=actual?.map(op=>op.name)??[]
      const same=names.length===r.operators.length && names.every(n=>r.operators.includes(n))
      return <p key={r.slot}><b>{r.name} · {r.slot}</b>　{!actual?'实况未知':same?'名单一致':
        (names.join('、')||'空岗')+' → '+(r.operators.join('、')||'空岗')}</p>
    })}
  </details>
  return <details className="t-diff" open><summary>对照当前在岗 · {new Date(info.snapshot!.ts*1000).toLocaleString()}</summary>
    <p className="muted-small">选中班次与同类设施全员对比，无法推定房间编号、交班时刻或任务是否成功。</p>
    {!!tired?.length && <p role="alert"><strong className="text-warn">计划上岗人员当前疲劳 · {tired.join('、')}。交班前请核对心情。</strong></p>}
    {[...new Set(shift.rooms.map(r=>r.name.replace(/ \d+$/,'')))].map(kind=>{
      const group=rooms.filter(r=>r.kind===kind)
      if(!group.length||group.some(r=>!r.staff)) return <p key={kind}>{kind} · 实况未知</p>
      const actual=group.flatMap(r=>r.staff??[]), people=actual.map(r=>r.name)
      const planned=shift.rooms.filter(r=>r.name.replace(/ \d+$/,'')===kind).flatMap(r=>r.operators)
      const diff=(a:string[],b:string[])=>a.filter(n=>!b.includes(n)).join('、')||'—'
      return <p key={kind}><b>{kind}</b>　计划未见 {diff(planned,people)}　额外在岗 {diff(people,planned)}
       　心情不足 4 点 {actual.filter(r=>r.mood!=null&&r.mood<4).map(r=>r.name).join('、')||'—'}</p>
    })}
  </details>
}

type Trainee={name:string;owned:boolean;elite:number;mastery:(number|null)[];limits:number[]}
export function Mastery({id,data}:{id:string;data:RiicResult|null}){
  const [options,set]=useState<Record<string,Trainee>>({})
  const [operator,pick]=useState('')
  const [start,from]=useState(0), [end,to]=useState(3)
  const [rates,change]=useState([0,0,0])
  const [bonus,control]=useState(false)
  const [delay,buffer]=useState(0)
  const [error,fail]=useState(false)
  useEffect(()=>{
    const ctrl=new AbortController()
    fetch('/api/accounts/'+encodeURIComponent(id)+'/training',{signal:ctrl.signal}).then(async r=>{
      if(!r.ok) throw Error()
      const result=await r.json()
      if(result.account_id===id && !ctrl.signal.aborted)set(result.options)
    }).catch(()=>{if(!ctrl.signal.aborted)fail(true)})
    return ()=>ctrl.abort()
  },[id])
  const targets=Object.entries(options).filter(([,v])=>v.owned && v.elite===2 && v.limits.some(n=>n>0))
  const op=options[operator]
  const stages=[1,2,3].filter(i=>i>start&&i<=end)
  const minutes=(i:number,rate:number)=>Math.ceil(i*480/(1+(rate+(bonus?5:0))/100))
  const format=(m:number)=>Math.floor(m/60)+' 时 '+m%60+' 分'
  const valid=Number.isInteger(delay)&&delay>=0&&delay<=120&&rates.every(n=>n>=0&&n<=500)
  const conflicts=data?.review.shifts.filter(s=>s.rooms.some(r=>r.operators.includes(op?.name))).map(s=>s.name)
  const coaches=Object.entries(data?.review.skills??{}).flatMap(([n,ss])=>ss.filter(s=>s.room==='training'&&s.status==='生效'&&n!==op?.name).map(s=>n+' · '+s.name))
  return <details className="t-diff"><summary>单技能专精试算 · {targets.length} 名精二干员</summary>
    <p className="muted-small">每阶段基础 8 / 16 / 24 小时。请按技能、职业和教官条件手填当前生效的额外加速。假设技能 7 级、材料、训练室与心情充足，未计特殊减半和休息。</p>
    <div className="toolbar">
      <select className="input" aria-label="受训干员" value={operator} onChange={e=>pick(e.target.value)}>
        <option value="">选择干员（可选）</option>{targets.map(([k,v])=><option key={k} value={k}>{v.name}</option>)}</select>
      <label>当前 <select className="input" value={start} onChange={e=>{from(+e.target.value);to(Math.max(end,+e.target.value+1))}}>{[0,1,2].map(i=><option key={i} value={i}>专 {i}</option>)}</select></label>
      <label>目标 <select className="input" value={end} onChange={e=>to(+e.target.value)}>{[1,2,3].filter(i=>i>start).map(i=><option key={i} value={i}>专 {i}</option>)}</select></label>
      <label><input type="checkbox" checked={bonus} onChange={e=>control(e.target.checked)}/>全程中枢 +5%</label>
    </div>
    {error && <p>无法读取本号练度，可手动试算。</p>}
    {op && <p>{op.name} · 当前专精 {op.mastery.slice(0,op.limits.length).map(n=>n??'?').join('/')}　{conflicts?.length?'已排班 '+conflicts.join('、'):''}</p>}
    {!!coaches.length && <p>本号训练室技能 · {coaches.join('、')}</p>}
    {stages.map(i=><label className="t-row" key={i}>专 {i} 加速（%）<input className="input" type="number" min="0" max="500" value={rates[i-1]}
      onChange={e=>change(rates.map((n,j)=>j===i-1?+e.target.value:n))}/>{valid?format(minutes(i,rates[i-1])):'—'}</label>)}
    <label>每次交接预留（分钟） <input className="input" type="number" min="0" max="120" value={delay} onChange={e=>buffer(+e.target.value)}/></label>
    <p>{valid?'按阶段交接 '+format(stages.reduce((n,i)=>n+minutes(i,rates[i-1]),delay*(stages.length-1)))+
      '　沿用首段加速 '+format(stages.reduce((n,i)=>n+minutes(i,rates[start]),0)):'请填写 0–500% 加速、0–120 分钟整数余量。'}</p>
  </details>
}
