(function () {
  'use strict';
  var root = document.getElementById('pd-diagnostic');
  var data = JSON.parse(root.querySelector('#pd-data').textContent);
  var allData=data;
  function knownIdle(f){var es=Object.values(f.P).concat(Object.values(f.D));return es.length&&es.every(function(e){return e.num_requests_running===0&&e.num_requests_waiting===0;});}
  var activityFirst=0,activityLast=allData.length-1;
  while(activityFirst<allData.length&&knownIdle(allData[activityFirst]))activityFirst++;
  while(activityLast>=activityFirst&&knownIdle(allData[activityLast]))activityLast--;
  var activityData=activityFirst<=activityLast?allData.slice(Math.max(0,activityFirst-2),Math.min(allData.length,activityLast+3)):allData;
  function windowRows(rows){return rows.filter(function(r){return r[0]>=data[0].t&&r[0]<=data[data.length-1].t;});}
  var definitions = JSON.parse(root.querySelector('#pd-balances').textContent).defs;
  ['external_prefix_cache_queries_total','external_prefix_cache_hits_total'].forEach(function(metric,n){definitions[metric]={label:n?'外部KV累计命中':'外部KV累计查询',unit:'token（累计原值）',percent:false};});
  var input = root.querySelector('#pd-time');
  var select = root.querySelector('#pd-balance-metric');
  var index = 0;
  var key = 'kv_cache_usage_perc';
  var active = 'pd-chart-queue';
  var reportMode = root.getAttribute('data-report') === 'true';
  var peakChoices = {};
  var viewStates = {};
  function chooseIndex(mode, value) {
    if (reportMode) { viewStates[mode].index = value; renderReportSection(root.querySelector('#' + mode)); }
    else { index = value; renderDetails(); }
    save();
  }
  var peakSeries = '', peakCount = 3, peaks = [];
  var balanceRole=Object.keys(data[0].D).length?'D':'P';
  var engineIds = Object.keys(data[0][balanceRole]);
  var colors = ['var(--viz-series-1,var(--blue))', 'var(--viz-series-2,var(--orange))'];
  function element(tag, attrs, text) {
    var node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    Object.keys(attrs || {}).forEach(function (k) { node.setAttribute(k, attrs[k]); });
    if (attrs && attrs['data-tooltip']) {
      var title = document.createElementNS('http://www.w3.org/2000/svg', 'title');
      title.textContent = attrs['data-tooltip']; node.appendChild(title);
    }
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function text(svg, x, y, value, anchor) {
    svg.appendChild(element('text', { x: x, y: y, fill: 'var(--muted-foreground)', 'text-anchor': anchor || 'start', 'class': 'text-small' }, value));
  }
  function setup(container, height, title) {
    container.replaceChildren();
    var heading = document.createElement('h3'); heading.textContent = title; container.appendChild(heading);
    var width = Math.max(280, container.clientWidth);
    var svg = element('svg', { width: '100%', height: height, role: 'img', 'aria-label': title });
    container.appendChild(svg);
    return { svg: svg, width: width };
  }
  function total(f, role, metric) {
    var values=Object.values(f[role]).map(function(e){return e[metric];});return !values.length||values.some(function(v){return !Number.isFinite(v);})?null:values.reduce(function(a,b){return a+b;},0);
  }
  function roleReadout(f){return ['P','D'].filter(function(role){return Object.keys(f[role]).length;}).map(function(role){var r=total(f,role,'num_requests_running'),w=total(f,role,'num_requests_waiting');return role+'：'+(r===null?'缺测':r)+' 运行 / '+(w===null?'缺测':w)+' 等待';}).join('　');}
  function format(v) { if(!Number.isFinite(v))return '缺测';return definitions[key].percent ? (v * 100).toFixed(2) + '%' : String(v); }
  function peakCandidates(rows, column, count) {
    var ranked = rows.map(function (r, i) { return { index: i, t: data[i].t, value: r[column] }; }).filter(function (p) { return Number.isFinite(p.value) && p.value > 0; });
    ranked.sort(function (a, b) { return b.value - a.value || a.index - b.index; });
    var selected = [];
    ranked.forEach(function (p) { if (selected.length < count && selected.every(function (q) { return Math.abs(q.t - p.t) >= 0.5; })) selected.push(p); });
    return selected;
  }
  function preparePeaks(){peaks=[];peakSeries='';root.querySelector('#pd-peak-series').replaceChildren();root.querySelector('#pd-peak-list').replaceChildren();}
  function appendPeakButtons(){}
  function chartConfig(section){var c=JSON.parse(section.querySelector('[data-viz-chart]').textContent),view=viewStates[section.id]?.view;return view&&c.views?.[view]?Object.assign({},c,c.views[view]):c;}
  function bulkSelection(legend,labels,visible,redraw){
    [['全选',true],['取消全选',false]].forEach(function(choice){var b=document.createElement('button');b.type='button';b.className='btn';b.textContent=choice[0];b.dataset.bulkSelection=choice[1]?'all':'none';b.addEventListener('click',function(){labels.forEach(function(label){visible[label]=choice[1];});redraw();});legend.appendChild(b);});
  }
  function lineChart(container, mode, suppliedConfig) {
    var config=suppliedConfig||chartConfig(container.parentElement),rows=windowRows(config.rows);
    var state=viewStates[mode]||(viewStates[mode]={index:0,series:'',count:3,metric:'kv_cache_usage_perc'});
    var visible=state.visible||(state.visible={});
    container.replaceChildren();var heading=document.createElement('h3');heading.textContent=config.title;container.appendChild(heading);
    var legend=document.createElement('div');legend.className='viz-row';legend.setAttribute('aria-label',config.title+' 曲线显示开关');container.appendChild(legend);
    if(mode==='pd-chart-cache'||mode==='pd-chart-transfer')bulkSelection(legend,config.columns.slice(1),visible,function(){renderReportSection(root.querySelector('#'+mode));});
    config.columns.slice(1).forEach(function(label,n){
      var role=label.charAt(0)==='P'?0:1,enabled=visible[label]!==false;
      var button=document.createElement('button');button.type='button';button.className='btn';button.setAttribute('aria-pressed',String(enabled));button.setAttribute('aria-label',(enabled?'隐藏':'显示')+label);
      var swatch=element('svg',{width:32,height:14,'aria-hidden':'true'});swatch.appendChild(element('line',{x1:0,x2:32,y1:7,y2:7,stroke:config.spec.colors?.[n]||colors[role],'stroke-width':2,'stroke-dasharray':(config.spec.dashed?.[n]??(n%2===1))?'7 5':'none'}));button.appendChild(swatch);
      var name=document.createElement('span');name.textContent=((mode==='pd-chart-cache'||mode==='pd-chart-transfer')?label.replace(/^[PD] \/ /,''):label)+(enabled?'':'（已隐藏）');button.appendChild(name);
      button.addEventListener('click',function(){visible[label]=!enabled;if(reportMode)renderReportSection(root.querySelector('#'+mode));else show(mode);});legend.appendChild(button);
    });
    if(mode==='pd-chart-cache'||mode==='pd-chart-transfer')bvDisplay.group(legend,balanceRole,engineIds);var note=document.createElement('div');note.className='text-small text-muted';note.textContent=config.note||'点击图例显示/隐藏曲线 · P同色、D同色 · 实线运行/容量/查询，虚线等待/deferred/命中';container.appendChild(note);

    var w=Math.max(280,container.clientWidth),left=mode==='pd-chart-transfer'?100:56,right=w-16,top=28,bottom=280,height=330;
    var svg=element('svg',{width:'100%',height:height,role:'img','aria-label':config.title+'，点击上方图例切换曲线'});container.appendChild(svg);
    var values=rows.flatMap(function(r){return r.slice(1).filter(function(v){return v!==null;});});
    var maximum=Math.max.apply(null,values.concat([1])),ceiling=config.spec.yMax||Math.ceil(maximum/4)*4,end=data[data.length-1].t,start=data[0].t;
    function x(v){return left+(v-start)/(end-start||1)*(right-left);}function y(v){return bottom-v/ceiling*(bottom-top);}
    text(svg,left,16,config.spec.yLabel);
    for(var tick=0;tick<=4;tick++){var value=ceiling*tick/4;svg.appendChild(element('line',{x1:left,x2:right,y1:y(value),y2:y(value),stroke:'var(--border)'}));text(svg,left-8,y(value)+4,Math.round(value).toLocaleString(),'end');}

    var engineAxis=mode==='pd-chart-cache'||mode==='pd-chart-transfer';
    bvDisplay.axis(svg,text,x,start,end,w<500?3:5,engineAxis,engineAxis?'距窗口首采样点':'距采集首点');
    config.columns.slice(1).forEach(function(label,n){if(visible[label]===false)return;
      var role=label.charAt(0)==='P'?0:1,dashed=config.spec.dashed?.[n]??(n%2===1),points=[];
      function flush(){if(points.length)svg.appendChild(element('polyline',{points:points.join(' '),fill:'none',stroke:config.spec.colors?.[n]||colors[role],'stroke-width':2,'stroke-dasharray':dashed?'7 5':'none','pointer-events':'none','data-series':label}));points=[];}
      rows.forEach(function(row){if(row[n+1]===null)flush();else points.push(x(row[0])+','+y(row[n+1]));});flush();
      if(mode==='pd-chart-transfer'&&dashed)rows.forEach(function(row,i){if(i%6===0&&row[n+1]!==null)svg.appendChild(element('circle',{cx:x(row[0]),cy:y(row[n+1]),r:3,fill:'var(--background)',stroke:config.spec.colors?.[n]||colors[role],'stroke-width':2,'pointer-events':'none'}));});
    });
    rows.forEach(function(row,i){var a=i?(x(rows[i-1][0])+x(row[0]))/2:left,b=i<rows.length-1?(x(row[0])+x(rows[i+1][0]))/2:right;
      var label=data[i].time+' ｜ '+config.columns.slice(1).map(function(name,n){return visible[name]===false?null:name+' '+(row[n+1]===null?'未计算':Number(row[n+1].toFixed(2)));}).filter(Boolean).join(' · ');
      var mark=element('rect',{x:a,y:top,width:b-a,height:bottom-top,fill:'transparent','data-tooltip':label});mark.addEventListener('click',function(){chooseIndex(mode,i);});svg.appendChild(mark);
    });
    if(visible[peakSeries]!==false)peaks.forEach(function(p,n){svg.appendChild(element('circle',{cx:x(data[p.index].t),cy:y(p.value),r:5,fill:colors[peakSeries.charAt(0)==='P'?0:1],'data-tooltip':'#'+(n+1)+' · '+data[p.index].time+' · '+p.value}));});
    var cursor=element('line',{'data-sample-cursor':'true',y1:top,y2:bottom,stroke:'var(--foreground)','stroke-width':1,'stroke-dasharray':'4 4','pointer-events':'none'});svg.appendChild(cursor);container.updateSampleCursor=function(i){var at=x(data[i].t);cursor.setAttribute('x1',at);cursor.setAttribute('x2',at);cursor.setAttribute('data-index',i);cursor.setAttribute('data-time',data[i].time);};container.updateSampleCursor(state.index);
    appendPeakButtons(container);
  }
  function engineLines(container, mode) {
    mode=mode||'pd-chart-cache';
    var percent=definitions[key].percent;
    var seriesColors=engineIds.map(function(id,n){var hue=balanceRole==='P'?212:28;return 'hsl('+hue+', '+(60+(n%3)*10)+'%, '+(30+(n%5)*10)+'%)';});
    lineChart(container,mode,{
      title:balanceRole+' 各 engine · '+definitions[key].label,
      columns:['分钟'].concat(engineIds.map(function(id){return balanceRole+' / '+id;})),
      rows:data.map(function(frame){return [frame.t].concat(engineIds.map(function(id){var v=frame[balanceRole][id][key];return Number.isFinite(v)?v*(percent?100:1):null;}));}),
      spec:{yLabel:percent?'KV占用 (%)':definitions[key].unit,yMax:percent?100:Math.max(1,...allData.flatMap(function(f){return Object.values(f[balanceRole]).map(function(e){return e[key];}).filter(Number.isFinite);})),colors:seriesColors,dashed:engineIds.map(function(){return false;})},
      note:'每条线对应一个 engine · 点击图例独立显示/隐藏 · 缺测断线，不补零 · 与热力图共用原始采样和时间游标'
    });
  }
  function heatmap(container,mode) {
    mode=mode||'pd-chart-cache';
    var state=viewStates[mode]||{},visible=state.visible||(state.visible={}),labels=engineIds.map(function(id){return balanceRole+' / '+id;}),shown=engineIds.filter(function(id){return visible[balanceRole+' / '+id]!==false;});
    var height = 90 + shown.length * 35;
    var plot = setup(container, height, balanceRole+' 各 engine · ' + definitions[key].label);
    var svg = plot.svg, left = Math.min(plot.width*0.4,Math.max(100,...engineIds.map(function(id){return id.length*7+24;}))), right = plot.width - 10, cell = (right - left) / data.length;
    var scaleMax=definitions[key].percent?1:Math.max(1,...allData.flatMap(function(f){return Object.values(f[balanceRole]).map(function(e){return e[key];}).filter(Number.isFinite);}));
    var legend=document.createElement('div');legend.className='viz-row';legend.style.margin='12px 0';bulkSelection(legend,labels,visible,function(){renderReportSection(root.querySelector('#'+mode));});labels.forEach(function(label){var b=document.createElement('button');b.type='button';b.className='btn';b.textContent=label.replace(/^[PD] \/ /,'');b.setAttribute('aria-pressed',String(visible[label]!==false));b.addEventListener('click',function(){visible[label]=visible[label]===false;renderReportSection(root.querySelector('#'+mode));});legend.appendChild(b);});bvDisplay.group(legend,balanceRole,engineIds);container.insertBefore(legend,svg);
    text(svg, 4, 20, shown.length?'深色表示数值较高 · 点击色块检查该采样点':'请选择 engine 或点击全选');
    for (var engine = 0; engine < shown.length; engine++) {
      text(svg, 4, 60 + engine * 35, shown[engine]);
      data.forEach(function (f, i) {
        var value = f[balanceRole][shown[engine]][key];
        var mark = element('rect', { x: left + i * cell, y: 39 + engine * 35, width: cell, height: 29, fill: colors[balanceRole==='P'?0:1], 'fill-opacity': Number.isFinite(value)?0.08 + 0.92 * value / scaleMax:0, 'data-tooltip': f.time + ' · '+balanceRole+' / '+shown[engine]+' · ' + format(value) });
        mark.addEventListener('click', function () { chooseIndex(mode, i); }); svg.appendChild(mark);
      });
    }

    bvDisplay.heatTicks(svg,text,data,left,right,cell,height);
    peaks.forEach(function (p, n) { var row = engineIds.indexOf(peakSeries.slice(1)); text(svg, left + (p.index + 0.5) * cell, 60 + row * 35, String(n + 1), 'middle'); });
    var cursor=element('line',{'data-sample-cursor':'true',y1:35,y2:35+shown.length*35,stroke:'var(--foreground)','stroke-width':1,'stroke-dasharray':'4 4','pointer-events':'none'});svg.appendChild(cursor);container.updateSampleCursor=function(i){var at=left+(i+0.5)*cell;cursor.setAttribute('x1',at);cursor.setAttribute('x2',at);cursor.setAttribute('data-index',i);cursor.setAttribute('data-time',data[i].time);};container.updateSampleCursor(index);
    appendPeakButtons(container);
  }
  function bars(target,requestedRole,requestedMetric,requestedFrame){
    var role=requestedRole||balanceRole,metric=requestedMetric||key,f=requestedFrame||data[index],entries=Object.entries(f[role]);if(!entries.length){target.replaceChildren();return;}
    var percent=metric==='kv_cache_usage_perc',label=definitions[metric].label,max=percent?1:Math.max(1,...allData.flatMap(function(frame){return Object.values(frame[role]).map(function(e){return e[metric];}).filter(Number.isFinite);}));
    var figure=document.createElement('figure');figure.className='metric-plot';figure.dataset.snapshotChart='true';figure.dataset.snapshotRole=role;figure.dataset.snapshotMetric=metric;var title=document.createElement('figcaption');title.textContent=f.time+' · '+role+' engine '+label;figure.appendChild(title);var scale=document.createElement('div');scale.className='text-small text-muted';scale.textContent=percent?'占用比例 · 0–100%':'全轮同角色统一标尺 · 0–'+max;figure.appendChild(scale);
    entries.forEach(function(pair){var value=pair[1][metric],item=document.createElement('div');item.className='metric-item';item.dataset.plotRole=role;item.dataset.plotEngine=role+'/'+pair[0];var row=document.createElement('div');row.className='metric-bar-row';var name=document.createElement('span');name.className='metric-bar-label';name.textContent=pair[0];var track=document.createElement('div');track.className='metric-track';var fill=document.createElement('div');fill.className='metric-fill '+(role==='P'?'metric-p':'metric-d');fill.style.width=(Number.isFinite(value)?Math.max(0,Math.min(100,value/max*100)):0)+'%';track.appendChild(fill);var number=document.createElement('span');number.className='metric-bar-value';number.textContent=Number.isFinite(value)?percent?(value*100).toFixed(2)+'%':String(value):'缺测';number.dataset.rawValue=Number.isFinite(value)?String(value):'missing';row.append(name,track,number);item.appendChild(row);if(!Number.isFinite(value)){var why=document.createElement('p');why.className='metric-bar-detail text-small text-muted';var fetch=f.fetch_windows?.[pair[1].source_target];why.textContent=fetch&&fetch.status!=='observed'?'采样失败：'+fetch.status:'此采样端点没有上报该字段；不补0。';item.appendChild(why);}figure.appendChild(item);});target.replaceChildren(figure);
  }
  root.renderEngineSnapshot=function(target,frame,role,metric){bars(target,role,metric,frame);};
  function renderDetails() {
    var f = data[index]; input.value = index;
    root.querySelector('#pd-time-label').textContent = f.time + ' 北京时间 · ' + (index + 1) + '/' + data.length;
    root.querySelector('#pd-readout').textContent = roleReadout(f);
    if (active === 'pd-chart-transfer') {
      var detail=root.querySelector('#pd-readout'),role=balanceRole;
      if(index===0)detail.textContent='首个采样点没有前值，无法计算区间增量。';
      else {
        var previous=data[index-1],seconds=(f.t-previous.t)*60;
        function deltaMetric(metric){var ids=Object.keys(f[role]);if(!ids.length)return {status:'missing'};var value=0;
          for(var id of ids){var a=previous[role][id][metric],b=f[role][id][metric];if(!Number.isFinite(a)||!Number.isFinite(b))return {status:'missing'};if(b<a)return {status:'counter_reset'};value+=b-a;}return {status:'observed',value:value};}
        var q=deltaMetric('external_prefix_cache_queries_total'),h=deltaMetric('external_prefix_cache_hits_total');
        if(q.status==='counter_reset'||h.status==='counter_reset')detail.textContent=role+'存在单engine计数回退；本区间不汇总增量、不计算速率。';
        else if(q.status==='missing'||h.status==='missing')detail.textContent='缺少逐engine外部KV计数；不从聚合量补造本图时序。';
        else detail.textContent=previous.time+'–'+f.time+' ｜ '+role+'查询 '+q.value.toLocaleString()+' token；命中 '+h.value.toLocaleString()+' token；差额 '+(q.value-h.value).toLocaleString()+' token；采样间隔 '+seconds.toFixed(3)+'s。';
      }
    }
    var tbody = root.querySelector('#pd-engine-table'); tbody.replaceChildren();
    ['P', 'D'].forEach(function (role) { Object.entries(f[role]).forEach(function (pair) { var tr = document.createElement('tr'); [role + ' / ' + pair[0], pair[1].num_requests_running, pair[1]['num_requests_waiting_by_reason:capacity'], pair[1]['num_requests_waiting_by_reason:deferred'], Number.isFinite(pair[1].kv_cache_usage_perc)?(pair[1].kv_cache_usage_perc * 100).toFixed(2) + '%':'缺测'].forEach(function (value) { var td = document.createElement('td'); td.textContent = value===null?'缺测':value; tr.appendChild(td); }); tbody.appendChild(tr); }); });
    var values = Object.values(f[balanceRole]).map(function (e) { return e[key]; });
    root.querySelector('#pd-balance-summary').textContent = 'D 最大 ' + format(Math.max.apply(null, values)) + ' · 最小 ' + format(Math.min.apply(null, values)) + ' ｜ P 独立观察，不参加 D 均衡比较';
    if (active === 'pd-chart-cache' && !reportMode) bars();
  }
  function renderReportSection(section) {
    var id = section.id,engineView=id==='pd-chart-cache'||id==='pd-chart-transfer';
    var state = viewStates[id] || (viewStates[id] = { index: 0, series: '', count: 3, metric: 'kv_cache_usage_perc' });
    if(id==='pd-chart-transfer'&&!state.externalCounterInitialized){state.metric='external_prefix_cache_queries_total';state.chartType='line';state.externalCounterInitialized=true;}
    data=state.window==='full'?allData:activityData;state.index=Math.min(state.index,data.length-1);
    active = id; index = state.index; peakSeries = state.series; peakCount = state.count; key = state.metric;
    preparePeaks(); state.series = peakSeries; section.hidden = false;
    var old = section.querySelector('[data-local-controls]');var keepScope=old?.querySelector('.bv-scope details')?.open; if (old) old.remove();
    var controls = document.createElement('div'); controls.className = 'viz-controls'; controls.setAttribute('data-local-controls', '');
    function picker(label, choices, current, onChange) {
      var wrap = document.createElement('label'); wrap.className = 'form-label'; wrap.textContent = label;
      var field = document.createElement('select'); field.className = 'form-select';
      choices.forEach(function (choice) { var option = document.createElement('option'); option.value = choice[0]; option.textContent = choice[1]; field.appendChild(option); });
      field.value = current; field.addEventListener('change', function () { onChange(field.value); renderReportSection(section); });
      wrap.appendChild(field); controls.appendChild(wrap);
    }
    picker('显示窗口', [['activity','观测活动窗口'],['full','完整采集窗口']],state.window||'activity',function(value){state.window=value;state.index=0;});
    var scopeNote=document.createElement('div');bvDisplay.note(scopeNote,state.window,data.length,allData.length,'仅缩放视图：连续已知零负载前后各保留2点；缺测与内部空闲不裁剪。保留全部原点，吞吐/分位统计不变。当前 '+data.length+' / '+allData.length+' 点；非精确bench或稳态边界。');
    var baseConfig=JSON.parse(section.querySelector('[data-viz-chart]').textContent);if(baseConfig.views)picker('图中指标',(id==='pd-chart-qps'?[]:[['queue','运行/排队']]).concat(Object.entries(baseConfig.views).map(function(pair){return [pair[0],pair[1].label];})),state.view||(id==='pd-chart-qps'?(baseConfig.title.includes('QPS')?'qps':'completed'):'queue'),function(value){state.view=value;});
    if (engineView) {
      balanceRole=state.role||(Object.keys(data[0].D).length?'D':'P');engineIds=Object.keys(data[0][balanceRole]);
      picker('角色',['P','D'].filter(function(role){return Object.keys(data[0][role]).length;}).map(function(role){return [role,role+' 侧'];}),balanceRole,function(value){state.role=value;});
      picker('比较指标',(id==='pd-chart-transfer'?['external_prefix_cache_queries_total','external_prefix_cache_hits_total']:['kv_cache_usage_perc','num_requests_running','num_requests_waiting']).map(function(k){return [k,definitions[k].label];}),key,function(value){state.metric=value;});
      picker('图表形式',[['heatmap','热力图'],['line','折线图']],state.chartType||'line',function(value){state.chartType=value;});
    }
    if(id==='pd-chart-cache'){
      var moduleTitle=section.querySelector('[data-engine-module-title]');if(!moduleTitle){moduleTitle=document.createElement('h3');moduleTitle.dataset.engineModuleTitle='true';moduleTitle.className='engine-module-title';section.insertBefore(moduleTitle,section.firstChild);var moduleNote=document.createElement('p');moduleNote.className='report-policy-note';moduleNote.dataset.engineModuleNote='true';moduleTitle.after(moduleNote);}
      moduleTitle.textContent='同角色 '+balanceRole+' engine 负载 / KV';section.querySelector('[data-engine-module-note]').textContent='使用同轮原始 Gauge 采样；P、D 独立观察，缺测不补零。';
    }
    if(keepScope)scopeNote.querySelector('details').open=true;controls.appendChild(scopeNote);
    var container = section.querySelector('[data-viz-container]'); section.insertBefore(controls,container);
    if(engineView){if((state.chartType||'line')==='line')engineLines(container,id);else heatmap(container,id);}else lineChart(container,id);
    if(id==='pd-chart-queue'||id==='pd-chart-qps')bvDisplay.titlebar(container,controls);var local = document.createElement('div');local.setAttribute('data-sampling-inspector',id);
    var graphTitle=engineView?balanceRole+' 各 engine · '+definitions[key].label:chartConfig(section).title;
    var title=document.createElement('h3');title.textContent=graphTitle+' · 采样点检查';local.appendChild(title);
    var time = document.createElement('label'); time.className='form-label';time.setAttribute('for',id+'-sample-time');time.textContent='采样点检查 · '+data[index].time+' 北京时间 · '+(index+1)+'/'+data.length;
    var range=document.createElement('input');range.type='range';range.className='form-range';range.min=0;range.max=data.length-1;range.value=index;range.setAttribute('aria-label',id+' 查看时刻');
    range.id=id+'-sample-time';
    local.appendChild(time);local.appendChild(range);
    renderDetails();
    var readout=document.createElement('div');readout.className='text-small';local.appendChild(readout);
    var viewReadout=document.createElement('div');viewReadout.className='text-small';viewReadout.dataset.supplyReadout='true';local.appendChild(viewReadout);
    var transferReadout=document.createElement('div');transferReadout.className='text-small';transferReadout.hidden=id!=='pd-chart-transfer';local.appendChild(transferReadout);
    var details=document.createElement('details');
    var summary=document.createElement('summary');summary.textContent='查看所选时刻的逐 engine 明细';details.appendChild(summary);
    var wrapper=document.createElement('div');wrapper.className='table-responsive';
    var table=document.createElement('table');table.className='table table-sm';
    var head=document.createElement('thead');var header=document.createElement('tr');
    ['角色 / engine','运行','capacity','deferred','KV 使用率'].forEach(function(label){var th=document.createElement('th');th.textContent=label;header.appendChild(th);});head.appendChild(header);table.appendChild(head);
    var body=document.createElement('tbody');
    table.appendChild(body);wrapper.appendChild(table);details.appendChild(wrapper);local.appendChild(details);
    var target;
    var engineInspection;if(engineView||id==='pd-chart-queue'){engineInspection=document.createElement('details');engineInspection.className='report-policy-detail';engineInspection.dataset.engineInspection=id;engineInspection.open=state.engineInspectionOpen===true;var inspectionTitle=document.createElement('summary');inspectionTitle.textContent='展开逐 engine 检查';engineInspection.appendChild(inspectionTitle);engineInspection.addEventListener('toggle',function(){state.engineInspectionOpen=engineInspection.open;});local.appendChild(engineInspection);}
    var snapshotMetric='num_requests_running',snapshotTargets={};
    if(engineView){target=document.createElement('div');engineInspection.appendChild(target);}
    if(id==='pd-chart-queue'){var snapshotControl=document.createElement('label');snapshotControl.className='form-label';snapshotControl.textContent='逐engine检查';var metricSelect=document.createElement('select');metricSelect.className='form-select';metricSelect.dataset.snapshotMetric='true';[['num_requests_running','运行请求'],['num_requests_waiting','等待请求'],['kv_cache_usage_perc','KV占用']].forEach(function(o){var option=document.createElement('option');option.value=o[0];option.textContent=o[1];metricSelect.appendChild(option);});snapshotControl.appendChild(metricSelect);engineInspection.appendChild(snapshotControl);var grid=document.createElement('div');grid.className='metric-plot-grid';['P','D'].forEach(function(role){if(Object.keys(data[0][role]).length){var t=document.createElement('div');snapshotTargets[role]=t;grid.appendChild(t);}});engineInspection.appendChild(grid);metricSelect.onchange=function(){snapshotMetric=metricSelect.value;refreshInspector();};}

    function refreshInspector(){
      data=state.window==='full'?allData:activityData;
      active=id;index=state.index;key=state.metric;
      var frame=data[index];
      range.value=index;
      if(container.updateSampleCursor)container.updateSampleCursor(index);
      bvDisplay.stamp(time,frame.time,index,data.length);
      readout.textContent=roleReadout(frame);
      var visibleConfig=chartConfig(section),vr=visibleConfig.rows.find(function(r){return r[0]===frame.t;});viewReadout.textContent=state.view&&state.view!=='queue'&&vr?visibleConfig.columns.slice(1).map(function(name,n){return name+'：'+(vr[n+1]===null?'缺测':Number(vr[n+1].toFixed(3)));}).join(' / ')+(state.view==='completed'&&vr[1]!==null&&vr[2]!==null?' / 完成差额：'+(vr[1]-vr[2])+' 请求（非KV就绪库存）':''):'';
      renderDetails();
      if(id==='pd-chart-transfer')transferReadout.textContent='展示各 engine 每次抓取的累计原值；不换算增量速率。计数回退需结合进程身份解释。';
      body.replaceChildren();
      ['P','D'].forEach(function(role){Object.entries(frame[role]).forEach(function(pair){var row=document.createElement('tr');[role+' / '+pair[0],pair[1].num_requests_running,pair[1]['num_requests_waiting_by_reason:capacity'],pair[1]['num_requests_waiting_by_reason:deferred'],Number.isFinite(pair[1].kv_cache_usage_perc)?(pair[1].kv_cache_usage_perc*100).toFixed(2)+'%':'缺测'].forEach(function(value){var td=document.createElement('td');td.textContent=value===null?'缺测':value;row.appendChild(td);});body.appendChild(row);});});
      if(target)bars(target);
      Object.entries(snapshotTargets).forEach(function(pair){bars(pair[1],pair[0],snapshotMetric);});
    }
    range.addEventListener('input',function(){state.index=Number(range.value);refreshInspector();});
    range.addEventListener('change',save);
    refreshInspector();
    container.appendChild(local);
  }
  function show(id) {
    active = id;
    if (reportMode) {
      root.querySelectorAll('[data-viz-composition]').forEach(function (section) {
        renderReportSection(section);
      });
      root.querySelector('[role="tablist"]').hidden=true;
      root.querySelector('#pd-balance-controls').hidden=true;
      root.querySelector('#pd-peak-series').parentElement.parentElement.hidden=true;
      root.querySelector('#pd-peak-list').hidden=true;
      input.parentElement.hidden=true;
      return;
    }
    preparePeaks();
    root.querySelectorAll('[data-viz-composition]').forEach(function (section) { section.hidden = section.id !== id; });
    root.querySelectorAll('[role="tab"]').forEach(function (tab) { var selected = tab.getAttribute('aria-controls') === id; tab.classList.toggle('active', selected); tab.setAttribute('aria-selected', String(selected)); });
    var balance = id === 'pd-chart-cache';
    root.querySelector('#pd-balance-controls').hidden = !balance; root.querySelector('#pd-balance-detail').hidden = !balance;
    var container = root.querySelector('#' + id + ' [data-viz-container]');
    if (balance) heatmap(container); else lineChart(container, id);
    renderDetails();
  }
  function restore(state) {
    if (state && Number.isInteger(state.sampleIndex) && state.sampleIndex >= 0 && state.sampleIndex < data.length) index = state.sampleIndex;
    if (state && Object.prototype.hasOwnProperty.call(definitions, state.balanceMetric)) key = state.balanceMetric;
    select.value = key;
  }
  function save() {
    if (window.openai && window.openai.setWidgetState) window.openai.setWidgetState({ modelContent: { sampleIndex: index, time: data[index].time, balanceMetric: key }, privateContent: null }).catch(function () {});
  }
  restore(window.openai && window.openai.widgetState && window.openai.widgetState.modelContent);
  root.querySelectorAll('[role="tab"]').forEach(function (tab) { tab.addEventListener('click', function () { show(tab.getAttribute('aria-controls')); }); });
  input.addEventListener('input', function () { index = Number(input.value); renderDetails(); }); input.addEventListener('change', save);
  input.max = data.length - 1;
  root.querySelector('#pd-peak-series').addEventListener('change', function (event) { peakSeries = event.target.value; peakChoices[active] = peakSeries; show(active); });
  root.querySelector('#pd-peak-count').addEventListener('change', function (event) { peakCount = Number(event.target.value); show(active); });
  select.addEventListener('change', function () { key = select.value; show(active); save(); });
  window.addEventListener('openai:set_globals', function (event) { restore(event.detail && event.detail.globals && event.detail.globals.widgetState && event.detail.globals.widgetState.modelContent); show(active); });
  var lastWidth = 0;
  if (typeof ResizeObserver !== 'undefined') {
    var observer = new ResizeObserver(function () { if (!root.isConnected) { observer.disconnect(); return; } var width = root.clientWidth; if (width !== lastWidth) { lastWidth = width; show(active); } }); observer.observe(root);
  }
  show(active);
})();
