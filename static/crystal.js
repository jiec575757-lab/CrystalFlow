// Ideal fractional sites, with periodic neighbours retained at cell boundaries.
const phases = [
  {label:'SrTiO₃', group:'Pm3̅m · 221', elements:['Sr','Ti','O'], colors:['#3075db','#0c3e9c','#83bdcf']},
  {label:'GaAs', group:'F4̅3m · 216', elements:['Ga','As'], colors:['#2668c7','#66b6c6']},
  {label:'Si', group:'Fd3̅m · 227', elements:['Si'], colors:['#2d70cf']}
]

function lattice(index) {
  const sites=[], bonds=[], faces=[], edges=[]
  function site(x,y,z,type,size) {
    const found=sites.find(s=>s.x===x && s.y===y && s.z===z)
    if (found) return found
    const point={x,y,z,type,size}
    sites.push(point)
    return point
  }
  if (!index) {
    for (const x of [-1,0,1]) for (const y of [-.5,.5]) for(const z of [-1,0,1])
      site(x,y,z,0,.146)
    for (const x of [-.5,.5]) for (const z of [-.5,.5]) {
      const ti=site(x,0,z,1,.127)
      const oxy=[site(x-.5,0,z,2,.086),site(x+.5,0,z,2,.086),
        site(x,-.5,z,2,.086),site(x,.5,z,2,.086),site(x,0,z-.5,2,.086),site(x,0,z+.5,2,.086)]
      for (const o of oxy) bonds.push([ti,o])
      for (let a=0;a<2;a++) for(let b=2;b<4;b++) for(let c=4;c<6;c++)
        faces.push([oxy[a],oxy[b],oxy[c]])
    }
    for (const a of sites) for (const b of sites) {
      if (a.type===0 && b.type===0 && Math.hypot(a.x-b.x,a.y-b.y,a.z-b.z)===1 && sites.indexOf(a)<sites.indexOf(b))
        edges.push([a,b])
    }
  } else {
    for(let i=0;i<=8;i++) for(let j=0;j<=4;j++) for(let k=0;k<=4;k++) {
      if(i%2===j%2 && j%2===k%2 && (i+j+k)%4===(i%2)*3)
        site((i-4)/4,(j-2)/4,(k-2)/4,index===1?i%2:0,.092)
    }
    for (const a of sites) for (const b of sites) {
      const d = Math.hypot(a.x-b.x,a.y-b.y,a.z-b.z)
      if(sites.indexOf(a)>=sites.indexOf(b)) continue
      if (Math.abs(d-Math.sqrt(3)/4)<.0001) bonds.push([a,b])
      if (d===1 && [a.x,a.y-.5,a.z-.5].every(Number.isInteger)) edges.push([a,b])
    }
  }
  return {sites,bonds,faces,edges}
}

