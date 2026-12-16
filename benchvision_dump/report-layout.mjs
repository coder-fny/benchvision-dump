// Observer 0.3.5 embeds private rendering functions in its 1.5.0 template.
// Adapt their display calls at build time, including calls made on redraw.
// Work on a whole renderer or leave it unchanged if its signature has changed.
import { createReportView } from './report-view.mjs';

function adapt(source, render) {
  let code = source;
  function replace(start, replacement, end = start) {
    const i = code.indexOf(start);
    const last = end === start ? i : code.indexOf(end, i + start.length);
    if (i < 0 || last < 0 || code.indexOf(start, i + start.length) !== -1) {
      throw new Error('Unrecognized template anchor: ' + start);
    }
    code = code.slice(0, i) + replacement + code.slice(last + end.length);
  }
  try {
    render(replace);
    return code;
  } catch (error) {
    console.warn('[bvd] Keeping original ' + render.name + ': ' + error.message);
    return source;
  }
}

function timeSeries(replace) {
  replace('left=56,right=w-16', "left=mode==='pd-chart-transfer'?100:56,right=w-16");
  replace(
    'var count=w<500?3:5,engineAxis=',
    `
    var engineAxis=mode==='pd-chart-cache'||mode==='pd-chart-transfer';
    bvDisplay.axis(svg,text,x,start,end,w<500?3:5,engineAxis,engineAxis?'距窗口首采样点':'距采集首点');`,
    "'距首个采样点（分钟）','middle');",
  );
  replace(
    'var ticks = plot.width < 500 ? 3 : 5;',
    `
    bvDisplay.heatTicks(svg,text,data,left,right,cell,height);`,
    "'北京时间 · 每列一个实际采样点', 'middle');",
  );
  replace('text(svg, left, 20, shown.length?', 'text(svg, 4, 20, shown.length?');

  const controls = "var old = section.querySelector('[data-local-controls]');";
  replace(controls, controls + "var keepScope=old?.querySelector('.bv-scope details')?.open;");
  replace(
    "var scopeNote=document.createElement('p');scopeNote.className='text-small text-muted';scopeNote.textContent=",
    "var scopeNote=document.createElement('div');bvDisplay.note(scopeNote,state.window,data.length,allData.length,",
  );
  replace("非精确bench或稳态边界。';", "非精确bench或稳态边界。');");
  replace(
    'controls.appendChild(scopeNote);',
    "if(keepScope)scopeNote.querySelector('details').open=true;controls.appendChild(scopeNote);",
  );
  const inspector =
    "var local = document.createElement('div');local.setAttribute('data-sampling-inspector',id);";
  replace(
    inspector,
    "if(id==='pd-chart-queue'||id==='pd-chart-qps')bvDisplay.titlebar(container,controls);" + inspector,
  );
  replace(
    "time.textContent='采样点检查 · '+frame.time+' 北京时间 · '+(index+1)+'/'+data.length;",
    'bvDisplay.stamp(time,frame.time,index,data.length);',
  );

  const lineNote =
    "var note=document.createElement('div');note.className='text-small text-muted';note.textContent=config.note";
  replace(
    lineNote,
    "if(mode==='pd-chart-cache'||mode==='pd-chart-transfer')bvDisplay.group(legend,balanceRole,engineIds);" +
      lineNote,
  );
  replace(
    'container.insertBefore(legend,svg);',
    'bvDisplay.group(legend,balanceRole,engineIds);container.insertBefore(legend,svg);',
  );
}

