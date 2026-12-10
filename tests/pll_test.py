# Builds ddpll_test.cpp (if changed), runs QAM16 scenarios through DDPLL and plots phase error,
# frequency estimate, constellation (correct / wrong decisions) and per-symbol error.
# Usage: python test_ddpll.py [--no-plot | --save]   (ddpll_test.cpp must be in the same folder)
import math
import subprocess
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

HERE = Path(__file__).resolve().parent
SRC, BIN = HERE / "pll_test.cpp", HERE / "pll_test"
RS = 300e3
N_SYM = 8000
SETTLE = 1500  # symbols ignored at the start (pull-in from 700 Hz takes ~1100 symbols at BnTs 0.01)
POST_SETTLE = 500  # symbols ignored after an outage
CHUNK = 3000
CLAMP_HZ = 215 + 5000  # DDPLL _frequency_clamp

# (phase deg, CFO Hz or (before, after, step symbol), Es/N0 dB, phase noise deg rms/symbol, BnTs,
#  outage (first sym, n sym) or None, freeze during outage, expect)
# expect "lock": all checks must pass. "limit": known limit of the loop, checks are printed but never fail the run.
# The DD loop locks modulo 90°: the quadrant it ends in is reported, a change of quadrant is a cycle slip.
# Pull-in time grows ~ with CFO²: at BnTs 0.01 about 130 sym for 300 Hz, 1.1k for 700 Hz, 2-3.5k for 1 kHz,
# 7-11k (25-40 ms) for 2 kHz. A frequency step of 1 kHz throws the loop out of lock (16QAM corner points
# cross a decision boundary at only ~17° phase error).
SCENARIOS = [
    (30, 0, 25, 0.0, 0.01, None, False, "lock"),
    (120, 500, 18, 0.0, 0.01, None, False, "lock"),
    (-60, 300, 15, 0.3, 0.01, None, False, "lock"),               # + oscillator phase noise
    (10, (300, 515, 4000), 18, 0.0, 0.01, None, False, "lock"),   # CFO step +215 Hz (Doppler 40 km/h)
    (45, 400, 18, 0.0, 0.01, (3500, 600), True, "lock"),          # outage, loop frozen
    (45, 400, 18, 0.0, 0.01, (3500, 600), False, "lock"),         # outage, loop runs on noise (quadrant may change)
    (-60, 2000, 15, 0.0, 0.01, None, False, "limit"),             # cold start 2 kHz: too slow
    (10, (300, 1300, 4000), 18, 0.0, 0.01, None, False, "limit"), # CFO step +1 kHz: loses lock
]

LEV = np.array([-3, -1, 1, 3]) / np.sqrt(10)


def build():
    if not BIN.exists() or SRC.stat().st_mtime > BIN.stat().st_mtime:
        print("compiling pll_test.cpp ...")
        subprocess.run(["g++", "-std=c++20", "-O2", "-Wall", "-Wextra", str(SRC), "-o", str(BIN)], check=True)


def cfo_track(cfo):
    if isinstance(cfo, tuple):
        f0, f1, at = cfo
        return np.where(np.arange(N_SYM) < at, f0, f1).astype(float)
    return np.full(N_SYM, float(cfo))


def make_stream(phase_deg, cfo, esn0_db, pn_deg, outage, rng):
    a = rng.choice(LEV, N_SYM) + 1j * rng.choice(LEV, N_SYM)
    f = cfo_track(cfo)
    theta = np.deg2rad(phase_deg) + np.concatenate([[0], np.cumsum(2 * np.pi * f[:-1] / RS)])
    theta += np.cumsum(np.deg2rad(pn_deg) * rng.standard_normal(N_SYM))  # Wiener phase noise
    s = a * np.exp(1j * theta)
    if outage:
        s[outage[0]:outage[0] + outage[1]] = 0
    n0 = 10 ** (-esn0_db / 10)
    r = s + np.sqrt(n0 / 2) * (rng.standard_normal(N_SYM) + 1j * rng.standard_normal(N_SYM))
    if outage:  # ideal AGC pulls the noise up to unit power during the outage
        o = slice(outage[0], outage[0] + outage[1])
        r[o] /= np.sqrt(np.mean(np.abs(r[o]) ** 2))
    return r, a, theta, f


def run(r, bnts, chunk, freeze):
    args = [str(BIN), str(bnts), str(chunk)] + ([str(freeze[0]), str(freeze[1])] if freeze else [])
    out = subprocess.run(args, input=r.astype(np.complex64).tobytes(), capture_output=True, check=True).stdout
    re, im, ph, integ, err = np.loadtxt(out.decode().splitlines(), delimiter=",", unpack=True, ndmin=2)
    return re + 1j * im, ph, integ, err


