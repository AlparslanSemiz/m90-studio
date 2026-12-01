"""Edifier M90 BLE protocol (frames, commands, decoders).

Source: github.com/kralonur/edifier-speakers-ble docs/edifier-m90-ble.md
(cross-checked against github.com/Droid567492/EdifierDesktop backend/protocol.py).
Only commands documented and verified on real M90 hardware are implemented.
Deliberately NOT implemented: codec/LDAC changes, OTA, reset, pairing.
"""
from __future__ import annotations

import struct
import time
from dataclasses import dataclass, field

ADV_UUID = "00004503-0000-1000-8000-00805f9b34fb"
SERVICE_UUID = "48094503-1a48-11e9-ab14-d663bd873d93"
NOTIFY_UUID = "48090001-1a48-11e9-ab14-d663bd873d93"
WRITE_UUID = "48090002-1a48-11e9-ab14-d663bd873d93"

EC, ED = 0xEC, 0xED
MAX_VOLUME = 50
INPUT_GROUP = 0x1D

SOURCES = {1: "Bluetooth", 2: "USB", 3: "HDMI", 4: "Optical", 5: "AUX"}
PRESETS = {0: "Classic", 1: "Monitor", 2: "Dynamic", 3: "Custom"}
SUB_OUT = {0: "Low", 1: "Medium", 2: "High"}
TIMED_OFF = [0, 15, 30, 60, 90]
EQ_FREQS = (62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
EQ_ZERO, EQ_MIN, EQ_MAX = 6, 0, 12  # code 6 = 0 dB, 0.5 dB per step, -3..+3 dB

# op codes
Q_SUB_OUT, S_SUB_OUT = 0x13, 0x14          # ED magic
Q_CUSTOM_EQ, S_EQ_BAND = 0x43, 0x44
Q_INPUT, S_INPUT = 0x61, 0x62
Q_VOLUME, S_VOLUME = 0x66, 0x67
Q_MULTIPOINT, S_MULTIPOINT = 0x7C, 0x7D
Q_PROMPT, S_PROMPT = 0x86, 0x87
Q_POWER_SAVE, S_POWER_SAVE = 0xB1, 0xB2
MEDIA = 0xC2
S_PRESET, Q_PRESET = 0xC4, 0xD5
Q_FIRMWARE, Q_NAME, S_NAME = 0xC6, 0xC9, 0xCA
POWER_OFF = 0xCE
S_TIMED_OFF, C_TIMED_OFF, Q_TIMED_OFF = 0xD1, 0xD2, 0xD3

MEDIA_ACTIONS = {"play": 0x00, "pause": 0x01, "next": 0x04, "prev": 0x05}


def build(op: int, payload: bytes = b"", magic: int = EC) -> bytes:
    n = len(payload)
    body = bytes([0xAA, magic, op, (n >> 8) & 0xFF, n & 0xFF]) + bytes(payload)
    return body + bytes([sum(body) & 0xFF])


@dataclass(frozen=True)
class Frame:
    header: int
    magic: int
    op: int
    payload: bytes


class Reassembler:
    """Turns BLE notification chunks into checksum-valid frames."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, chunk: bytes) -> list[Frame]:
        self.buf.extend(chunk)
        out: list[Frame] = []
        while len(self.buf) >= 6:
            if self.buf[0] not in (0xBB, 0xCC) or self.buf[1] not in (EC, ED):
                del self.buf[0]
                continue
            n = (self.buf[3] << 8) | self.buf[4]
            total = 6 + n
            if total > 1024:
                del self.buf[0]
                continue
            if len(self.buf) < total:
                break
            fr = bytes(self.buf[:total])
            if sum(fr[:-1]) & 0xFF != fr[-1]:
                del self.buf[0]
                continue
            del self.buf[:total]
            out.append(Frame(fr[0], fr[1], fr[2], fr[5:-1]))
        return out


@dataclass
class EqBand:
    index: int
    freq: int
    code: int = EQ_ZERO

    @property
    def db(self) -> float:
        return (self.code - EQ_ZERO) * 0.5


@dataclass
class CustomEq:
    fmt: int = 0x10
    bands: list[EqBand] = field(default_factory=list)
    timestamp: int | None = None
    name: str = ""


def db_to_code(db: float) -> int:
    return max(EQ_MIN, min(EQ_MAX, int(round(db * 2)) + EQ_ZERO))


def decode_custom_eq(p: bytes) -> CustomEq | None:
    if len(p) < 2:
        return None
    fmt, count = p[0], p[1]
    end = 2 + count * 4
    if fmt != 0x10 or len(p) < end:
        return None
    bands = [EqBand(p[2 + i * 4], (p[3 + i * 4] << 8) | p[4 + i * 4], p[5 + i * 4]) for i in range(count)]
    tail = p[end:]
    ts = struct.unpack("<I", tail[:4])[0] if len(tail) >= 4 else None
    name = tail[4:].decode("utf-8", "replace").rstrip("\x00") if len(tail) > 4 else ""
    return CustomEq(fmt, bands, ts, name)


# ---- request builders -------------------------------------------------------
def q(op: int, magic: int = EC) -> bytes:
    return build(op, b"", magic)


def set_volume(v: int) -> bytes:
    return build(S_VOLUME, bytes([max(0, min(MAX_VOLUME, v))]))


def set_input(src: int) -> bytes:
    if src not in SOURCES:
        raise ValueError(src)
    return build(S_INPUT, bytes([INPUT_GROUP, src]))


def set_preset(p: int) -> bytes:
    if p not in PRESETS:
        raise ValueError(p)
    return build(S_PRESET, bytes([p]))


def set_eq_band(b: EqBand) -> bytes:
    if not 0 <= b.index <= 8:
        raise ValueError(b.index)
    code = max(EQ_MIN, min(EQ_MAX, b.code))
    return build(S_EQ_BAND, bytes([b.index, (b.freq >> 8) & 0xFF, b.freq & 0xFF, code]))


def set_sub_out(level: int) -> bytes:
    if level not in SUB_OUT:
        raise ValueError(level)
    return build(S_SUB_OUT, bytes([0x00, level]), ED)


def set_prompt(on: bool) -> bytes:
    return build(S_PROMPT, bytes([0x02, 0x01, 1 if on else 0]))


def set_power_save(on: bool) -> bytes:
    return build(S_POWER_SAVE, bytes([1 if on else 0]))


def set_multipoint(on: bool) -> bytes:
    return build(S_MULTIPOINT, bytes([0x00, 1 if on else 0]))


def set_timed_off(minutes: int) -> bytes:
    if minutes not in TIMED_OFF:  # only the values the official app offers
        raise ValueError(minutes)
    if minutes == 0:
        return build(C_TIMED_OFF)
    return build(S_TIMED_OFF, bytes([(minutes >> 8) & 0xFF, minutes & 0xFF]))


def set_name(name: str) -> bytes:
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
        raise ValueError("name must not contain control characters")
    raw = name.encode("utf-8")
    if not 1 <= len(raw) <= 35:
        raise ValueError("name must be 1..35 UTF-8 bytes")
    return build(S_NAME, raw)


def media(action: str) -> bytes:
    return build(MEDIA, bytes([MEDIA_ACTIONS[action]]))


def power_off() -> bytes:
    return build(POWER_OFF)


def apply_frame(state: dict, f: Frame) -> set[str]:
    """Update state dict from a reply frame; return the keys that changed."""
    p, changed = f.payload, set()

    def put(k, v):
        if state.get(k) != v:
            state[k] = v
            changed.add(k)

    if f.header != 0xBB:
        return changed
    if f.magic == ED:
        if f.op == Q_SUB_OUT and len(p) >= 2:
            put("sub_out", p[1])
        return changed
    if f.op == Q_VOLUME and len(p) >= 2:
        put("max_volume", p[0])
        put("volume", p[1])
    elif f.op == Q_INPUT and len(p) >= 2 and p[0] == INPUT_GROUP:
        put("source", p[1])
    elif f.op == Q_PRESET and len(p) >= 1:
        put("preset", p[0])
    elif f.op == Q_CUSTOM_EQ:
        eq = decode_custom_eq(p)
        if eq:
            put("custom_eq", eq)
    elif f.op == Q_PROMPT and len(p) >= 2:
        put("prompt", bool(p[1]))
    elif f.op == Q_POWER_SAVE and len(p) >= 1:
        put("power_save", bool(p[0]))
    elif f.op == Q_TIMED_OFF and len(p) >= 2:
        put("timed_off", (p[0] << 8) | p[1])
    elif f.op == Q_MULTIPOINT and len(p) >= 2:
        put("multipoint", bool(p[1]))
    elif f.op == Q_NAME:
        put("name", p.decode("utf-8", "replace").rstrip("\x00"))
    elif f.op == Q_FIRMWARE and len(p) >= 3:
        put("firmware", f"{p[0]}.{p[1]}.{p[2]}")
    return changed
