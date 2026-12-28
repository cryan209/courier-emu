"""Offline INVITE response handling and its effect on the real RTP sender."""
from collections import deque
from types import SimpleNamespace
import threading

import pytest

from courier_emu.rtp import RtpPlayout, RtpReceiveStats, RtpTransmitStats, parse_rtp
from courier_emu.sip import SipSession


SDP = b'v=0\r\nc=IN IP4 127.0.0.1\r\nm=audio 5000 RTP/AVP 0\r\n'
PEER = ('127.0.0.1', 5060)


def session():
    value = object.__new__(SipSession)
    value.config = SimpleNamespace(username='6000', display_name='Courier')
    value.local_ip, value.local_port, value.server_host = '127.0.0.1', 5062, 'example.test'
    value.direction, value.state = 'outbound', 'inviting'
    value.closed = False
    value.call_id, value.from_tag = 'current-call', 'local-tag'
    value.cseq = value._invite_cseq = 1
    value._invite_branch = 'z9hG4bK-original-invite'
    value.branch = ''
    value.target_uri = 'sip:callee@example.test'
    value.remote_target, value.to_header = '', '<sip:callee@example.test>'
    value.remote_rtp, value.payload_type = None, 0
    value.last_status, value.error, value.events = 0, '', deque(maxlen=64)
    value._auth_attempted = True
    value._next_rtp_at = 0
    value.sent, value.media = [], []
    value.socket = SimpleNamespace(send=value.sent.append)
    value.rtp_socket = SimpleNamespace(sendto=lambda data, peer: value.media.append(data))
    value._rtp_lock = threading.RLock()
    value._rtp_clock_thread = None
    value.rtp_port = 4000
    value._rx_audio, value._rx_codewords = deque(), deque()
    value._rtp_rx_stats, value._rtp_playout = RtpReceiveStats(), RtpPlayout()
    value._incoming_headers, value._incoming_response = {}, b''
    value._rtp_sequence = value._rtp_timestamp = 0
    value._rtp_ssrc = 7
    value._rtp_tx_stats = RtpTransmitStats()
    value._tx_codewords, value._tx_audio = deque(), deque()
    value.rtp_packets_sent = value.rtp_octets_sent = 0
    value.codewords = True
    return value


def response(status=200, *, call_id='current-call', cseq='1 INVITE', body=SDP, compact=False):
    names = ('i', 't', 'm') if compact else ('Call-ID', 'To', 'Contact')
    return (f'SIP/2.0 {status} Response\r\n{names[0]}: {call_id}\r\nCSeq: {cseq}\r\n'
            f'{names[1]}: <sip:callee@example.test>;tag=remote-tag\r\n'
            f'{names[2]}: <sip:callee@127.0.0.1:5060>\r\n'
            f'Content-Length: {len(body)}\r\n\r\n').encode() + body


@pytest.mark.parametrize('compact', [False, True])
def test_initial_success_establishes_correct_dialog_and_ack_target(monkeypatch, compact):
    monkeypatch.setattr('courier_emu.sip.time.monotonic', lambda: 10.0)
    value = session()
    value._handle_response(response(compact=compact), PEER)
    assert value.state == 'connected' and value._next_rtp_at == 10
    assert value.remote_rtp == ('127.0.0.1', 5000)
    assert value.remote_target == 'sip:callee@127.0.0.1:5060'
    assert value.sent[-1].startswith(b'ACK sip:callee@127.0.0.1:5060 SIP/2.0\r\n')
    assert b'CSeq: 1 ACK\r\n' in value.sent[-1]


@pytest.mark.parametrize('arrival', [10.015, 10.5, 11.0])
def test_duplicate_success_is_acked_without_reanchoring_media(monkeypatch, arrival):
    clock = [10.0]
    monkeypatch.setattr('courier_emu.sip.time.monotonic', lambda: clock[0])
    value = session()
    value._handle_response(response(), PEER)
    value._next_rtp_at = 10.02
    clock[0] = arrival
    value._handle_response(response(), PEER)
    assert len(value.sent) == 2
    assert value.state == 'connected' and value._next_rtp_at == 10.02


