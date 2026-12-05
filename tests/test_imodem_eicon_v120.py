from tools.probe_imodem_eicon_v120 import make_witness


def test_v120_binary_witness_exercises_all_octets_without_repeating_blocks():
    one = make_witness(b"courier v120", b"first", 769, True)
    other = make_witness(b"eicon v120", b"first", 769, True)
    assert len(one) == len(other) == 769
    assert one != other
    first, second, third = one[:256], one[256:512], one[512:768]
    assert len({first, second, third}) == 3
    assert all(set(block) == set(range(256)) for block in (first, second, third))


def test_v120_printable_witness_is_compatible_with_7e1():
    witness = make_witness(b"courier v120", b"first", 64, False)
    assert len(witness) == 64
    assert all(33 <= value <= 126 for value in witness)
