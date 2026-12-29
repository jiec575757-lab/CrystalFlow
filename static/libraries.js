import {$,$$,icon,api,esc,num,head,empty,opt,table,detail,tag,bindRows,modal,notify} from './ui.js'

const searchBox=(hint)=>`<label class="search">${icon('search',18)}<input type="search" name="q" placeholder="${hint}" aria-label="${hint}"></label>`
const matchLabel={equivalent:'结构等价',same_cell_8dp:'晶胞一致',conflict:'匹配冲突',ambiguous:'存在歧义',unmatched:'未匹配'}
const systems={Cubic:'立方',Tetragonal:'四方',Orthorhombic:'正交',Hexagonal:'六方',Trigonal:'三方',Monoclinic:'单斜',Triclinic:'三斜'}
const formula=s=>esc(s).replace(/(\d+)/g,'<sub>$1</sub>')
const safeLink=url=>typeof url==='string'&&/^https?:\/\//.test(url)?`<a rel="noreferrer" target="_blank" class="link" href="${esc(url)}">查看来源 ${icon('up',15)}</a>`:''
let catalog

export function modelLibrary(arg,session,main) {
  const r=session.registry
  main.innerHTML=`<div class="wrap page">
    ${head('模型库',`${r.models} 个模型 · ${r.weights} 套权重 · ${r.bulk} 种体相物理性质 · ${r.screen_physical} 种性质支持标量筛选`)}
    <section class="panel data">
    <div class="tabs"><a href="#models" class="${arg?'':'active'}">模型总览</a><a href="#models/weights" class="${arg?'active':''}">权重与预测性质</a></div>
    <form class="toolbar">${searchBox('模型、权重、性质或筛选别名')}<select name="family" aria-label="选择模型"><option value="">所有模型</option></select>
    <select name="property" aria-label="选择性质"><option value="">所有性质</option></select>
    <label class="tick"><input type="checkbox" name="scalar">可直接筛选</label></form>
    <div class="counter"></div><div id="list">${empty('正在读取登记表…')}</div></section></div>`
  const form=$('form',main),list=$('#list')
  form.onsubmit=e=>e.preventDefault()
  async function init(){
    catalog??=await api('models')
    const {models,weights,properties}=catalog
    const families=Object.entries(models)
    form.family.insertAdjacentHTML('beforeend',families.map(([k,m])=>opt(k,m.name)).join(''))
    form.property.insertAdjacentHTML('beforeend',Object.entries(properties).sort((a,b)=>a[1].name.localeCompare(b[1].name,'zh-CN')).map(([k,p])=>opt(k,p.name)).join(''))
    const outputLabel=o=>properties[o.property_id]?.name||o.property_id
    const all=Object.entries(weights).map(([id,w])=>({...w,id,family:models[w.model],props:w.outputs.map(outputLabel)}))
    function inspect(w) {
      const m=w.family
      modal(m.name+'　/　'+w.id,`<h2>${esc(w.label)}</h2><p class="subtle wraptext">${esc(w.name)}</p>
        ${detail([['输入与输出',w.input_format+' → '+w.output_format],['材料域',w.domain],['权重版本',w.version],
        ['功能测试',w.test==='pass'?'已跑通 · 仅代表功能测试':w.test],['运行设备',w.device],['峰值内存',w.rss==null?'未记录':num(w.rss,1)+' MiB'],
        ['平均耗时',w.seconds==null?'未记录':num(w.seconds,4)+' s · '+w.timing],
        ['元素范围',m.elements?.join(' ')||'见模型卡']])}
        <h3>输出定义与单位</h3>${w.outputs.map(o=>`<div class="definition"><b>${esc(outputLabel(o))}　${esc(o.unit)}</b> ${o.screen_alias?tag(o.screen_alias):''}<p>${esc(properties[o.property_id]?.definition)}</p><small>${esc([o.field,o.method].filter(Boolean).join(' · '))}</small></div>`).join('')}
        <h3>来源与权重校验</h3><p>${esc(m.acquisition?.method)}　${safeLink(w.url||m.acquisition?.reference)}</p>
        ${detail(Object.entries(w.files||{}))}`)
    }
    function render() {
      const q=form.q.value.toLowerCase().trim()
      const filtered=all.filter(w=> (!form.family.value||form.family.value===w.model)
        &&(!form.scalar.checked||w.outputs.some(o=>o.screen_alias))
        &&(!form.property.value||w.outputs.some(o=>o.property_id===form.property.value && (!form.scalar.checked||o.screen_alias)))
        && [w.name,w.label,w.family.name,w.id,...w.props,...w.outputs.flatMap(o=>[o.property_id,o.screen_alias,o.method])].join(' ').toLowerCase().includes(q))
      const found=families.map(([id,m])=>({...m,id,weights:filtered.filter(w=>w.model===id)})).filter(m=>m.weights.length)
      $('.counter',main).textContent=`${found.length} 个模型　/　${filtered.length} 套权重`
      if(!filtered.length){list.innerHTML=empty();return}
      if(!arg) {
        list.innerHTML=table(['模型名称','权重数','主要预测性质与功能',''],found.map((m,i)=>{
          const props=[...new Set(m.weights.flatMap(w=>w.props))]
          const text=m.weights.length===1?m.weights[0].label:props.slice(0,7).join('、')+(props.length>7?' 等':'')
          return `<tr tabindex="0" data-row="${i}"><td><b>${esc(m.name)}</b></td><td>${m.weights.length}</td><td class="wraptext">${esc(text)}</td><td>${icon('right',16)}</td></tr>`
        }).join(''))
        bindRows(list,found,m=>{
          modal(m.name,`<h2>${m.weights.length} 套权重</h2><p class="subtle">${esc(m.version)}</p>${table(['权重名称','预测性质与功能'],m.weights.map((w,i)=>`<tr tabindex="0" data-row="${i}"><td class="wraptext"><b>${esc(w.name)}</b></td><td class="wraptext">${esc(w.label)}</td></tr>`).join(''))}`,true)
          bindRows($('#content'),m.weights,inspect)
        })
      } else {
        list.innerHTML=table(['模型','权重名称','预测性质与功能','筛选别名',''],filtered.map((w,i)=>`<tr tabindex="0" data-row="${i}"><td>${esc(w.family.name)}</td><td class="wraptext"><b>${esc(w.name)}</b></td><td class="wraptext">${esc(w.label)}</td><td class="wraptext">${esc(w.outputs.map(o=>o.screen_alias).filter(Boolean).join(' · ')||'—')}</td><td>${icon('right',16)}</td></tr>`).join(''))
        bindRows(list,filtered,inspect)
      }
    }
    form.oninput=render
    if(list.isConnected)render()
  }
  init()
}

