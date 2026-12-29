const paths={
  book:'M12 6C9 3 5 3 2 4v15c3-1 7-1 10 2 3-3 7-3 10-2V4c-3-1-7-1-10 2v15',
  arrow:'M4 12h16m-6-6 6 6-6 6',right:'m9 6 6 6-6 6',left:'m15 6-6 6 6 6',
  up:'M5 19 19 5M6 5h13v13',close:'m6 6 12 12M18 6 6 18',
  model:'m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10M7.5 4.5l9 5v5',
  layers:'m12 2 10 5-10 5L2 7zM2 12l10 5 10-5M2 17l10 5 10-5',
  database:'M3.5 5a8.5 3 0 1 0 17 0 8.5 3 0 1 0-17 0M3.5 5v14c0 4 17 4 17 0V5M3.5 12c0 4 17 4 17 0',
  folder:'M3 5a1 1 0 0 1 1-1h5l2 2h9a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1zM3 10h18',
  goal:'M21 12a9 9 0 1 1-9-9m5 9a5 5 0 1 1-5-5m0 5 8-8m-3 3V3l3-2v3h3l-2 3z',
  flow:'M3 3h7v6H3zM14 15h7v6h-7zM3 15h7v6H3zM6.5 9v6m0-3h11v3',
  nodes:'M9 4h6v6H9zM2 16h6v6H2zm14 0h6v6h-6zM12 10v3H5v3m7-3h7v3',
  pilot:'M9 2h6M10 2v7L4 19a2 2 0 0 0 2 3h12a2 2 0 0 0 2-3L14 9V2M8 13h8m-6 4h.2m3.5 1.5h.2',
  pool:'M3 5a9 3 0 1 0 18 0A9 3 0 1 0 3 5M3 5v13c0 2 4 3 9 3M3 11c0 2 4 3 9 3M21 5v6m-7 6 3 3 5-6',
  filter:'M3 4h18v3l-7 7v6l-4 2v-8L3 7z',
  cube:'m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10M12 2v4m-9 11 4-2m14 2-4-2',
  tune:'M3 6h5m4 0h9M3 12h10m4 0h4M3 18h3m4 0h11M8 4h4v4H8zm5 6h4v4h-4zm-7 6h4v4H6z',
  refresh:'M20 10a8.5 8.5 0 0 0-15-4l-2 3m0-6v6h6m-5 5a8.5 8.5 0 0 0 15 4l2-3m0 6v-6h-6',
  search:'M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0m-2 6 5.5 5.5',
  down:'M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5',
  save:'M4 3h13l4 4v14H3V3zM7 3v7h9V3M7 21v-7h10v7',
  play:'M6 3v18l15-9z',file:'M5 2h9l5 5v15H5zM14 2v6h5M9 12h6m-6 4h6',
  check:'m4 12 5 5L20 6',info:'M12 3a9 9 0 1 0 0 18 9 9 0 1 0 0-18m0 8v5m0-9v.5',
  chart:'M3 3v18h18M8 16v-4m5 4V7m5 9V4',plus:'M12 4v16M4 12h16'
}
export const icon=(id,size=18)=>`<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="${paths[id]}"/></svg>`
export const $=(s,root=document)=>root.querySelector(s)
export const $$=(s,root=document)=>Array.from(root.querySelectorAll(s))
export const esc=value=>String(value??'—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
export const num=(v,d=3)=>Number.isFinite(v)?v.toLocaleString('en-US',{maximumFractionDigits:d}):'—'
export const pct=v=>v==null?'—':num(100*v,1)+'%'
export const opt=(v,t)=>`<option value="${esc(v)}">${esc(t)}</option>`
export const tag=(text,style='')=>`<span class="tag ${style}">${esc(text)}</span>`
export const empty=(text='未找到匹配记录')=>`<div class="empty">${esc(text)}</div>`
export const head=(name,desc,action='')=>`<div class="pagehead"><div><h1>${name}</h1><p>${desc}</p></div>${action}</div>`
export function table(headers,body) {
  return `<div class="scroll"><table><thead><tr>${headers.map(h=>`<th>${h}</th>`).join('')}</tr></thead><tbody>${body}</tbody></table></div>`
}
export function detail(rows) {
  return `<dl>${rows.map(([k,v])=>`<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('')}</dl>`
}
export function modal(title,html,wide=false) {
  const d=$('#drawer')
  $('#dialogtitle').textContent=title
  $('#content').innerHTML=html
  d.classList.toggle('wide',wide)
  if(!d.open)d.showModal()
  $('#content').scrollTop=0
}
let timer
export function notify(message) {
  const el=$('#notice')
  const parent=$('#drawer').open?$('#drawer'):document.body
  if(el.parentNode!==parent)parent.append(el)
  el.textContent=message
  el.classList.add('visible')
  clearTimeout(timer)
  timer=setTimeout(()=>el.classList.remove('visible'),3600)
}
export async function api(path,body) {
  const options=body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}
  const response=await fetch('/api/'+path,options)
  if(!response.ok){
    const result=await response.json().catch(()=>({}))
    const error=new Error(result.error||`本地服务返回 ${response.status}，请检查输入与运行记录。`)
    error.status=response.status
    throw error
  }
  return response.json()
}
export function download(name,contents) {
  const a=document.createElement('a')
  a.href=URL.createObjectURL(new Blob([JSON.stringify(contents,null,2)],{type:'application/json'}))
  a.download=name+'.json'
  a.click()
  setTimeout(()=>URL.revokeObjectURL(a.href),1500)
}
export function bindRows(container,data,callback) {
  $$('[data-row]',container).forEach(row=>{
    row.onclick=()=>callback(data[row.dataset.row])
    row.onkeydown=e=>{if(e.key==='Enter')row.click()}
  })
}
export const metrics=[
  ['正对照召回率','recall','min_recall','≥','入围正对照数 ÷ 全部登记正对照数','验证有独立证据满足全部目标的经典晶相能否进入前 K 名。'],
  ['负对照入围率','negative_rate','max_negative','≤','入围负对照数 ÷ 全部登记负对照数','判断已知不满足目标的材料有多少进入复核名单。'],
  ['候选池压缩率','compression','min_compression','≥','1 − 入围结构数 ÷ 本次提交结构数','衡量本轮减少的候选量。正式大池结合后续复核名额重新设定。']
]
export const steps=[
  ['goal','明确需求','明确器件场景、材料范围、工况和最终物理目标。','写下使用温度、波长或测试方向，标明每项指标的单位与证据。光学案例在 450 nm 评价折射率和消光系数。'],
  ['flow','设计流程','把物理目标转成可测量的条件与排序规则。','登记初筛容差、前 K 名额、三项评价门槛与复测预算。事先列出备选方案，完整保留最终目标。'],
  ['nodes','匹配模型','核对每项性质的定义、单位、适用域与模型权重。','从模型库检索同一物理量，比较计算口径、测试状态与成本。用筛选别名指向具体权重，指定方法或权重的目标会锁定模型。'],
  ['pilot','典型材料测试','先用已知晶相检验流程，再决定能否正式建池。','登记正负对照与文献依据，在相同结构上计算三项指标。贝叶斯优化模式在未通过时联合选择兼容模型、建议初筛边界和排序权重。首个合格版本停止，证据缺失或预算耗尽时暂停建池。'],
  ['pool','确定候选池','按已通过的取材方案确定范围，完成结构去重。','从公共材料库中按元素与晶胞大小取材，保留晶相、来源、哈希和代表结构映射。按结构匹配结果去重。'],
  ['filter','多目标筛选','在公共库原构型上应用性质门槛与多目标排序。','用未舍入的预测值筛选，异常转待核；在原始大池重新统计压缩率与经典晶相排名。'],
  ['cube','输出结构','导出候选晶体、指标明细与统一筛选报告。','记录筛选背景、目标和应用场景、筛选总材料池、筛选流程、筛选结果和补充说明。列出数据库版本、权重哈希、MP 匹配状态与待核原因。']
]
