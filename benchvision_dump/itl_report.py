"""Offline client stream interval statistics. Raw vLLM itls are in seconds."""
import bisect
import math

from .report_data import number


def summarize(metrics):
    # Keep a single list of references. Never send the flattened data to JS.
    raw = metrics.get("itls")
    samples = []
    if isinstance(raw, list):
        samples = [x for row in raw for x in (row if isinstance(row, list) else [row])
                   if number(x) and not isinstance(x, bool)]
    samples.sort()
    n = len(samples)

    def percentile(q):
        pos = q * (n - 1)
        low = int(pos)
        return 1000 * (samples[low] + (pos-low)*(samples[math.ceil(pos)]-samples[low]))

    stats = ([math.fsum(samples)*1000/n, samples[0]*1000,
              *[percentile(q) for q in (.5,.9,.95,.99)], samples[-1]*1000]
             if n else [None]*7)
    for i, names in enumerate([('mean',),('min',),('p50','median'),('p90',),('p95',),('p99',),('max',)]):
        for name in names:
            ms = metrics.get(name+'_itl_ms')
            sec = metrics.get(name+'_itl_s')
            if number(ms) and not isinstance(ms,bool):
                stats[i] = ms
                break
            if number(sec) and not isinstance(sec,bool):
                stats[i] = sec*1000
                break
    if not n:
        if not any(stats):
            stats = [None]*7
        return stats, [], 0
    # Limit the horizontal scale to a rounded P99, retaining all tail samples.
    step = max(.001, percentile(.99)/16)
    unit = 10**math.floor(math.log10(step))
    step = math.ceil(step/unit)*unit
    cuts = [bisect.bisect_left(samples,i*step/1000) for i in range(17)] + [n]
    return stats, [b-a for a,b in zip(cuts,cuts[1:])], step


def metadata(stats):
    values = ','.join('' if v is None else str(v) for v in (stats[0],*stats[2:6]))
    return f'<meta name="benchvision-itl-ms" content="{values}">'


def panel(stats, bins, step):
    if not any(v is not None for v in stats):
        return ''
    body = '<section class="card" id="itl"><h2>ITL · 流式输出间隔分布</h2>'
    if bins:
        n = sum(bins)
        body += (f'<small>共 {n:,} 个间隔 · 横轴为客户端连续收到两次流式输出的间隔（ms），'
                 '纵轴为间隔数。一次输出可能含多个 token。</small>'
                 '<div class="scroll"><svg style="min-width:720px" viewBox="0 0 1060 242" role="img" aria-label="ITL 直方图">')
        high = max(bins)
        for j in range(5):
            y = 200-j*43
            body += (f'<path d="M80 {y}H1044" stroke="#dfe8e8"/>'
                     f'<text x="73" y="{y+4}" text-anchor="end">{round(high*j/4):,}</text>')
        for i, count in enumerate(bins):
            tail = i == len(bins)-1
            x, height = 80+i*56, count/high*172
            edge = f'{i*step:g}'
            label = '≥ '+edge if tail else f'[{edge}, {(i+1)*step:g})'
            color = '#cc8029' if tail else '#008a73'
            body += (f'<rect x="{x+2}" y="{200-height:.3f}" width="52" height="{height:.3f}" rx="3" fill="{color}">'
                     f'<title>{label} ms · {count:,} 个间隔 · {count/n:.2%}</title></rect>')
            if i%2 == 0:
                body += f'<text x="{x}" y="222" text-anchor="middle">{"≥ " if tail else ""}{edge}</text>'
        body += '</svg></div>'
    else:
        body += '<p>仅有客户端汇总值，缺少逐次流式输出间隔，无法绘制直方图。</p>'
    body += '<div class="row sub">'
    for i in (50,90,95,99):
        v = stats[{50:2,90:3,95:4,99:5}[i]]
        if v is not None:
            body += f'<strong class="em">P{i}　{v:,.3f} ms</strong>'
    return body+'</div></section>'


CSS = """
@media(min-width:1100px){.latency-cards{grid-template-columns:repeat(3,minmax(0,1fr))}
.latency-cards article{padding:16px}.latency-cards b{font-size:clamp(15px,1.35vw,19px)}
.latency-cards article>div>div+div{padding-left:9px}}
#itl .sub{flex-wrap:wrap;gap:12px}#itl rect:hover{opacity:.72}
"""