def ser_theory(esn0_db):
    q = lambda x: 0.5 * math.erfc(x / math.sqrt(2))
    p = 1.5 * q(math.sqrt(10 ** (esn0_db / 10) / 5))
    return 1 - (1 - p) ** 2


def slice16(z):
    d = lambda x: LEV[np.clip(np.round((x * np.sqrt(10) + 3) / 2), 0, 3).astype(int)]
    return d(z.real) + 1j * d(z.imag)


def analyse(y, ph, a, theta, outage):
    n = np.arange(N_SYM)
    perr = np.angle(np.exp(1j * (theta - ph)))         # true minus estimated phase, -pi..pi
    quad = np.round(perr / (np.pi / 2)).astype(int) % 4  # 90° ambiguity the loop locked to
    res = np.angle(np.exp(1j * (perr - quad * np.pi / 2)))  # residual phase error, -45..45°

    ev = n >= SETTLE
    if outage:
        ev &= ~((n >= outage[0]) & (n < outage[0] + outage[1] + POST_SETTLE))

    ref = a * 1j ** quad  # what the derotated symbol should be in the quadrant the loop sits in
    wrong = slice16(y) != ref
    err = np.abs(y - ref)
    both = ev[:-1] & ev[1:]
    slips = int(np.sum(np.diff(quad)[both] != 0))

    # quadrant before vs after an outage (the outage itself is not judged)
    q_jump = None
    if outage:
        before = quad[outage[0] - 200:outage[0]]
        after = quad[outage[0] + outage[1] + POST_SETTLE:outage[0] + outage[1] + POST_SETTLE + 200]
        q_jump = int((np.bincount(after, minlength=4).argmax() - np.bincount(before, minlength=4).argmax()) % 4)

    mer = 10 * np.log10(np.sum(np.abs(ref[ev]) ** 2) / np.sum(err[ev] ** 2))
    return dict(n=n, res=res, quad=quad, wrong=wrong, err=err, ev=ev, slips=slips, q_jump=q_jump,
                rms_deg=np.rad2deg(np.sqrt(np.mean(res[ev] ** 2))), ser=np.mean(wrong[ev]), mer=mer)


def check(res, esn0, f, f_est, ph_whole, ph_chunk, freeze):
    errors = []
    tail = slice(N_SYM - 1000, N_SYM)
    f_err = np.mean(f_est[tail]) - np.mean(f[tail])
    if res["slips"]:
        errors.append(f"{res['slips']} cycle slips")
    if res["rms_deg"] > 5:
        errors.append("phase rms > 5°")
    if abs(f_err) > 50:
        errors.append("frequency error > 50 Hz")
    if res["mer"] < esn0 - 1.0:
        errors.append("MER loss > 1 dB")
    if res["ser"] > 1.5 * ser_theory(esn0) + 5 / res["ev"].sum():
        errors.append("SER too high")
    if freeze and res["q_jump"]:
        errors.append(f"quadrant changed by {res['q_jump'] * 90}° over frozen outage")
    if np.max(np.abs(ph_whole - ph_chunk)) > 1e-6:
        errors.append("chunking changes output")
    return errors, f_err


build()
rng = np.random.default_rng(0)
plot = "--no-plot" not in sys.argv
if plot:
    fig, axes = plt.subplots(len(SCENARIOS), 4, figsize=(18, 2.8 * len(SCENARIOS)),
                             gridspec_kw={"width_ratios": [3, 2.4, 1.3, 3]})
all_ok = True

