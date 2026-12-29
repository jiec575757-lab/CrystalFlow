import {$, $$, api, empty, esc, head, icon, num, table, tag} from './ui.js'

const main = $('#main')
const dateTime = seconds => seconds ? new Date(seconds*1000).toLocaleString('zh-CN', {
  month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', second:'2-digit', hour12:false
}) : '尚未同步'
let view = 0

function note(message, error=false) {
  const field = $('#feedback')
  if (!field) return
  field.classList.toggle('error', error)
  field.textContent = message
}

function reportError(error) {
  if ([401,403].includes(error.status)) {
    route()
    return
  }
  note(error.message, true)
}

async function run(button, work) {
  if (button.disabled) return
  const current = view
  button.disabled = true
  note('')
  try {
    await work()
  } catch (error) {
    if (current === view) reportError(error)
  } finally {
    button.disabled = false
  }
}

function signIn(activate) {
  main.innerHTML = `<section class="panel">
    <h1>管理员登录</h1>
    <div class="tabs">
      <a href="#login" class="${activate?'':'active'}">密码登录</a>
      <a href="#activate" class="${activate?'active':''}">首次激活</a>
    </div>
    <form class="auth-form">
      ${activate?'<p class="small">使用服务器签发的一次性激活码，设置管理员密码。</p>':''}
      <label>管理员账号<input name="name" required autocomplete="username" minlength="3" maxlength="32" placeholder="输入管理员账号"></label>
      ${activate?'<label>一次性激活码<input type="password" name="code" required maxlength="128" autocomplete="off" placeholder="见本机首次登录文件"></label>':''}
      <label>${activate?'设置密码':'密码'}<input type="password" name="password" required minlength="12" maxlength="128"
        autocomplete="${activate?'new-password':'current-password'}" placeholder="${activate?'至少 12 个字符':'输入登录密码'}"></label>
      ${activate?'<label>确认密码<input name="repeat" type="password" required maxlength="128" autocomplete="new-password" placeholder="再次输入密码"></label>':''}
      <p class="form-error" role="alert"></p>
      <button class="btn primary">${activate?'激活并登录':'登录管理后台'} ${icon('arrow',17)}</button>
    </form>
  </section>`
  const form = $('form', main)
  form.onsubmit = async event => {
    event.preventDefault()
    const data = Object.fromEntries(new FormData(form))
    const error = $('.form-error',form)
    if (activate && data.password !== data.repeat) {
      error.textContent = '两次输入的密码不一致。'
      return
    }
    delete data.repeat
    const submit = $('button', form)
    submit.disabled = true
    error.textContent = ''
    try {
      await api(activate?'auth/activate':'auth/login', data)
      form.reset()
      if (['#login','#activate'].includes(location.hash)) history.replaceState(null,'','/admin')
      await route()
    } catch (err) {
      error.textContent = err.message
      submit.disabled = false
    }
  }
}

function summary(items) {
  return `<section class="panel summary">${items.map(([symbol,label,value,style=''])=>
    `<div><span class="caption-label">${icon(symbol,16)} ${label}</span><b class="${style}">${value}</b></div>`
  ).join('')}</section>`
}

function projectTable(projects) {
  const labels = ['筛选项目','轮次','入围结构','正对照召回率','负对照入围率','候选池压缩率','归档文件']
  const rows = Object.entries(projects).map(([key,project]) => {
    const url = '/#projects/'+encodeURIComponent(key)
    const values = [project.rounds, num(project.structures), ...project.metrics]
    return `<tr>
      <td><a class="project-name" href="${url}"><span>${String(project.number).padStart(2,'0')}</span>${esc(project.title)}</a></td>
      ${values.map((value,i)=>`<td data-label="${labels[i+1]}">${esc(value)}</td>`).join('')}
      <td><a class="link" href="${url}">读报告</a>
        <a class="link" download href="/api/projects/${encodeURIComponent(key)}/download/bundle" aria-label="下载${esc(project.title)}入围结构">${icon('down',14)} 结构包</a></td>
    </tr>`
  }).join('')
  return rows?`<div class="project-table">${table(labels, rows)}</div>`:empty('同步后可在这里查看最终报告、历轮记录和入围结构。')
}

