// Inlined by eplb.mjs. All labels from logs are inserted as plain text.
export function showEplb(root, data, single) {
  const get=id=>root.querySelector('#ep-'+id);
  const series=data?.series||[], select=get('source'), chart=get('chart'), slider=get('slider');
  const ok=Number.isFinite;
  get('warning').textContent=(data?.warnings||[]).join(' · ');
  if(!series.length){
    select.hidden=true;
    get('info').textContent=data?'未采集到有效 EPLB 值。请核对 MoE 服务的指标暴露或工作进程日志。':'历史报告未提供 EPLB 记录，无法从 Engine 请求数还原。';
    return
  }
  get('view').hidden=false;
  for(const [i,s] of series.entries()){
    const source=s.source==='log'?'日志 '+s.file:s.metric?'均衡度指标':'热度指标';
    const labels=s.model||s.labels?.map(([k,v])=>k+'='+v).join(' ')||'';
    select.add(new Option([single?'单实例':s.role,s.target,source,labels].join(' · '),i));
  }
  let points,keys,worst,ratio;
  const value=v=>!ok(v)?'—':ratio?(100*v).toFixed(2)+'%':v.toFixed(3)+'×';
  const names={balancedness:'均衡度',current_mean:'当前层均值',current_max:'当前最差层',update_mean:'方案估算均值',update_max:'方案估算最差层'};
  const colors=['#2061c9','#bb521a','#00816e','#8453b2'];
  const change=()=>{
    points=series[+select.value].points;
    ratio=ok(points[0].balancedness);
    keys=ratio?['balancedness']:['current_mean','current_max','update_mean','update_max'].filter(k=>points.some(p=>ok(p[k])));
    const k=ratio?'balancedness':keys.includes('current_max')?'current_max':'current_mean';
    worst=points.reduce((best,p,i)=>ok(p[k])&&(!ok(points[best][k])||(ratio?p[k]<points[best][k]:p[k]>points[best][k]))?i:best,0);
    get('info').textContent=points.length+(series[+select.value].source==='log'?' 条日志事件':' 个抓取点')+'　·　'+(ratio?'最低均衡度 ':'最大峰均比 ')+value(points[worst][k])+'　·　'+(ratio?'越接近 100% 越均衡':'越接近 1× 越均衡');
    get('worst').textContent=ratio?'定位最低均衡度':'定位最大峰均比';
    get('key').replaceChildren();
    keys.forEach((k,i)=>{
      const span=document.createElement('span');span.textContent=names[k];
      span.style.setProperty('--c',colors[i]);get('key').append(span);
    });
    get('note').textContent=(ratio?'来自 vLLM balancedness，各层 EP Rank 平均负载之和 ÷ 各层最大负载之和。':
      'Ascend 每层取 EP Rank 最大负载 ÷ 平均负载。虚线为同一热度下调整方案的估算，非调整后实测。若只报告部分层，按可见层汇总。')+
      (series[+select.value].source==='log'?' 横轴为本轮新增日志的事件序号，时间按日志原文显示。':' 横轴为采样槽序号，缺测处断开。重复抓到相同值不代表执行了新一轮调度。');
    slider.max=points.length-1;slider.value=points.length-1;draw();
  };
  function draw(){
    const w=chart.clientWidth;if(w<90)return;
    const h=178,dpr=window.devicePixelRatio||1,ctx=chart.getContext('2d');
    chart.width=w*dpr;chart.height=h*dpr;chart.style.height=h+'px';ctx.scale(dpr,dpr);
    const id=+slider.value, chosen=points[id], n=i=>points[i].slot??i;
    const x=i=>60+(w-85)*(points.length===1 ? 0.5 : (n(i)-n(0))/(n(points.length-1)-n(0)||1));
    let min=ratio?0:1,max=ratio?1:1.01;
    if(!ratio)for(const p of points)for(const k of keys)if(ok(p[k]))max=Math.max(max,p[k]);
    const y=v=>144-127*(v-min)/(max-min);
    ctx.font='12px system-ui';ctx.fillStyle=getComputedStyle(root).color;ctx.strokeStyle='#8796ae33';
    for(const v of [min,(max+min)/2,max]){
      ctx.fillText(value(v),0,y(v)+4,56);ctx.beginPath();ctx.moveTo(60,y(v));ctx.lineTo(w-22,y(v));ctx.stroke()
    }
    ctx.textAlign='center';
    for(const i of new Set([0,Math.floor(points.length/2),points.length-1]))ctx.fillText('#'+(n(i)+1),x(i),166);
    keys.forEach((k,j)=>{
      ctx.strokeStyle=ctx.fillStyle=colors[j];ctx.lineWidth=1.8;ctx.setLineDash(k.startsWith('update')?[5,4]:[]);
      ctx.beginPath();
      points.forEach((p,i)=>{
        if(!ok(p[k]))return;
        if(i&&ok(points[i-1][k])&&n(i)-n(i-1)===1)ctx.lineTo(x(i),y(p[k]));
        else ctx.moveTo(x(i),y(p[k]));
        if(points.length*8<w-85||i===id||!ok(points[i-1]?.[k])||n(i)-n(i-1)>1)ctx.fillRect(x(i)-2,y(p[k])-2,4,4);
      });
      ctx.stroke()
    });
    ctx.fillStyle=getComputedStyle(root).color;ctx.fillRect(x(id),8,1,139);
    get('point').textContent=['#'+(n(id)+1),chosen.time,chosen.step!=null?'step '+chosen.step:'',...keys.map(k=>names[k]+' '+value(chosen[k]))].filter(Boolean).join('　');
    const layers=Object.entries(chosen.layers||{}).filter(([,p])=>ok(p.current)).sort((a,b)=>b[1].current-a[1].current);
    const host=get('layers');host.replaceChildren();
    if(layers.length){
      const table=document.createElement('table');
      for(const row of [['当前最不均衡的层 · 前 5','峰均比','均衡度 1 / 峰均比','估算峰均比'],...layers.slice(0,5).map(([l,p])=>['Layer '+l,value(p.current),(100/p.current).toFixed(2)+'%',value(p.update)])]){
        const tr=table.insertRow();for(const v of row)tr.insertCell().textContent=v
      }
      host.append(table)
    }
    chart.onpointerdown=e=>{
      let best=0;
      for(let i=1;i<points.length;i++)if(Math.abs(x(i)-e.offsetX)<Math.abs(x(best)-e.offsetX))best=i;
      slider.value=best;draw()
    };
  }
  get('worst').onclick=()=>{slider.value=worst;draw()};slider.oninput=draw;
  select.onchange=change;window.addEventListener('resize',draw);change();
  new ResizeObserver(draw).observe(get('view'));
}
