# Builds uw_test.cpp (if changed), runs 3 scenarios and plots rho(m).
# Usage: python test_uwsynblock.py   (uw_test.cpp must be in the same folder)
import subprocess
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

HERE = Path(__file__).resolve().parent
SRC, BIN = HERE / "uw_test.cpp", HERE / "uw_test"
RS, NOISE, BLOCKS = 300e3, 2000, 20

# (phase deg, CFO Hz, Es/N0 dB)
SCENARIOS = [(0, 0, 20), (45, 1000, 10), (120, -2000, 3), (42, 10_000, 17)]


def build():
    if not BIN.exists() or SRC.stat().st_mtime > BIN.stat().st_mtime:
        print("compiling uw_test.cpp ...")
        subprocess.run(["g++", "-std=c++20", "-O2", "-Wall", "-Wextra", str(SRC), "-o", str(BIN)], check=True)


def make_stream(phase_deg, cfo_hz, esn0_db, rng):
    uw = np.exp(-1j * np.pi * np.arange(16) ** 2 / 16)
    lev = np.array([-3, -1, 1, 3]) / np.sqrt(10)
    noise = lambda n, p: np.sqrt(p / 2) * (rng.standard_normal(n) + 1j * rng.standard_normal(n))

    parts, uw_starts, pos = [noise(NOISE, 1.0)], [], NOISE
    for _ in range(BLOCKS):
        parts += [rng.choice(lev, 112) + 1j * rng.choice(lev, 112), uw]
        uw_starts.append(pos + 112)
        pos += 128
    s = np.concatenate(parts)

    n = np.arange(len(s))
    r = s * np.exp(1j * (np.deg2rad(phase_deg) + 2 * np.pi * cfo_hz * n / RS))
    return r + noise(len(r), 10 ** (-esn0_db / 10)), uw_starts


def run(r):
    out = subprocess.run([str(BIN)], input=r.astype(np.complex64).tobytes(), capture_output=True, check=True).stdout
    lines = out.decode().splitlines()
    idx, rho = np.loadtxt([l for l in lines if not l.startswith("#")], delimiter=",", unpack=True)
    lock = next((l.split() for l in lines if l.startswith("# lock")), None)
    return idx, rho, (int(lock[2]), float(lock[3])) if lock else None


build()
rng = np.random.default_rng(0)
fig, axes = plt.subplots(len(SCENARIOS), 1, figsize=(11, 8), sharex=True)
all_ok = True

for ax, (ph, cfo, snr) in zip(axes, SCENARIOS):
    r, uw_starts = make_stream(ph, cfo, snr, rng)
    idx, rho, lock = run(r)
    ok = lock is not None and (lock[0] - uw_starts[0]) % 128 == 0 and lock[0] >= uw_starts[0]
    all_ok &= ok
    name = f"phase {ph}°, CFO {cfo} Hz, Es/N0 {snr} dB"
    print(f"{name:36s} -> {'lock p = %d, Λ = %.2f' % lock if lock else 'no lock'}  {'OK' if ok else 'FAIL'}")

    o = np.argsort(idx)
    ax.plot(idx[o], rho[o], lw=0.7)
    for u in uw_starts:
        ax.axvline(u, color="r", ls="--", lw=0.5)
    ax.axhline(0.37, color="k", ls=":", lw=0.8)
    if lock:
        ax.axvline(lock[0], color="g", lw=2)
    ax.set_title(f"{name}: {'OK' if ok else 'FAIL'}", fontsize=10)
    ax.set_ylabel("ρ(m)")

axes[-1].set_xlabel("m")
fig.tight_layout()
print("ALL OK" if all_ok else "SOMETHING FAILED")
plt.show()
sys.exit(0 if all_ok else 1)