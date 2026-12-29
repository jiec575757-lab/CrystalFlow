import {$,$$,icon,esc,num,pct,api,metrics,steps,head,notify} from './ui.js'
import {mountCrystal} from './crystal.js'
import {modelLibrary,materialLibrary,projects} from './libraries.js'
import {laboratory,accountPanel,gatedView,compactTrace} from './lab.js'

const main=$('#main')
let session,dispose
$('#guideLink').insertAdjacentHTML('afterbegin',icon('book',17))
$('#close').innerHTML=icon('close',21)
$('#close').onclick=()=>$('#drawer').close()
$('#drawer').onclick=e=>{if(e.target===$('#drawer'))$('#drawer').close()}
window.addEventListener('unhandledrejection',e=>notify(e.reason?.message||'请检查本地服务连接'))

function home() {
  const {registry:r,database:d,defaults}=session
  const stats=[['model','模型',r.models,'models'],['layers','模型权重',r.weights,'models/weights'],
    ['database','公共材料',d.total,'materials'],['chart','可筛选性质',r.screen_physical,'models/weights']]
  main.innerHTML=`<section class="hero">
    <div class="wrap intro"><div class="herotext">
      <div class="eyebrow">CRYSTAL MATERIALS DESIGN</div>
      <h1>无机晶体高通量筛选</h1>
      <p>用经典材料检验方案，结合贝叶斯优化筛选候选晶体。</p>
      <div class="actions"><a class="btn primary" href="#lab/live">计算工作台 ${icon('arrow',19)}</a>
      <a class="btn" href="#lab">${icon('chart',18)} 优化演示</a></div>
    </div>
    <figure class="visual">
      <canvas tabindex="0" title="拖动旋转晶体，使用左右按钮切换晶相"></canvas>
      <figcaption><div class="caption"></div><div class="legend"></div>
        <div class="arrows"><button class="prev" aria-label="上一晶相">${icon('left',15)}</button><button class="next" aria-label="下一晶相">${icon('right',15)}</button></div>
      </figcaption>
    </figure></div>
  </section>
  <div class="wrap dashboard">
    ${session.configured?`<section class="panel stats">${stats.map(([i,label,n,url])=>`<a href="#${url}">
      <span class="symbol">${icon(i,26)}</span><span><span class="small">${label}</span><b>${num(n)}</b></span>${icon('up',16)}</a>`).join('')}</section>`:'<section class="panel">教学模式 · 已载入合成对照样例，尚未挂载计算资源。</section>'}
    <section class="panel workflow">
      <div class="sectionhead"><h2>筛选工作流</h2><a href="#guide">步骤说明 ${icon('arrow',16)}</a></div>
      <div class="flow">${steps.map(([i,t],n)=>`<a href="#guide/${n}" class="${n===3?'selected':''}"><span>${icon(i,26)}</span><b>${t}</b>${n<6?icon('arrow',20):''}</a>`).join('')}
      <a class="loop" href="#lab"><span>${icon('refresh',14)} 贝叶斯优化 · 换模与调参</span></a></div>
    </section>
    <div class="homegrid">
      <section class="panel"><div class="sectionhead"><h2>初筛评估标准</h2><a href="#guide/3">指标定义 ${icon('tune',16)}</a></div>
        <div class="standards">${metrics.map(([label,key,limit,sign])=>`<a href="#guide/3"><span>${label}</span><b>${sign} ${pct(defaults[limit])}</b>
          <span class="track ${key}"><i style="width:${100*defaults[limit]}%"></i></span></a>`).join('')}</div>
      </section>
      <section class="panel"><div class="sectionhead"><h2>贝叶斯优化</h2><a href="#lab">逐轮查看 ${icon('arrow',16)}</a></div>
        <p class="small">合成示例 · 各轮正对照召回率</p>
        ${compactTrace(session.tutorial)}
      </section>
    </div>
  </div>`
  return mountCrystal($('.visual'))
}