function showProjects(data) {
  const list = Object.values(data.projects)
  const expected = data.sources.length
  const ready = data.configured && expected > 0
  const matched = list.filter(p=>data.sources.includes(p.source)).length
  const rounds = list.reduce((total,p)=>total+p.rounds,0)
  const count = list.reduce((total,p)=>total+p.structures,0)
  const button = `<button class="btn primary" id="sync" ${ready?'':'disabled'}>${icon('refresh',17)} ${ready?'同步全部 '+expected+' 个项目':'等待配置同步清单'}</button>`
  main.innerHTML = head('项目同步','将本机筛选结果同步至管理员项目库，仅管理员可见。',button)
    + '<div class="flash" id="feedback" role="status"></div>'
    + summary([['folder','清单内已同步',`${matched} <small>/ ${expected}</small>`],
               ['layers','归档筛选轮次',num(rounds)], ['cube','入围结构总数',num(count)],
               ['refresh','最近核对',dateTime(data.checked),'stamp']])
    + `<section class="panel data">
      <div class="sectionhead"><h2>项目归档</h2><a href="/#projects">打开项目库 ${icon('arrow',16)}</a></div>
      ${projectTable(data.projects)}
    </section>
    <p class="small">三项指标取自统一报告的最终筛选结果。结构数按项目累加，跨项目可能重复。</p>`
  if (!ready) note('请在服务器配置项目根目录和同步清单。',true)
  if (data.result) {
    const {added,updated,unchanged}=data.result
    note(`同步完成。新增 ${added} 个，更新 ${updated} 个，内容相同 ${unchanged} 个。`)
  }
  const sync = $('#sync')
  sync.onclick = () => run(sync, async () => {
    const label = sync.innerHTML
    sync.textContent = '正在校验报告与结构包…'
    try {
      const result = await api('admin/sync',{})
      if (sync.isConnected) showProjects(result)
    } finally {
      sync.innerHTML = label
    }
  })
}

function showAccounts(data, issued) {
  const rows = data.users.map(user=>`<tr>
    <td>${esc(user.name)}</td><td>${user.admin?'管理员':'计算账号'}</td>
    <td>${user.enabled?tag('可用','green'):tag('已停用','gray')}</td>
    <td>${num(user.used)}</td>
    <td>${user.admin?user.daily:`<form class="quota" data-id="${user.id}">
      <input type="number" aria-label="${esc(user.name)} 的每日额度" name="daily" min="0" max="1000" required value="${user.daily}">
      <button class="text">保存</button></form>`}</td>
    <td>${user.admin?'—':`<button class="text toggle" data-id="${user.id}" data-enabled="${user.enabled}">${user.enabled?'停用':'恢复'}</button>`}</td>
  </tr>`).join('')
  const invitations = data.invitations.map(item=>`<tr><td>#${item.id}</td><td>${dateTime(item.expires)}</td>
    <td><button class="text revoke" data-id="${item.id}">撤销邀请</button></td></tr>`).join('')
  main.innerHTML = head('账号与邀请','管理受邀计算账号及其滚动 24 小时额度。')
    + '<div class="flash" id="feedback" role="status"></div>'
    + `<section class="panel data">
      <div class="sectionhead"><h2>账号</h2><span class="small">停用时注销该账号的所有登录会话</span></div>
      ${table(['账号','角色','状态','已提交','每日额度','操作'],rows)}
    </section>
    <section class="panel data">
      <div class="sectionhead"><h2>待用邀请</h2>
        <form class="issue"><label>有效期<input type="number" name="hours" min="1" max="720" value="72" required>小时</label>
        <button class="btn primary">签发邀请码</button></form>
      </div>
      <div id="issued" role="status"></div>
      ${invitations?table(['编号','到期时间','操作'],invitations):empty('暂无待用邀请')}
    </section>`
  if (issued) {
    $('#issued').innerHTML = `<p>邀请 #${issued.id} 仅显示一次，请复制后私下交给受邀人。</p>
      <input aria-label="新邀请码" readonly><button class="text">复制</button>`
    const code = $('#issued input')
    code.value = issued.code
    $('#issued button').onclick = async event => {
      code.select()
      try {
        await navigator.clipboard.writeText(code.value)
        event.target.textContent = '已复制'
      } catch {
        note('已选中邀请码，请手动复制。')
      }
    }
  }
  function update(button,path,body,message) {
    run(button, async () => {
      const result = await api('admin/'+path,body)
      if (!button.isConnected) return
      if (result.code) {
        showAccounts({...data,invitations:[{id:result.id,expires:result.expires},...data.invitations]},result)
      } else {
        const fresh = await api('admin/accounts')
        if (button.isConnected) {
          showAccounts(fresh)
          note(message)
        }
      }
    })
  }
  $('.issue').onsubmit = event => {
    event.preventDefault()
    const form = event.currentTarget
    update($('button',form),'invitations',{hours:form.elements.hours.valueAsNumber})
  }
  $$('.quota').forEach(form=>form.onsubmit = event => {
    event.preventDefault()
    update($('button',form),'accounts/'+form.dataset.id,{daily:form.elements.daily.valueAsNumber},'已更新每日额度。')
  })
  $$('.toggle').forEach(button=>button.onclick = () => {
    const enabled = button.dataset.enabled==='0'
    if (!enabled && !confirm('停用该计算账号并注销其登录会话？')) return
    update(button,'accounts/'+button.dataset.id,{enabled},enabled?'账号已恢复。':'账号已停用。')
  })
  $$('.revoke').forEach(button=>button.onclick = () => {
    if (confirm('撤销这份未使用的邀请？')) update(button,`invitations/${button.dataset.id}/revoke`,{},'邀请已撤销。')
  })
}

