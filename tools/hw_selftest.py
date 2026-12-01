"""Hardware self-test for an Edifier M90.

Changes every supported setting, verifies the change by reading it back from the
speaker, then restores the original value and verifies that too. Whatever happens
(failure, Ctrl+C), all original settings are restored at the end.
Quit M90 Studio first (the speaker accepts only one BLE connection).

    python tools/hw_selftest.py            # all tests except input switching
    python tools/hw_selftest.py --input    # also switch input and back (audio drops for a few seconds)

Never sends power-off.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import protocol as P  # noqa: E402
from speaker import Speaker  # noqa: E402

REQUIRED = ("volume", "source", "preset", "custom_eq", "sub_out", "prompt", "power_save", "timed_off",
            "multipoint", "name")
results = []


def wait(cond, timeout=6.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


def check(name, setter, key, new, orig, timeout=6.0, getter=None):
    get = getter or (lambda: sp.state.get(key))
    setter(new)
    ok1 = wait(lambda: get() == new, timeout)
    got_new = get()
    setter(orig)
    ok2 = wait(lambda: get() == orig, timeout)
    status = "OK  " if ok1 and ok2 else "FAIL"
    results.append(ok1 and ok2)
    print(f"[{status}] {name:24s} {orig!r} -> {got_new!r} -> {get()!r}", flush=True)


def test_name(orig: str) -> str:
    """A different, valid (<= 35 UTF-8 bytes) name."""
    suffix = " T"
    base = orig
    while len((base + suffix).encode("utf-8")) > 35:
        base = base[:-1]
    return base + suffix


def restore(st):
    """Put every setting back as it was at the start (best effort)."""
    eq_codes = [b.code for b in st["custom_eq"].bands]
    steps = [
        ("volume", lambda: sp.set_volume(st["volume"])),
        ("custom_eq", lambda: sp.apply_eq(eq_codes)),
        ("preset", lambda: sp.set_preset(st["preset"])),
        ("sub_out", lambda: sp.set_sub_out(st["sub_out"])),
        ("prompt", lambda: sp.set_prompt(st["prompt"])),
        ("power_save", lambda: sp.set_power_save(st["power_save"])),
        ("multipoint", lambda: sp.set_multipoint(st["multipoint"])),
        ("timed_off", lambda: sp.set_timed_off(st["timed_off"])),
        ("name", lambda: sp.set_name(st["name"])),
        ("source", lambda: sp.set_input(st["source"])),
    ]
    for key, fn in steps:
        current = sp.state.get(key)
        same = ([b.code for b in current.bands] == eq_codes) if key == "custom_eq" and current else current == st[key]
        if not same:
            if not wait(lambda: sp.connected, 45):
                print(f"[WARN] could not reconnect to restore {key}")
                continue
            fn()
            time.sleep(1.5)
    if sp.state.get("preset") != st["preset"]:  # apply_eq switches to Custom
        sp.set_preset(st["preset"])
        time.sleep(1.0)
    diff = [k for k in REQUIRED if k != "custom_eq" and sp.state.get(k) != st[k]]
    print("Restored all settings." if not diff else f"[WARN] not restored: {diff}")


sp = Speaker(lambda st, ch: None, lambda ok, t: print(f"  {'connected' if ok else t}", flush=True), lambda m: None)
sp.start()
if not wait(lambda: sp.connected, 60):
    sys.exit("Speaker not found.")
if not wait(lambda: all(k in sp.state for k in REQUIRED), 15):
    sys.exit(f"Speaker did not report all settings: missing {[k for k in REQUIRED if k not in sp.state]}")
st = dict(sp.state)
print("Initial state:", {k: v for k, v in st.items() if k != "custom_eq"}, flush=True)

try:
    v = st["volume"]
    check("Volume", sp.set_volume, "volume", v + 1 if v < P.MAX_VOLUME else v - 1, v)
    check("EQ preset", sp.set_preset, "preset", 0 if st["preset"] != 0 else 1, st["preset"])

    codes = [b.code for b in st["custom_eq"].bands]
    alt = list(codes)
    alt[8] = codes[8] + 1 if codes[8] < P.EQ_MAX else codes[8] - 1
    eq_codes = lambda: [b.code for b in sp.state["custom_eq"].bands]  # noqa: E731
    check("Custom EQ (16 kHz band)", sp.apply_eq, None, alt, codes, getter=eq_codes)
    if sp.state.get("preset") != st["preset"]:
        sp.set_preset(st["preset"])
        wait(lambda: sp.state.get("preset") == st["preset"])

    check("Subwoofer output", sp.set_sub_out, "sub_out", 0 if st["sub_out"] != 0 else 2, st["sub_out"])
    check("Connection tone", sp.set_prompt, "prompt", not st["prompt"], st["prompt"])
    check("Power saving", sp.set_power_save, "power_save", not st["power_save"], st["power_save"])
    check("Multipoint", sp.set_multipoint, "multipoint", not st["multipoint"], st["multipoint"])
    check("Sleep timer", sp.set_timed_off, "timed_off", 15 if st["timed_off"] != 15 else 0, st["timed_off"])
    check("Speaker name", sp.set_name, "name", test_name(st["name"]), st["name"])
    if "--input" in sys.argv:
        # the speaker drops BLE after an input change; Speaker re-sends after reconnecting
        check("Input source", sp.set_input, "source", 5 if st["source"] != 5 else 2, st["source"], timeout=45)
    sp.media("pause")
    time.sleep(0.5)
finally:
    restore(st)
    sp.stop()

print("[----] Media keys               sent (only effective on Bluetooth input, cannot be verified)")
print("[----] Power off                not tested (it really turns the speaker off)")
print(f"\n{sum(results)}/{len(results)} tests passed")
sys.exit(0 if results and all(results) else 1)
