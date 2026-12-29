import {$,$$,api,esc,icon,num,pct,metrics,tag,opt,modal,notify,empty} from './ui.js'

const working=s=>['planning','testing','screening'].includes(s.status)
const done=s=>s.status==='complete'
const chosen=(options,value)=>options.map(([key,text])=>`<option value="${esc(key)}" ${value===key?'selected':''}>${esc(text)}</option>`).join('')
const field=(name,label,value,type='text')=>`<label>${label}<input name="${name}" type="${type}" ${type==='number'?'step="any"':''} value="${esc(value??'')}"></label>`
const stages=['提出需求','设计方案','经典材料测试','正式筛选','生成报告']
const statusName={draft:'草稿',planning:'规划中',testing:'前测中',ready:'待正式筛选',blocked:'待调整',screening:'筛选中',failed:'已中断',complete:'已归档'}

function track(state) {
  const current=state?({draft:1,planning:state.pilot?2:1,testing:2,ready:3,blocked:state.final?3:2,screening:state.publishing?4:3,failed:state.retry==='screen'?3:2,complete:5})[state.status]:0
  return `<ol class="run-track">${stages.map((name,i)=>`<li class="${i<current?'done':i===current?'here':''}"><span>${i<current?'✓':i+1}</span>${name}</li>`).join('')}</ol>`
}

const remoteNotice='CMSG 将接收项目名、本次需求、已选指标和模型目录摘要，调用可能计费。'
const optimizers=[['tpe','贝叶斯优化 · TPE'],['stepwise','逐项调整 · AI / 规则']]
function budget(assistant,provider,optimizer) {
  if(optimizer==='tpe')return `每次最多 ${assistant.max_rounds} 轮开发回测。本机联合选参，独立盲测通过后建池。`+
    (provider==='cmsg'?'仅拟定方案时，'+remoteNotice:'')
  const bound=`每次最多 ${assistant.max_rounds} 轮前测。`
  return bound+(provider==='cmsg'
    ?`CMSG 最多调用 ${assistant.max_calls} 次，接收项目名、需求、模型与方案摘要及匿名指标，可能计费。`
    :'本机识别需求，按 Skill 规则选用兼容权重与备选判据。')
}
function assistants(assistant) {
  const local=opt('local',assistant.local.available?'本机 Qwen · 4B':'本机规则助手')
  const cloud=assistant.cmsg
  if(cloud.configured)return opt('cmsg','CMSG · '+cloud.model)+local
  return local
}

function newProject(create,assistant,provider,demo=false) {
  modal('新建筛选项目',`<form id="new-project" class="project-form">
    <label>项目名称<input name="name" required maxlength="90" placeholder="例如 高 κ 栅介质筛选"></label>
    <div class="plan-grid">
      <label>启动方式<select name="kind">${chosen([['autopilot','全自动筛选'],['auto','仅拟定方案'],['blank','空白方案 · 手动设置'],['demo','光电半导体 · 四个已知晶相']],demo?'demo':'autopilot')}</select></label>
      <label id="create-assistant">决策助手<select name="provider">${assistants(assistant)}</select></label>
      <label id="create-optimizer">优化策略<select name="optimizer">${chosen(optimizers,'tpe')}</select></label>
    </div>
    <label>材料需求与建议筛选指标<textarea name="message" rows="6" maxlength="3000" placeholder="可粘贴整段需求或指标表。例如，面向二维晶体管筛选氧化物栅介质，静态介电常数 ≥ 25，HSE 带隙 ≥ 4 eV，凸包上方能量 ≤ 50 meV/atom。"></textarea></label>
    <p class="small" id="kind-help"></p>
    <div class="actions"><span role="status" class="small" id="create-status"></span><button class="btn primary">创建项目 ${icon('arrow',16)}</button></div>
  </form>`)
  const form=$('#new-project')
  form.elements.provider.value=provider
  let saved=null
  const showHelp=()=>{
    const {kind,provider,optimizer}=form.elements
    $('#create-assistant').hidden=!['autopilot','auto'].includes(kind.value)
    $('#create-optimizer').hidden=kind.value!=='autopilot'
    $('button',form).textContent=kind.value==='autopilot'?'创建并全自动运行':'创建项目'
    const local=assistant.local.available?'本机 Qwen 识别需求，平台按模型库核对指标和单位。':'当前使用本机规则提取明确指标。'
    $('#kind-help').textContent={
      autopilot:'助手拟定方案并匹配 MP 对照，明确的物理目标与验收线固定。'+budget(assistant,provider.value,optimizer.value),
      auto:(provider.value==='cmsg'?remoteNotice:local)+'识别后从本地 MP 库匹配晶相，生成候选范围、多目标标准和正负对照，核对后采用。',
      blank:'保留需求原文，创建后在「编辑方案」中手动设置全部指标和对照。',
      demo:'载入已登记四个晶相的光电半导体示例，可继续调整方案。'
    }[kind.value]
  }
  const populate=()=>{
    const {kind,name,message}=form.elements
    if(kind.value==='demo'){
      saved={name:name.value,message:message.value}
      name.value='Ga–In–As–P 光电半导体筛选'
      message.value='面向室温光电器件，筛选 GaAs、InP 等晶相。带隙 1–2 eV，体积模量至少 50 GPa。'
    }else if(saved){
      name.value=saved.name
      message.value=saved.message
      saved=null
    }
    showHelp()
  }
  form.elements.kind.onchange=populate
  form.elements.provider.onchange=showHelp
  form.elements.optimizer.onchange=showHelp
  populate()
  form.onsubmit=async e=>{
    e.preventDefault()
    const data=Object.fromEntries(new FormData(form))
    const submit=$('button',form)
    if(submit.disabled)return
    const status=$('#create-status',form)
    status.textContent=data.kind==='auto'?'正在识别需求、匹配权重与 MP 对照…':'正在创建…'
    for(const el of form.elements)el.disabled=true
    try{
      await create(data)
      if(form.isConnected)$('#drawer').close()
    }catch(err){notify(err.message)}finally{
      status.textContent=''
      for(const el of form.elements)el.disabled=false
    }
  }
}

