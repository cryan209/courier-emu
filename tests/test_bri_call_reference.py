"""Other Q.931 references do not tear down the single tracked call."""
from unittest.mock import Mock

import pytest

from courier_emu.bri import (
    ALERTING, CONNECT, DISCONNECT, RELEASE, RELEASE_COMPLETE, INFORMATION,
    BriNetwork, decode_q931, q931_message,
)


@pytest.mark.parametrize("reference", [0, 2])
@pytest.mark.parametrize("kind", [ALERTING, CONNECT, DISCONNECT, RELEASE, RELEASE_COMPLETE])
def test_unrelated_reference_preserves_pending_call(kind, reference):
    media = Mock()
    peer = BriNetwork(call_reference=1, call_tei=64, media_channel=1,
                      call_state="call-present", media_peer=media)
    peer._t303_expiry = 123
    peer._call_control(decode_q931(q931_message(kind, reference, False)), 65)
    assert (peer.call_reference, peer.call_tei, peer.media_channel, peer.call_state) == (
        1, 64, 1, "call-present",
    )
    assert peer._t303_expiry == 123
    media.stop.assert_not_called()


def test_global_release_during_second_tei_init_keeps_active_bearer():
    media = Mock()
    peer = BriNetwork(call_reference=1, call_tei=64, media_channel=1,
                      call_state="active", media_peer=media)
    for kind in (INFORMATION, RELEASE_COMPLETE):
        peer._call_control(decode_q931(q931_message(kind, 0, True)), 65)
    assert peer.call_state == "active"
    assert peer.media_channel == 1
    media.stop.assert_not_called()

    peer._call_control(decode_q931(q931_message(RELEASE_COMPLETE, 1, True)), 64)
    assert peer.call_state == "null"
    assert peer.media_channel is None
    media.stop.assert_called_once()


def test_matching_alerting_cancels_setup_timer():
    peer = BriNetwork(call_reference=1, call_state="call-present", media_channel=1)
    peer._t303_expiry = 123
    peer._call_control(decode_q931(q931_message(ALERTING, 1, False)), 64)
    assert peer.call_state == "delivered"
    assert peer.call_tei == 64
    assert peer._t303_expiry is None