def test_duplicate_success_does_not_require_reparsing_or_replace_negotiated_media(monkeypatch):
    monkeypatch.setattr('courier_emu.sip.time.monotonic', lambda: 10.0)
    value = session()
    value._handle_response(response(), PEER)
    value._next_rtp_at = 10.02
    value._handle_response(response(body=b''), PEER)
    assert value.state == 'connected' and value._next_rtp_at == 10.02
    assert len(value.sent) == 2 and value.remote_rtp == ('127.0.0.1', 5000)


@pytest.mark.parametrize('status', [100, 180, 183, 401, 486])
def test_delayed_response_does_not_downgrade_established_call(monkeypatch, status):
    monkeypatch.setattr('courier_emu.sip.time.monotonic', lambda: 10.0)
    value = session()
    value._handle_response(response(), PEER)
    value._next_rtp_at = 10.02
    value._handle_response(response(status), PEER)
    assert value.state == 'connected'
    assert value.last_status == 200 and not value.error
    assert value._next_rtp_at == 10.02 and len(value.sent) == 1


@pytest.mark.parametrize('fields', [dict(call_id='previous-call'), dict(cseq='0 INVITE'),
    dict(cseq='2 INVITE'), dict(cseq='1 OPTIONS'), dict(cseq='broken INVITE'), dict(cseq='')])
def test_foreign_stale_or_malformed_response_cannot_connect_current_call(fields):
    value = session()
    value._handle_response(response(**fields), PEER)
    assert value.state == 'inviting' and value.remote_rtp is None
    assert value.last_status == 0 and not value.sent


def test_old_success_cannot_resurrect_locally_cleared_call():
    value = session()
    value.direction, value.state = '', 'idle'
    value._handle_response(response(), PEER)
    assert value.state == 'idle' and value.remote_rtp is None and not value.sent


def test_success_ack_uses_invite_sequence_not_later_local_request_sequence(monkeypatch):
    monkeypatch.setattr('courier_emu.sip.time.monotonic', lambda: 10.0)
    value = session()
    value._handle_response(response(), PEER)
    value.cseq = 9
    value._handle_response(response(), PEER)
    assert b'CSeq: 1 ACK\r\n' in value.sent[-1]


def test_error_ack_reuses_invite_transaction_branch():
    value = session()
    value._handle_response(response(486, body=b''), PEER)
    assert value.state == 'failed'
    assert b'branch=z9hG4bK-original-invite;' in value.sent[-1]
    assert b'CSeq: 1 ACK\r\n' in value.sent[-1]


def test_auth_retry_ignores_old_challenge_and_accepts_new_transaction(monkeypatch):
    monkeypatch.setattr('courier_emu.sip.time.monotonic', lambda: 10.0)
    value = session()
    value._auth_attempted = False
    value._authorization = lambda *args, **kwargs: 'Digest test'
    value._handle_response(response(401, body=b''), PEER)
    assert value.state == 'inviting' and value._invite_cseq == 2
    assert b'branch=z9hG4bK-original-invite;' in value.sent[0]
    assert b'CSeq: 2 INVITE\r\n' in value.sent[1]
    value._handle_response(response(401, body=b''), PEER)
    assert value.state == 'inviting' and len(value.sent) == 2
    value._handle_response(response(cseq='2 INVITE'), PEER)
    assert value.state == 'connected' and b'CSeq: 2 ACK\r\n' in value.sent[-1]


@pytest.mark.parametrize('cseq', ['0001 INVITE', '0' * 6000 + '1 INVITE'],
                         ids=['leading-zeroes', 'long-zero-padding'])
def test_valid_padded_sequence_matches_without_unbounded_integer_parsing(monkeypatch, cseq):
    monkeypatch.setattr('courier_emu.sip.time.monotonic', lambda: 10.0)
    value = session()
    value._handle_response(response(cseq=cseq), PEER)
    assert value.state == 'connected'