export function materialLibrary(arg,session,main) {
  const d=session.database
  main.innerHTML=`<div class="wrap page">
    ${head('公共材料库',`${num(d.total)} 条结构 · ${num(d.matched)} 条严格匹配 · Materials Project ${esc(d.version)}`)}
    <section class="panel data"><form class="toolbar">${searchBox('化学式、mp-2534 或本地编号')}
    <select name="system" aria-label="晶系"><option value="">所有晶系</option>${Object.entries(systems).map(([k,v])=>opt(k,v+'晶系')).join('')}</select>
    <input name="gap" type="number" min="0" step="any" placeholder="带隙 ≥ eV" aria-label="带隙下限 eV">
    <input name="hull" type="number" min="0" step="any" placeholder="凸包 ≤ meV/atom" aria-label="凸包上限 meV/atom">
    <label class="tick"><input name="linked" type="checkbox" value="1">严格匹配</label><button class="text" type="reset">重置</button></form>
    <div class="counter">正在查询…</div><div id="list"></div><div class="pagination"></div></section>
    <p class="footnote">结构来源　${esc(d.dataset)}。带隙、凸包等 MP 性质仅关联晶胞一致或等价且无冲突的记录。缺失值显示为 —，详情另列 Matbench 历史值。</p></div>`
  const form=$('form',main),list=$('#list'),pager=$('.pagination'),counter=$('.counter')
  let current=0,timer
  form.onsubmit=e=>{e.preventDefault();update(1)}
  async function inspect(item) {
    const r=await api('materials/'+item.id)
    if(!list.isConnected)return
    const unit=(v,s)=>v==null?'—':num(v,5)+' '+s
    const hull=v=>v==null?null:v*1000
    modal((r.mp_formula||r.formula)+'　/　'+r.id,`<div class="actions">
      ${session.user?`<a class="btn primary" href="/api/materials/${r.id}?format=cif" download>${icon('down')} 下载 CIF</a>`:'<a class="btn" href="#lab/live">登录后下载 CIF</a>'}
      ${r.mp_id?`<a class="btn" target="_blank" rel="noreferrer" href="https://next-gen.materialsproject.org/materials/${esc(r.mp_id)}">${esc(r.mp_id)} ${icon('up',15)}</a>`:''}</div>
      <h3>结构与来源</h3>${detail([['本地编号',r.id],['结构匹配',matchLabel[r.match_status]||r.match_status],['晶系',systems[r.crystal_system]],['空间群',r.sg_symbol+' · '+r.sg_number],['晶胞原子数',r.natoms],['晶胞体积',unit(r.volume_a3,'Å³')],['密度',unit(r.density_g_cm3,'g/cm³')],['结构 SHA-256',r.sha]])}
      <h3>Materials Project　${esc(d.version)}</h3>${detail([['带隙',unit(r.mp_band_gap_ev,'eV')],['带隙方法',r.mp_gap_method],['形成能',unit(r.mp_formation_ev_atom,'eV/atom')],['凸包上方能量',unit(hull(r.mp_hull_ev_atom),'meV/atom')],['体积模量 VRH',unit(r.mp_bulk_vrh_gpa,'GPa')],['剪切模量 VRH',unit(r.mp_shear_vrh_gpa,'GPa')],['泊松比',r.mp_poisson],['静态相对介电常数',r.mp_epsilon_static],['折射率',r.mp_refractive_index],['最大压电系数',unit(r.mp_e_max_c_m2,'C/m²')],['德拜温度',unit(r.mp_debye_k,'K')],['磁有序',r.mp_ordering]])}
      <h3>Matbench 历史记录</h3>${detail([['形成能',unit(r.mb_formation_ev_atom,'eV/atom')],['PBE 带隙',unit(r.mb_pbe_gap_ev,'eV')],['体积模量 VRH',unit(r.mb_bulk_vrh_gpa,'GPa')],['剪切模量 VRH',unit(r.mb_shear_vrh_gpa,'GPa')],['折射率',r.mb_refractive_index]])}`)
  }
  async function update(page){
    const seq=++current
    const params=new URLSearchParams(new FormData(form))
    params.set('page',page)
    const r=await api('materials?'+params)
    if(seq!==current || !list.isConnected)return
    counter.textContent=`匹配 ${num(r.total)} 条结构`
    list.innerHTML=r.total?table(['化学式','本地编号','MP 编号','空间群','晶系','带隙 / eV','凸包 / meV·atom⁻¹',''],r.rows.map((v,i)=>`<tr tabindex="0" data-row="${i}"><td><b>${formula(v.mp_formula||v.formula)}</b></td><td>${v.id}</td><td>${esc(v.mp_id)}</td><td>${esc(v.sg_symbol)} (${v.sg_number})</td><td>${esc(systems[v.crystal_system])}</td><td>${num(v.mp_band_gap_ev)}</td><td>${num(v.mp_hull_ev_atom==null?null:v.mp_hull_ev_atom*1000,2)}</td><td>${icon('right',16)}</td></tr>`).join('')):empty()
    bindRows(list,r.rows,inspect)
    const pages=Math.ceil(r.total/20)
    pager.innerHTML=pages>1?`<button class="btn" ${r.page<=1?'disabled':''} aria-label="上一页">${icon('left',16)}</button><input aria-label="页码" type="number" value="${r.page}" min="1" max="${pages}"> / ${num(pages)} 页<button class="btn" ${r.page>=pages?'disabled':''} aria-label="下一页">${icon('right',16)}</button>`:''
    if(pages>1){
      const jump=n=>{update(n);window.scrollTo(0,0)}
      $('button:first-child',pager).onclick=()=>jump(r.page-1)
      $('button:last-child',pager).onclick=()=>jump(r.page+1)
      $('input',pager).onchange=e=>jump(Number(e.target.value)||1)
    }
  }
  form.oninput=form.onreset=()=>{clearTimeout(timer);timer=setTimeout(()=>update(1),210)}
  update(1)
  return ()=>clearTimeout(timer)
}

