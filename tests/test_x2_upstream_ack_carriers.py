from collections import defaultdict

from tools.audit_x2_upstream_ack_carriers import (ack_progress, compare, expected_staged_hash,
                                                  hash_with_fcs, reframed_copies)


def test_piggyback_requires_full_hash_and_separates_late_copy_from_original():
    staged = dict(kind='tx_staged', decoded={'type': 'I', 'ns': 3, 'nr': 5},
                  header_hex='03060a', line_frame=100, staged_sha256_with_expected_fcs='expected')
    native = dict(crc_valid=True, frame_sha256='other', first_observed_line_frame=100,
                  last_observed_line_frame=100, closed_gate_groups=0, last_instruction=100)
    late = dict(native, frame_sha256='expected', first_observed_line_frame=110,
                last_observed_line_frame=111, last_instruction=201)
    host = [dict(kind='rx_crc_gate', line_frame=111, frame_sha256='expected', firmware_crc_valid=True,
                 ring_crc_matches_firmware=True)]
    kwargs = dict(frame=100, before=25, after=325, close=200)
    witness, = compare([staged], [native, late], host, **kwargs)
    assert witness['verdict'] == 'exact_only_at_or_after_observed_close'
    early = dict(late, last_instruction=199, first_observed_line_frame=101, last_observed_line_frame=101)
    host[0]['line_frame'] = 101
    witness, = compare([staged], [native, early], host, **kwargs)
    assert witness['verdict'] == 'exact_before_observed_close_cpu_crc'
    assert {w['verdict'] for w in compare([staged, staged], [early], host, **kwargs)} == {'ambiguous_repeated_copy'}
    del staged['staged_sha256_with_expected_fcs']
    witness, = compare([staged], [early], host, **kwargs)
    assert witness['verdict'] == 'header_only'


def test_later_same_ns_and_changed_ack_is_only_associated_with_exact_old_body():
    old_header = bytes.fromhex('03060a')
    new_header = bytes.fromhex('03060e')
    payload = b'body'
    original = dict(kind='tx_staged', line_frame=100, header_hex=old_header.hex(),
                    decoded={'type': 'I', 'address': 3, 'ns': 3, 'nr': 5})
    digest = hash_with_fcs(old_header+payload)
    new = dict(original, line_frame=130, header_hex=new_header.hex(),
               decoded=dict(original['decoded'], nr=7), staged_sha256_with_expected_fcs=hash_with_fcs(new_header+payload))
    new_digest = new['staged_sha256_with_expected_fcs']
    # The native reader has already CRC-qualified the later frame.
    wire = dict(complete_hex=(new_header+payload+b'\0\0').hex(), last_instruction=900,
                last_observed_line_frame=132)
    args = (original, digest, [new], defaultdict(list, {new_digest: [wire]}), defaultdict(list))
    match, = reframed_copies(*args, frame=100, end=200, close=800)
    assert match['carrier']['nr'] == 7
    wire['complete_hex'] = (new_header+b'else'+b'\0\0').hex()
    assert reframed_copies(*args, frame=100, end=200, close=800) == []


def test_peer_progress_requires_one_verified_native_write_strictly_between_packets():
    packet = dict(kind='rx_crc_gate', cpu_retired=100, decoded={'nr': 55}, firmware_crc_valid=True,
                  ring_crc_matches_firmware=True)
    write = dict(offset=0xe5aa, pc_observed=0xaf0ce, size=1, old=49, value=55,
                 cpu_retired=105, line_frame=20)
    trace = dict(packets=[packet, dict(kind='tx_staged', cpu_retired=120)],
                 states=[write], counts={'state_change': 1})
    assert ack_progress(trace)[100]['value'] == 55
    write['cpu_retired'] = 120
    assert not ack_progress(trace)
    write['cpu_retired'] = 105
    write['pc_observed'] = 0xaf0cf
    assert not ack_progress(trace)


def test_supervisory_staged_digest_is_only_derived_for_complete_payload_free_header():
    packet = dict(decoded={'type': 'RR'}, header_hex='01010a', payload_length=0, header_length=3)
    assert len(expected_staged_hash(packet)) == 64
    assert expected_staged_hash(dict(packet, payload_length=1)) is None
    assert expected_staged_hash(dict(packet, header_hex='0101')) is None
