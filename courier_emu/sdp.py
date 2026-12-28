"""Select one unicast, UDP, 8-kHz mono audio stream without mutating a call.

This is the minimal endpoint's media selector, not a full SDP offer/answer or
hold implementation. Unsupported media sections never supply audio mappings
or connection addresses to a different section.
"""
from dataclasses import dataclass, field
from ipaddress import IPv4Address
import re


_STATIC_PAYLOADS = {'PCMU': 0, 'PCMA': 8}
_Mapping = tuple[str, int | None, int | None] | None


def _number(text: str, maximum: int) -> int | None:
    if not text.isascii() or not text.isdecimal():
        return None
    normalized = text.lstrip('0') or '0'
    if len(normalized) > len(str(maximum)):
        return None
    value = int(normalized)
    return value if value <= maximum else None


def _connection(value: str) -> str | None:
    fields = value.split()
    if len(fields) != 3 or fields[:2] != ['IN', 'IP4']:
        return None
    address = fields[2]
    try:
        ip = IPv4Address(address)
    except ValueError:
        # SDP can carry a DNS name, but not an IPv6 literal, malformed numeric
        # IPv4 address, multicast TTL suffix, or arbitrary socket syntax.
        dns_name = address.removesuffix('.')
        labels = dns_name.split('.')
        if (len(dns_name) > 253 or all(ch in '0123456789.' for ch in address)
                or any(not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', label)
                       for label in labels)):
            return None
    else:
        if ip.is_unspecified or ip.is_multicast or int(ip) == 0xffffffff:
            return None
    return address


def _mapping(value: str) -> _Mapping:
    fields = value.split('/')
    if len(fields) not in (2, 3) or not fields[0]:
        return None
    return (fields[0].upper(), _number(fields[1], 8000),
            _number(fields[2], 1) if len(fields) == 3 else 1)


@dataclass
class _Media:
    fields: list[str]
    connection: str | None = None
    connection_seen: bool = False
    mappings: dict[int, set[_Mapping]] = field(default_factory=dict)


def select_audio_stream(body: bytes, encoding: str, source_host: str) -> tuple[str, int, int]:
    encoding = encoding.upper()
    if encoding not in ('PCMU', 'PCMA', 'CLEARMODE'):
        raise ValueError(f'unsupported audio encoding {encoding}')
    connection = _connection(f'IN IP4 {source_host}')
    connection_seen = False
    sections = []
    current = None
    # Human-readable SDP text may be UTF-8. Invalid codec/address bytes must
    # not disappear and accidentally turn an incompatible attribute valid.
    for raw in body.decode('utf-8', 'replace').splitlines():
        line = raw.strip()
        if line.startswith('m='):
            current = _Media(line[2:].split())
            sections.append(current)
        elif line.startswith('c='):
            address = _connection(line[2:])
            if current is None:
                connection = address if not connection_seen or connection == address else None
                connection_seen = True
            else:
                current.connection = (address if not current.connection_seen or
                                      current.connection == address else None)
                current.connection_seen = True
        elif current is not None and line.startswith('a=rtpmap:'):
            fields = line[len('a=rtpmap:'):].split()
            payload = _number(fields[0], 127) if fields else None
            if payload is not None:
                mapping = _mapping(fields[1]) if len(fields) == 2 else None
                current.mappings.setdefault(payload, set()).add(mapping)
    for media in sections:
        fields = media.fields
        if len(fields) < 4 or fields[0] != 'audio' or fields[2].upper() != 'RTP/AVP':
            continue
        ports = fields[1].split('/')
        if len(ports) > 2 or (len(ports) == 2 and _number(ports[1], 1) != 1):
            continue
        port = _number(ports[0], 65535)
        host = media.connection if media.connection_seen else connection
        if not port or host is None:
            continue
        static = _STATIC_PAYLOADS.get(encoding)
        for text in fields[3:]:
            payload = _number(text, 127)
            if payload is None or (payload < 96 and payload != static):
                continue
            mappings = media.mappings.get(payload)
            if mappings is None:
                if payload != static:
                    continue  # A dynamic payload always needs an explicit map.
            elif mappings != {(encoding, 8000, 1)}:
                continue  # Includes contradictory or malformed duplicates.
            return host, port, payload
    raise ValueError(f'SIP peer offered no compatible mono {encoding}/8000 UDP RTP/AVP audio endpoint')
