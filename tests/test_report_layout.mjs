import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createReportView } from '../benchvision_dump/report-view.mjs';
import { formatReport } from '../benchvision_dump/report-layout.mjs';

const view = createReportView();

test('short ticks stay distinct and long windows keep the original time origin', () => {
  function labels(start, end, relative) {
    const ticks = [];
    view.axis(
      null,
      (_, x, y, label) => ticks.push(label),
      (t) => t,
      start / 60,
      end / 60,
      5,
      relative,
      '窗口',
    );
    return ticks;
  }
  assert.deepEqual(labels(0, 2.2, false), ['0', '0.44', '0.88', '1.32', '1.76', '2.2', '窗口（秒）']);
  assert.equal(labels(25, 478, false)[0], '0:25');
  assert.equal(labels(25, 478, true)[0], '0:00');
  assert.equal(labels(25, 478, true)[5], '7:33');
  assert.equal(view.elapsed(119.9, 120, 24), '2:00');
});

test('snapshot ticks include the first and last engine without crowded labels', () => {
  for (const count of [1, 2, 6, 7, 8, 16, 24, 40]) {
    const ticks = Array.from({ length: count }, (_, i) => i).filter((i) => view.snapshotTick(i, count));
    assert.equal(ticks[0], 0);
    assert.equal(ticks.at(-1), count - 1);
    assert.equal(ticks.length, Math.min(7, count));
  }
});

const version = '<meta name="benchmark-report-template" content="1.5.0">';
test('only the matching renderer changes, never the event payload or embedded JSON', () => {
  const marker = "width: '100%', height: 310, role: 'img', 'aria-label': 'Mooncake READ 逐事件'";
  const payload = JSON.stringify([{ id: marker }]);
  const evidence = '<script type="application/json" id="pd-data">' + payload + '</script>';
  const worker =
    '<script>(function drawWorkerTransfers(rows) {const attrs={' +
    marker +
    '};\n})(' +
    payload +
    ');</script>';
  const page = '<head>' + version + '</head>' + evidence + worker;
  const result = formatReport(page, '');
  assert.ok(result.includes(evidence));
  assert.ok(result.endsWith('(' + payload + ');</script>'));
  assert.ok(result.includes('width: w, height: 310'));
  assert.ok(formatReport(page.replace(version, ''), '').endsWith(evidence + worker));
});

test('partial matches leave the whole original renderer intact', (t) => {
  const warning = t.mock.method(console, 'warn', () => {});
  const script =
    "<script>(function () {\n  'use strict';\n  var root = document.getElementById('pd-diagnostic');var left=56,right=w-16;})();</script>";
  assert.ok(formatReport('<head>' + version + '</head>' + script, '').endsWith(script));
  assert.equal(warning.mock.calls.length, 1);
});