export function mountCrystal(root) {
  const canvas=root.querySelector('canvas'), ctx=canvas.getContext('2d')
  let index=0, yaw=.59, pitch=.34, drag=null, data=lattice(0)
  const turn=(next)=>{
    index=(next+phases.length)%phases.length
    data=lattice(index)
    const phase=phases[index]
    root.querySelector('.caption').innerHTML=`<strong>${phase.label}</strong><span>${phase.group}</span>`
    root.querySelector('.legend').innerHTML=phase.elements.map((e,i)=>`<span><i style="background:${phase.colors[i]}"></i>${e}</span>`).join('')
    canvas.setAttribute('aria-label',phase.label+' 理想晶体结构示意，可拖动或用方向键旋转')
    draw()
  }
  function draw() {
    const w=canvas.clientWidth,h=canvas.clientHeight
    if(!w || !h) return
    const dpr=Math.min(3,window.devicePixelRatio||1)*1.3
    canvas.width=Math.round(w*dpr)
    canvas.height=Math.round(h*dpr)
    ctx.scale(dpr,dpr)
    const cx=Math.cos(yaw),sx=Math.sin(yaw),cy=Math.cos(pitch),sy=Math.sin(pitch)
    const pts=data.sites.map((s)=>{
      const depth=s.z*cx-s.x*sx
      const p={a:s.x*cx+s.z*sx,b:s.y*cy+depth*sy,z:depth*cy-s.y*sy}
      const perspective=1+p.z*.045
      p.a*=perspective
      p.b*=perspective
      p.radius=s.size*perspective
      s.p=p
      return p
    })
    const x1=Math.min(...pts.map(p=>p.a-p.radius)),x2=Math.max(...pts.map(p=>p.a+p.radius))
    const y1=Math.min(...pts.map(p=>p.b-p.radius)),y2=Math.max(...pts.map(p=>p.b+p.radius))
    const scale=Math.min((w-24)/(x2-x1),(h-24)/(y2-y1))
    for(const p of pts){
      p.x=(p.a-(x1+x2)/2)*scale+w/2
      p.y=(p.b-(y1+y2)/2)*scale+h/2
      p.r=p.radius*scale
    }
    const shapes=[]
    function shape(sites,offset,fn){
      const points=sites.map(s=>s.p)
      shapes.push({z:points.reduce((z,p)=>z+p.z,0)/points.length+offset,paint:()=>fn(...points)})
    }
    function line(a,b,color,width) {
      ctx.beginPath()
      ctx.moveTo(a.x,a.y)
      ctx.lineTo(b.x,b.y)
      ctx.strokeStyle=color
      ctx.lineWidth=width
      ctx.stroke()
    }
    for(const edge of data.edges) shape(edge,-.05,(a,b)=>{
      line(a,b,'rgba(61,112,180,.5)',1.12)
    })
    for(const face of data.faces) shape(face,0,(a,b,c)=>{
      ctx.beginPath()
      ctx.moveTo(a.x,a.y)
      ctx.lineTo(b.x,b.y)
      ctx.lineTo(c.x,c.y)
      ctx.closePath()
      ctx.fillStyle=`rgba(68,143,223,${.11+(a.z>b.z?.10:.025)})`
      ctx.fill()
      ctx.strokeStyle='rgba(43,105,180,.35)'
      ctx.lineWidth=.95
      ctx.stroke()
    })
    for(const bond of data.bonds) {
      // Splitting a rod keeps both ends occluded by their atom at oblique angles.
      const [a,b]=bond.map(s=>s.p)
      const dx=b.x-a.x,dy=b.y-a.y,d=Math.hypot(dx,dy)
      if(d<1) continue
      const r=scale*(index?.023:.018)
      const grad=ctx.createLinearGradient(a.x-r*dy/d,a.y+r*dx/d,a.x+r*dy/d,a.y-r*dx/d)
      for(const [t,c] of [[0,'#506f98'],[.24,'#9bb8d3'],[.55,'#f6fdff'],[.83,'#acc8db'],[1,'#6c8eb6']]) grad.addColorStop(t,c)
      const mid={p:{x:(a.x+b.x)/2,y:(a.y+b.y)/2,z:(a.z+b.z)/2}}
      for(const pair of [[bond[0],mid],[mid,bond[1]]])shape(pair,-.14,(u,v)=>line(u,v,grad,r*2))
    }
    for(const site of data.sites) shape([site],.02,p=>{
      const {x,y,r}=p
      const palettes=[
        ['#fbfeff','#9ec4fd','#447fd7','#134eac','#082c72','#487fd3'],
        ['#eff8ff','#78a9ee','#235bb9','#103b91','#071f54','#345ca0'],
        ['#fff','#ecfbff','#b9e1ed','#77b2c6','#447a99','#9dc9d7']
      ]
      const palette=palettes[index===1 && site.type===1?2:site.type]
      const ball=ctx.createRadialGradient(x-r*.34,y-r*.43,r*.02,x-r*.09,y-r*.10,r*1.13)
      ;[0,.13,.4,.7,.88,1].forEach((v,i)=>ball.addColorStop(v,palette[i]))
      ctx.globalAlpha=Math.min(1,.955+p.z*.1)
      ctx.shadowColor='rgba(25,68,133,.14)'
      ctx.shadowOffsetY=r*.15*dpr
      ctx.shadowBlur=r*.3*dpr
      ctx.fillStyle=ball
      ctx.beginPath()
      ctx.arc(x,y,r,0,Math.PI*2)
      ctx.fill()
      ctx.shadowBlur=ctx.shadowOffsetY=0
      ctx.globalAlpha=1
    })
    shapes.sort((a,b)=>a.z-b.z).forEach(item=>item.paint())
  }
  canvas.onpointerdown=e=>{
    canvas.setPointerCapture(e.pointerId)
    drag={x:e.clientX,y:e.clientY,yaw,pitch}
  }
  canvas.onpointermove=e=>{
    if(!drag)return
    yaw=drag.yaw+(e.clientX-drag.x)*.008
    pitch=drag.pitch+(e.clientY-drag.y)*.008
    draw()
  }
  canvas.onlostpointercapture=()=>drag=null
  canvas.onkeydown=e=>{
    if(!e.key.startsWith('Arrow'))return
    e.preventDefault()
    yaw+=({ArrowLeft:-.15,ArrowRight:.15}[e.key]||0)
    pitch+=({ArrowDown:.15,ArrowUp:-.15}[e.key]||0)
    draw()
  }
  root.querySelector('.prev').onclick=()=>turn(index-1)
  root.querySelector('.next').onclick=()=>turn(index+1)
  const resize=new ResizeObserver(draw)
  resize.observe(canvas)
  turn(0)
  return ()=>resize.disconnect()
}
