import {$, api, esc, num, icon, head, modal} from './ui.js'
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
  const message=session.configured?'受邀用户可以提交计算，在个人项目库下载报告和晶体结构。':'当前为预览模式。挂载模型登记表、权重与材料数据库后可使用此功能。'
  main.innerHTML=`<div class="wrap page"><section class="panel gate">
    <span class="symbol">${icon('model',27)}</span><h1>${name}</h1><p>${message}</p>
    <div class="actions">${session.configured?'<button class="btn primary" id="enter">账号登录</button><button class="btn" id="join">使用邀请码注册</button>':''}
    <a class="text" href="#guide">查看使用教程 ${icon('arrow',16)}</a></div></section></div>`
  if(session.configured) {
    $('#enter').onclick=()=>accountPanel(session)
    $('#join').onclick=()=>accountPanel(session,true)
  }
}

export function laboratory(_arg,session,main) {
  if(!session.configured||!session.user) return gatedView(session,main,'计算工作台')
  main.innerHTML=`<div class="wrap page">
    ${head('计算工作台','个人项目 · 本机队列运行 · 每次最多 '+num(session.max_candidates)+' 个候选结构','<span class="small" id="quota"></span>')}
    <div id="bench"></div></div>`
  const q=session.user.quota
  $('#quota').textContent=`24 小时计算额度　剩余 ${q.remaining} / ${q.daily} 次`
  return workspace($('#bench'),session)
}
