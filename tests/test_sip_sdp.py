"""SDP negotiation must not silently change the modem's 8-kHz mono bearer."""
import threading

import pytest

from courier_emu.sip import SipConfig, SipSession


def session(encoding='PCMU', payload_type=None):
    value = object.__new__(SipSession)
    value._rtp_lock = threading.RLock()
    value.encoding = encoding
    value.payload_type = {'PCMU': 0, 'PCMA': 8, 'CLEARMODE': 97}[encoding] if payload_type is None else payload_type
    value.remote_rtp = ('192.0.2.10', 4000)
    return value


def offer(formats='0', *, port='5000', profile='RTP/AVP', attributes='', host='192.0.2.20'):
    return (f'v=0\r\nc=IN IP4 {host}\r\nm=audio {port} {profile} {formats}\r\n'
            + attributes).encode()


@pytest.mark.parametrize('encoding,formats,attributes,expected', [
    ('PCMU', '0', '', 0), ('PCMA', '8', '', 8),
    ('PCMU', '96', 'a=rtpmap:96 PCMU/8000\r\n', 96),
    ('PCMA', '101', 'a=rtpmap:101 pcma/8000/1\r\n', 101),
    ('CLEARMODE', '97', 'a=rtpmap:97 CLEARMODE/8000\r\n', 97),
])
def test_supported_static_and_explicit_dynamic_codecs(encoding, formats, attributes, expected):
    value = session(encoding)
    value._parse_sdp(offer(formats, attributes=attributes), '192.0.2.1')
    assert value.payload_type == expected and value.remote_rtp == ('192.0.2.20', 5000)


@pytest.mark.parametrize('formats,attributes', [
    ('96', 'a=rtpmap:96 PCMU/16000\r\n'),
    ('96', 'a=rtpmap:96 PCMU/8000/2\r\n'),
    ('96', 'a=rtpmap:96 PCMU/8000/0\r\n'),
    ('96', 'a=rtpmap:96 PCMU\r\n'),
    ('96', 'a=rtpmap:96 PCMU/8000/1/extra\r\n'),
    ('96', ''),
    ('0', 'a=rtpmap:0 PCMA/8000\r\n'),
    ('0', 'a=rtpmap:0 PCMU/16000\r\n'),
    ('128', 'a=rtpmap:128 PCMU/8000\r\n'),
    ('-1', 'a=rtpmap:-1 PCMU/8000\r\n'),
    ('18', 'a=rtpmap:18 PCMU/8000\r\n'),
    ('96', 'a=rtpmap:96 PCMU/8000\r\na=rtpmap:96 OPUS/48000\r\n'),
])
def test_incompatible_or_ambiguous_mapping_is_rejected_without_mutation(formats, attributes):
    value = session()
    with pytest.raises(ValueError):
        value._parse_sdp(offer(formats, attributes=attributes), '192.0.2.1')
    assert value.payload_type == 0 and value.remote_rtp == ('192.0.2.10', 4000)


@pytest.mark.parametrize('port,profile', [('0', 'RTP/AVP'), ('-1', 'RTP/AVP'),
    ('65536', 'RTP/AVP'), ('5000', 'RTP/SAVP'), ('5000', 'TCP/RTP/AVP')])
def test_rejected_transport_cannot_poison_negotiated_payload_or_endpoint(port, profile):
    value = session()
    with pytest.raises(ValueError):
        value._parse_sdp(offer('96', port=port, profile=profile,
                               attributes='a=rtpmap:96 PCMU/8000\r\n'), '192.0.2.1')
    assert value.payload_type == 0 and value.remote_rtp == ('192.0.2.10', 4000)


def test_truncated_media_line_is_value_error_not_uncaught_index_error():
    value = session()
    with pytest.raises(ValueError):
        value._parse_sdp(b'v=0\r\nm=audio\r\n', '192.0.2.1')


@pytest.mark.parametrize('host', ['192.0.2.999', '0.0.0.0', '239.1.1.1',
    '255.255.255.255', '192.0.2.20/127', 'host..example', 'host.example..', '-host.example'])
