import { useState } from 'react'
import type { AccountOverview } from '../types'
import type { Open, Tab } from './Terminal'
import { tabs } from './Terminal'
import { useSkland } from './SklandDesk'
import { RosterFile } from './RiicTools'

type Step = [string,string,Tab|'settings'|'site'|'roster'|'app']
type Lesson = {title:string; intro:string; steps:Step[]; trouble:string[]}
const lessons:Record<string,Lesson> = {
  first: {
    title:'从演示到第一份档案',intro:'准备独立的 MAA 目录和本号数据。在接入设备之前，可以先从文件开始。',
    steps:[
      ['先看样例','解压到可写目录。运行 start-demo.bat 可以练习看板和试算。准备接入时使用 start.bat，在新打开的正式窗口继续。','board'],
      ['建立账号','在设置向导中填写账号名称、区服和首页完整 UID，选择独立 MAA 目录。先保持只读、调度沙盒和关闭托管。多号请分开目录、模拟器实例与 ADB 地址。','settings'],
      ['先导入，再同步','新手引导中先做本地自检，点「导入本地数据」。如果缺少导出，确认账号首页、UID、设备空闲且 MAA 已退出，再按提示做首次实机同步。','onboarding'],
      ['核对结果','在运行与档案核对干员数、仓库和同步日期。只看到摘要时，先补全干员明细。再用战术总览决定今天的第一项事务。','overview'],
    ],
    trouble:['设置向导不可用时，检查是否误开了独立演示窗口或有任务正在运行。','端口被占用时请使用启动器给出的本机地址。不要关闭现有后台来腾出端口。'],
  },
  plan: {
    title:'养成、刷图和兑换',intro:'把目标转成可核对的缺口，再决定今天刷什么。',
    steps:[
      ['建立目标','选择本号已持有的干员，填写目标等级、技能和专精。缺失的当前技能请回游戏核实，试算后再保存本号计划。','training'],
      ['单独核算模组','核对精英阶段、信赖门槛和当前模组等级，按优先级分配材料。同一批库存用于两份计划时，请避免重复预算。','modules'],
      ['核对本周预算','查看剿灭、保全、凭证与资源保留量。先看采集日期，缺失余额不要当成零。','modeDesk'],
      ['验证收益','选择日期范围，点击关卡查看掉落。对比库存趋势时，记得合成、兑换和消耗也会影响净变化。','analytics'],
    ],
    trouble:['培养目标找不到时检查是否仅有六星摘要、干员 ID 是否存在于离线目录。','保存报数据变化时请重新读取，核对刚更新的干员或库存。'],
  },
  shift: {
    title:'本地排班与技能复核',intro:'本地排班不需要登录外站。先了解限制，再考虑是否使用外部求解器。',
    steps:[
      ['核对房间','按贸易、制造、发电的数量选择布局，例如 243。发展中的 132 要逐房检查站级、人数和产物。','riicDesk'],
      ['试排两班或三班','选择首次换班时间并生成，切换班次查看名单、中枢联动和基建技能。检查重复、候补、产线变化、时间重叠与空档。','riicDesk'],
      ['对照实况','可选接入森空岛，先刷新角色快照，再比对本班名单与心情。没有实况数据时回到游戏逐房核对。','sklandDesk'],
      ['确认交接边界','下载可用班表或预览外站结果。定时采集只更新档案。确认实机是否换班要看实际房间、人员和对应时间。','review'],
    ],
    trouble:['发展中布局与动态编组只供核对。未计入的条件技能可能改变日产。','不想接入外站时，可直接在基建经营中心用本地干员试算。'],
  },
  guard: {
    title:'演练、急停与恢复',intro:'每次先确认作用范围，遇到中断保留现场。',
    steps:[
      ['备份本地资料','创建快照并查看差异。手记存于浏览器，另行导出。授权信息和游戏进度不随客户端快照恢复。','recovery'],
      ['检查执行范围','逐个确认已加入演练的账号和设备，查看策略、费用上限和阻塞原因。当前账号选择框不能限制整轮演练。','review'],
      ['先做演练','打开策略演练与台账，选择本轮或连续演练。查看模拟结果和拦截原因。演练不消耗游戏资源。','autopilot'],
      ['处理异常','发现错号或异常时使用顶部一键急停。等待当前操作结束，回游戏检查结果，按证据处理待核实项，禁止盲目重试。','autopilot'],
    ],
    trouble:['备份恢复前逐项读差异，恢复不会撤回已经发生的游戏操作。','显示仍有待核实操作时，先复核台账，保留当前记录。'],
  },
  closureGuide: {
    title:'可露希尔基建终端',intro:'本号练度文件 → 外站求解 → MAA 班表 → 本机逐房复核。全程无需森空岛授权。',
    steps:[
      ['准备一份新鲜的干员明细','确认顶部账号，最近一次 MAA 同步应在 24 小时内。只读摘要、缺失同步时间或过期时，先重新导入。','onboarding'],
      ['下载本号练度 JSON','只导出 ID、名称、持有状态、精英阶段、星级、等级、潜能。核对导出人数和跳过人数。文件包含个人练度，建议只保留在本机。','roster'],
      ['在外站导入并求解','打开 riic.autos，阅读条款和隐私说明，自行决定是否登录和提交。MAA 导入需要已验证的网站账号。进入「配置Box与布局」选 MAA，上传练度文件。核对站级、配方、可用干员和换班时间，再求解。','site'],
      ['下载班表并逐房比对','在外站导出 MAA 排班 JSON。回到基建经营中心，先生成本地基线，再选择外部 JSON（最多 512 KiB）。对照每班时间、人员、配方、技能和覆盖。','riicDesk'],
      ['按实况调整','已关联森空岛时，导入后按本号 15 分钟内的快照调整工位和配方。跳过未匹配设施，固定宿舍名单，关闭无人机。也可选择「调整本地基线」。','riicDesk'],
      ['交班前复核','在森空岛刷新本号，回到基建选择「按最新快照重新调整」。逐间核对名单和心情，待核人员需查看游戏。看原件可对照调整前的名单。预览不会写入 MAA 或操作游戏。','riicDesk'],
    ],
    trouble:['直接导出失败时，可在「调整方案」里复制到手动排班工作台，再导出到 MAA。请核对中枢工位、回收站、自动补位和无人机设置，复制后名单可能发生变化。','若文件只有各班时长，请先在客户端选择首班时间再导入。仅接受带 plans 的 MAA 排班 JSON，不能导入练度数组或工作区存档。','人数不符时核对服务器、同步时间和跳过条目。切换账号后需要重新加载基线和方案。','网站不可用时可继续使用本地生成与试算。'],
  },
  sklandGuide: {
    title:'森空岛只读接入',intro:'森空岛 App 扫码 → 本机匹配角色 → 查看快照。无需上传可露希尔文件。',
    steps:[
      ['先在手机核对角色','在森空岛 App 内登录并绑定自己的明日方舟角色，核对区服、昵称和完整 UID。只支持官服和 B 服。','app'],
      ['确认客户端绑定','选择同一个本机账号，在设置向导填写对应区服与完整 UID。只读查询不要求开启托管或连接模拟器。','settings'],
      ['使用 App 扫码','打开森空岛工作区，默认只关联当前号。需要共用授权时明确选择同一登录下的第二个角色。点击生成二维码，使用 App 扫码并在手机上确认。不要转发二维码、令牌或截图。','sklandDesk'],
      ['核对快照','确认昵称、UID 尾号和服务时间。检查理智、无人机、心情与干员技能。15 分钟内且与本机练度匹配的记录才参与培养补充。','sklandDesk'],
      ['决定刷新方式','默认手动刷新。可为单号开启每 10 分钟读取，或随时暂停。换号前先移除旧关联。删除最后一个共用角色后清理本机授权，如需撤销平台授权请在官方账号侧处理。','sklandDesk'],
    ],
    trouble:['扫码组件不可用时请使用完整 Windows 便携包。二维码过期请重新生成。','匹配失败时逐一核对 UID、区服、角色绑定和系统时间。共用扫码时两个角色必须同时匹配。','出现限流请等待，授权失效请重新扫码。服务端快照有延迟，实际游戏画面优先。'],
  },
}

