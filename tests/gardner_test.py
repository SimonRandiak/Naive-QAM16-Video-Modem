# Builds gardner_test.cpp (if changed), runs QAM16 scenarios through GardnerTED and plots
# timing error, loop state v, constellation (correct / wrong decisions) and per-symbol error.
# Usage: python test_gardner.py [--no-plot | --save]   (gardner_test.cpp must be in the same folder)
import math
import subprocess
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

HERE = Path(__file__).resolve().parent
SRC, BIN = HERE / "gardner_test.cpp", HERE / "gardner_test"
RS, SPS, ALPHA, SPAN = 300e3, 8, 0.4, 8  # symbol rate, samples/symbol, RRC roll-off, RRC half-length [sym]
FS = RS * SPS
N_SYM = 4000
SETTLE = 400  # symbols ignored at the start and after an outage
CHUNK = 3000  # max random chunk size fed to process()

# (fractional delay [samples], clock offset [ppm], Es/N0 [dB], phase [deg], CFO [Hz], BnTs, outage (first sym, n sym) or None)
# delay 4.0 = half a symbol: Gardner starts on its unstable zero crossing and must walk away from it
SCENARIOS = [
    (0.0, 0, 30, 0, 0, 0.01, None),
    (4.0, 80, 20, 45, 0, 0.01, None),
    (2.7, 80, 12, 120, 300, 0.01, None),
    (1.3, 500, 15, -30, 0, 0.01, None),
    (5.5, 80, 18, 10, 0, 0.01, (1500, 300)),
]

LEV = np.array([-3, -1, 1, 3]) / np.sqrt(10)


def build():
    if not BIN.exists() or SRC.stat().st_mtime > BIN.stat().st_mtime:
        print("compiling gardner_test.cpp ...")
        subprocess.run(["g++", "-std=c++20", "-O2", "-Wall", "-Wextra", str(SRC), "-o", str(BIN)], check=True)


def rrc(t):
    """Root-raised-cosine pulse, t in symbol periods."""
    a = ALPHA
    t = np.asarray(t, float)
    out = np.empty_like(t)
    z = np.isclose(t, 0)
    s = np.isclose(np.abs(t), 1 / (4 * a))
    g = ~(z | s)
    tg = t[g]
    out[g] = (np.sin(np.pi * tg * (1 - a)) + 4 * a * tg * np.cos(np.pi * tg * (1 + a))) / (
        np.pi * tg * (1 - (4 * a * tg) ** 2))
    out[z] = 1 - a + 4 * a / np.pi
    out[s] = a / np.sqrt(2) * ((1 + 2 / np.pi) * np.sin(np.pi / (4 * a)) + (1 - 2 / np.pi) * np.cos(np.pi / (4 * a)))
    out[np.abs(t) > SPAN] = 0
    return out


TAPS = rrc(np.arange(-SPAN * SPS, SPAN * SPS + 1) / SPS)
NORM = np.sqrt(np.sum(TAPS ** 2))  # unit-energy taps: MF peak = symbol, noise power unchanged
TAPS /= NORM
D_MF = SPAN * SPS  # MF group delay [samples]


def make_stream(delay, ppm, esn0_db, phase_deg, cfo_hz, outage, rng):
    """Returns MF output (what Gardner sees after the energy AGC) and the transmitted symbols."""
    eps = ppm * 1e-6
    a = rng.choice(LEV, N_SYM) + 1j * rng.choice(LEV, N_SYM)
    if outage:
        a_tx = a.copy()
        a_tx[outage[0]:outage[0] + outage[1]] = 0  # fade: transmitter "gone"
    else:
        a_tx = a

    # TX waveform evaluated directly at the RX sample instants: RX sample n sits at TX time n(1+eps) - delay
    n_s = int((N_SYM * SPS + delay) / (1 + eps)) + 2 * D_MF
    t_tx = np.arange(n_s) * (1 + eps) - delay
    k0 = np.floor(t_tx / SPS).astype(int)
    s = np.zeros(n_s, complex)
    for dk in range(-SPAN - 1, SPAN + 2):
        k = k0 + dk
        ok = (k >= 0) & (k < N_SYM)
        s[ok] += a_tx[k[ok]] * rrc(t_tx[ok] / SPS - k[ok])
    s /= NORM

    n = np.arange(n_s)
    s *= np.exp(1j * (np.deg2rad(phase_deg) + 2 * np.pi * cfo_hz * n / FS))
    n0 = 10 ** (-esn0_db / 10)
    s += np.sqrt(n0 / 2) * (rng.standard_normal(n_s) + 1j * rng.standard_normal(n_s))

    r = np.convolve(s, TAPS)  # RX matched filter, delay D_MF

    # ideal energy AGC: unit power, separately inside the outage (AGC pulls noise up to 1)
    mask = np.zeros(len(r), bool)
    if outage:
        a0 = int(outage[0] * SPS / (1 + eps)) + D_MF + SPAN * SPS
        a1 = int((outage[0] + outage[1]) * SPS / (1 + eps)) + D_MF - SPAN * SPS
        mask[a0:a1] = True
        r[mask] /= np.sqrt(np.mean(np.abs(r[mask]) ** 2))
    r[~mask] /= np.sqrt(np.mean(np.abs(r[~mask]) ** 2))
    return r, a


