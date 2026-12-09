import io
import json

import pytest

from tools.audit_x2_upstream_slicer import inspect_slicer
from tools.imodem_upstream_gate import (SLICER_CELLS, SLICER_FIELDS, SLICER_PC,
                                        SLICER_SIGNATURE, UpstreamGateTrace)
from test_imodem_upstream_gate import Core


def capture():
    core, sink = Core(), io.StringIO()
    core.program = lambda address: SLICER_SIGNATURE[address - SLICER_PC]
    trace = UpstreamGateTrace(sink, slicer=True)
    trace.sample(core, 100)
    core.rows = [[1, 10, 0, 6, 0, 8, 65535, 1, 1, 1, 17, 11]]
    trace.sample(core, 101)
    core.rows += [[2, 20, 0, 6, 0, 8, 2, 2, 2, 2, 25, 17],
                  [3, 30, 0, 6, 0, 0, 16, 0, 0, 0, 33, 25]]
    trace.sample(core, 124)
    trace.finish()
    return [json.loads(line) for line in sink.getvalue().splitlines()], trace.status()


def test_slicer_reports_native_energy_and_gate_without_treating_it_as_bits():
    rows, summary = capture()
    assert rows[0]['fields'] == list(SLICER_FIELDS)
    assert len(SLICER_CELLS) == 7
    result = inspect_slicer(iter(rows), summary, 120)
    assert result['baseline_median_error_energy'] == 4
    assert result['capture_rows'] == 3
    last = result['windows'][-1]
    assert last['relative_frame'] == 4
    assert last['open_gate_groups'] == last['open_groups_above_baseline_max'] == 1
    assert last['max_error_energy'] == 256
    assert last['last_bit_ring_cursors'] == [33, 25]


@pytest.mark.parametrize('mutation', ['missing_footer', 'wrong_signature', 'clock_rewind', 'totals'])
def test_slicer_rejects_malformed_capture(mutation):
    rows, summary = capture()
    if mutation == 'missing_footer':
        rows.pop()
    elif mutation == 'wrong_signature':
        rows[0]['signature'][0] = '0000'
    elif mutation == 'clock_rewind':
        rows[2]['row'][1] = 1
    else:
        rows[-1]['rows'] = 5
    with pytest.raises(ValueError):
        inspect_slicer(iter(rows), summary, 120)
