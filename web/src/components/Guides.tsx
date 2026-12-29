import { useEffect, useState } from 'react'
import type { AccountOverview } from '../types'
import type { Open, Tab } from './Terminal'
import { Glyph, tabs } from './Terminal'
import { useSkland } from './SklandDesk'
import { RosterFile } from './RiicTools'

// An explicit progress ID keeps previous checkmarks attached to their original steps.
type Step = [string,string,Tab|'settings'|'site'|'roster'|'app',number?]
type Lesson = {title:string; intro:string; steps:Step[]; trouble:string[]}
const lessons:Record<string,Lesson> = {
  first: {
    title:'从演示到第一份档案',intro:'准备独立的 MAA 目录和本号数据。在接入设备之前，可以先从文件开始。',
    steps:[
      ['先看样例','解压到可写目录。运行 start-demo.bat 可以练习看板和试算。准备接入时使用 start.bat，在新打开的正式窗口继续。','board'],
      ['建立账号','点首页「接入我的账号」，填写名称、区服和本号的 MAA 目录。先保持只读。要连接森空岛或实机同步，再展开绑定选项，填写游戏首页完整 UID。','settings'],
      ['先导入，再同步','在「账号接入」先做本地自检，点「导入本地数据」。如果缺少导出，确认账号首页、UID、设备空闲且 MAA 已退出，再按提示做首次实机同步。','onboarding'],
      ['核对结果','在「档案 → 仓库与运行」核对干员数、仓库和同步日期。只有摘要时先补全干员明细。回首页查看本号的下一步建议。','overview'],
    ],
    trouble:['设置向导不可用时，检查是否误开了独立演示窗口或有任务正在运行。','端口被占用时请使用启动器给出的本机地址。不要关闭现有后台来腾出端口。'],
  },
  battle: {
    title:'按练度找作业',intro:'主线进度和近期同步的干员档案可以帮助你选关。',
    steps:[
      ['确认账号与关卡','先看首页账号和主线进度。普通关卡可带入作业匹配页。遇到教学关或没有近期记录时，先回游戏核对关卡代号。','briefing'],
      ['匹配本号编队','在「作业匹配」确认关卡，再点「匹配作业」。作业站收到公开关卡和作业编号，干员练度在本机比对。演示账号使用离线样例。','prts'],
      ['看清缺口再导入','缺少干员或技能资料时先同步。编队符合要求后，点「下载 MAA 作业」核对完整指令，再到 MAA 自动战斗导入 JSON。请确认关卡、编队和技能。','prts'],
    ],
    trouble:['下载需要本号 MAA 的地图资源和近期干员档案。资料不完整时，可以先查看缺口。','联网失败时请稍后重试。编队符合要求仍可能因部署时机等原因无法通关。'],
  },
  shop: {
    title:'安排凭证与兑换',intro:'先查余额，再把想要的材料和寻访券放进同一份预算。',
    steps:[
      ['先核对库存','查看本号黄票和绿票余额及更新时间。数值与游戏不同时，先核对来源，不把缺失数据当作零。','modeDesk'],
      ['比较材料缺口','查看常规和模组培养共用的库存，记下仍然缺少的材料。','growthBudget'],
      ['试算兑换','在凭证商店查看档位、单价和保留量。切换账号前先保存需要保留的计划。','modeDesk'],
    ],
    trouble:['限时活动有独立商店和截止时间，请到「作战 → 限时活动」核对。','计算结果依赖已同步的库存，购买前还需在游戏里核对余额。'],
  },
  archive: {
    title:'核对与备份档案',intro:'先核对游戏角色与资料时间，再比较历史变化或迁移。',
    steps:[
      ['确认数据属于本号','在仓库与运行中查看干员、龙门币和仓库的更新时间。多个账号需要独立的导出目录。','overview'],
      ['查看近期变化','到历史趋势核对同一账号的记录。想核对多个账号时，可在档案里打开「多号对比」。','trends'],
      ['保留一份备份','先创建快照并查看差异。需要完整迁移时另行备份配置和数据目录，浏览器中的手记应单独导出。','recovery'],
    ],
    trouble:['客户端快照不会撤销已发生的游戏操作。','配置和备份含个人资料，请勿上传到公开仓库。'],
  },
  plan: {
    title:'从培养目标到材料缺口',intro:'把目标转成可核对的缺口，再决定今天刷什么。',
    steps:[
      ['建立目标','选择本号已持有的干员，填写目标等级、技能和专精。缺失的当前技能请回游戏核实，试算后再保存本号计划。','training'],
      ['单独核算模组','核对精英阶段、信赖门槛和当前模组等级，保存本号计划。打开「培养总预算」核对两份计划的共同缺口。','modules'],
      ['设定培养期限','可给每个干员目标和模组培养步骤填写北京时间截止时间。保存后到「培养总预算」查看每日理智、拟用药量与延期风险。先按优先级，同档先看截止时间，再按偏好。请结合实际资源调整逾期目标。','growthBudget',15],
      ['按总预算备料','选择优先级、同档顺序和配方后带入日常设置，分别勾选刷取、合成。开启资源补缺可补龙门币、作战记录、技巧概要和芯片。','growthBudget',2],
      ['核对关卡开放日历','资源补缺默认按国服周表选关，北京时间 04:00 换日。可点「刷新官网公告」核对来源和时段。勾选「自动获取官网全开放公告」并保存后定期检查，手动时段优先。未开放时先补其他缺口，跨天培养在授权期内等相关关卡开放后复核。','settings',12],
      ['跟随限时活动补缺','开启刷材料、按培养总预算清理智和双芯片生产与专项兑换。在「刷新限时活动」核对时段、掉落与商品，再勾选自动活动补缺。活动普通关单独授权，默认只刷材料。要兑换请同时设置每日支出和单份上限，需补币时再设置补币场次。','settings',13],
      ['按掉落样本比较关卡','在资源补缺下开启刷材料和按培养总预算自动清理智，勾选「使用企鹅物流掉落统计选关」。保存后在演练或简报中比较先刷不同关卡时的预计总理智。国服样本不足 100 场时沿用原规则，预计产出不计入库存。','settings',14],
      ['按缺口生产双芯片','在资源补缺下开启「双芯片生产与专项兑换」，单独勾选制造站生产。按详情页填写编号与每日件数，确认指定站有干员进驻、空闲且已关闭自动补货。不会覆盖订单。','settings',7],
      ['选择兑换来源','红票可换芯片助剂或模组数据块。活动商店还可换数据增补条和增补仪。每种商品只选一个区，核对支出上限和保留额。活动兑换另填活动名、商店名、单份价格上限，同号需关闭独立活动商店兑换。','settings',8],
      ['不足时再刷币','在对应兑换区开启自动选关刷取，设置每日场次。红票勾选已能代理的 AP 关，活动币填写本期普通关编号、单场理智和预计掉落。只为可兑换商品补币，每场回店复核，够一份就兑换。','settings',9],
      ['按优先级培养','开启资源补缺后勾选「资源充足后按总预算优先级培养」。在干员和模组养成中分别勾选操作，核对候选关卡、额度与保留量。保存后先演练本号日常。','settings',5],
      ['按培养缺口分配理智','在资源补缺下勾选「按培养总预算自动清理智」，设置保留理智、每日总场次和授权天数。保存后选择「仅演练本号跨天培养」查看跨天安排。无合适的药或今日药量用尽时等自然恢复，作战达限等到次日 04:00。','autopilot',10],
      ['按下一场缺口用药','开启按培养总预算清理智后，在上方「理智与作战」勾选「培养缺理智时用药」，设置临期范围与每日瓶数。先用快过期的药，其他限时药需另行勾选。每次只用一瓶，够下一场且能保留设定理智就停。不会碎石。','settings',11],
      ['按缺口安排基建产出','更新本号森空岛布局与干员明细，勾选「基建收菜」和「按培养总预算自动清理智」。打开基建产出联动，核对生产上限与赤金保留量。交付和加速需在「基建日常」另行勾选。','settings',16],
      ['多站排产与恢复','在基建产出设置中勾选「按培养缺口统筹多个制造站和贸易站」，核对站号、允许切换的配方和各站共用的无人机额度。双芯片和换班仍需独立授权。全部达标后核对原配方和班组的恢复记录。','growthBudget',17],
      ['加工站换班与副产品','开启基建自动换班、展开配方、资源补缺、按总预算清理智和优先级培养。在「培养材料自动合成」下设置批次、加工费并勾选加工干员与宿舍换班。核对加工顺序与心情消耗，副产品回仓后才减少缺口。达标后核对原排班。','settings',18],
      ['芯片转换、技巧概要与九色鹿','在加工站排班下按需勾选三项授权。芯片同级 3 换 2，技巧概要 3 合 1，每批占一次额度。在培养总预算查看原料与产量。九色鹿当班核实因果或业报，默认只加工培养所需配方。','growthBudget',19],
      ['九色鹿自动垫刀','在「九色鹿因果与业报」下单独授权，填写每日额外批次上限和各原料保留量。留空的材料不会用于垫刀。先在演练中核对可用余量和保底目标，再到简报查看因果变化和实收副产品。','settings',20],
      ['九色鹿双保底与跨班加工','开启九色鹿计数后单独勾选跨班加工。核对因果和业报各自的目标、可补缺口、心情和预计复核时间。业报只用必要合成积累，跨班消耗余料攒因果仍需另开自动垫刀。','growthBudget',21],
      ['多宿舍协同恢复','在双保底与跨班加工下开启。比较可选床位、氛围、恢复技能和实测速率。只用空床安排待命的恢复干员，九色鹿心情够下一段加工时即可返岗。达标后在简报核对临时调整的宿舍名单。','growthBudget',22],
      ['检查下一步','核对演练列出的刷取、合成、生产、兑换和手动补齐清单。双芯片和专项兑换每次只做 1 件或兑换 1 份，整包超过缺口不买。材料齐备后继续已授权的培养。核验未通过即暂停，达标后按授权恢复生产计划。','autopilot',6],
      ['核对本周预算','查看剿灭、保全、凭证与资源保留量。先看采集日期，缺失余额不要当成零。','modeDesk',3],
      ['验证收益','选择日期范围，点击关卡查看掉落。对比库存趋势时，记得合成、兑换和消耗也会影响净变化。','analytics',4],
    ],
    trouble:['培养目标找不到时检查是否仅有六星摘要、干员 ID 是否存在于离线目录。','保存报数据变化时请重新读取，核对刚更新的干员或库存。'],
  },
  shift: {
    title:'本地排班与技能复核',intro:'本地排班不需要登录外站。设置房间和班次后，就能查看本号的在岗建议。',
    steps:[
      ['核对房间','按贸易、制造、发电的数量选择布局，例如 243。发展中的 132 要逐房检查站级、人数和产物。','riicDesk'],
      ['试排两班或三班','选择首班时间，点「生成本地班表」，切换班次查看名单、中枢联动和基建技能。检查重复、候补、产线变化、时间重叠与空档。','riicDesk'],
      ['对照实况','可选接入森空岛，先刷新角色快照，再比对本班名单与心情。没有实况数据时回到游戏逐房核对。','sklandDesk'],
      ['确认交接边界','下载可用班表或预览外站结果。定时采集只更新档案。确认实机是否换班要看实际房间、人员和对应时间。','review'],
    ],
    trouble:['发展中布局与动态编组只供核对。未计入的条件技能可能改变日产。','不想接入外站时，可直接在「基建 → 排班与设施」用本地干员试算。'],
  },
  guard: {
    title:'演练、急停与恢复',intro:'每次先确认作用范围，遇到中断保留现场。',
    steps:[
      ['备份本地资料','创建快照并查看差异。手记存于浏览器，另行导出。授权信息和游戏进度不随客户端快照恢复。','recovery'],
      ['检查演练范围','逐个确认已加入演练的账号和设备，查看策略、费用上限和阻塞原因。当前账号选择框不能限制整轮演练。','review'],
      ['查看演练结果','打开「任务 → 演练与台账」，选择本轮或连续演练。查看模拟结果和拦截原因。演练不消耗游戏资源。','autopilot'],
      ['处理异常','发现错号或异常时点右上角「急停」。等待当前操作结束，回游戏检查结果，按证据处理待核实项，禁止盲目重试。','autopilot'],
    ],
    trouble:['备份恢复前逐项读差异，恢复不会撤回已经发生的游戏操作。','显示仍有待核实操作时，先复核台账，保留当前记录。'],
  },
  closureGuide: {
    title:'可露希尔基建终端',intro:'本号练度文件 → 外站求解 → MAA 班表 → 本机逐房复核。全程无需森空岛授权。',
    steps:[
      ['准备一份新鲜的干员明细','确认顶部账号，最近一次 MAA 同步应在 24 小时内。只读摘要、缺失同步时间或过期时，先重新导入。','onboarding'],
      ['下载本号练度 JSON','只导出 ID、名称、持有状态、精英阶段、星级、等级、潜能。核对导出人数和跳过人数。文件包含个人练度，建议只保留在本机。','roster'],
      ['在外站导入并求解','打开 riic.autos，阅读条款和隐私说明，自行决定是否登录和提交。MAA 导入需要已验证的网站账号。进入「配置Box与布局」选 MAA，上传练度文件。核对站级、配方、可用干员和换班时间，再求解。','site'],
      ['下载班表并逐房比对','在外站导出 MAA 排班 JSON。回到「基建 → 排班与设施」，点「生成本地班表」，再展开「可露希尔与 MAA」导入班表 JSON（最多 512 KiB）。对照每班时间、人员、配方、技能和覆盖。','riicDesk'],
      ['按实况调整','已关联森空岛时，导入后按本号 15 分钟内的快照调整工位和配方。跳过未匹配设施，固定宿舍名单，关闭无人机。也可选择「调整本地基线」。','riicDesk'],
      ['交班前复核','在森空岛刷新本号，回到基建选择「按最新快照重新调整」。逐间核对名单和心情，待核人员需查看游戏。看原件可对照调整前的名单。预览不会写入 MAA 或操作游戏。','riicDesk'],
    ],
    trouble:['直接导出失败时，可在「调整方案」里复制到手动排班工作台，再导出到 MAA。请核对中枢工位、回收站、自动补位和无人机设置，复制后名单可能发生变化。','若文件只有各班时长，请先在客户端选择首班时间再导入。仅接受带 plans 的 MAA 排班 JSON，不能导入练度数组或工作区存档。','人数不符时核对服务器、同步时间和跳过条目。切换账号后需要重新加载基线和方案。','网站不可用时可继续使用本地生成与试算。'],
  },
  sklandGuide: {
    title:'森空岛只读接入',intro:'森空岛 App 扫码 → 本机匹配角色 → 查看快照。无需上传可露希尔文件。',
    steps:[
      ['先在手机核对角色','在森空岛 App 内登录并绑定自己的明日方舟角色，核对区服、昵称和完整 UID。只支持官服和 B 服。','app'],
      ['确认客户端绑定','选择同一个本机账号，在设置向导填写对应区服与完整 UID。查询快照无需连接模拟器。','settings'],
      ['使用 App 扫码','打开森空岛工作区，默认只关联当前号。需要共用授权时明确选择同一登录下的第二个角色。点击生成二维码，使用 App 扫码并在手机上确认。不要转发二维码、令牌或截图。','sklandDesk'],
      ['核对快照','确认昵称、UID 尾号和服务时间。检查理智、无人机、心情与干员技能。15 分钟内且与本机练度匹配的记录才参与培养补充。','sklandDesk'],
      ['决定刷新方式','默认手动刷新。可为单号开启每 10 分钟读取，或随时暂停。换号前先移除旧关联。删除最后一个共用角色后清理本机授权，如需撤销平台授权请在官方账号侧处理。','sklandDesk'],
    ],
    trouble:['扫码组件不可用时请使用完整 Windows 便携包。二维码过期请重新生成。','匹配失败时逐一核对 UID、区服、角色绑定和系统时间。共用扫码时两个角色必须同时匹配。','出现限流请等待，授权失效请重新扫码。服务端快照有延迟，实际游戏画面优先。'],
  },
}