function ruleText(t) {
  const unit=t.unit==='1'?'':' '+t.unit
  const bounds=[t.min!=null?'≥ '+t.min+unit:'',t.max!=null?'≤ '+t.max+unit:''].filter(Boolean)
  const order=t.prefer==null?'':({max:'优先高值',min:'优先低值'}[t.prefer]||'优先接近 '+t.prefer+unit)
  return [bounds.join('，')||'仅排序',order].filter(Boolean).join(' · ')
}

const settings=['min','max','prefer']

function evidence(card,mp) {
  const generated=new Set(mp?.generated?.map(c=>c.mp_id))
  const groups=[['positive','正对照'],['negative','负对照'],['reference','参照相']]
  const phase=c=>`<details class="phase-row">
    <summary><span>${esc(c.name)}</span><span>${esc(c.mp_id)}</span></summary>
    <p>${esc(c.reason)}</p><p class="small">${esc(c.source)}</p>
    <a href="https://next-gen.materialsproject.org/materials/${encodeURIComponent(c.mp_id)}" target="_blank" rel="noopener noreferrer">查看 MP 晶相 ↗</a>
  </details>`
  return groups.map(([role,title])=>{
    const rows=card.controls.filter(c=>c.role===role)
    if(!rows.length)return ''
    const auto=rows.filter(c=>generated.has(c.mp_id)).length
    return `<section class="phase-group"><h4>${title} · ${rows.length}${auto?'<span>MP 推荐 '+auto+'</span>':''}</h4>
      ${rows.map(phase).join('')}</section>`
  }).join('')
}

function sources(mp) {
  if(!mp||mp.stale)return ''
  const coverage=Object.entries(mp.coverage||{})
  return `<details class="review-details mp-sources">
    <summary>MP ${esc(mp.version)} · 对照依据与数据覆盖</summary>
    <p>按前测取材顺序核对晶相。${num(mp.comparable)} 个可比晶相中，${coverage.length?'各硬条件的参考值覆盖如下。':'尚未指定硬门槛。'}</p>
    ${coverage.map(([k,n])=>`<p><b>${esc(k)}　${num(n)} 个</b> · ${esc(mp.methods[k]||'暂无同口径数据')}</p>`).join('')}
    ${Object.entries(mp.criteria).map(([k,note])=>`<p>${esc(k)} · ${esc(note)}</p>`).join('')}
    ${mp.notes.map(note=>`<p>${esc(note)}</p>`).join('')}
    ${mp.transport?'<a href="https://doi.org/10.1038/sdata.2017.85" target="_blank" rel="noopener noreferrer">Ricci 等 · Scientific Data 2017 ↗</a>':''}
  </details>`
}

function reviewRows(info) {
  if(!info?.rows.length)return ''
  return `<div class="review-list">${info.rows.map(row=>`<div>
    <span class="${row.alias?'matched':'pending'}">${row.alias?'已匹配':'待复核'}</span>
    <div><b>${esc(row.text)}</b><small>${esc(row.note)}</small>
      ${row.suggested_alias?`<small>助手建议 ${esc(row.suggested_alias)}，本机规则匹配 ${esc(row.alias)}。可在编辑方案中切换。</small>`:''}</div>
  </div>`).join('')}</div>`
}

