"""BLE connection core: runs its own asyncio loop in a background thread.

Public methods are safe to call from any thread. Callbacks (on_change,
on_connection, on_device) are invoked on the BLE thread; the Qt side forwards
them through queued signals.
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Callable

from bleak import BleakClient, BleakScanner

import protocol as P

WRITE_TIMEOUT = 3.0
PENDING_INPUT_TTL = 30.0
PENDING_INPUT_ATTEMPTS = 3
# state keys refreshed by a full re-query (everything except the fast-polled volume)
SLOW_KEYS = {"name", "firmware", "source", "preset", "custom_eq", "sub_out", "prompt",
             "power_save", "timed_off", "multipoint"}


def mask_address(addr: str | None) -> str:
    """Hide all but the last two bytes of a Bluetooth address for logs."""
    if not addr:
        return "?"
    parts = addr.split(":")
    return ":".join(["XX"] * (len(parts) - 2) + parts[-2:]) if len(parts) == 6 else "XX"


def _looks_like_m90(dev, adv) -> bool:
    uuids = [u.lower() for u in (adv.service_uuids or [])]
    name = (adv.local_name or dev.name or "").upper()
    # 0x4503 is the M90's ConneX advertising UUID; some adverts omit it, so also
    # accept "EDIFIER ..." names - the GATT service is verified after connecting.
    return P.ADV_UUID in uuids or name.startswith("EDIFIER")


class Speaker:
    POLL_VOLUME = 0.35
    POLL_SLOW = 3.0

    def __init__(self, on_change: Callable[[dict, set], None],
                 on_connection: Callable[[bool, str], None],
                 log: Callable[[str], None],
                 address: str | None = None,
                 on_device: Callable[[str], None] | None = None):
        self.on_change = on_change
        self.on_connection = on_connection
        self.log = log
        self.on_device = on_device
        self.address = address          # remembered speaker; None = first M90 found
        self.state: dict = {}
        self.connected = False
        self.loop: asyncio.AbstractEventLoop | None = None
        self.client: BleakClient | None = None
        self._reasm = P.Reassembler()
        self._waiters: list[tuple[tuple[int, int], asyncio.Future]] = []
        self._lock: asyncio.Lock | None = None
        self._eq_lock: asyncio.Lock | None = None
        self._tasks: set = set()
        self._vol_target: int | None = None
        self._vol_busy = False
        self._vol_verifying = False
        self._last_req: tuple[int, float] | None = None
        self._eq_target: list[int] | None = None
        self._pending_input: tuple[int, float, int] | None = None  # (source, since, attempts)
        self._stopping = False
        self._wake: asyncio.Event | None = None

    # ------------------------------------------------------------ threading
    def start(self):
        threading.Thread(target=self._thread, daemon=True, name="ble").start()

    def _thread(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.loop.set_exception_handler(
            lambda _l, ctx: self.log(f"async error: {ctx.get('exception') or ctx.get('message')!r}"))
        self._lock = asyncio.Lock()
        self._eq_lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self.loop.run_until_complete(self._main())

    def _submit(self, coro):
        if self.loop is None or not self.connected:
            coro.close()
            return None
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        fut.add_done_callback(self._report)
        return fut

    def _report(self, fut):
        if not fut.cancelled() and fut.exception() is not None:
            self.log(f"command failed: {fut.exception()!r}")

    def _spawn(self, coro):
        task = self.loop.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(self._report)

    def stop(self, timeout: float = 3.0):
        """Close the BLE link cleanly (the speaker accepts only one client)."""
        self._stopping = True
        if self.loop and self.client:
            try:
                asyncio.run_coroutine_threadsafe(self.client.disconnect(), self.loop).result(timeout)
            except Exception as e:  # noqa: BLE001
                self.log(f"disconnect on quit failed: {e!r}")

    def reconnect_now(self):
        """Skip the back-off delay (e.g. 'Retry now' button)."""
        if self.loop and self._wake:
            self.loop.call_soon_threadsafe(self._wake.set)

    def forget(self):
        """Forget the remembered speaker and drop the current link."""
        self.address = None
        if self.loop and self.client:
            asyncio.run_coroutine_threadsafe(self.client.disconnect(), self.loop)

    # ------------------------------------------------------------ public API (any thread)
    def current_volume(self) -> int | None:
        if self._last_req and time.monotonic() - self._last_req[1] < 1.0:
            return self._last_req[0]
        return self.state.get("volume")

    def set_volume(self, v: int):
        mx = self.state.get("max_volume") or P.MAX_VOLUME
        v = max(0, min(mx, int(v)))
        self._last_req = (v, time.monotonic())
        self._vol_target = v
        if self.loop and self.connected:
            self.loop.call_soon_threadsafe(lambda: self._spawn(self._flush_volume()))

    def step_volume(self, delta: int) -> int | None:
        base = self.current_volume()
        if base is None:
            return None
        v = base + delta
        self.set_volume(v)
        return self._last_req[0] if self._last_req else v

    def set_input(self, src: int):
        # The M90 drops the BLE link a few seconds after an input change, so remember the
        # request and re-send it after reconnecting until the speaker reports that source.
        P.set_input(src)  # validate
        self._pending_input = (src, time.monotonic(), 0)
        self._submit(self._send_pending_input())

    @property
    def switching_input(self) -> int | None:
        p = self._pending_input
        if p and time.monotonic() - p[1] < PENDING_INPUT_TTL:
            return p[0]
        return None

    def set_preset(self, preset: int):
        self._submit(self._set(P.set_preset(preset), (P.EC, P.S_PRESET), P.q(P.Q_PRESET), (P.EC, P.Q_PRESET), "preset"))

    def apply_eq(self, codes: list[int]):
        self._eq_target = list(codes)
        if self.loop and self.connected:
            self.loop.call_soon_threadsafe(lambda: self._spawn(self._flush_eq()))

    def set_sub_out(self, level: int):
        self._submit(self._set(P.set_sub_out(level), (P.ED, P.S_SUB_OUT), P.q(P.Q_SUB_OUT, P.ED), (P.ED, P.Q_SUB_OUT), "sub_out"))

    def set_prompt(self, on: bool):
        self._submit(self._set(P.set_prompt(on), (P.EC, P.S_PROMPT), P.q(P.Q_PROMPT), (P.EC, P.Q_PROMPT), "prompt"))

    def set_power_save(self, on: bool):
        self._submit(self._set(P.set_power_save(on), (P.EC, P.S_POWER_SAVE), P.q(P.Q_POWER_SAVE), (P.EC, P.Q_POWER_SAVE), "power_save"))

    def set_multipoint(self, on: bool):
        self._submit(self._set(P.set_multipoint(on), (P.EC, P.S_MULTIPOINT), P.q(P.Q_MULTIPOINT), (P.EC, P.Q_MULTIPOINT), "multipoint"))

    def set_timed_off(self, minutes: int):
        ack = (P.EC, P.S_TIMED_OFF if minutes > 0 else P.C_TIMED_OFF)
        self._submit(self._set(P.set_timed_off(minutes), ack, P.q(P.Q_TIMED_OFF), (P.EC, P.Q_TIMED_OFF), "timed_off"))

    def set_name(self, name: str):
        self._submit(self._set(P.set_name(name), (P.EC, P.S_NAME), P.q(P.Q_NAME), (P.EC, P.Q_NAME), "name"))

    def media(self, action: str):
        self._submit(self._send(P.media(action)))

    def power_off(self):
        self._submit(self._send(P.power_off()))

    def refresh(self):
        self._submit(self._refresh_all())

    # ------------------------------------------------------------ internals
    def _emit(self, keys: set):
        if keys:
            self.on_change(dict(self.state), set(keys))

    def _on_notify(self, _char, data: bytearray):
        for f in self._reasm.feed(bytes(data)):
            key = (f.magic, f.op)
            for k, fut in list(self._waiters):
                if k == key and not fut.done():
                    fut.set_result(f)
            if f.magic == P.EC and f.op == P.Q_VOLUME and not self._vol_verifying:
                # a poll answered just before/while we were changing the volume would
                # briefly show the old value: ignore it
                recent = self._last_req and time.monotonic() - self._last_req[1] < 0.5
                if self._vol_busy or recent:
                    continue
            self._emit(P.apply_frame(self.state, f))

    async def _send(self, data: bytes, expect: tuple[int, int] | None = None, timeout: float = 1.5):
        client = self.client
        if client is None:
            return None
        fut = entry = None
        if expect:
            fut = self.loop.create_future()
            entry = (expect, fut)
            self._waiters.append(entry)
        try:
            async with self._lock:
                await asyncio.wait_for(client.write_gatt_char(P.WRITE_UUID, data, response=False), WRITE_TIMEOUT)
            if fut:
                return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self.log(f"timeout ({'write' if fut is None or not fut.done() else 'reply'}) for {data.hex(' ')}")
            return None
        finally:
            if entry:
                try:
                    self._waiters.remove(entry)
                except ValueError:
                    pass

    async def _set(self, frame: bytes, ack, query: bytes, query_key, state_key: str, settle: float = 0.15):
        self.log(f"TX {frame.hex(' ')}")
        await self._send(frame, expect=ack)
        await asyncio.sleep(settle)
        await self._send(query, expect=query_key)
        # always re-publish the key, even if unchanged, so an optimistic UI control
        # snaps back when the speaker ignored or missed the command
        self._emit({state_key} if state_key in self.state else set())

    async def _flush_volume(self):
        if self._vol_busy:
            return
        self._vol_busy = True
        try:
            # Keep going until no new target arrived while we were sending or verifying;
            # otherwise a value requested during the final read-back would be lost.
            while True:
                while self._vol_target is not None:
                    v, self._vol_target = self._vol_target, None
                    await self._send(P.set_volume(v))
                    if self.state.get("volume") != v:
                        self.state["volume"] = v
                        self._emit({"volume"})
                    await asyncio.sleep(0.04)
                await asyncio.sleep(0.15)
                if self._vol_target is not None:
                    continue
                self._vol_verifying = True
                try:
                    await self._send(P.q(P.Q_VOLUME), expect=(P.EC, P.Q_VOLUME))
                finally:
                    self._vol_verifying = False
                if self._vol_target is None:
                    break
        finally:
            self._vol_busy = False

    async def _send_pending_input(self):
        p = self._pending_input
        if p is None:
            return
        src, since, attempts = p
        if time.monotonic() - since > PENDING_INPUT_TTL or attempts >= PENDING_INPUT_ATTEMPTS:
            self.log(f"giving up on input {src}")
            self._pending_input = None
            return
        reply = await self._send(P.q(P.Q_INPUT), expect=(P.EC, P.Q_INPUT))
        if reply is not None and self.state.get("source") == src:
            self._pending_input = None
            return
        self._pending_input = (src, since, attempts + 1)
        self.log(f"TX input {src} (attempt {attempts + 1})")
        await self._send(P.set_input(src), expect=(P.EC, P.S_INPUT))
        reply = await self._send(P.q(P.Q_INPUT), expect=(P.EC, P.Q_INPUT))
        if reply is not None and self.state.get("source") == src and self._pending_input and self._pending_input[0] == src:
            self._pending_input = None
        self._emit({"source"} if "source" in self.state else set())

    async def _flush_eq(self):
        """Serialised, coalescing EQ writer: the last requested curve always wins."""
        async with self._eq_lock:
            while self._eq_target is not None:
                codes, self._eq_target = self._eq_target, None
                eq = self.state.get("custom_eq")
                if eq is None:
                    await self._send(P.q(P.Q_CUSTOM_EQ), expect=(P.EC, P.Q_CUSTOM_EQ))
                    eq = self.state.get("custom_eq")
                if eq is None or len(eq.bands) != len(codes):
                    self.log("custom EQ unknown, not writing")
                    return
                written = [b.code for b in eq.bands]
                for band in eq.bands:
                    if self._eq_target is not None:
                        break  # a newer curve arrived: restart with it
                    code = codes[band.index] if band.index < len(codes) else band.code
                    if written[band.index] != code:
                        nb = P.EqBand(band.index, band.freq, code)
                        await self._send(P.set_eq_band(nb), expect=(P.EC, P.S_EQ_BAND))
                        written[band.index] = code
                if self._eq_target is not None:
                    # read back before diffing the newer curve
                    await self._send(P.q(P.Q_CUSTOM_EQ), expect=(P.EC, P.Q_CUSTOM_EQ))
                    continue
                if self.state.get("preset") != 3:
                    await self._send(P.set_preset(3), expect=(P.EC, P.S_PRESET))
                await asyncio.sleep(0.15)
                await self._send(P.q(P.Q_CUSTOM_EQ), expect=(P.EC, P.Q_CUSTOM_EQ))
                await self._send(P.q(P.Q_PRESET), expect=(P.EC, P.Q_PRESET))
                self.log(f"EQ written: {codes}")
                self._emit({k for k in ("custom_eq", "preset") if k in self.state})

    async def _refresh_all(self):
        for op, magic in [(P.Q_NAME, P.EC), (P.Q_FIRMWARE, P.EC), (P.Q_VOLUME, P.EC),
                          (P.Q_INPUT, P.EC), (P.Q_PRESET, P.EC), (P.Q_CUSTOM_EQ, P.EC),
                          (P.Q_SUB_OUT, P.ED), (P.Q_PROMPT, P.EC), (P.Q_POWER_SAVE, P.EC),
                          (P.Q_TIMED_OFF, P.EC), (P.Q_MULTIPOINT, P.EC)]:
            await self._send(P.q(op, magic), expect=(magic, op))
        # publish everything once after (re)connecting so the UI is fully in sync
        self._emit(SLOW_KEYS & set(self.state))

    async def _find_device(self):
        if self.address:
            return await BleakScanner.find_device_by_address(self.address, timeout=20)
        found = await BleakScanner.discover(timeout=8, return_adv=True)
        cands = [(adv.rssi, dev) for dev, adv in found.values() if _looks_like_m90(dev, adv)]
        if not cands:
            return None
        cands.sort(key=lambda c: c[0], reverse=True)  # nearest first
        return cands[0][1]

    async def _sleep_or_wake(self, seconds: float):
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    async def _main(self):
        while not self._stopping:
            backoff = 2.0
            try:
                self.on_connection(False, "Looking for the speaker…")
                dev = await self._find_device()
                if dev is None:
                    self.on_connection(False, "Speaker not found. Is it on and nearby? "
                                              "The EDIFIER ConneX phone app must be closed.")
                    await self._sleep_or_wake(3)
                    continue
                gone = asyncio.Event()
                loop = self.loop
                async with BleakClient(dev, timeout=20,
                                       disconnected_callback=lambda _c: loop.call_soon_threadsafe(gone.set)) as c:
                    if c.services.get_service(P.SERVICE_UUID) is None:
                        self.log(f"{mask_address(dev.address)} is not an M90, skipping")
                        await self._sleep_or_wake(10)
                        continue
                    self.client = c
                    self._reasm = P.Reassembler()
                    await c.start_notify(P.NOTIFY_UUID, self._on_notify)
                    self.connected = True
                    if self.address != dev.address:
                        self.address = dev.address
                        if self.on_device:
                            self.on_device(dev.address)
                    self.log(f"connected {mask_address(dev.address)}")
                    self.on_connection(True, "Connected")
                    await self._send_pending_input()
                    await self._refresh_all()
                    if self._eq_target is not None:
                        self._spawn(self._flush_eq())
                    last_slow = time.monotonic()
                    while c.is_connected and not gone.is_set() and not self._stopping:
                        if not self._vol_busy:
                            await self._send(P.q(P.Q_VOLUME))
                        if time.monotonic() - last_slow > self.POLL_SLOW:
                            await self._send(P.q(P.Q_INPUT))
                            await self._send(P.q(P.Q_PRESET))
                            last_slow = time.monotonic()
                        try:
                            await asyncio.wait_for(gone.wait(), self.POLL_VOLUME)
                        except asyncio.TimeoutError:
                            pass
            except Exception as e:  # noqa: BLE001 - keep reconnecting whatever happens
                msg = str(e).lower()
                if "adapter" in msg or "turned off" in msg or "radio" in msg or "not available" in msg:
                    self.on_connection(False, "Bluetooth is off or no Bluetooth adapter was found.")
                    backoff = 15.0
                self.log(f"ble error: {e!r}")
            finally:
                was = self.connected
                self.connected = False
                self.client = None
                if was:
                    self.log("disconnected")
                    for k in ("volume", "source"):  # these can change while we are away
                        self.state.pop(k, None)
            if self._stopping:
                break
            if self.switching_input is not None:
                self.on_connection(False, f"Switching to {P.SOURCES[self.switching_input]}… "
                                          "the speaker reconnects in a few seconds.")
            elif backoff < 10:
                self.on_connection(False, "Connection lost, reconnecting…")
            await self._sleep_or_wake(backoff)
