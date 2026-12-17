// Inlined in the standalone report. Keep this function independent of Node and module scope.

export function createReportView() {
  const node = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const pad = (v) => String(v).padStart(2, '0');
  function elapsed(sec, span, step) {
    if (span >= 60) {
      const total = Math.round(sec);
      return Math.floor(total / 60) + ':' + pad(total % 60);
    }
    const precision = step >= 1 ? 1 : step >= 0.1 ? 2 : 3;
    return String(+sec.toFixed(precision));
  }
  function axis(svg, draw, x, start, end, n, relative, caption) {
    const span = (end - start) * 60,
      step = span / n;
    for (let j = 0; j <= n; j++) {
      const at = start + ((end - start) * j) / n;
      draw(
        svg,
        x(at),
        302,
        elapsed((at - (relative ? start : 0)) * 60, span, step),
        j === n ? 'end' : j === 0 ? 'start' : 'middle',
      );
    }
    draw(svg, (x(start) + x(end)) / 2, 325, caption + (span >= 60 ? '（分:秒）' : '（秒）'), 'middle');
  }
  function duration(seconds, step) {
    return elapsed(seconds, seconds, step) + (seconds >= 60 ? '（分:秒）' : ' 秒');
  }
  function heatTicks(svg, draw, data, left, right, cell, height) {
    const last = data.length - 1,
      span = (data[last].t - data[0].t) * 60;
    const ticks = Math.min(last, Math.max(1, Math.floor((right - left) / 66)), 5);
    for (let j = 0; j <= ticks; j++) {
      const i = ticks ? Math.round((j * last) / ticks) : 0;
      draw(
        svg,
        left + (i + 0.5) * cell,
        height - 33,
        elapsed((data[i].t - data[0].t) * 60, span, span / (ticks || 1)),
        j === ticks ? 'end' : j ? 'middle' : 'start',
      );
    }
    draw(
      svg,
      (left + right) / 2,
      height - 6,
      span >= 60 ? '窗口时间（分:秒）' : '窗口时间（秒）',
      'middle',
    );
  }
  // A lone engine is both endpoints. Left-align it so the name fits inside the plot.
  function snapshotTick(i, count) {
    const last = count - 1,
      intervals = Math.min(6, last);
    return last === 0 || Math.round((Math.round((i * intervals) / last) * last) / intervals) === i;
  }
  function resize(figure, refresh) {
    let width = figure.clientWidth;
    new ResizeObserver(() => {
      const next = figure.clientWidth;
      if (next && next !== width) {
        width = next;
        refresh();
      }
    }).observe(figure);
  }
  function titlebar(container, controls) {
    const heading = container.querySelector(':scope>h3');
    if (!heading) return;
    const bar = node('div', 'plot-titlebar');
    bar.append(heading, ...controls.querySelectorAll('label'));
    controls.prepend(bar);
  }
  function note(box, mode, count, total, copy) {
    if (!box.classList.contains('bv-scope')) {
      const brief = node('span'),
        details = node('details'),
        summary = node('summary', null, '统计口径');
      details.append(summary, node('div', 'bv-note', copy));
      box.replaceChildren(brief, details);
      box.className = 'bv-scope';
    }
    box.firstChild.textContent =
      (mode === 'full' ? '完整采集窗口' : '观测活动窗口') + ' · ' + count + ' / ' + total + ' 个采样点';
    box.querySelector('.bv-note').textContent = copy;
  }
  function stamp(label, stamp, idx, count) {
    const wrap = label.closest('[data-sampling-inspector]');
    if (!label.parentElement.classList.contains('bv-stamp')) {
      const head = wrap.querySelector(':scope>h3'),
        bar = node('div', 'bv-stamp');
      head.textContent = '采样点检查';
      head.before(bar);
      bar.append(head, label);
      label.replaceChildren(node('time'), node('small'));
      const detail = wrap.querySelector(':scope>details');
      if (detail) detail.querySelector('summary').after(node('div', 'bv-instant'));
    }
    const clock = label.firstChild,
      match = stamp.match(/[T ](\d\d:\d\d:\d\d)(?:\.(\d+))?/);
    clock.textContent = match
      ? match[1] + (match[2] ? '.' + match[2].slice(0, 3).padEnd(3, '0') : '')
      : stamp;
    clock.dateTime = stamp;
    clock.title = stamp;
    label.lastChild.textContent = idx + 1 + ' / ' + count;
    label.setAttribute('aria-label', '采样点检查 ' + stamp + ' ' + (idx + 1) + ' / ' + count);
    const full = wrap.querySelector('.bv-instant');
    if (full) full.textContent = '采样时间　' + stamp;
  }
  function group(legend, role, ids) {
    const buttons = Array.from(legend.querySelectorAll(':scope>button[aria-pressed]'));
    if (buttons.length !== ids.length || ids.length < 2) return;
    const matches = ids.map((id) => id.match(/^(.+)\/engine(\d+)$/i));
    if (matches.some((m) => !m)) return;
    const rows = node('div', 'bv-groups'),
      groups = new Map();
    matches.forEach((m, i) => {
      const key = m[1],
        instance = role ? key : key.replace(/^[PD]\//, ''),
        title = /^[PD]\d*$/i.test(instance) ? instance.toUpperCase() : key;
      const side = role || key[0];
      if (!groups.has(key)) {
        const row = node('div', 'bv-group'),
          body = node('div', 'bv-engines');
        row.dataset.kind = side;
        row.setAttribute('role', 'group');
        row.setAttribute('aria-label', role ? role + ' / ' + key : key);
        row.append(node('b', null, title), body);
        rows.appendChild(row);
        groups.set(key, body);
      }
      const b = buttons[i];
      b.title = role ? role + ' / ' + ids[i] : ids[i];
      b.setAttribute('aria-label', b.title);
      (b.querySelector('span') || b).textContent = 'E' + m[2];
      groups.get(key).appendChild(b);
    });
    const title = legend.previousElementSibling;
    if (role && title?.tagName === 'H3') {
      const bar = node('div', 'bv-keybar'),
        tools = node('div', 'viz-row');
      title.before(bar);
      tools.append(...legend.querySelectorAll(':scope>button'));
      bar.append(title, tools);
    }
    legend.appendChild(rows);
  }
  return { axis, elapsed, duration, heatTicks, snapshotTick, resize, titlebar, note, stamp, group };
}
