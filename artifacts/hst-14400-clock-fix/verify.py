"""Check captured terminal data and recompute HST goodput from supervisor steps."""
import csv
import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STEP = 12 / 10_000_000
RUNS = {
    'caller': (128, 0), 'answerer': (0, 128), 'duplex': (64, 64),
    'caller38400': (128, 0), 'answerer38400': (0, 128),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify(name, sizes):
    path = ROOT / name
    summary = (ROOT / (name + '.txt')).read_text()
    require(summary.count('CONNECT 14400/ARQ/HST/HST/V42BIS') == 2, name)
    require(summary.count('DSP resets 0 faults 0 wire underruns 0') == 2, name)
    starts, ends, rows, hashes, checkpoints = [], [], [], [], []
    for i, kib in enumerate(sizes):
        tx = path / f'board-{i}.tx'
        rx = path / f'board-{1-i}.rx'
        data = (ROOT / f'side{i}-{kib}.bin').read_bytes() if kib else b''
        require(len(data) == 1024*kib and data == tx.read_bytes() == rx.read_bytes(), str(rx))
        log = (path / f'board-{1-i}.log').read_text()
        require(' 0 faults' in log and 'NO CARRIER' not in log, str(rx))
        if not kib:
            continue
        for file in (tx, rx):
            hashes.append(f'{hashlib.sha256(file.read_bytes()).hexdigest()}  {file.relative_to(ROOT)}')
        match = re.search(rf'DTE {i}->{1-i} first_tx_step=(\d+) last_rx_step=(\d+) bytes=(\d+)', summary)
        require(match, name)
        start, end, count = map(int, match.groups())
        marks = {int(b): int(t) for b,t in re.findall(r'^DTE RX (\d+) step (\d+)', log, re.M)}
        require(count == len(data) and end == marks[count] and start < marks[1], name)
        starts.append(start)
        ends.append(end)
        elapsed = (end-start)*STEP
        lo, hi = count//8, 7*count//8
        steady = 8*(hi-lo)/((marks[hi]-marks[lo])*STEP)
        rows.append([name, f'{i}->{1-i}', count, f'{elapsed:.6f}', f'{8*count/elapsed:.2f}',
                     f'{steady:.2f}', f'{(marks[1]-start)*STEP:.6f}'])
        for b,t in marks.items():
            checkpoints.append([name, i, b, t, f'{(t-start)*STEP:.6f}'])
    span = (max(ends)-min(starts))*STEP
    aggregate = sum(sizes)*8192/span
    require(f'aggregate seconds={span:.7f} bps={aggregate:.2f}' in summary, name)
    if len(rows)>1:
        rows.append([name, 'combined', sum(sizes)*1024, f'{span:.6f}', f'{aggregate:.2f}', '', ''])
    return rows, hashes, checkpoints


if __name__ == '__main__':
    results = [verify(name, sizes) for name, sizes in RUNS.items()]
    with (ROOT/'throughput.csv').open('w', newline='') as out, (ROOT/'progress.csv').open('w', newline='') as progress:
        stats, points = csv.writer(out), csv.writer(progress)
        stats.writerow(['run','direction','bytes','elapsed_s','file_bps','middle_75pct_bps','first_byte_latency_s'])
        points.writerow(['run','sender','received_bytes','rx_step','seconds_from_first_tx'])
        for rows, hashes, checkpoints in results:
            stats.writerows(rows)
            points.writerows(checkpoints)
    (ROOT/'SHA256SUMS').write_text(''.join(h+'\n' for _, hashes, _ in results for h in hashes))
    print((ROOT/'throughput.csv').read_text())