function editPlan(state,aliases,save) {
  const card=structuredClone(state.proposal?.card||state.card), pool=card.pool, c=card.context
  const info=state.proposal?.info||state.analysis
  const choices=info?.suggestions||[]
  const previous=state.card.targets.map(t=>aliases[t.alias].property+' '+ruleText(t)).join('，')
  modal(state.proposal?'核对并编辑建议方案':'编辑筛选方案',`<form id="plan" class="project-form">
    ${state.proposal?`<div class="plan-note">保存后采用下方方案。原方案的性质条件为${esc(previous||'空')}。</div>`:''}
    <label>筛选背景<textarea name="background" rows="3" maxlength="3000">${esc(c.background)}</textarea></label>
    ${field('application','应用场景',c.application)}
    ${field('objective','筛选目标',c.objective)}
    <h2>候选池筛选</h2>
    ${info?.pool_hint?`<div class="small">候选体系建议　${esc(info.pool_hint)}</div>`:''}
    <div class="plan-grid">${field('allow','允许元素 · 留空表示全部',pool.allow.join(' '))}${field('contains','必须同时含有',pool.contains.join(' '))}</div>
    ${info?.elements.length&&!pool.allow.length?`<div class="plan-choice"><div><b>${esc(info.elements.join(' '))}</b><small>可选元素范围，可能遗漏其他组分。请核对后填入。</small></div><button class="text" type="button" id="use-elements">填入允许元素</button></div>`:''}
    <div class="plan-grid">${field('max_atoms','每胞原子数上限',pool.max_atoms,'number')}${field('max_candidates','取材上限',card.max_candidates,'number')}</div>
    <div class="sectionhead"><h2>多目标筛选</h2><button class="text" type="button" id="add-target">${icon('plus',15)} 添加性质</button></div>
    <div class="small">满足全部上下限即入围。入围后按行依次排序，优先值填 max、min 或目标数值。勾选「固定权重」后，全自动筛选将沿用该权重。</div>
    <div id="targets"></div>
    ${choices.length?`<div class="choice-list"><h3>可选指标</h3>${choices.map(({rule,reason},i)=>`<div class="plan-choice">
      <div><b>${esc(aliases[rule.alias].property)}　${esc(ruleText(rule))}</b><small>${esc(reason)}</small></div>
      <button type="button" class="text" data-suggest="${i}">加入方案</button></div>`).join('')}</div>`:''}
    ${info?.rows.length?`<details class="review-details"><summary>查看原始需求的 ${info.rows.length} 项识别结果</summary>${reviewRows(info)}</details>`:''}
    <div class="sectionhead"><h2>经典材料与对照</h2><button class="text" type="button" id="add-control">${icon('plus',15)} 添加对照</button></div>
    <p class="small">调整取材或性质后，可按当前条件重新匹配。直接保存会移除失效的自动对照。手工登记的晶相优先保留。</p>
    ${sources(info?.mp)}
    <div id="controls"></div>
    <div class="actions"><button type="submit" class="btn" value="mp_plan">按当前条件匹配 MP 对照</button><button class="btn primary" value="edit">保存方案</button></div>
  </form>`,true)
  const form=$('#plan')
  const remove=`<button class="text remove" aria-label="移除" type="button">${icon('close',17)}</button>`
  const targetRow=alias=>$$('#targets .plan-row',form).find(row=>$('select',row).value===alias)
  function syncChoices(){
    $$('[data-suggest]',form).forEach(btn=>{
      const {rule}=choices[btn.dataset.suggest]
      const row=targetRow(rule.alias)
      btn.disabled=!!row&&settings.every(k=>$('[name='+k+']',row).value===String(rule[k]??''))
      btn.textContent=btn.disabled?'已加入':row?'采用建议值':'加入方案'
    })
  }
  function append(id,content) {
    const row=document.createElement('div')
    row.className='plan-row'
    row.innerHTML=content+remove
    $(id).append(row)
    $('.remove',row).onclick=()=>{row.remove();syncChoices()}
    return row
  }
  const options=Object.entries(aliases).map(([k,v])=>[k,k+' · '+v.property])
  function target(t={}) {
    const row=append('#targets',`<label>性质与权重<select name="alias">${chosen(options,t.alias)}</select></label>
      <span class="unit"></span>${field('min','下限',t.min,'number')}${field('max','上限',t.max,'number')}${field('prefer','优先值',t.prefer)}
      <label class="lock-weight"><input type="checkbox" name="fixed" ${t.weight?'checked':''}>固定权重</label>`)
    const select=$('select',row)
    const show=()=>{
      const spec=aliases[select.value]
      $('.unit',row).textContent=spec.unit==='1'?'无量纲':spec.unit
      select.title=spec.model+' · '+spec.property
      syncChoices()
    }
    select.onchange=()=>{
      $$('input:not([type=checkbox])',row).forEach(f=>f.value='')
      $('[name=fixed]',row).checked=true
      show()
    }
    show()
  }
  function control(c={}) {
    const row=append('#controls',`<label>分组<select name="role">${chosen([['positive','正对照'],['negative','负对照'],['reference','参照']],c.role)}</select></label>
      ${field('name','晶相名称',c.name)}${field('mp_id','MP 编号',c.mp_id)}${field('reason','入组依据',c.reason)}${field('source','来源或文献',c.source)}`)
    $$('input',row).forEach(f=>f.required=true)
  }
  card.targets.forEach(target)
  card.controls.forEach(control)
  $('#targets',form).oninput=syncChoices
  const useElements=$('#use-elements',form)
  if(useElements){
    const allow=form.elements.allow
    allow.oninput=()=>{useElements.disabled=!!allow.value.trim()}
    useElements.onclick=()=>{
      if(!allow.value.trim())allow.value=info.elements.join(' ')
      allow.oninput()
    }
  }
  $$('[data-suggest]',form).forEach(btn=>btn.onclick=()=>{
    const {rule}=choices[btn.dataset.suggest]
    const row=targetRow(rule.alias)
    if(!row)return target(rule)
    for(const k of settings)$('[name='+k+']',row).value=rule[k]??''
    syncChoices()
    row.scrollIntoView({block:'center'})
  })
  $('#add-target').onclick=()=>target()
  $('#add-control').onclick=()=>control()
  form.onsubmit=async e=>{
    e.preventDefault()
    const data=Object.fromEntries(new FormData(form))
    for(const k of ['background','objective','application'])c[k]=data[k]
    for(const k of ['allow','contains'])pool[k]=data[k].split(/[\s,，、]+/).filter(Boolean)
    pool.max_atoms=Number(data.max_atoms)
    card.max_candidates=Number(data.max_candidates)
    delete card.shortlist
    const rows=id=>$$(id+' .plan-row').map(row=>Object.fromEntries($$('input,select',row).map(el=>
      [el.name,el.type==='checkbox'?el.checked:el.value.trim()])))
    card.targets=rows('#targets').map(({alias,min,max,prefer,fixed})=>{
      const t={alias,unit:aliases[alias].unit}
      if(fixed)t.weight=aliases[alias].weight
      if(min)t.min=Number(min)
      if(max)t.max=Number(max)
      if(prefer)t.prefer=['max','min'].includes(prefer)?prefer:Number(prefer)
      return t
    })
    const original=state.proposal?.card||state.card
    const sameBounds=new Set(card.targets.filter(t=>original.targets.some(old=>
      t.alias===old.alias&&t.min===old.min&&t.max===old.max
    )).map(t=>t.alias))
    card.controls=rows('#controls').map(item=>{
      const previous=original.controls.find(c=>c.mp_id===item.mp_id&&c.role===item.role)
      if(previous?.expect){
        item.expect=Object.fromEntries(Object.entries(previous.expect).filter(([key])=>sameBounds.has(key)))
      }
      return item
    })
    const buttons=$$('button[type=submit],button.primary',form)
    for(const b of buttons)b.disabled=true
    try{await save(card,e.submitter?.value||'edit');$('#drawer').close()}catch(err){notify(err.message)}finally{for(const b of buttons)b.disabled=false}
  }
}

function assessment(q) {
  const count=role=>q.groups?.[role]?q.groups[role].hits+' / '+q.groups[role].total:''
  const counts={recall:count('positive'),negative_rate:count('negative'),compression:(q.total-q.shortlisted)+' / '+q.total}
  return `<div class="project-metrics">${metrics.map(([label,k,bound,sign])=>`<div>
    <span>${label}</span><b class="${q.checks[k]?'ok':''}">${pct(q[k])}</b>
    <small>${sign} ${pct(q.limits[bound])}</small><span>${counts[k]}</span></div>`).join('')}</div>`
}