def test_retransmitted_success_does_not_send_next_rtp_packet_early(monkeypatch):
    clock = [10.0]
    monkeypatch.setattr('courier_emu.sip.time.monotonic', lambda: clock[0])
    value = session()
    value._handle_response(response(), PEER)
    payload = bytes(range(160)) * 2
    value.send_pcmu(payload)
    assert len(value.media) == 1
    clock[0] = 10.015
    value._handle_response(response(), PEER)
    value._flush_rtp(clock[0])
    assert len(value.media) == 1
    clock[0] = 10.02000001
    value._flush_rtp(clock[0])
    assert len(value.media) == 2
    packets = [parse_rtp(data) for data in value.media]
    assert [p.timestamp for p in packets] == [0, 160]
    assert b''.join(p.payload for p in packets) == payload
    assert value._next_rtp_at == pytest.approx(10.04)


def request(method, *, call_id='current-call', number='1', branch='z9hG4bK-inbound',
            uri='sip:6000@example.test', from_tag='caller-tag', via_host='127.0.0.1:5060',
            body=None):
    if body is None:
        body = SDP if method == 'INVITE' else b''
    return (f'{method} {uri} SIP/2.0\r\n'
            f'Via: SIP/2.0/UDP {via_host};branch={branch}\r\n'
            f'From: <sip:caller@example.test>;tag={from_tag}\r\n'
            'To: <sip:6000@example.test>\r\n'
            f'Call-ID: {call_id}\r\nCSeq: {number} {method}\r\n'
            'Contact: <sip:caller@127.0.0.1:5060>\r\n'
            f'Content-Length: {len(body)}\r\n\r\n').encode() + body


@pytest.mark.parametrize('body', [
    b'v=0\r\nm=audio 5000 RTP/AVP 96\r\na=rtpmap:96 PCMU/16000\r\n',
    b'v=0\r\nm=audio 0 RTP/AVP 96\r\na=rtpmap:96 PCMU/8000\r\n',
])
def test_rejected_incoming_sdp_does_not_poison_next_valid_call(body):
    value = session()
    value.direction, value.state = '', 'idle'
    value._handle_request(request('INVITE', body=body), PEER)
    assert value.state == 'idle' and value.sent[-1].startswith(b'SIP/2.0 488 ')
    assert value.payload_type == 0 and value.remote_rtp is None
    value._handle_request(request('INVITE'), PEER)
    assert value.state == 'incoming' and value.payload_type == 0


def test_invalid_provisional_sdp_does_not_break_valid_final_answer(monkeypatch):
    monkeypatch.setattr('courier_emu.sip.time.monotonic', lambda: 10.0)
    value = session()
    bad = b'v=0\r\nm=audio 0 RTP/AVP 96\r\na=rtpmap:96 PCMU/8000\r\n'
    value._handle_response(response(183, body=bad), PEER)
    assert value.state == 'trying' and value.payload_type == 0 and value.remote_rtp is None
    value._handle_response(response(), PEER)
    assert value.state == 'connected' and value.payload_type == 0
    assert value.remote_rtp == ('127.0.0.1', 5000)


def incoming():
    value = session()
    value.direction, value.state = '', 'idle'
    value._handle_request(request('INVITE'), PEER)
    assert value.state == 'incoming'
    return value


@pytest.mark.parametrize('fields', [dict(call_id='previous-call'), dict(number='2'),
    dict(branch='z9hG4bK-previous'), dict(uri='sip:other@example.test'),
    dict(from_tag='previous-caller'), dict(number='broken'), dict(branch=''),
    dict(via_host='127.0.0.2:5060')])
def test_unmatched_cancel_cannot_clear_current_incoming_call(fields):
    value = incoming()
    value._handle_request(request('CANCEL', **fields), PEER)
    assert value.state == 'incoming'
    assert value.sent[-1].startswith(b'SIP/2.0 481 ')
    assert value._incoming_response.startswith(b'SIP/2.0 100 ')


@pytest.mark.parametrize('compact_invite', [False, True])
@pytest.mark.parametrize('compact_cancel', [False, True])
def test_compact_and_full_headers_match_the_same_inbound_transaction(compact_invite, compact_cancel):
    def wire(method, compact):
        data = request(method)
        if compact:
            for full, short in [(b'Via:', b'v:'), (b'From:', b'f:'), (b'To:', b't:'),
                                (b'Call-ID:', b'i:'), (b'Contact:', b'm:')]:
                data = data.replace(full, short)
        return data
    value = session()
    value.direction, value.state = '', 'idle'
    value._handle_request(wire('INVITE', compact_invite), PEER)
    assert value.state == 'incoming'
    value._handle_request(wire('CANCEL', compact_cancel), PEER)
    assert value.state == 'closed' and value.sent[-1].startswith(b'SIP/2.0 487 ')