def test_unsupported_or_malformed_connection_does_not_change_call(host):
    value = session()
    with pytest.raises(ValueError):
        value._parse_sdp(offer(host=host), '192.0.2.1')
    assert value.remote_rtp == ('192.0.2.10', 4000)


def test_invalid_media_connection_does_not_fall_back_to_valid_session_connection():
    value = session()
    with pytest.raises(ValueError):
        value._parse_sdp(offer() + b'c=IN IP6 ::1\r\n', '192.0.2.1')


def test_dns_connection_and_utf8_session_description_remain_supported():
    value = session()
    body = offer(host='media.example.test').replace(b'v=0\r\n', 'v=0\r\ns=Caf\u00e9\r\n'.encode())
    value._parse_sdp(body, '192.0.2.1')
    assert value.remote_rtp == ('media.example.test', 5000)


def test_invalid_attribute_bytes_cannot_disappear_to_make_codec_name_valid():
    value = session()
    with pytest.raises(ValueError):
        value._parse_sdp(offer('96') + b'a=rtpmap:96 PC\xffMU/8000\r\n', '192.0.2.1')


def test_later_static_offer_does_not_depend_on_previous_dynamic_payload_number():
    value = session()
    value._parse_sdp(offer('96', attributes='a=rtpmap:96 PCMU/8000\r\n'), '192.0.2.1')
    value._parse_sdp(offer('0', port='6000'), '192.0.2.1')
    assert value.payload_type == 0 and value.remote_rtp == ('192.0.2.20', 6000)


def test_other_media_cannot_replace_audio_connection_or_payload_map():
    value = session()
    body = (b'v=0\r\nc=IN IP4 192.0.2.1\r\nm=audio 5000 RTP/AVP 0\r\n'
            b'c=IN IP4 192.0.2.20\r\nm=video 6000 RTP/AVP 96\r\n'
            b'c=IN IP4 192.0.2.30\r\na=rtpmap:96 PCMU/8000\r\n')
    value._parse_sdp(body, '192.0.2.1')
    assert value.payload_type == 0 and value.remote_rtp == ('192.0.2.20', 5000)


def test_video_mapping_cannot_supply_missing_audio_mapping():
    value = session()
    body = offer('96') + b'm=video 6000 RTP/AVP 96\r\na=rtpmap:96 PCMU/8000\r\n'
    with pytest.raises(ValueError):
        value._parse_sdp(body, '192.0.2.1')
    assert value.payload_type == 0 and value.remote_rtp == ('192.0.2.10', 4000)


def test_source_address_fallback_remains_available_when_no_connection_is_given():
    value = session()
    value._parse_sdp(b'v=0\r\nm=audio 5000 RTP/AVP 0\r\n', '192.0.2.1')
    assert value.remote_rtp == ('192.0.2.1', 5000)


def test_choose_first_compatible_active_audio_section():
    value = session()
    body = (offer('0') + b'm=audio 6000 RTP/AVP 8\r\nc=IN IP4 192.0.2.30\r\n')
    value._parse_sdp(body, '192.0.2.1')
    assert value.remote_rtp == ('192.0.2.20', 5000) and value.payload_type == 0


def test_dynamic_codec_requires_rtpmap_even_when_payload_matches_previous_default():
    value = session('CLEARMODE')
    with pytest.raises(ValueError):
        value._parse_sdp(offer('97'), '192.0.2.1')


@pytest.mark.parametrize('codec,encoding,previous,expected', [
    ('pcmu', 'PCMU', 96, 0), ('pcma', 'PCMA', 101, 8), ('clearmode', 'CLEARMODE', 110, 97)])
def test_new_outgoing_offer_uses_configured_default_not_previous_call_mapping(codec, encoding, previous, expected):
    value = session(encoding, previous)
    value.config = SipConfig(server='example.test', codec=codec)
    value.server_host, value.local_ip, value.rtp_port = 'example.test', '192.0.2.1', 4000
    value.state = 'idle'
    value._reset_receive_media = lambda: None
    offers = []
    value._send_invite = lambda: offers.append(value._sdp())
    value.start_call('1234')
    assert f'm=audio 4000 RTP/AVP {expected}\r\n'.encode() in offers[0]