const selectable=r=>!r.replay&&/^v\d+$/.test(r.trial)
const versionKey=r=>r.round+'/'+r.trial

function decisionPanel(trials,selected) {
  const options=trials.map(r=>[versionKey(r),`${r.round} · ${r.trial}　${r.change||r.profile}`])
  return `<section class="round-choice" aria-label="经典材料测试决策">
    <label for="select-version">选择已测方案</label>
    <select id="select-version">${chosen(options,selected)}</select>
    <div id="version-summary" aria-live="polite"></div>
    <div class="decision-actions">
      <button class="btn" id="optimize-more">${icon('refresh',15)} 继续优化</button>
      <button class="btn primary" id="review-version">下一步 · 确定方案 ${icon('arrow',15)}</button>
    </div>
    <p class="small">继续优化沿用当前项目设置，完成后停在选版。确定方案可按所选版本正式筛选。</p>
  </section>`
}

function versionSummary(r) {
  const q=r.quality
  return `<div class="evaluation-label">${esc(versionKey(r))} · ${esc(q.verdict)}　${esc(q.reasons.join('、'))}</div>
    ${assessment(q)}<p class="small">${esc(r.weights.join(' · '))}　入围 ${q.shortlisted} / ${q.total}</p>`
}

function reviewVersion(plan,aliases,submit) {
  const {source,quality:q,pool:p,controls:c,rank_weights:shares}=plan
  const label=source.replace('/',' · ')
  const group=(key,name)=>{
    const pending=q.groups?.[key]?.pending
    return name+' '+c[key]+(pending?'（待核 '+pending+'）':'')
  }
  const ranking=plan.targets.filter(t=>'prefer' in t)
    .map((t,i)=>esc(t.alias)+(shares?' '+pct(shares[i]):'')).join(shares?' · ':' → ')
  modal('确定方案 · '+label,`<div class="choice-review">
    <p class="plan-note">按 ${esc(label)} 固定复核一次后建池，正式结果另存为探索性筛选。报告保留原验收结论和待核项。</p>
    <h3>经典材料测试</h3>
    ${assessment(q)}
    <p>${esc([q.verdict,...q.reasons].join(' · '))}　独立盲测 ${esc(plan.blind)}</p>
    <p class="small">${esc(group('positive','正对照'))}　${esc(group('negative','负对照'))}　参照 ${c.total-c.positive-c.negative}　入围 ${q.shortlisted} / ${q.total}</p>
    <h3>候选池筛选</h3>
    <p>${esc(p.allow?.join(' ')||'所有元素')}${p.contains?.length?' · 必含 '+esc(p.contains.join(' ')):''}</p>
    <p class="small">每胞 ≤ ${p.max_atoms} 原子 · 最多 ${num(plan.max_candidates)} 个 · 几何检查与去重</p>
    <h3>多目标筛选</h3>
    ${plan.targets.map(t=>{
      const original=plan.original.find(row=>row.alias===t.alias)
      const changed=original&&ruleText(original)!==ruleText(t)
      return `<div class="plan-target"><div>${esc(aliases[t.alias]?.property||t.alias)}
        <small>${esc(plan.models[t.alias])} · ${esc(t.alias)}</small></div>
        <div><strong>${esc(ruleText(t))}</strong>${changed?`<small>原目标　${esc(ruleText(original))}</small>`:''}</div></div>`
    }).join('')}
    <p class="small">${ranking?(shares?'加权排序　':'依次排序　')+ranking+' · ':''}全部达标结构入围，排名仅用于展示</p>
    <div class="actions"><button class="btn" id="cancel-version">返回选版</button>
      <button class="btn primary" id="confirm-version">用 ${esc(label)} 正式筛选</button></div>
  </div>`)
  $('#cancel-version').onclick=()=>$('#drawer').close()
  const button=$('#confirm-version')
  button.onclick=async()=>{
    button.disabled=true
    try{
      await submit()
      $('#drawer').close()
    }catch(err){
      button.disabled=false
      notify(err.message)
    }
  }
}

function history(state) {
  const rows=state.history||[]
  if(!rows.length)return ''
  return `<details class="rounds" open><summary>运行记录 · ${rows.length} 次评估</summary>
    <div class="round-table"><table><thead><tr><th>轮次与方案</th><th>召回</th><th>负入围</th><th>压缩</th></tr></thead>
    <tbody>${rows.slice().reverse().map(r=>{
      const q=r.quality, formal=r.trial==='screen'
      const stage=formal?'正式':r.trial==='blind'?'盲测':r.replay?'固定复核':r.development?'开发':r.trial
      const label=r.change||r.profile
      return `<tr><td><button class="text" data-round="${esc(r.round)}" data-trial="${esc(r.trial)}">
        ${esc(r.round)} · ${esc(stage)} ${icon('arrow',12)}</button>
        ${!working(state)&&!done(state)&&selectable(r)?`<button class="text pick-version" data-pick="${esc(versionKey(r))}" aria-label="选用 ${esc(versionKey(r))}">选用</button>`:''}
        <span>${esc(label)}</span>
        ${q.status==='incomplete'?'<span class="miss">对照或预测待核</span>':''}
        ${!formal?`<details><summary>权重与决策依据</summary>
          <p>权重　${esc(r.weights.join('、'))}</p>
          ${r.problems?.length?`<p>错项　${esc(r.problems.join('、'))}</p>`:''}
          ${r.reason?`<p>${esc(r.engine)} · ${esc(r.reason)}</p>`:''}</details>`:''}</td>
        ${metrics.map(([,key])=>`<td class="${q.checks[key]?'ok':'miss'}">${pct(q[key])}</td>`).join('')}</tr>`
    }).join('')}</tbody></table></div></details>`
}