def test_matching_cancel_caches_final_invite_response_for_retransmission():
    value = incoming()
    value.ring_incoming()
    value._handle_request(request('CANCEL'), PEER)
    assert value.state == 'closed'
    assert value.sent[-2].startswith(b'SIP/2.0 200 ')
    assert b'CSeq: 1 CANCEL\r\n' in value.sent[-2]
    assert value.sent[-1].startswith(b'SIP/2.0 487 ')
    assert value._incoming_response == value.sent[-1]
    value._handle_request(request('INVITE'), PEER)
    assert value.sent[-1].startswith(b'SIP/2.0 487 ') and value.state == 'closed'


def test_rejected_invite_retransmits_final_response_not_previous_ringing():
    value = incoming()
    value.ring_incoming()
    value.reject_incoming()
    value._handle_request(request('INVITE'), PEER)
    assert value.sent[-1].startswith(b'SIP/2.0 480 ')
    assert value.state == 'failed'


def test_canceled_invite_retransmission_after_local_clear_does_not_create_new_call():
    value = incoming()
    value._handle_request(request('CANCEL'), PEER)
    terminated = value.sent[-1]
    value.hangup()
    value._handle_request(request('INVITE'), PEER)
    assert value.state == 'idle'
    assert value.sent[-1] == terminated


def test_completed_invite_cache_is_bounded_and_expiry_is_not_refreshed_by_retries(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr('courier_emu.sip.time.monotonic', lambda: clock[0])
    value = session()
    value.direction, value.state = '', 'idle'
    for index in range(20):
        call_id = f'call-{index}'
        value._handle_request(request('INVITE', call_id=call_id), PEER)
        value._handle_request(request('CANCEL', call_id=call_id), PEER)
        value.hangup()
    assert len(value._completed_invites) == 16
    clock[0] = 31.0
    value._handle_request(request('INVITE', call_id='call-19'), PEER)
    assert value.state == 'idle' and value.sent[-1].startswith(b'SIP/2.0 487 ')
    clock[0] = 33.0
    value._handle_request(request('INVITE', call_id='call-19'), PEER)
    assert value.state == 'incoming'  # The bounded retention window really expires.


def test_previous_invite_retry_does_not_create_or_cancel_successor_call():
    value = incoming()
    value._handle_request(request('CANCEL'), PEER)
    terminated = value.sent[-1]
    value.hangup()
    value._handle_request(request('INVITE', call_id='successor-call'), PEER)
    assert value.state == 'incoming'
    value._handle_request(request('INVITE'), PEER)
    assert value.state == 'incoming' and value.call_id == 'successor-call'
    assert value.sent[-1] == terminated
    value._handle_request(request('CANCEL'), PEER)
    assert value.state == 'incoming' and value.sent[-1].startswith(b'SIP/2.0 481 ')


@pytest.mark.parametrize('ringing', [False, True])
def test_local_clear_of_unanswered_inbound_invite_rejects_instead_of_sending_cancel(ringing):
    value = incoming()
    if ringing:
        value.ring_incoming()
    value.hangup()
    assert value.state == 'idle'
    assert value.sent[-1].startswith(b'SIP/2.0 480 ')
    assert not any(data.startswith(b'CANCEL ') for data in value.sent)
    value._handle_request(request('INVITE'), PEER)
    assert value.state == 'idle' and value.sent[-1].startswith(b'SIP/2.0 480 ')


def test_matching_cancel_after_answer_does_not_drop_established_call(monkeypatch):
    monkeypatch.setattr('courier_emu.sip.time.monotonic', lambda: 10.0)
    value = incoming()
    value.answer_incoming()
    accepted = value._incoming_response
    value._handle_request(request('CANCEL'), PEER)
    assert value.state == 'connected' and value._incoming_response == accepted
    assert value.sent[-1].startswith(b'SIP/2.0 200 ')
