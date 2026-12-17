// Preserve one row per engine. Filtering never changes the unit scales or raw evidence.
for (const chart of document.querySelectorAll('.pd-compare')) {
  const controls = chart.querySelector('.pd-options');
  const groups = [...chart.querySelectorAll('.pd-group')];
  const engines = new Map();
  for (const row of chart.querySelectorAll('.pd-entry')) {
    engines.set(row.dataset.side+'/'+row.dataset.engine, row.dataset.side);
  }
  function element(parent, tag, text) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    parent.append(node);
    return node;
  }
  const tools = element(controls,'div');
  function picker(title, options) {
    const select = element(element(tools,'label',title),'select');
    for (const [value,text] of options) select.add(new Option(text,value));
    select.onchange = refresh;
    return select;
  }
  const sides = [...new Set(engines.values())];
  const role = picker('角色', [['all','全部'], ...sides.map(s=>[s,s+' 侧'])]);
  role.disabled = sides.length === 1;
  const mode = picker('图表形式',[['bar','条形图'],['heat','热力图'],['value','数值表']]);
  const reset = element(tools,'button','重置');
  reset.type = 'button';
  function chips(title, entries) {
    const strip = element(controls,'div');
    element(strip,'span',title);
    const buttons = new Map();
    for (const [id,text,side] of entries) {
      const b = element(strip,'button',text);
      b.type='button';
      if(side) b.dataset.side=side;
      b.setAttribute('aria-pressed','true');
      b.onclick=()=>{
        b.setAttribute('aria-pressed',String(b.getAttribute('aria-pressed')!=='true'));
        refresh();
      };
      buttons.set(id,b);
    }
    return buttons;
  }
  const engineButtons=chips('实例',[...engines].map(([key,side])=>[key,key.slice(2),side]));
  const metricButtons=chips('指标',groups.map(g=>[g,g.dataset.name]));
  const selected=b=>!b.hidden && b.getAttribute('aria-pressed')==='true';
  const allowed=side=>role.value==='all'||role.value===side;
  function refresh(){
    chart.dataset.mode=mode.value;
    for(const b of engineButtons.values()) b.hidden=!allowed(b.dataset.side);
    for(const group of groups){
      const rows=[...group.querySelectorAll('.pd-entry')];
      const b=metricButtons.get(group);
      b.hidden=!rows.some(r=>allowed(r.dataset.side));
      for(const r of rows) r.hidden=!selected(engineButtons.get(r.dataset.side+'/'+r.dataset.engine));
      group.hidden=!selected(b)||rows.every(r=>r.hidden);
    }
    const empty=chart.querySelector('.pd-empty');
    empty.hidden=groups.some(g=>!g.hidden);
    empty.textContent='当前组合没有可显示的行，请选择实例和指标，或点击重置。';
  }
  reset.onclick=()=>{
    role.value='all'; mode.value='bar';
    for(const b of controls.querySelectorAll('[aria-pressed]')) b.setAttribute('aria-pressed','true');
    refresh();
  };
  refresh();
}