export function projects(arg,session,main) {
  let active=true
  main.innerHTML=empty('正在读取项目库…')
  api('projects').then(records=>{
    if(!active)return
    session.projects=records
    renderProjects(arg,session,main)
  }).catch(err=>{if(active)main.innerHTML=empty(esc(err.message))})
  return ()=>{active=false}
}

function renderProjects(arg,session,main) {
  const all=session.projects
  const records=Object.entries(all)
  main.innerHTML=`<div class="wrap page">
    ${head('项目库',`${records.length} 个独立项目 · ${records.reduce((s,[,p])=>s+p.rounds,0)} 轮筛选记录 · 任务书与归档报告`,
      session.user.admin?'<a class="btn" href="/admin">'+icon('refresh',16)+' 管理项目同步</a>':'')}
    <div class="split projects"><aside class="panel">${records.map(([id,p])=>`<a href="#projects/${id}"><span>${esc(p.title)}<small>${p.archived?'管理归档 · '+esc(p.source):esc(id)}　·　${p.rounds} 轮</small></span>${icon('right',15)}</a>`).join('')}</aside>
    <section class="panel reading"><div class="readerhead"></div><article class="report"></article></section></div></div>`
  const id=Object.hasOwn(all,arg)?arg:records[0]?.[0]
  if(!id){
    main.innerHTML=`<div class="wrap page"><section class="panel gate"><h1>个人项目库</h1>
      <p>完成筛选并通过核验的项目会在这里归档。进行中的项目可在工作台查看。</p>
      <a class="btn primary" href="#lab/live">打开计算工作台 ${icon('arrow')}</a></section></div>`
    return
  }
  const p=all[id]
  const bar=$('.readerhead'),article=$('article')
  $(`.projects aside a[href="#projects/${id}"]`).classList.add('active')
  bar.innerHTML=`<select aria-label="选择报告">${p.files.map(f=>opt(f.id,f.name)).join('')}</select>`
  if(p.files.some(f=>f.id==='统一筛选报告.md')){
    bar.insertAdjacentHTML('beforeend',`<a class="btn" href="/api/projects/${id}/download/report" download>下载统一报告</a>`)
  }
  if(p.bundle)bar.insertAdjacentHTML('beforeend',`<a class="btn" href="/api/projects/${id}/download/bundle" download>${icon('down',15)} 结构包</a>`)
  const select=$('select',bar)
  const first=p.files.find(f=>f.id==='统一筛选报告.md')
    ||p.files.find(f=>f.id.includes('放宽初筛'))
    ||p.files.find(f=>f.id==='report.md')
    ||p.files[0]
  select.value=first.id
  select.onchange=async()=>{
    const file=select.value
    article.innerHTML=empty('正在载入报告…')
    const response=await api(`projects/${id}?file=${encodeURIComponent(file)}`)
    if(select.value===file)article.innerHTML=response.html
  }
  select.onchange()
}