function snapshots(replace) {
  replace('controls.after(legend);', 'controls.append(legend);');
  replace(
    'w=Math.max(320,figure.clientWidth),h=300,L=60,R=w-20',
    'w=Math.max(240,figure.clientWidth-2,Math.min(entries.length,7)*108+68),h=300,L=60,R=w-20',
  );
  const label = "svg.setAttribute('aria-label','逐engine快照对比折线，横轴不是时间');";
  replace(label, label + "svg.setAttribute('width',w);svg.setAttribute('height',h);");
  replace(
    'entries.forEach((row,i)=>{if(i%Math.max(1,Math.ceil(entries.length/6))===0',
    "entries.forEach((row,i)=>{if(bvDisplay.snapshotTick(i,entries.length))svg.appendChild(node('text',{x:x(i),y:B+22,'text-anchor':i===0?'start':i===entries.length-1?'end':'middle'",
    "'text-anchor':i===entries.length-1?'end':'start'",
  );
  const refresh = 'role.onchange=refresh;mode.onchange=refresh;refresh();';
  replace(
    refresh,
    refresh +
      `
    if(keys.length>3)bvDisplay.group(legend,null,keys);
    bvDisplay.resize(figure,refresh);`,
  );

  // The separate Prefill chart has its own window and selection state.
  replace('<p class="text-small text-muted" data-p-scope></p>', '<div data-p-scope></div>');
  replace(
    "panel.querySelector('[data-p-at]').textContent='采样点检查 · '+frames[i].time+' 北京时间 · '+(i+1)+'/'+frames.length;",
    "bvDisplay.stamp(panel.querySelector('[data-p-at]'),frames[i].time,i,frames.length);",
  );
  replace(
    "panel.querySelector('[data-p-scope]').textContent=",
    "bvDisplay.note(panel.querySelector('[data-p-scope]'),scope.value,frames.length,fullFrames.length,",
  );
  replace("非精确bench或稳态边界。';", "非精确bench或稳态边界。');");
  const scope = "const scope=panel.querySelector('[data-p-window]');";
  replace(scope, "bvDisplay.group(legend,'P',ids);" + scope);
  replace(
    'for(let tick=0;tick<=5;tick++){const seconds=(last-first)*60*tick/5;',
    `bvDisplay.axis(svg,(s,x,y,v,align)=>s.appendChild(el('text',{x,y,'font-size':11,fill:'currentColor','text-anchor':align},v)),
      x,first,last,w<500?3:5,true,'距窗口首采样点');`,
    "'距当前窗口首采样点（秒）'));",
  );
  replace(
    "'距首采样 '+Math.round((last-first)*60)+'秒 · 真实采样时差'",
    "'窗口跨度 '+bvDisplay.duration((last-first)*60,1)",
  );
}

function clientTimeline(replace) {
  replace(
    'w=Math.max(320,plot.clientWidth),left=w<500?78:130',
    'w=Math.max(400,plot.clientWidth),left=w<500?78:130',
  );
  replace(
    "svg.setAttribute('width','100%');svg.setAttribute('height',height);",
    "svg.setAttribute('width',w);svg.setAttribute('height',height);",
  );
  const toggle = "host.addEventListener('toggle',()=>{if(host.open)draw();});";
  replace(toggle, toggle + "window.addEventListener('resize',()=>{if(host.open)draw()});");
  replace("t.toFixed(2)+'s'))", "bvDisplay.elapsed(t,end,end/4)+(end>=60?'':'s')))");
  replace(
    "'距首条客户端请求 0–'+end.toFixed(2)+' 秒'",
    "'距首条客户端请求 0–'+bvDisplay.duration(end,1)",
  );
}

function workerTimeline(replace) {
  replace(
    "width: '100%', height: 310, role: 'img', 'aria-label': 'Mooncake READ 逐事件'",
    "width: w, height: 310, role: 'img', 'aria-label': 'Mooncake READ 逐事件'",
  );
}

// Keep run data out of the substitutions, including JSON inside executable scripts.
function renderer(script) {
  if (
    script.startsWith(
      "(function () {\n  'use strict';\n  var root = document.getElementById('pd-diagnostic');",
    )
  ) {
    return adapt(script, timeSeries);
  }
  if (script.startsWith('(function curateBenchmarkReport(')) {
    const end = script.lastIndexOf('\n})(');
    if (end >= 0) return adapt(script.slice(0, end), snapshots) + script.slice(end);
  }
  if (script.startsWith('(function(){\n const data=[')) {
    const start = script.lastIndexOf(",root=document.getElementById('request-analysis')");
    if (start >= 0) return script.slice(0, start) + adapt(script.slice(start), clientTimeline);
  }
  if (script.startsWith('(function drawWorkerTransfers(rows)')) {
    const end = script.indexOf('\n})([');
    if (end >= 0) return adapt(script.slice(0, end), workerTimeline) + script.slice(end);
  }
  return script;
}

export function formatReport(html, style) {
  if (html.includes('<meta name="benchmark-report-template" content="1.5.0">')) {
    html = html.replace(
      /<script>([\s\S]*?)<\/script>/g,
      (_, script) => '<script>' + renderer(script) + '</script>',
    );
  }
  const view = '<script>const bvDisplay=(' + createReportView.toString() + ')();</script>';
  return html.replace('</head>', () => style + view + '</head>');
}