def run(r, chunk=CHUNK):
    out = subprocess.run([str(BIN), str(SPS), str(BNTS), str(chunk)],
                         input=r.astype(np.complex64).tobytes(), capture_output=True, check=True).stdout
    t, re, im, e, v, integ = np.loadtxt(out.decode().splitlines(), delimiter=",", unpack=True, ndmin=2)
    return t, re + 1j * im, e, v, integ


def ser_theory(esn0_db):
    q = lambda x: 0.5 * math.erfc(x / math.sqrt(2))
    p = 1.5 * q(math.sqrt(10 ** (esn0_db / 10) / 5))  # per axis, 4-PAM
    return 1 - (1 - p) ** 2


def slice16(z):
    d = lambda x: LEV[np.clip(np.round((x * np.sqrt(10) + 3) / 2), 0, 3).astype(int)]
    return d(z.real) + 1j * d(z.imag)


def mer_db(z, ref):
    return 10 * np.log10(np.sum(np.abs(ref) ** 2) / np.sum(np.abs(z - ref) ** 2))


def derotate(y, t, phase_deg, cfo_hz):
    return y * np.exp(-1j * (np.deg2rad(phase_deg) + 2 * np.pi * cfo_hz * (t - D_MF) / FS))


def analyse(r, t, y, delay, ppm, phase_deg, cfo_hz, a, outage):
    eps = ppm * 1e-6
    # symbol k peaks at MF sample (k*SPS + delay)/(1+eps) + D_MF
    kf = ((t - D_MF) * (1 + eps) - delay) / SPS
    k = np.round(kf).astype(int)
    terr = (kf - k) * SPS / (1 + eps)  # timing error [samples]; >0 = sampling late
    valid = (k >= 0) & (k < N_SYM)

    # evaluation region: after settling, outside outage (+ settle after it), away from the end
    ev = valid & (k >= SETTLE) & (k < N_SYM - SPAN)
    if outage:
        ev &= ~((k >= outage[0]) & (k < outage[0] + outage[1] + SETTLE))

    # genie phase/CFO removal + LS gain, so only timing errors are left
    z = derotate(y, t, phase_deg, cfo_hz)
    ref = np.where(valid, a[np.clip(k, 0, N_SYM - 1)], 0)
    g = np.sum(z[ev] * np.conj(ref[ev])) / np.sum(np.abs(ref[ev]) ** 2)
    z /= g
    wrong = valid & (slice16(z) != ref)
    err = np.abs(z - ref)

    # genie: same MF output, sampled (linear interpolation) at the true instants of the same symbols
    m = (k[ev] * SPS + delay) / (1 + eps) + D_MF
    i = np.floor(m).astype(int)
    zg = derotate(r[i] + (r[i + 1] - r[i]) * (m - i), m, phase_deg, cfo_hz)
    zg /= np.sum(zg * np.conj(ref[ev])) / np.sum(np.abs(ref[ev]) ** 2)

    # skipped / doubled symbols between neighbouring outputs inside the evaluated region
    both = ev[:-1] & ev[1:]
    slips = int(np.sum(np.diff(k)[both] != 1))

    # re-acquisition after an outage: symbols until 32-symbol rms timing error < 0.1 symbol
    relock = None
    if outage:
        end = outage[0] + outage[1]
        after = valid & (k >= end)
        rms32 = np.sqrt(np.convolve(terr[after] ** 2, np.ones(32) / 32, "valid"))
        hit = np.flatnonzero(rms32 < 0.1 * SPS)
        relock = int(k[after][hit[0]] - end) if len(hit) else -1

    return dict(k=k, terr=terr, z=z, ref=ref, wrong=wrong, err=err, ev=ev, slips=slips, relock=relock,
                rms=np.sqrt(np.mean(terr[ev] ** 2)),
                ser=np.mean(wrong[ev]),
                mer=mer_db(z[ev], ref[ev]), mer_genie=mer_db(zg, ref[ev]))


def check(res, esn0, t_whole, t_chunk):
    errors = []
    if res["slips"]:
        errors.append(f"{res['slips']} slips")
    if res["rms"] > 0.1 * SPS:
        errors.append("timing rms > 0.1 sym")
    if res["mer_genie"] - res["mer"] > 1.5:
        errors.append("timing loss > 1.5 dB")
    if res["ser"] > 1.5 * ser_theory(esn0) + 5 / res["ev"].sum():
        errors.append("SER too high")
    if len(t_whole) != len(t_chunk) or np.max(np.abs(t_whole - t_chunk)) > 1e-3:
        errors.append("chunking changes output")
    return errors