function showResources(data) {
  const gib = bytes => num(bytes/1024**3,1)
  const rows = data.jobs.map(job=>`<tr><td>#${job.id}</td><td>${esc(job.name)}</td><td>${esc(job.project)}</td>
    <td>${dateTime(job.created)}</td><td>${job.status==='running'?tag('运行中','green'):tag('排队中')}</td></tr>`).join('')
  const devices = data.devices.map(gpu=>`<span>${esc(gpu.name)}　负载 ${gpu.load}%　显存 ${num(gpu.used)} / ${num(gpu.total)} MiB</span>`)
  main.innerHTML = head('计算资源','服务器当前负载与任务队列 · '+dateTime(data.checked),
    `<button class="btn" id="refresh">${icon('refresh',16)} 刷新</button>`)
    + '<div class="flash" id="feedback" role="status"></div>'
    + summary([['chart','CPU 利用率',data.cpu+'%'],['layers','内存占用',`${gib(data.ram.used)} <small>/ ${gib(data.ram.total)} GiB</small>`],
      ['model','可读 GPU 数量',data.devices.length||'—'],['flow','运行与排队',`${data.jobs.length} <small>/ ${data.capacity}</small>`]])
    + `<section class="panel data"><div class="sectionhead"><h2>计算设备</h2></div>
      <div class="devices"><span>CPU　${num(data.cores)} 逻辑核心</span>${devices.join('')||'<span>GPU 指标暂不可用</span>'}</div></section>
      <section class="panel data"><div class="sectionhead"><h2>任务队列</h2></div>
      ${rows?table(['任务','账号','项目','提交时间','状态'],rows):empty('当前没有排队或运行中的任务。')}</section>`
  const button = $('#refresh')
  button.onclick = () => run(button,async()=>{
    const data = await api('admin/resources')
    if (button.isConnected) showResources(data)
  })
}

async function route() {
  const current = ++view
  const hash = location.hash.slice(1)
  const pages = {projects:showProjects, accounts:showAccounts, resources:showResources}
  const page = Object.hasOwn(pages,hash)?hash:'projects'
  main.innerHTML = '<div class="loading">正在读取管理信息…</div>'
  try {
    const {user} = await api('auth/me')
    if (current !== view) return
    $('nav').hidden = !user?.admin
    $('#logout').hidden = !user
    main.classList.toggle('signin',!user?.admin)
    if (!user) return signIn(hash==='activate')
    if (!user.admin) {
      main.innerHTML = `<section class="panel"><h1>需要管理员权限</h1>
        <p class="limited">${esc(user.name)} 是普通计算账号。请退出后使用管理员账号登录。</p>
        <a class="btn" href="/#lab/live">返回计算工作台</a></section>`
      return
    }
    $$('nav a').forEach(link=>link.classList.toggle('active',link.hash==='#'+page))
    const data = await api('admin/'+page)
    if (current===view) pages[page](data)
  } catch (err) {
    if (current===view) main.innerHTML = `<div class="empty">${esc(err.message)}　<a class="link" href="/admin">重试</a></div>`
  }
}

$('#logout').onclick = async () => {
  try {
    await api('auth/logout',{})
    location.replace('/admin')
  } catch (error) {
    if (error.status===401) location.replace('/admin')
    else alert(error.message)
  }
}
window.addEventListener('hashchange',route)
window.addEventListener('pageshow',event=>{ if (event.persisted) route() })
route()