function summary(state,aliases) {
  const active=working(state), editable=!active&&!done(state)
  const pending=state.proposal
  const showProposal=pending&&!state.pilot&&!active
  const c=showProposal?pending.card:state.card, p=c.pool
  const info=showProposal?pending.info:state.analysis
  const mp=info?.mp
  const unresolved=info?.rows.filter(row=>!row.alias).length||0
  const optional=info?.suggestions.filter(({rule})=>!c.targets.some(t=>t.alias===rule.alias&&settings.every(k=>t[k]===rule[k]))).length||0
  const counts=['positive','negative','reference'].map(role=>c.controls.filter(t=>t.role===role).length)
  const gate=state.validation
  const originalIds=new Set(c.controls.map(t=>t.mp_id))
  const extra=gate&&!showProposal?(state.effective?.controls||[]).filter(t=>!originalIds.has(t.mp_id)):[]
  const ready=(!gate||gate.status==='passed')&&(state.status==='ready'||(state.status==='failed'&&state.retry==='screen'))
  const applied=state.effective?.targets
  const shares=state.rank_weights
  const changed=applied&&(shares||JSON.stringify(applied)!==JSON.stringify(state.card.targets))
  const heading=done(state)?'筛选方案':state.round&&state.pilot&&!showProposal?'人工调整 · '+esc(state.round):'人工调整'
  return `<div class="sectionhead"><h2>${heading}</h2>
      ${editable?'<button class="text" id="edit-plan">'+icon('tune',16)+(showProposal?' 编辑建议':' 编辑方案')+'</button>':''}
      ${state.auto_running&&!state.publishing?`<button class="btn" id="pause-run" ${state.pause_requested?'disabled':''}>${state.pause_requested?'等待暂停':'暂停并接管'}</button>`:''}</div>
    ${active?`<p class="small">${state.publishing?'正在核验正式结果和报告。':state.auto_running?'暂停后可接管，当前步骤会先执行完毕。':'当前方案正在计算。'}</p>`:''}
    ${pending&&editable?`<div class="plan-note">${state.pilot?'另有一份待选建议。自动续跑沿用已测试的对照，采用新建议后需重新前测。':'下方为待选建议。可在左侧直接采用并运行。'}
      <div class="actions"><button class="btn" id="review-plan">核对建议</button>
      <button class="text" id="keep-plan">保留原方案</button></div></div>`:''}
    ${editable?`<div class="manual-actions actions">
      ${!pending?`<button class="btn" id="manual-pilot">${icon('pilot',15)} 仅测当前方案</button>
        ${ready?'<button class="btn primary" id="manual-screen">开始正式筛选</button>':''}`:''}
      <button class="text" id="mp-plan">${icon('refresh',14)} 刷新 MP 对照</button>
      <button class="text" id="reinterpret">重新拟定方案</button></div>`:''}
    ${changed?`<div class="actual-plan"><h3>${esc(state.round)} · 本轮初筛判据</h3>
      ${applied.map(t=>`<p><b>${esc(t.alias)}</b>　${esc(ruleText(t))}</p>`).join('')}
      ${shares?`<p class="small">加权百分位排名　${applied.filter(t=>'prefer' in t).map((t,i)=>esc(t.alias)+' '+pct(shares[i])).join(' · ')}</p>`:''}
      ${editable?'<button class="text" id="use-trial">按本轮判据编辑</button>':''}
      <p class="small">以下为最初登记的方案。</p></div>`:''}
    <h3>候选池筛选</h3>
    <p>${esc(p.allow.join(' ')||'所有元素')} ${p.contains.length?' · 必含 '+esc(p.contains.join(' ')):''}</p>
    <p class="small">每胞 ≤ ${p.max_atoms} 原子 · 最多 ${num(c.max_candidates)} 个 · 几何检查与去重</p>
    ${mp&&!mp.stale?`<p class="pool-estimate">符合范围 ${num(mp.eligible)}　预计取材 ${num(mp.sampled)}　严格匹配 ${num(mp.linked)}</p>`:''}
    ${mp?.stale?'<p class="plan-note">条件有变更，请用 MP 重新匹配对照。</p>':''}
    <h3>多目标筛选</h3>
    ${c.targets.map(t=>`<div class="plan-target"><div>${esc(aliases[t.alias].property)}<small>${esc(t.alias)} · ${esc(aliases[t.alias].family)}${mp?.criteria[t.alias]?' · 建议':''}${t.weight?' · 已固定':''}</small></div><strong>${esc(ruleText(t))}</strong></div>`).join('')||'<p class="small">请在对话中描述性质和阈值，或编辑方案。</p>'}
    <p class="small">满足全部门槛即入围，${shares?'加权排名':'排名'}仅用于展示。</p>
    ${optional&&!working(state)&&!done(state)?`<button class="text" id="see-choices">查看 ${optional} 项备选条件 ${icon('arrow',15)}</button>`:''}
    ${info?.rows.length?`<details class="review-details" ${unresolved&&!mp&&!info.edited&&!state.round?'open':''}>
      <summary>${info.edited?'原始需求识别':'需求识别'} · ${info.rows.length} 项${unresolved?'，'+unresolved+' 项待复核':''}</summary>${reviewRows(info)}</details>`:''}
    <h3>典型材料测试</h3>
    <p>${gate?'原登记　':''}正对照 ${counts[0]}　负对照 ${counts[1]}　参照 ${counts[2]}</p>
    <p class="small">召回率 ≥ 80% · 负对照入围率 ≤ 25% · 压缩率 ≥ 50%</p>
    ${mp&&!mp.stale?`<p class="small">开发回测按硬门槛分组。全达标为正，任一确证不达标为负，其余作参照。点击晶相查看数值和来源。</p>
      ${mp.notes.filter(n=>/缺少|尚未齐备|无严格匹配|未进入本次/.test(n)).map(n=>`<p class="mp-alert">${esc(n)}</p>`).join('')}`:''}
    ${evidence(c,mp)}
    ${extra.length?`<details class="review-details"><summary>新增开发对照 · ${extra.length} 个</summary>
      ${evidence({controls:extra},{generated:extra})}</details>`:''}
    ${sources(mp)}
    ${state.approved?`<p class="adopted">${gate&&gate.status!=='passed'?'开发组通过':'通过方案'}　${esc(state.approved.models)} · ${esc(state.approved.profile)}</p>`:''}`
}

