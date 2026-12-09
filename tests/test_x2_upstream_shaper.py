from courier_emu.rom_rate_trace import TX_SHAPER_CAPTURE
from tools.audit_x2_upstream_shaper import fir_result, inspect_shaper


def test_fir_preserves_signed_operands_and_native_rounding():
    assert fir_result([0xffff, 3], [32768, 16384], 1) == 3
    assert fir_result([0xffff], [32767], 0) == 0xffff


def test_audit_compares_only_histories_not_modified_by_third_arm():
    pc, _, _, addresses, dp = TX_SHAPER_CAPTURE
    table = [16384] + [0]*13
    def row(i, phase, output, cont):
        return [i, i * 10, 0, dp, 0, phase, output, 8, 1, cont, 8,
                8, *([0]*13), 16, *([0]*13)]
    rows = [row(1, 0, 4, 0xb006), row(2, 1, 5, 0xaeab), row(3, 2, 100, 0xaeab)]
    trace = dict(signature_verified=True, bit_source='tx_shaper', bit_pc=pc, bit_addresses=list(addresses),
                 events=[dict(line_frame=2918, capture_complete=True, shaper_coefficient_words=table * 3,
                              snapshots=[dict(signature_verified=True, rows=rows, dsp={'cycles': 15})])])
    report = inspect_shaper(trace)
    assert report['rows_by_phase'] == {0: 1, 1: 1, 2: 1}
    assert report['compared_rows'] == dict(before_request=1, after_request=1)
    assert report['mismatched_rows'] == dict(after_request=1)
    assert report['first_mismatch']['relative_cycle'] == 5
    switch, = report['history_switch']
    assert switch['transition_relative_cycle'] == 5
    assert switch['unchanged_history_cells'] == 28