build()
rng = np.random.default_rng(0)
plot = "--no-plot" not in sys.argv
if plot:
    fig, axes = plt.subplots(len(SCENARIOS), 4, figsize=(18, 2.9 * len(SCENARIOS)),
                             gridspec_kw={"width_ratios": [3, 2, 1.3, 3]})
    axes = np.atleast_2d(axes)
all_ok = True

for row, (delay, ppm, esn0, ph, cfo, BNTS, outage) in enumerate(SCENARIOS):
    r, a = make_stream(delay, ppm, esn0, ph, cfo, outage, rng)
    t, y, e, v, integ = run(r)
    t_whole, *_ = run(r, chunk=len(r))  # same input in one piece: must give the same t
    res = analyse(r, t, y, delay, ppm, ph, cfo, a, outage)
    W = 1024  # effective symbol-rate offset the loop runs at, measured over W symbols (jitter averages out)
    rate = np.full_like(t, np.nan)
    rate[W // 2:-W // 2] = (SPS * W / (t[W:] - t[:-W]) - 1) * 1e6
    errors = check(res, esn0, t_whole, t)
    all_ok &= not errors

    name = f"τ={delay} smp, {ppm} ppm, {esn0} dB, BnTs {BNTS}" + (f", outage {outage[1]} sym" if outage else "")
    status = "OK" if not errors else "FAIL: " + ", ".join(errors)
    print(f"{name:52s} rms {res['rms']:.3f} smp, MER {res['mer']:5.2f} dB (genie {res['mer_genie']:5.2f}), "
          f"SER {res['ser']:.2e} (theory {ser_theory(esn0):.2e}), slips {res['slips']}, "
          f"rate {np.nanmean(rate[res['ev']]):6.1f} ppm"
          + (f", relock {res['relock']} sym" if outage else "") + f"  {status}")
    if not plot:
        continue

    k, ev = res["k"], res["ev"]
    ax = axes[row]

    # 1) true timing error per symbol
    ax[0].plot(k, res["terr"], lw=0.6)
    ax[0].axhline(0, color="g", ls=":", lw=0.8)
    ax[0].axvline(SETTLE, color="0.5", ls="--", lw=0.6)
    ax[0].set_ylim(-SPS / 2, SPS / 2)
    ax[0].set_ylabel("timing error [smp]")
    ax[0].set_title(f"{name}: {'OK' if not errors else 'FAIL'}", fontsize=9, loc="left")

    # 2) loop frequency: integrator and the rate the loop actually runs at (should sit on the clock offset)
    ax[1].plot(k, integ * 1e6, lw=0.4, color="0.75", label="integrator")
    ax[1].plot(k, np.convolve(integ, np.ones(256) / 256, "same") * 1e6, lw=0.8, color="0.4", label="integrator (avg 256)")
    ax[1].plot(k, rate, lw=1.5, color="C0", label=f"effective rate (over {W} sym)")
    ax[1].axhline(ppm, color="g", ls=":", lw=1.0, label="clock offset")
    lim = max(300, 2 * abs(ppm))
    ax[1].set_ylim(-lim, lim)
    ax[1].set_ylabel("[ppm]")
    ax[1].legend(fontsize=7, loc="lower right")

    # 3) constellation after settling: correct in blue, wrong decisions in red
    z, w = res["z"], res["wrong"]
    ax[2].scatter(z[ev & ~w].real, z[ev & ~w].imag, s=1, color="C0", alpha=0.4)
    ax[2].scatter(z[ev & w].real, z[ev & w].imag, s=6, color="r")
    gx, gy = np.meshgrid(LEV, LEV)
    ax[2].scatter(gx, gy, marker="x", color="k", s=20)
    ax[2].set_aspect("equal")
    ax[2].set_xlim(-1.5, 1.5)
    ax[2].set_ylim(-1.5, 1.5)
    ax[2].set_title(f"MER {res['mer']:.1f} dB (genie {res['mer_genie']:.1f})", fontsize=8)

    # 4) error vector magnitude per symbol, wrong decisions marked
    ax[3].plot(k, res["err"], ".", ms=1, color="0.6")
    ax[3].plot(k[w], res["err"][w], ".", ms=4, color="r", label="wrong symbol")
    ax[3].axhline(1 / np.sqrt(10), color="k", ls=":", lw=0.8, label="decision boundary")
    if outage:
        for a_ in (ax[0], ax[1], ax[3]):
            a_.axvspan(outage[0], outage[0] + outage[1], color="0.85")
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
        plt.savefig(HERE / "gardner_test.png", dpi=110)
    else:
        plt.show()
sys.exit(0 if all_ok else 1)