function studySummary(state) {
  const gate=state.validation, study=state.automation?.study
  if(!gate||!study)return ''
  const label={reserved:'已留出',running:'验收中',passed:'通过',failed:'未通过 · 已封存',insufficient:'样本不足',invalid:'需核查'}
  if(Math.min(gate.blind.positive,gate.blind.negative)<2)label.reserved='样本不足 · 仅诊断'
  if(gate.quality?.status==='incomplete')label.failed='证据不足 · 已封存'
  const group=g=>`${g.total} 个 · ${g.positive} 正 / ${g.negative} 负`
  const dims=Object.keys(study.dims)
  const available=[['model','兼容模型'],['margin','建议阈值']]
    .filter(([prefix])=>dims.some(k=>k.startsWith(prefix+'_'))).map(([,name])=>name)
  return `<div class="study-overview">
    <p><b>贝叶斯优化</b>　Optuna ${esc(study.version)} · 多目标 TPE</p>
    <div><b>开发回测</b><span>${group(gate.development)}</span><strong>${study.observations.length} 版</strong></div>
    <div><b>独立盲测</b><span>${group(gate.blind)}</span><strong>${label[gate.status]}</strong></div>
    <p>${available.length?'优化范围　'+available.join('、'):'仅原始判据可用'}　·　按全部达标结构计算三项指标</p>
    ${study.observations.length?`<details class="observation-log"><summary>逐轮选点与三项指标</summary>
      ${study.observations.map(o=>`<p><b>${esc(o.round)} · ${esc(o.engine)}</b>　${esc(o.label)}<br>
      召回 ${pct(o.values[0])}　负对照入围 ${pct(o.values[1])}　压缩 ${pct(o.values[2])}</p>`).join('')}</details>`:''}
  </div>`
}

async function runReport(id,round,trial) {
  const formal=trial==='screen',blind=trial==='blind'
  const params=new URLSearchParams({report:formal||blind?trial:'pilot',round})
  if(!formal&&!blind)params.set('trial',trial)
  const data=await api(`workspace/${id}?${params}`)
  const options=formal||blind?'':`<label>方案版本　<select id="choose-trial">${chosen(data.trials.map(t=>[t,t]),data.trial)}</select></label>`
  modal(round+(formal?' · 正式筛选':blind?' · 独立盲测':' · 典型材料测试'),options+`<article class="report">${data.html}</article>`,true)
  if(options)$('#choose-trial').onchange=e=>runReport(id,round,e.target.value).catch(err=>notify(err.message))
}

