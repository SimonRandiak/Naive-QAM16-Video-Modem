# Builds uw_test.cpp (if changed), runs scenarios through UwBlockSync and plots SEARCH and TRACK.
# Usage: python test_uwsynblock.py   (uw_test.cpp must be in the same folder)
import subprocess
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

HERE = Path(__file__).resolve().parent
SRC, BIN = HERE / "uw_test.cpp", HERE / "uw_test"
RS, NOISE, BLOCKS, THRESHOLD = 300e3, 2000, 60, 0.35

# (phase deg, CFO Hz, Es/N0 dB, outage (first block, n blocks) or None, allowed UW offsets)
# 10 kHz CFO is outside the working range: the Chu time-frequency ambiguity makes offsets 0 and +1
# almost equally good, so SEARCH and TRACK may pick either (see the jumps in the right plot)
SCENARIOS = [
    (0, 0, 20, None, {0}),
    (45, 1000, 10, None, {0}),
    (120, -2000, 3, None, {0}),
    (42, 10_000, 17, None, {0, 1}),
    (30, 500, 12, (20, 8), {0}),
]


def build():
    if not BIN.exists() or SRC.stat().st_mtime > BIN.stat().st_mtime:
        print("compiling uw_test.cpp ...")
        subprocess.run(["g++", "-std=c++20", "-O2", "-Wall", "-Wextra", str(SRC), "-o", str(BIN)], check=True)


def make_stream(phase_deg, cfo_hz, esn0_db, outage, rng):
    uw = np.exp(-1j * np.pi * np.arange(16) ** 2 / 16)
    lev = np.array([-3, -1, 1, 3]) / np.sqrt(10)
    noise = lambda n, p: np.sqrt(p / 2) * (rng.standard_normal(n) + 1j * rng.standard_normal(n))

    parts, uw_starts, pos = [np.zeros(NOISE, complex)], [], NOISE
    for _ in range(BLOCKS):
        parts += [rng.choice(lev, 112) + 1j * rng.choice(lev, 112), uw]
        uw_starts.append(pos + 112)
        pos += 128
    s = np.concatenate(parts)
    s[:NOISE] = noise(NOISE, 1.0)  # leading noise at signal power
    if outage:
        a = NOISE + outage[0] * 128
        s[a:a + outage[1] * 128] = 0  # fade: only receiver noise is left

    n = np.arange(len(s))
    r = s * np.exp(1j * (np.deg2rad(phase_deg) + 2 * np.pi * cfo_hz * n / RS))
    return r + noise(len(r), 10 ** (-esn0_db / 10)), uw_starts


def run(r):
    out = subprocess.run([str(BIN)], input=r.astype(np.complex64).tobytes(), capture_output=True, check=True).stdout
    lines = out.decode().splitlines()
    idx, rho = np.loadtxt([l for l in lines if not l.startswith("#")], delimiter=",", unpack=True)
    events = [l.split()[1:] for l in lines if l.startswith("#")]
    return idx, rho, events


def offset(p, uw0):
    return (p - uw0 + 64) % 128 - 64  # UW offset in symbols, -64 .. 63


def check(events, uw0, outage, expect):
    kinds = [e[0] for e in events]
    locks = [int(e[1]) for e in events if e[0] == "lock"]
    hits = [int(e[1]) for e in events if e[0] == "track" and e[4] == "1"]
    errors = []
    if not locks:
        errors.append("no lock")
    if any(offset(p, uw0) not in expect for p in locks):
        errors.append("lock at wrong offset")
    if any(offset(p, uw0) not in expect for p in hits):
        errors.append("track hit at wrong offset")
    if outage:
        if "lost" not in kinds:
            errors.append("outage not detected")
        elif "lock" not in kinds[kinds.index("lost"):]:
            errors.append("no relock after outage")
    elif "lost" in kinds:
        errors.append("lost without outage")
    if not kinds or kinds[-1] != "track" or events[-1][4] != "1":
        errors.append("not tracking at the end")
    return errors