for row, (ph0, cfo, esn0, pn, bnts, outage, frz, expect) in enumerate(SCENARIOS):
    r, a, theta, f = make_stream(ph0, cfo, esn0, pn, outage, rng)
    freeze = (outage[0], outage[0] + outage[1]) if (outage and frz) else None
    y, ph, integ, e = run(r, bnts, CHUNK, freeze)
    _, ph_whole, _, _ = run(r, bnts, N_SYM, freeze)
    f_est = integ * RS / (2 * np.pi)
    res = analyse(y, ph, a, theta, outage)
    errors, f_err = check(res, esn0, f, f_est, ph_whole, ph, freeze)
    if expect == "lock":
        all_ok &= not errors

    cfo_s = f"{cfo[0]}→{cfo[1]} Hz" if isinstance(cfo, tuple) else f"{cfo} Hz"
    name = (f"{ph0}°, {cfo_s}, {esn0} dB" + (f", PN {pn}°" if pn else "") + f", BnTs {bnts}"
            + (f", outage {outage[1]} {'frozen' if frz else 'free'}" if outage else "")
            + (" [limit]" if expect == "limit" else ""))
    status = ("OK" if not errors else ("LIMIT: " if expect == "limit" else "FAIL: ") + ", ".join(errors))
    verdict = "OK" if not errors else ("LIMIT" if expect == "limit" else "FAIL")
    print(f"{name:52s} rms {res['rms_deg']:5.2f}°, MER {res['mer']:5.2f} dB, SER {res['ser']:.2e} "
          f"(theory {ser_theory(esn0):.2e}), slips {res['slips']}, f err {f_err:+7.1f} Hz, "
          f"quadrant {res['quad'][-1] * 90}°" + (f", jump over outage {res['q_jump'] * 90}°" if outage else "")
          + f"  {status}")
    if not plot:
        continue

    n, ev, ax = res["n"], res["ev"], axes[row]

    # 1) residual phase error (modulo 90°) and the quadrant the loop locked to
    ax[0].plot(n, np.rad2deg(res["res"]), lw=0.5)
    ax[0].axhline(0, color="g", ls=":", lw=0.8)
    ax[0].axvline(SETTLE, color="0.5", ls="--", lw=0.6)
    ax[0].set_ylim(-45, 45)
    ax[0].set_ylabel("phase error [°] mod 90")
    tq = ax[0].twinx()
    tq.step(n, res["quad"] * 90, color="C1", lw=0.8, where="post")
    tq.set_ylim(-10, 280)
    tq.set_yticks([0, 90, 180, 270])
    tq.set_ylabel("quadrant [°]", color="C1", fontsize=8)
    ax[0].set_title(f"{name}: {verdict}", fontsize=9, loc="left")

    # 2) frequency: loop integrator in Hz vs true CFO, clamp marked
    ax[1].plot(n, f_est, lw=0.6, label="integrator")
    ax[1].plot(n, f, color="g", ls=":", lw=1.2, label="true CFO")
    lim = max(1000, 1.3 * max(np.max(np.abs(f)), np.max(np.abs(f_est[SETTLE:]))))
    if CLAMP_HZ < lim:
        ax[1].axhline(CLAMP_HZ, color="r", ls="--", lw=0.6, label="clamp")
        ax[1].axhline(-CLAMP_HZ, color="r", ls="--", lw=0.6)
    ax[1].set_ylim(-lim, lim)
    ax[1].set_ylabel("[Hz]")
    ax[1].legend(fontsize=7, loc="lower right")

    # 3) constellation after settling: correct in blue, wrong decisions in red
    w = res["wrong"]
    ax[2].scatter(y[ev & ~w].real, y[ev & ~w].imag, s=1, color="C0", alpha=0.4)
    ax[2].scatter(y[ev & w].real, y[ev & w].imag, s=6, color="r")
    gx, gy = np.meshgrid(LEV, LEV)
    ax[2].scatter(gx, gy, marker="x", color="k", s=20)
    ax[2].set_aspect("equal")
    ax[2].set_xlim(-1.5, 1.5)
    ax[2].set_ylim(-1.5, 1.5)
    ax[2].set_title(f"MER {res['mer']:.1f} dB", fontsize=8)

    # 4) error vector magnitude per symbol, wrong decisions marked
    ax[3].plot(n, res["err"], ".", ms=1, color="0.6")
    ax[3].plot(n[w], res["err"][w], ".", ms=4, color="r", label="wrong symbol")
    ax[3].axhline(1 / np.sqrt(10), color="k", ls=":", lw=0.8, label="decision boundary")
    if outage:
        for a_ in (ax[0], ax[1], ax[3]):
            a_.axvspan(outage[0], outage[0] + outage[1], color="0.85", zorder=0)
    ax[3].set_ylim(0, 1)
    ax[3].set_ylabel("|z − a|")
    ax[3].set_title(f"SER {res['ser']:.1e} (theory {ser_theory(esn0):.1e}), slips {res['slips']}", fontsize=8)
    ax[3].legend(fontsize=7, loc="upper right")

print("ALL OK" if all_ok else "SOMETHING FAILED")
if plot:
    for c in (0, 1, 3):
        axes[-1][c].set_xlabel("symbol")
    fig.tight_layout()
    if "--save" in sys.argv:
        plt.savefig(HERE / "ddpll_test.png", dpi=100)
    else:
        plt.show()
sys.exit(0 if all_ok else 1)