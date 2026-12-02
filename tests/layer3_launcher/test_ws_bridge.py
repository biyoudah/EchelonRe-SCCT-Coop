"""Layer 3A: ws_bridge.py standalone packet fidelity and reconnect tests.

Tests CloudRelayBridge UDP-to-WebSocket relay without the game running.
"""

from __future__ import annotations

import os
import socket
import struct
import sys
import threading
import time
from pathlib import Path

import pytest

OUAIS_DIR = Path(__file__).resolve().parent.parent.parent / "coop-net" / "Ouais"
sys.path.insert(0, str(OUAIS_DIR))

import ws_bridge  # noqa: E402

MAGIC = 0x31524353
VERSION = 1
MSG_REGISTER = 1
MSG_HEARTBEAT = 3
MARKER = 0x7EC3
GAME_PORT = 9100


def _build_register(game_port: int) -> bytes:
    return struct.pack("<IHHHH", MAGIC, VERSION, MSG_REGISTER, game_port, MARKER)


def _build_heartbeat() -> bytes:
    return struct.pack("<IHHH", MAGIC, VERSION, MSG_HEARTBEAT, MARKER)


class TestBridgeLifecycle:
    """Bridge start/stop and connection lifecycle."""

    def test_pick_free_udp_pair(self):
        port = ws_bridge.pick_free_udp_pair()
        assert 27120 <= port <= 27300
        # Verify the port and port+1 are actually free.
        s1 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s1.bind(("127.0.0.1", port))
            s2.bind(("127.0.0.1", port + 1))
        except OSError as e:
            pytest.fail(f"Port pair {port}/{port+1} not free: {e}")
        finally:
            s1.close()
            s2.close()

    def test_bridge_starts_and_stops_cleanly(self):
        bridge = ws_bridge.CloudRelayBridge(
            "https://scct-revival-directory.echelonre.workers.dev",
            "SCCT-TEST01",
            "fake-bearer-token-for-test",
            on_status_change=lambda st: None,
        )
        bridge.start()
        assert bridge._thread is not None
        assert bridge._thread.is_alive()
        # Bridge should have bound local UDP ports.
        assert bridge._ctrl_sock is not None
        assert bridge._data_sock is not None

        status = bridge.get_status()
        assert status["running"] is True
        assert status["room_code"] == "SCCT-TEST01"

        bridge.stop()
        # After stop, thread should be joined.
        assert bridge._thread is None or not bridge._thread.is_alive()
        assert bridge._ctrl_sock is None
        assert bridge._data_sock is None

    def test_bridge_get_status_idle(self):
        bridge = ws_bridge.CloudRelayBridge(
            "https://scct-revival-directory.echelonre.workers.dev",
            "SCCT-TEST02",
            "fake-token",
        )
        status = bridge.get_status()
        assert status["running"] is False
        assert status["ws_connected"] is False
        assert status["partner_connected"] is False
        assert status["tx_packets"] == 0
        assert status["rx_packets"] == 0


class TestProtocolMessages:
    """Verify SCR1 protocol message construction."""

    def test_build_register(self):
        pkt = _build_register(9100)
        assert len(pkt) == 12
        magic, ver, mtype, port, marker = struct.unpack_from("<IHHHH", pkt, 0)
        assert magic == MAGIC
        assert ver == VERSION
        assert mtype == MSG_REGISTER
        assert port == 9100
        assert marker == MARKER

    def test_build_heartbeat(self):
        pkt = _build_heartbeat()
        assert len(pkt) == 10
        magic, ver, mtype, marker = struct.unpack_from("<IHHH", pkt, 0)
        assert magic == MAGIC
        assert ver == VERSION
        assert mtype == MSG_HEARTBEAT
        assert marker == MARKER

    def test_build_register_ok(self):
        has_other = True
        ip_bytes = bytes((10, 99, 0, 2))
        peer_port = 40000
        pkt = ws_bridge.build_register_ok(42, has_other, ip_bytes, peer_port)
        assert len(pkt) == 21
        magic, ver, mtype, peer_id, ho = struct.unpack_from("<IHHIB", pkt, 0)
        assert magic == MAGIC
        assert peer_id == 42
        assert ho == 1

    def test_build_refused(self):
        pkt = ws_bridge.build_refused(ws_bridge.REFUSE_UNKNOWN)
        assert len(pkt) == 12
        magic, ver, mtype, reason, marker = struct.unpack_from("<IHHHH", pkt, 0)
        assert magic == MAGIC
        assert mtype == ws_bridge.MSG_REFUSED
        assert reason == ws_bridge.REFUSE_UNKNOWN
        assert marker == MARKER
