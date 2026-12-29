import {$, api, esc, pct, num, icon, head, metrics, modal} from './ui.js'
import {workspace} from './workspace.js'

export function accountPanel(session, register=false) {
  if (session.user) {
    const {name,quota}=session.user
    modal('计算账号',`<h2>${esc(name)}</h2>
      <p class="subtle">过去 24 小时内还可提交 ${quota.remaining} / ${quota.daily} 次计算。每个账号最多保存 ${quota.projects} 个项目。</p>
      <div class="actions auth-footer"><a class="btn" href="#projects" id="my-projects">我的项目</a>
      ${session.user.admin?'<a class="btn primary" href="/admin">管理后台</a>':''}
      <button class="btn" id="logout">退出登录</button></div>`)
    $('#my-projects').onclick=()=>$('#drawer').close()
    $('#logout').onclick=async()=>{
      await api('auth/logout',{})
      location.reload()
    }
    return
  }
  modal(register?'使用邀请注册':'登录计算工作台',`<form class="auth-form">
    ${register?'<label>一次性邀请码<input name="code" autocomplete="off" required maxlength="128" placeholder="由平台管理员签发"></label>':''}
    <label>账号<input name="name" required minlength="3" maxlength="32" pattern="[a-zA-Z0-9_\\-]{3,32}" autocomplete="username" placeholder="3–32 位字母、数字、短横线或下划线"></label>
    <label>密码<input name="password" type="password" required minlength="12" maxlength="128" autocomplete="${register?'new-password':'current-password'}" placeholder="至少 12 个字符"></label>
    <p class="form-error" role="alert"></p>
    <div class="actions"><button class="btn primary" type="submit">${register?'注册并登录':'登录'} ${icon('arrow',16)}</button>
    <button class="text" type="button" id="toggle-auth">${register?'已有账号，直接登录':'使用邀请码注册'}</button></div>
    <p class="small">个人项目、计算记录和筛选报告保存在运行此站点的服务器上。</p>
    ${register?'':'<a class="link" href="/admin">管理员登录 '+icon('arrow',15)+'</a>'}
  </form>`)
  $('#toggle-auth').onclick=()=>accountPanel(session,!register)
  const form=$('.auth-form')
  form.onsubmit=async e=>{
    e.preventDefault()
    const submit=$('button[type=submit]',form)
    submit.disabled=true
    try {
      await api('auth/'+(register?'register':'login'),Object.fromEntries(new FormData(form)))
      if (!location.hash.startsWith('#projects')&&location.hash!=='#lab/live') location.hash='#lab/live'
      location.reload()
    } catch (err) {
      $('.form-error',form).textContent=err.message
      submit.disabled=false
    }
  }
}

export function gatedView(session,main,name) {
  const message=session.configured?'受邀用户可以提交计算，在个人项目库下载报告和晶体结构。':'教学实例已启动。挂载模型登记表、权重与材料数据库后可使用此功能。'
  main.innerHTML=`<div class="wrap page"><section class="panel gate">
    <span class="symbol">${icon('model',27)}</span><h1>${name}</h1><p>${message}</p>
    <div class="actions">${session.configured?'<button class="btn primary" id="enter">账号登录</button><button class="btn" id="join">使用邀请码注册</button>':''}
    <a class="text" href="#lab">查看贝叶斯优化演示 ${icon('arrow',16)}</a></div></section></div>`
  if(session.configured) {
    $('#enter').onclick=()=>accountPanel(session)
    $('#join').onclick=()=>accountPanel(session,true)
  }
}

export function compactTrace(data) {
  return `<div class="mini-trace">${data.rounds.map(r=>`<a href="#lab/${r.number}">
    <small>${esc(r.engine.split(' · ').at(-1))}</small>
    <strong>${pct(r.quality.recall)}</strong>
    <span style="--ratio:${r.quality.recall*100}%"></span></a>`).join('')}</div>`
}

