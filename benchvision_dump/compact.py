"""Lossless offline report blocks. No imports in the sampling worker."""
import array
import base64
import gzip
import io
import itertools
import json
import math
import struct
import sys

BASE = '<script id="client-base" type="application/octet-stream">'
PART = '<script class="itl-part" type="application/octet-stream">'
END = '</script>'
MAX_POINTS = 150000
MAX_ROWS = 8192


def pack(data):
    return base64.b64encode(gzip.compress(data, compresslevel=5, mtime=0)).decode('ascii')


def encode_rows(rows):
    # Group equal-significance bytes so gzip sees repeated exponent bits.
    values = array.array('d', itertools.chain.from_iterable(rows))
    if sys.byteorder != 'little':
        values.byteswap()
    raw = values.tobytes()
    header = struct.pack('<I' + 'I'*len(rows), len(rows), *map(len, rows))
    return header + b''.join(raw[k::8] for k in range(8))


def client_blocks(obj):
    rows = obj.get('itls') if isinstance(obj, dict) else None
    if not isinstance(rows, list) or not all(isinstance(r, list) for r in rows):
        return None
    if sum(map(len, rows)) < 4096:
        return None
    parts = []
    start = count = 0
    for i, row in enumerate(rows):
        if len(row) > MAX_POINTS or not all(
                (type(x) is float and math.isfinite(x)) or
                (type(x) is int and abs(x) <= 2**53) for x in row):
            return None
        if count + len(row) > MAX_POINTS or i-start >= MAX_ROWS:
            parts.append(PART + pack(encode_rows(rows[start:i])) + END)
            start, count = i, 0
        count += len(row)
    parts.append(PART + pack(encode_rows(rows[start:])) + END)
    base = {k:v for k,v in obj.items() if k != 'itls'}
    body = json.dumps(base, ensure_ascii=False, separators=(',', ':')).encode()
    return BASE + pack(body) + END + ''.join(parts)


def decode_rows(raw):
    if len(raw) < 4:
        raise ValueError('Missing ITL row count')
    count = int.from_bytes(raw[:4], 'little')
    offset = 4*(count+1)
    if not count or offset > len(raw) or (len(raw)-offset)%8:
        raise ValueError('Invalid ITL block')
    sizes = struct.iter_unpack('<I', raw[4:offset])
    n = (len(raw)-offset)//8
    buf = bytearray(n*8)
    for k in range(8):
        buf[k::8] = raw[offset+k*n:offset+(k+1)*n]
    values = array.array('d')
    values.frombytes(buf)
    if sys.byteorder != 'little':
        values.byteswap()
    pos = 0
    for size, in sizes:
        if pos+size > n:
            raise ValueError('Invalid ITL length')
        yield values[pos:pos+size].tolist()
        pos += size
    if pos != n:
        raise ValueError('Trailing ITL data')


def read_client(buf, start, limit):
    """Read from bytes or mmap, bounding both encoded and inflated sizes."""
    stop = buf.find(b'</details>', start, start+limit)
    if stop < 0:
        raise ValueError('Missing client block end')
    remaining = limit

    def inflate(marker):
        nonlocal start, remaining
        if buf[start:start+len(marker)] != marker.encode():
            raise ValueError('Missing client block')
        start += len(marker)
        end = buf.find(END.encode(), start, stop)
        if end < 0:
            raise ValueError('Truncated client block')
        with gzip.GzipFile(fileobj=io.BytesIO(base64.b64decode(buf[start:end], validate=True))) as f:
            data = f.read(remaining+1)
        remaining -= len(data)
        if remaining < 0:
            raise ValueError('Client data exceeds limit')
        start = end + len(END)
        return data

    obj = json.loads(inflate(BASE))
    if not isinstance(obj, dict) or start == stop:
        raise ValueError('Invalid client data')
    rows = []
    while start < stop:
        rows.extend(decode_rows(inflate(PART)))
    obj['itls'] = rows
    return obj


def series_block(lines):
    # JSON keys preserve signed zero, nulls and exact number representations.
    def dump(v):
        return json.dumps(v, separators=(',', ':'), allow_nan=False)

    clocks, values, refs = {}, {}, []
    for line in lines:
        if any(len(point) != 2 for point in line):
            return pack(dump(lines).encode())
        t = dump([p[0] for p in line])
        v = dump([p[1] for p in line])
        refs.append([clocks.setdefault(t,len(clocks)),values.setdefault(v,len(values))])
    if len(clocks) == len(values) == len(lines):
        return pack(dump(lines).encode())
    body = ('{"axes":[' + ','.join(clocks) + '],"values":[' + ','.join(values)
            + '],"refs":' + dump(refs) + '}')
    return pack(body.encode())