function guide(arg) {
  const n=steps[Number(arg)]?Number(arg):0
  const [i,t,lead,desc]=steps[n]
  main.innerHTML=`<div class="wrap page">
    ${head('使用教程','从需求定义到候选结构，按七个步骤使用无机晶体设计 Skill。','<a class="btn primary" href="#lab/live">计算工作台 '+icon('arrow')+'</a>')}
    <div class="split guide"><aside class="panel">${steps.map(([i,t],j)=>`<a class="${j===n?'active':''}" href="#guide/${j}">${icon(i,20)}${t}</a>`).join('')}</aside>
      <div class="panel prose">
        <span class="symbol">${icon(i,25)}</span><h2>${t}</h2><h3>${lead}</h3><p>${desc}</p>
        ${n===0?'<p>在「计算工作台」新建项目，选择「全自动筛选」。输入应用需求或指标表，助手匹配模型，从本地 MP 库核对晶相、正负对照和参考值，拟定取材范围、门槛和排序。右侧可以暂停接管，编辑条件、锁定权重、刷新 MP 对照或仅测试当前方案。</p><p>左侧默认「贝叶斯优化 · TPE」。留空点「继续自动优化」可续用开发记录，输入新要求会重新拟定方案。也可切换到「逐项调整」，按错项逐个换模型、调整建议门槛。</p><p>访客可查看教学演示。使用一次性邀请码注册后，即可提交计算，并在个人项目库下载统一筛选报告及结构包。</p><p>登录后可在「决策助手」中查看可用模型。已开通 CMSG 的账号默认使用 gpt-6.3-astra 拟案，也可手选本机助手。逐项调整可由 Astra 选择下一版，贝叶斯选参和材料计算在本机执行。</p>':''}
        ${n===3?metrics.map(([label,key,limit,sign,formula,description])=>`<div class="definition"><b>${label}　${sign} ${pct(session.defaults[limit])}</b><p>${formula}</p><small>${description}</small></div>`).join('')+
          '<p>每个阶段按全部达标结构统计，排名仅用于展示。正、负对照至少各一例。缺少任一组、计分晶相待核，或待核数量可能使压缩率跌破下限时，判为证据不足。参照相单列保留率。用于调参的材料只支持开发回测，独立验收另留样本。</p>'+
          '<h3>贝叶斯优化与独立盲测</h3><p>按化学式预留独立盲组，目标为 3 正、4 负。保留原对照，尽可能把开发组补至 6 正、8 负。先测原方案，未通过再联合选择兼容模型和建议阈值。每次最多 6 轮开发回测，预算用完可续跑。明确的物理要求、锁定权重、取材范围和三项验收线固定。</p>'+
          '<p>全自动运行时，开发组达标后只盲测一次。盲组正、负各至少 2 个，三项通过才正式建池。盲测或正式复核失败即封存，新研究需另留盲组。</p>'+
          '<h3>手动选择已测方案</h3><p>「继续优化」仅追加前测。也可从运行记录选用任一已测版本，点击「下一步 · 确定方案」，核对后按选定的模型和门槛正式筛选，再对达标者排序。结果在新轮次中标为探索性，报告保留原成绩、独立盲测状态和待核项。MP 样本可能与模型训练数据重合，小样本成绩只用于评估本项目初筛。</p>':''}
        <div class="actions">${n?`<a class="btn" href="#guide/${n-1}">${icon('left')} 上一步</a>`:''}
          ${n===6?'<a class="btn primary" href="#projects">浏览项目库</a>':`<a class="btn primary" href="#guide/${n+1}">下一步　${steps[n+1][1]} ${icon('right')}</a>`}</div>
      </div>
    </div>
    <div class="panel lessons"><h2>动手调试</h2><div class="lessonsgrid">
      <a href="#lab/1"><strong>测量基线 ${icon('arrow',16)}</strong><p>检查正对照遗漏和负对照误入，理解达标条件的影响。</p></a>
      <a href="#lab"><strong>多目标 TPE ${icon('arrow',16)}</strong><p>比较各轮所用的模型、阈值与三项验收指标。</p></a>
      <a href="#lab/live"><strong>提交计算 ${icon('arrow',16)}</strong><p>登录后可新建项目，选择全自动筛选或手动编辑方案。</p></a>
    </div></div>
  </div>`
}

function route() {
  if(dispose)dispose()
  dispose=null
  $('#drawer').close()
  const [page,arg]=location.hash.slice(1).split('/')
  const views={home,guide,models:modelLibrary,materials:materialLibrary,projects,lab:laboratory}
  const name=Object.hasOwn(views,page)?page:'home'
  $$('nav a,#guideLink').forEach(a=>a.classList.toggle('active',a.hash===(name==='lab'&&arg==='live'?'#lab/live':'#'+name)))
  window.scrollTo(0,0)
  if(name==='projects'&&!session.user)return gatedView(session,main,'个人项目库')
  if(!session.configured&&['models','materials'].includes(name))return gatedView(session,main,'计算资源')
  dispose=views[name](arg,session,main)
}
try {
  const [data,tutorial]=await Promise.all([api('summary'),api('tutorial')])
  session={...data,tutorial}
  $('#online').textContent=session.user?.name||'登录 / 注册'
  $('#online').onclick=()=>accountPanel(session)
  if(!session.configured&&!session.user) $('#online').hidden=true
  window.addEventListener('hashchange',route)
  route()
} catch(error) {
  $('#online').textContent='连接异常'
  main.innerHTML=`<div class="wrap loading">${esc(error.message)} <a class="link" href="/">重新连接</a></div>`
}