build()
rng = np.random.default_rng(0)
fig, axes = plt.subplots(len(SCENARIOS), 3, figsize=(15, 2.6 * len(SCENARIOS)),
                         gridspec_kw={"width_ratios": [3, 2, 2]})
all_ok = True

for row, (ph, cfo, snr, outage, expect) in zip(axes, SCENARIOS):
    r, uw_starts = make_stream(ph, cfo, snr, outage, rng)
    idx, rho, events = run(r)
    errors = check(events, uw_starts[0], outage, expect)
    all_ok &= not errors

    name = f"{ph}°, {cfo} Hz, {snr} dB" + (f", outage {outage[1]} bl" if outage else "")
    n_lock = sum(e[0] == "lock" for e in events)
    n_lost = sum(e[0] == "lost" for e in events)
    n_miss = sum(e[0] == "track" and e[4] == "0" for e in events)
    offs = [offset(int(e[1]), uw_starts[0]) for e in events if e[0] == "track" and e[4] == "1"]
    n_jump = sum(a != b for a, b in zip(offs, offs[1:]))
    status = "OK" if not errors else "FAIL: " + ", ".join(errors)
    print(f"{name:34s} locks {n_lock}, lost {n_lost}, misses {n_miss}, offset jumps {n_jump}  {status}")

    # 1) SEARCH rho(m) with UW positions, locks (green) and losses (red)
    ax = row[0]
    o = np.argsort(idx)
    x, y = idx[o], rho[o]
    gap = np.flatnonzero(np.diff(x) > 1) + 1  # do not draw lines across parts SEARCH skipped
    ax.plot(np.insert(x, gap, np.nan), np.insert(y, gap, np.nan), lw=0.6)
    for u in uw_starts:
        ax.axvline(u, color="r", ls="--", lw=0.3)
    for e in events:
        if e[0] in ("lock", "lost"):
            ax.axvline(int(e[1]), color="g" if e[0] == "lock" else "r", lw=2)
    if outage:
        a = NOISE + outage[0] * 128
        ax.axvspan(a, a + outage[1] * 128, color="0.85")
    ax.axhline(THRESHOLD, color="k", ls=":", lw=0.8)
    ax.set_ylabel("SEARCH ρ")
    ax.set_title(f"{name}: {'OK' if not errors else 'FAIL'}", fontsize=9, loc="left")

    # 2) TRACK rho per block, misses in red
    tr = [e for e in events if e[0] == "track"]
    p = np.array([int(e[1]) for e in tr])
    trho = np.array([float(e[2]) for e in tr])
    hit = np.array([e[4] == "1" for e in tr], bool)
    blk = (p - uw_starts[0]) / 128 if len(p) else p
    ax = row[1]
    ax.plot(blk, trho, color="0.6", lw=0.6)
    ax.scatter(blk[hit], trho[hit], s=8, color="C0")
    ax.scatter(blk[~hit], trho[~hit], s=14, color="r")
    ax.axhline(THRESHOLD, color="k", ls=":", lw=0.8)
    ax.set_ylim(0, 1.05)
    ax.set_ylabel("TRACK ρ")

    # 3) UW offset of the tracked position (should be flat at the expected value)
    ax = row[2]
    ax.step(blk, offset(p, uw_starts[0]) if len(p) else p, where="mid")
    for e_ in expect:
        ax.axhline(e_, color="g", ls=":", lw=0.8)
    ax.set_ylim(-3, 3)
    ax.set_ylabel("p offset [sym]")

axes[-1][0].set_xlabel("symbol index")
axes[-1][1].set_xlabel("block")
axes[-1][2].set_xlabel("block")
fig.tight_layout()
print("ALL OK" if all_ok else "SOMETHING FAILED")
plt.show()
sys.exit(0 if all_ok else 1)