const topics = [
  ['first', '入门', 'home'], ['battle', '作业', 'combat'], ['plan', '培养', 'roster'],
  ['shift', '排班', 'base'], ['shop', '兑换', 'shop'], ['guard', '演练', 'tasks'],
  ['archive', '备份', 'archive'],
] as const

export default function Guides({id,account,tab,demo,open,settings,initialTopic}: {
  initialTopic?: string
  id:string; account:AccountOverview;tab:'tutorials'|'closureGuide'|'sklandGuide';demo:boolean;open:Open;settings?:()=>void
}) {
  const bookmark = JSON.stringify(['guide-topic',demo,account.server,id])
  const [topic, choose] = useState(() => {
    try {
      const previous = initialTopic || sessionStorage.getItem(bookmark)
      return previous && topics.some(([key]) => key === previous) ? previous : 'first'
    } catch { return 'first' }
  })
  useEffect(() => {
    if (tab === 'tutorials') {
      try { sessionStorage.setItem(bookmark,topic) } catch { /* optional local bookmark */ }
    }
  }, [bookmark,tab,topic])
  const {info}=useSkland(id)
  const scope=['tutorials.v1',demo,account.server,id,info?.revision || ''].join('.')
  const code=tab==='tutorials'?topic:tab
  return <main className="stack">
    {tab==='tutorials' && <div className="guide-topics" role="group" aria-label="按游戏板块查看教程">
      {topics.map(([key,label,icon])=>
        <button key={key} aria-pressed={key===code} onClick={()=>choose(key)}>
          <Glyph name={icon}/>{label}
        </button>)}
    </div>}
    {tab!=='tutorials' && <section className="card t-banner"><div className="t-heading">{tab==='closureGuide'?'RIIC　/　文件交接':'SKLAND　/　扫码授权'}
      <button className="btn btn-sm" onClick={()=>open('tutorials')}>全部教程</button></div>
      <h2>{lessons[code].title}</h2><p>{lessons[code].intro}</p>
      <span className="tag">{demo?'演示样例':tab==='closureGuide'?account.box.source==='maa_export'?'本机干员 '+account.box.total+' 名':'需要干员明细'
        :info?.linked?'已关联 · '+(info.fresh?'15 分钟内':'快照待更新'):info?.eligible?'UID 已配置，尚未关联':'请先检查账号设置'}</span></section>}
    <Steps key={scope+code} lesson={lessons[code]} storage={scope+'.'+code} id={id}
      open={open} settings={settings} ready={!!info} />
    {tab==='tutorials' && <div className="toolbar guide-more">
      <button className="btn" onClick={()=>open('sklandGuide')}>森空岛扫码帮助 →</button>
      <button className="btn" onClick={()=>open('closureGuide')}>可露希尔班表交接 →</button>
    </div>}
  </main>
}
function Steps({lesson,storage,open,settings,id,ready}:{
  lesson:Lesson; storage:string; open:Open; settings?:()=>void; id:string;ready:boolean
}) {
  const [done,mark]=useState<number[]>(()=>{
    try{
      const saved=JSON.parse(localStorage.getItem(storage) || '[]')
      return lesson.steps.map((step,i)=>step[3]??i).filter(i=>Array.isArray(saved)&&saved.includes(i))
    }catch{return []}
  })
  const [failed,fail]=useState(false)
  function save(next:number[]){
    mark(next)
    try{localStorage.setItem(storage,JSON.stringify(next));fail(false)}catch{fail(true)}
  }
  const rows = lesson.steps.map(([title,desc,action,progress],i)=><div className="t-step" key={i}>
      <input type="checkbox" aria-label={title} disabled={!ready} checked={done.includes(progress??i)}
        onChange={e=>save(e.target.checked?[...done,progress??i]:done.filter(n=>n!==(progress??i)))}/>
      <div><b>{i+1}　{title}</b><p>{desc}</p>
        {action==='roster' && <RosterFile id={id}/>}</div>
      {action==='settings'?<button className="btn" disabled={!settings} onClick={settings}>设置向导</button>
       : action==='site'?<a className="btn" href="https://riic.autos/" target="_blank" rel="noreferrer">可露希尔 ↗</a>
       : action==='app'?<a className="btn" href="https://www.skland.com/" target="_blank" rel="noreferrer">森空岛官网 ↗</a>
       : action!=='roster' && <button className="btn" onClick={()=>open(action)}>{tabs[action]} →</button>}
    </div>)
  const visible = lesson === lessons.plan ? 4 : rows.length
  return <section className="card t-steps"><div className="card-head">
    <h2>{lesson.title} <span className="guide-counter">{done.length} / {lesson.steps.length}</span></h2>
    <button className="btn btn-sm" disabled={!done.length} onClick={()=>save([])}>重置进度</button></div>
    {lesson !== lessons.sklandGuide && lesson !== lessons.closureGuide &&
      <p className="lesson-intro">{lesson.intro}</p>}
    <progress aria-label="本节进度" value={done.length} max={lesson.steps.length}/>
    <p className="muted-small">{failed || !ready?'暂时无法保存进度。':'勾选已读步骤，进度仅保存在当前浏览器。'}</p>
    {rows.slice(0,visible)}
    {visible < rows.length && <details>
      <summary>进阶试算与联动 · 另有 {rows.length-visible} 步</summary>
      {__LOCAL_EDITION__ && <p className="muted-small">以下策略用于估算顺序、条件和用量。演练不会修改游戏内的人员或库存。</p>}
      {rows.slice(visible)}
    </details>}
    <details><summary>遇到问题</summary>{lesson.trouble.map(s=><p key={s}>{s}</p>)}</details>
  </section>
}