export default function Guides({id,account,tab,demo,open,settings}: {
  id:string; account:AccountOverview;tab:'tutorials'|'closureGuide'|'sklandGuide';demo:boolean;open:Open;settings?:()=>void
}) {
  const [topic,choose]=useState('first')
  const {info}=useSkland(id)
  const scope=['tutorials.v1',demo,account.server,id,info?.revision || ''].join('.')
  const code=tab==='tutorials'?topic:tab
  return <main className="stack">
    {tab==='tutorials' && <section className="card">
      <h2>从哪一步开始？</h2>
      <div className="t-lessons">{Object.entries(lessons).map(([k,l],i)=>
        <button key={k} aria-pressed={k===code} onClick={()=>k==='closureGuide'||k==='sklandGuide'?open(k):choose(k)}>
          <small>{i>3?'外接服务　↗':'0'+(i+1)}</small><b>{l.title}</b>{l.intro}</button>)}</div>
    </section>}
    {tab!=='tutorials' && <section className="card t-banner"><div className="t-heading">{tab==='closureGuide'?'RIIC　/　文件交接':'SKLAND　/　扫码授权'}
      <button className="btn btn-sm" onClick={()=>open('tutorials')}>全部教程</button></div>
      <h2>{lessons[code].title}</h2><p>{lessons[code].intro}</p>
      <span className="tag">{demo?'演示样例':tab==='closureGuide'?account.box.source==='maa_export'?'本机干员 '+account.box.total+' 名':'需要干员明细'
        :info?.linked?'已关联 · '+(info.fresh?'15 分钟内':'快照待更新'):info?.eligible?'UID 已配置，尚未关联':'请先检查账号设置'}</span></section>}
    <Steps key={scope+code} lesson={lessons[code]} storage={scope+'.'+code} id={id}
      open={open} settings={settings} ready={!!info} />
  </main>
}
function Steps({lesson,storage,open,settings,id,ready}:{
  lesson:Lesson; storage:string; open:Open; settings?:()=>void; id:string;ready:boolean
}) {
  const [done,mark]=useState<number[]>(()=>{
    try{
      const saved=JSON.parse(localStorage.getItem(storage) || '[]')
      return lesson.steps.map((_,i)=>i).filter(i=>Array.isArray(saved)&&saved.includes(i))
    }catch{return []}
  })
  const [failed,fail]=useState(false)
  function save(next:number[]){
    mark(next)
    try{localStorage.setItem(storage,JSON.stringify(next));fail(false)}catch{fail(true)}
  }
  return <section className="card t-steps"><div className="card-head">
    <h2>{lesson.title} · {done.length} / {lesson.steps.length}</h2>
    <button className="btn btn-sm" disabled={!done.length} onClick={()=>save([])}>重置进度</button></div>
    <progress value={done.length} max={lesson.steps.length}/>
    <p className="muted-small">{failed || !ready?'暂时无法保存进度。':'请自行勾选已完成的步骤。进度只保存在本浏览器，不能作为操作成功的依据。'}</p>
    {lesson.steps.map(([title,desc,action],i)=><div className="t-step" key={i}>
      <input type="checkbox" aria-label={title} disabled={!ready} checked={done.includes(i)}
        onChange={e=>save(e.target.checked?[...done,i]:done.filter(n=>n!==i))}/>
      <div><b>{i+1}　{title}</b><p>{desc}</p>
        {action==='roster' && <RosterFile id={id}/>}</div>
      {action==='settings'?<button className="btn" disabled={!settings} onClick={settings}>设置向导</button>
       : action==='site'?<a className="btn" href="https://riic.autos/" target="_blank" rel="noreferrer">可露希尔 ↗</a>
       : action==='app'?<a className="btn" href="https://www.skland.com/" target="_blank" rel="noreferrer">森空岛官网 ↗</a>
       : action!=='roster' && <button className="btn" onClick={()=>open(action)}>{tabs[action]} →</button>}
    </div>)}
    <details open><summary>遇到问题</summary>{lesson.trouble.map(s=><p key={s}>{s}</p>)}</details>
  </section>
}