export function workspace(bench,session) {
  let state=null, timer, closed=false, busy=false, token=0
  const key='crystalflow-last-workspace-'+session.user.name
  const assistant=session.assistant
  bench.innerHTML=`<div class="workspace-toolbar">
      <div class="project-selector"><select id="switch-project" aria-label="切换本机项目"><option>选择项目</option></select>
      <label class="planner-engine"><span>决策助手</span><select id="planner-provider">${assistants(assistant)}</select></label></div>
      <div class="actions"><a class="text" href="#lab">${icon('chart',16)} 优化演示</a>
      <button class="btn primary" id="new-run">${icon('plus',17)} 新建项目</button></div>
    </div><div id="workspace-body"></div>`
  const body=$('#workspace-body',bench),select=$('#switch-project',bench)
  const provider=$('#planner-provider',bench)
  const driver=provider.parentNode
  const defaultProvider=assistant.default_provider
  provider.onchange=()=>{
    const notice=$('#remote-notice',bench)
    if(notice)notice.textContent=budget(assistant,provider.value,$('#optimizer',body)?.value)
  }
  function chooseProvider(value) {
    provider.value=value
    provider.onchange()
  }
  chooseProvider(defaultProvider)
  async function refresh() {
    const records=await api('workspace')
    if(closed)return
    select.innerHTML=opt('','选择本机项目')+records.map(r=>opt(r.id,`${r.name} · ${statusName[r.status]}`)).join('')
    select.value=state?.id||''
    return records
  }
  async function open(id,selectedProvider) {
    const t=++token
    clearTimeout(timer)
    const next=id?await api('workspace/'+id):null
    if(closed||t!==token)return
    const same=state?.id===next?.id
    // A previous run's engine is provenance, not a preference for the next request.
    if(!same)chooseProvider(next?.auto_running?next.automation.provider:selectedProvider||defaultProvider)
    else if(next&&done(next)&&!done(state))chooseProvider(defaultProvider)
    const changed=!same||next?.revision!==state?.revision||next?.pause_requested!==state?.pause_requested
    state=next
    if(id)localStorage.setItem(key,id)
    else localStorage.removeItem(key)
    if(id&&!Array.from(select.options).some(o=>o.value===id))select.add(new Option(next.name,id))
    select.value=id
    if(next)select.selectedOptions[0].textContent=`${next.name} · ${statusName[next.status]}`
    if(changed||!state)draw(same)
    if(changed&&state){
      const quota=$('#quota')
      api('summary').then(data=>{
        if(closed||!quota||!data.user)return
        session.user=data.user
        const q=data.user.quota
        quota.textContent=`24 小时计算额度　剩余 ${q.remaining} / ${q.daily} 次`
      }).catch(err=>notify(err.message))
    }
    if(working(state||{}))timer=setTimeout(()=>open(id).catch(retry),1500)
    else if(state){
      await refresh()
      if(done(state))session.projects=await api('projects')
    }
  }
  function retry(err) {
    if(closed)return
    notify(err.message)
    if(state&&working(state))timer=setTimeout(()=>open(state.id).catch(retry),3500)
  }
  async function change(data) {
    if(busy)throw Error('正在保存，请稍候。')
    busy=true
    select.disabled=true
    provider.disabled=true
    const waiting=$('#request-status',body)
    const tools=$$('button,textarea,#optimizer,#select-version',body).filter(el=>!el.disabled)
    for(const el of tools)el.disabled=true
    $('#new-run',bench).disabled=true
    if(['interpret','message','auto','optimize'].includes(data.action))data.provider=provider.value
    if(['auto','optimize'].includes(data.action))data.optimizer=$('#optimizer',body).value
    if(waiting)waiting.textContent=data.action==='mp_plan'?'正在按当前条件核对本地 MP 数据与可达晶相…':data.provider?'正在处理需求并核对模型与 MP 对照…':'正在更新方案…'
    try{
      const updated=await api('workspace/'+state.id,{...data,revision:state.revision})
      if(!closed)await open(updated.id)
    }finally{
      busy=false
      select.disabled=false
      provider.disabled=!!state&&working(state)
      for(const el of tools)el.disabled=false
      if(waiting)waiting.textContent=''
      if(!closed)$('#new-run',bench).disabled=false
    }
  }
  const create=async data=>{
    if(busy)throw Error('项目正在创建，请稍候。')
    busy=true
    const controls=$$('button,textarea,select',bench).filter(el=>!el.disabled)
    for(const el of controls)el.disabled=true
    try{
      const record=await api('workspace',data)
      if(!closed){
        await open(record.id,data.provider)
      }
    }finally{
      busy=false
      for(const el of controls)el.disabled=false
      provider.disabled=!!state&&working(state)
    }
  }
  $('#new-run',bench).onclick=()=>newProject(create,assistant,state&&!done(state)?defaultProvider:provider.value)
  select.onchange=()=>open(select.value).catch(retry)
  function draw(same) {
    provider.disabled=!!state&&working(state)
    if(!state){
      $('span',driver).textContent='新项目助手'
      $('.project-selector',bench).append(driver)
      body.innerHTML=track(null)+`<section class="panel start-run">
        <div><h2>从一个材料需求开始</h2>
        <p>AI 匹配模型与 MP 对照，本机 TPE 联合优化初筛参数。开发回测、独立盲测依次通过后正式筛选。</p>
        <button class="btn primary" id="begin-project">${icon('plus',16)} 新建项目</button></div>
        <div><small>可实跑示例</small><h2>光电半导体筛选</h2>
        <p>用 GaAs、InP、GaP 和 InAs 检查带隙与体积模量，再到公共库筛选。</p>
        <button class="text" id="use-example">载入示例方案 ${icon('arrow',16)}</button></div></section>`
      $('#begin-project').onclick=()=>newProject(create,assistant,provider.value)
      $('#use-example').onclick=()=>newProject(create,assistant,defaultProvider,true)
      return
    }
    const id=state.id,active=working(state),finished=done(state)
    const auto=state.automation
    const gate=state.validation
    const q=state.final||gate?.quality||state.pilot
    const trials=active||finished?[]:(state.history||[]).filter(selectable).reverse()
    const selected=same&&$('#select-version',body)?.value||state.selection?.source
    const optimizer=(same&&$('#optimizer',body)?.value)||auto?.optimizer||'tpe'
    const previous=$('.messages',body)
    const reading=same&&previous&&previous.scrollHeight-previous.clientHeight-previous.scrollTop>30
    const scroll=reading?previous.scrollTop:null
    const draft=same?$('#send-message textarea',body)?.value:''
    const collapsed=same&&$('.rounds',body)?.open===false
    const progress=auto?`${active?'本次':'上次'} ${auto.rounds} / ${assistant.max_rounds} 轮${auto.provider==='cmsg'?' · API '+auto.calls+' 次':''}`:''
    const sealed=['failed','invalid','insufficient'].includes(gate?.status)||!!(gate&&state.final)
    const runText=auto?.message?'重试需求并运行':sealed?'提交新需求':state.approved?(gate&&gate.status!=='passed'?'继续独立盲测':'继续正式筛选'):state.pilot?'恢复全自动运行':'全自动运行'
    const hint=gate?'留空续用冻结方案和开发记录，输入新条件将重新拟定方案和对照。':state.pilot?'留空沿用已测方案，输入新条件将重新拟定方案和对照。':
      state.proposal?'留空直接采用建议，也可输入修改要求。':'输入筛选需求或新增条件，留空按当前方案运行。'
    body.innerHTML=track(state)+`<div class="workspace-grid"><section class="panel dialogue">
      <div class="sectionhead"><h2>全自动筛选</h2>${tag(active?statusName[state.status]:state.phase,finished||state.status==='ready'?'green':state.status==='blocked'?'orange':'')}</div>
      <div class="controller"><div id="engine-spot"></div>
        ${finished?'':`<label class="planner-engine">优化策略<select id="optimizer" ${active?'disabled':''}>${chosen(optimizers,optimizer)}</select></label>`}
        ${progress?`<span class="small">${progress}</span>`:''}</div>
      ${studySummary(state)}
      <div class="messages" aria-live="polite">${state.messages.map(m=>`<div class="bubble ${m.role}"><small>${m.role==='user'?'你':esc(m.engine||'本机规则助手')}</small><p>${esc(m.text)}</p></div>`).join('')}</div>
      ${state.selection?`<p class="selection-label">人工选定 ${esc(state.selection.source)} → ${esc(state.round)} · 探索性正式筛选</p>`:''}
      ${q&&(!trials.length||state.final||gate?.quality)?`<div class="evaluation-label">${esc(state.round)} · ${state.final?'正式筛选':state.selection?'固定复核':gate?.quality?'独立盲测':gate?'开发回测':'典型材料测试'}　${esc(q.verdict)}</div>${assessment(q)}`:''}
      ${trials.length?decisionPanel(trials,selected):''}
      ${active?`<p class="active-run" role="status">${state.pause_requested?'已请求暂停，等待当前步骤结束。':esc(state.phase)+' · 可离开页面'}</p>`:finished?`<div class="actions finished">
        <button id="see-report" class="btn primary">查看完整报告</button><a class="btn" href="/api/projects/${id}/download/bundle">下载结构包</a><a class="text" href="#projects/${id}">项目库 ${icon('arrow',15)}</a></div>`:
      `<form id="send-message"><textarea aria-label="项目对话" placeholder="${sealed?'本研究已封存。输入新需求或在右侧修改方案，重新预留独立盲组。':hint}" maxlength="3000">${esc(draft||'')}</textarea>
        <div class="submit-auto"><p class="small" id="remote-notice"></p>
        <button class="btn primary" type="submit" id="advance-run">${icon('play',15)} <span>${runText}</span></button></div></form>
        <p class="small" role="status" id="request-status"></p>`}
      ${history(state)}
    </section><aside class="panel plan-summary">${summary(state,session.aliases)}</aside></div>`
    $('span',driver).textContent=finished?'新项目助手':'决策助手'
    const engineSlot=finished?$('.project-selector',bench):$('#engine-spot',body)
    engineSlot.append(driver)
    provider.onchange()
    const messages=$('.messages',body)
    messages.scrollTop=scroll??messages.scrollHeight
    if(collapsed&&$('.rounds',body))$('.rounds',body).open=false
    $$('[data-round]',body).forEach(button=>button.onclick=()=>{
      runReport(id,button.dataset.round,button.dataset.trial).catch(err=>notify(err.message))
    })
    const act=data=>change(data).catch(err=>notify(err.message))
    if(finished){
      $('#see-report',body).onclick=async()=>{
        const result=await api(`projects/${id}?file=统一筛选报告.md`)
        modal('统一筛选报告',`<article class="report">${result.html}</article>`,true)
      }
    }else if(state.auto_running&&!state.publishing){
      $('#pause-run',body).onclick=()=>act({action:'pause',session:auto.id})
    }else if(!active){
      if(trials.length){
        const picker=$('#select-version',body)
        const panel=$('#version-summary',body)
        picker.onchange=()=>{
          panel.innerHTML=versionSummary(trials.find(r=>versionKey(r)===picker.value))
          $$('[data-pick]',body).forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.pick===picker.value)))
        }
        picker.onchange()
        $$('[data-pick]',body).forEach(b=>b.onclick=()=>{
          picker.value=b.dataset.pick
          picker.onchange()
          picker.focus({preventScroll:true})
          picker.closest('section').scrollIntoView({block:'center'})
        })
        $('#optimize-more',body).onclick=()=>act({action:'optimize'})
        const next=$('#review-version',body)
        next.onclick=async()=>{
          const [round,trial]=picker.value.split('/')
          const params=new URLSearchParams({report:'choice',round,trial})
          next.disabled=true
          try{
            const plan=await api(`workspace/${id}?${params}`)
            if(closed||state.id!==id||picker.value!==plan.source)return
            if(plan.revision!==state.revision){
              await open(id)
              throw Error('项目状态已更新，请重新核对方案。')
            }
            reviewVersion(plan,session.aliases,()=>change({action:'select_screen',round,trial,confirmation:plan.confirmation}))
          }catch(err){
            notify(err.message)
          }finally{next.disabled=false}
        }
      }
      const edit=(adopt=false,base=state.card)=>{
        const view=adopt?state:{...state,proposal:null,card:base}
        editPlan(view,session.aliases,(card,action)=>change({action,card,adopt}))
      }
      const displayed=!!state.proposal&&!state.pilot
      $('#edit-plan',body).onclick=()=>edit(displayed)
      if($('#use-trial',body))$('#use-trial',body).onclick=()=>{
        const original=new Set(state.card.controls.map(c=>c.mp_id))
        edit(false,{...state.effective,controls:state.effective.controls.filter(c=>original.has(c.mp_id))})
      }
      $('#mp-plan',body).onclick=()=>act({action:'mp_plan',adopt:displayed})
      $('#reinterpret',body).onclick=()=>act({action:'interpret'})
      if($('#see-choices',body))$('#see-choices',body).onclick=()=>{
        edit(displayed)
        $('.choice-list',$('#plan')).scrollIntoView({block:'center'})
      }
      if(state.proposal){
        $('#review-plan',body).onclick=()=>edit(true)
        $('#keep-plan',body).onclick=()=>act({action:'dismiss'})
      }else{
        $('#manual-pilot',body).onclick=()=>act({action:'manual'})
        if($('#manual-screen',body))$('#manual-screen',body).onclick=()=>act({action:'screen'})
      }
      const form=$('#send-message',body),input=$('textarea',form)
      const strategy=$('#optimizer',body)
      input.oninput=()=>{
        const switched=auto?.optimizer&&strategy.value!==auto.optimizer
        $('#advance-run span',form).textContent=input.value.trim()?'发送并全自动运行':switched?'启动新策略':runText
        $('#advance-run',form).disabled=!!(sealed&&!switched&&!input.value.trim())
      }
      strategy.onchange=()=>{provider.onchange();input.oninput()}
      input.oninput()
      form.onsubmit=e=>{
        e.preventDefault()
        act({action:'auto',message:input.value.trim()})
      }
      input.onkeydown=e=>{
        if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();form.requestSubmit()}
      }
    }
  }
  refresh().then(records=>{
    if(!records)return
    const last=localStorage.getItem(key)
    return open(records.find(r=>r.id===last)?.id||records.find(r=>r.status!=='complete')?.id||'')
  }).catch(err=>{body.innerHTML=empty(esc(err.message))})
  return ()=>{closed=true;clearTimeout(timer)}
}
