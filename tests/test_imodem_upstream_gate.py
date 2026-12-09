import io
import json

import pytest

from tools.imodem_upstream_gate import PC, SIGNATURE, TX_PC, TX_SIGNATURE, UpstreamGateTrace


class Core:
    def __init__(self):
        self.rows = []
        self.armed = None
        self.signature = SIGNATURE

    def program(self, pc):
        return self.signature[pc - PC]

    def set_pc_capture(self, pc, cells):
        self.armed = (pc, cells)

    def pc_captures(self):
        return self.rows


def row(instruction, gate=8):
    return [instruction, instruction * 2, 0, 6, 0, gate, 0x7e, 8]


def armed(**kwargs):
    sink = io.StringIO()
    trace = UpstreamGateTrace(sink, **kwargs)
    core = Core()
    trace.sample(core, 100)
    return trace, core, sink


def records(sink):
    return [json.loads(line) for line in sink.getvalue().splitlines()]


def test_signature_and_read_only_capture_configuration():
    trace, core, _ = armed()
    assert core.armed == (PC, [0x006f, 0x0320, 0x0322])
    assert trace.status()['armed']
    bad = Core()
    bad.signature = (0,) * len(SIGNATURE)
    trace = UpstreamGateTrace(io.StringIO())
    trace.sample(bad, 100)
    assert trace.error and trace.done
    assert bad.armed is None


def test_downstream_profile_checks_store_and_return_before_arming():
    class TxCore(Core):
        def program(self, pc):
            return TX_SIGNATURE[pc - (TX_PC - 2)]
    sink, core = io.StringIO(), TxCore()
    trace = UpstreamGateTrace(sink, downstream=True)
    trace.sample(core, 100)
    assert core.armed == (TX_PC, [0x006f, 0x0380, 0x0382])
    core.rows = [row(10, 4)]
    core.rows[0][3] = 7
    trace.sample(core, 101)
    assert trace.transitions[0]['open']
    assert records(sink)[0]['fields'][-2:] == ['0380', '0382']


def test_overlap_deduplication_and_gate_transitions():
    trace, core, sink = armed()
    core.rows = [row(10), row(20, 0)]
    trace.sample(core, 101)
    core.rows = [row(20, 0), row(30, 8)]
    trace.sample(core, 102)
    trace.sample(core, 103)
    trace.finish()
    assert trace.rows == 3 and trace.gaps == 0
    assert [t['open'] for t in trace.transitions] == [True, False, True]
    assert [r['row'][0] for r in records(sink) if r['type'] == 'bits'] == [10, 20, 30]
    assert records(sink)[-1]['done']


def test_lost_interval_is_explicit_not_stitched():
    trace, core, sink = armed()
    core.rows = [row(10)]
    trace.sample(core, 101)
    core.rows = [row(30)]
    trace.sample(core, 102)
    assert trace.gaps == 1
    assert [r['type'] for r in records(sink)] == ['header', 'bits', 'gap', 'bits']


@pytest.mark.parametrize('rows', [
    [row(20), row(10)],
    [[1, 2]],
    [row(10, 0)],
    [row(5)],
])
def test_bad_layout_clock_or_overlap_fails_closed(rows):
    trace, core, _ = armed()
    core.rows = [row(10)]
    trace.sample(core, 101)
    core.rows = rows
    trace.sample(core, 102)
    assert trace.error and trace.done and trace.rows == 1


def test_core_replacement_fails_closed():
    trace, _, _ = armed()
    trace.sample(Core(), 101)
    assert trace.error and trace.done


@pytest.mark.parametrize('limits,frame,expected', [
    ({'max_rows': 2}, 101, 2),
    ({'max_frames': 1}, 101, 3),
])
def test_bounds_stop_without_touching_guest(limits, frame, expected):
    trace, core, sink = armed(**limits)
    core.rows = [row(10), row(20), row(30)]
    trace.sample(core, frame)
    assert trace.done and trace.rows == expected
    original = sink.getvalue()
    trace.sample(core, 999999)
    trace.finish()
    assert sink.getvalue() == original
