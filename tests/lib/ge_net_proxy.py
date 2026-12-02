"""Zero-admin Gilbert-Elliott 2-state Markov burst-loss UDP proxy.

Inserts itself between ScctCoopNet.dll (--relay 127.0.0.1:<game_port>) and
ws_bridge.py (listening on 127.0.0.1:<bridge_port>). Requires no admin rights
and accepts a fixed PRNG seed for 100% reproducible impairment runs.
"""

from __future__ import annotations

import asyncio
import random
import struct
from dataclasses import dataclass


@dataclass
class ImpairmentProfile:
    name: str
    one_way_delay_ms: float
    jitter_ms: float
    p_g_to_b: float       # Good -> Bad transition probability
    r_b_to_g: float       # Bad -> Good transition probability
    delivery_good: float  # Delivery probability in Good state
    delivery_bad: float   # Delivery probability in Bad state

    @property
    def steady_bad(self) -> float:
        return self.p_g_to_b / (self.p_g_to_b + self.r_b_to_g)

    @property
    def overall_loss(self) -> float:
        pi_b = self.steady_bad
        return (1.0 - self.delivery_good) * (1.0 - pi_b) + (1.0 - self.delivery_bad) * pi_b

    @property
    def mean_burst_pkts(self) -> float:
        return 1.0 / max(self.r_b_to_g, 0.001)


PROFILES: dict[int, ImpairmentProfile] = {
    1: ImpairmentProfile("Clean LAN", 0, 0, 0.000, 1.00, 1.000, 1.00),
    2: ImpairmentProfile("EU/US Broadband", 35, 8, 0.005, 0.40, 0.998, 0.65),
    3: ImpairmentProfile("Transatlantic", 75, 18, 0.015, 0.30, 0.995, 0.45),
    4: ImpairmentProfile("Degraded Wi-Fi", 110, 30, 0.040, 0.25, 0.990, 0.20),
}


class GilbertElliottState:
    """2-state Markov chain for burst loss."""

    def __init__(self, profile: ImpairmentProfile, seed: int = 42):
        self.profile = profile
        self.rng = random.Random(seed)
        self.good = True

    def should_deliver(self) -> bool:
        p = self.profile.p_g_to_b if self.good else self.profile.r_b_to_g
        if self.rng.random() < p:
            self.good = not self.good
        delivery = self.profile.delivery_good if self.good else self.profile.delivery_bad
        return self.rng.random() < delivery


class GELossProxy:
    """Asyncio UDP proxy with Gilbert-Elliott impairment between game and bridge."""

    def __init__(
        self,
        game_port: int,
        bridge_port: int,
        profile: ImpairmentProfile,
        seed: int = 42,
    ):
        self.game_port = game_port
        self.bridge_port = bridge_port
        self.profile = profile
        self.seed = seed
        self.ge = GilbertElliottState(profile, seed)
        self.tx_packets = 0
        self.rx_packets = 0
        self.dropped = 0
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._game_transport: Optional[asyncio.DatagramTransport] = None
        self._game_proto: Optional[_GameSideProtocol] = None
        self._bridges: dict[tuple[str, int], tuple[asyncio.DatagramTransport, _BridgeSideProtocol]] = {}
        self._bridge_lock: Optional[asyncio.Lock] = None
        self._tasks: list[asyncio.Task] = []
        self._closed = False

    async def start(self) -> None:
        self._closed = False
        self._loop = asyncio.get_running_loop()
        self._bridge_lock = asyncio.Lock()
        self._game_transport, self._game_proto = await self._loop.create_datagram_endpoint(
            lambda: _GameSideProtocol(self),
            local_addr=("127.0.0.1", self.game_port),
        )

    async def stop(self) -> None:
        self._closed = True
        for t in list(self._tasks):
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        for transport, _ in list(self._bridges.values()):
            transport.close()
        self._bridges.clear()
        if self._game_transport is not None:
            self._game_transport.close()
            self._game_transport = None

    async def _get_bridge_transport(self, client_addr: tuple[str, int]) -> Optional[asyncio.DatagramTransport]:
        if self._closed or self._loop is None:
            return None
        entry = self._bridges.get(client_addr)
        if entry is not None:
            return entry[0]
        assert self._bridge_lock is not None
        async with self._bridge_lock:
            if self._closed:
                return None
            entry = self._bridges.get(client_addr)
            if entry is not None:
                return entry[0]
            transport, proto = await self._loop.create_datagram_endpoint(
                lambda: _BridgeSideProtocol(self, client_addr),
                local_addr=("127.0.0.1", 0),
                remote_addr=("127.0.0.1", self.bridge_port),
            )
            self._bridges[client_addr] = (transport, proto)
            return transport

    def _compute_delay_s(self) -> Optional[float]:
        self.rx_packets += 1
        if not self.ge.should_deliver():
            self.dropped += 1
            return None
        delay = self.profile.one_way_delay_ms
        jitter = self.profile.jitter_ms
        if jitter > 0:
            delay += self.ge.rng.uniform(-jitter, jitter)
        return max(0.0, delay) / 1000.0

    def handle_from_game(self, data: bytes, client_addr: tuple[str, int]) -> None:
        delay_s = self._compute_delay_s()
        if delay_s is None or self._loop is None:
            return
        entry = self._bridges.get(client_addr)
        if delay_s <= 0.001 and entry is not None:
            entry[0].sendto(data)
            self.tx_packets += 1
            return

        async def _send() -> None:
            if delay_s > 0.001:
                await asyncio.sleep(delay_s)
            transport = await self._get_bridge_transport(client_addr)
            if transport is not None and not self._closed:
                transport.sendto(data)
                self.tx_packets += 1

        task = self._loop.create_task(_send())
        self._tasks.append(task)
        task.add_done_callback(lambda t: self._tasks.remove(t) if t in self._tasks else None)

    def handle_from_bridge(self, data: bytes, client_addr: tuple[str, int]) -> None:
        delay_s = self._compute_delay_s()
        if delay_s is None or self._loop is None or self._game_transport is None:
            return
        if delay_s > 0.001:
            self._loop.call_later(delay_s, self._send_to_game, data, client_addr)
        else:
            self._send_to_game(data, client_addr)

    def _send_to_game(self, data: bytes, client_addr: tuple[str, int]) -> None:
        if self._game_transport is not None and not self._closed:
            self._game_transport.sendto(data, client_addr)
            self.tx_packets += 1


class _GameSideProtocol(asyncio.DatagramProtocol):
    def __init__(self, proxy: GELossProxy):
        self.proxy = proxy

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.proxy.handle_from_game(data, addr)


class _BridgeSideProtocol(asyncio.DatagramProtocol):
    def __init__(self, proxy: GELossProxy, client_addr: tuple[str, int]):
        self.proxy = proxy
        self.client_addr = client_addr

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.proxy.handle_from_bridge(data, self.client_addr)