function demonstration(data,main,arg) {
  const current=data.rounds.find(r=>String(r.number)===arg)||data.rounds.at(-1)
  const q=current.quality
  const engine=current.engine.split(' · ').at(-1)
  const selected=new Set(current.selected)
  const scores=data.scores[current.model]
  const min=q.limits
  const explanations=[
    '按原方案计算基线分数，记录正对照遗漏和负对照误入。',
    '在允许的范围内探索另一组参数，补充第一轮观测。',
    'TPE 利用前两轮的实测结果，联合选择模型和初筛阈值。'
  ]
  main.innerHTML=`<div class="wrap page bo">
    ${head('贝叶斯优化','合成教学样例 · 6 个正对照，8 个负对照 · 固定前 '+data.top+' 名','<a class="btn primary" href="#lab/live">计算工作台 '+icon('arrow')+'</a>')}
    <div class="bo-grid"><section class="panel rounds"><h2>开发回测</h2>
    <p class="small">Optuna ${esc(data.version)} · 种子 ${data.seed}</p>
    ${data.rounds.map(r=>`<a href="#lab/${r.number}" class="${r===current?'selected':''}">
      <span>第 ${r.number} 轮　${esc(r.engine.split(' · ').at(-1))}</span>
      <small>模型 ${esc(r.model)}　分数 ≥ ${r.threshold}</small>
      ${icon('right',17)}</a>`).join('')}
    <p class="subtle">${explanations[Math.min(2,current.number-1)]}</p></section>
    <section class="panel bo-readout"><div class="sectionhead"><h2>${esc(engine)} · 模型 ${current.model}</h2>
      <b class="${q.status==='passed'?'pass':'review'}">${q.status==='passed'?'三项通过':'需继续优化'}</b></div>
      <div class="bo-metrics">${metrics.map(([label,key,bound,sign])=>`<div>
        <span>${label}</span><b class="${q.checks[key]?'pass':'review'}">${pct(q[key])}</b>
        <small>验收线 ${sign} ${pct(min[bound])}</small></div>`).join('')}</div>
      <div class="sectionhead"><h3>预测分数与入围结果</h3><small>${q.shortlisted} / ${q.total} 入围</small></div>
      <div class="bo-chart"><div class="threshold" style="bottom:${current.threshold}%"><span>${current.threshold}</span></div>
        ${scores.map((score,i)=>`<div class="score ${i<6?'positive':'negative'} ${selected.has(i)?'chosen':''}" style="height:${score}%" title="${i<6?'正对照':'负对照'} · ${score} 分 · ${selected.has(i)?'入围':'未入围'}">
          <b>${score}</b><small>${i<6?'P'+(i+1):'N'+(i-5)}</small></div>`).join('')}</div>
      <div class="bo-key"><span>正对照 P</span><span>负对照 N</span><small>实色为入围，虚线为阈值</small></div>
    </section></div>
    <section class="panel bo-note"><h2>从开发回测到正式筛选</h2>
      <p>教学样例只演示开发组选点，分数来自两列固定的合成数据。实际项目会先按化学式预留盲组，基线未达标时再探索兼容模型、建议阈值和排序权重。用户指定的物理指标、入围名额和三项验收线固定。</p>
      <p>全自动运行通过开发回测后，冻结方案并在独立盲组验收一次。也可继续优化，或选定历史版本开展探索性正式筛选。<a class="link" href="#guide/3">查看三项指标与验收规则 ${icon('arrow',15)}</a></p>
    </section></div>`
}

export function laboratory(arg,session,main) {
  if(arg!=='live') {
    demonstration(session.tutorial,main,arg)
    return
  }
  if(!session.configured||!session.user) return gatedView(session,main,'计算工作台')
  main.innerHTML=`<div class="wrap page">
    ${head('计算工作台','个人项目 · 本机队列运行 · 每次最多 '+num(session.max_candidates)+' 个候选结构','<span class="small" id="quota"></span>')}
    <div id="bench"></div></div>`
  const q=session.user.quota
  $('#quota').textContent=`24 小时计算额度　剩余 ${q.remaining} / ${q.daily} 次`
  return workspace($('#bench'),session)
}
