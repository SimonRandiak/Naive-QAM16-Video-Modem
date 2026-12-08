import matplotlib.pyplot as plt
import numpy as np

rng = np.random.default_rng(0)

def zadoff_chu_unique_word(length) -> np.ndarray:
    L = length
    q = 1  # root
    n = np.arange(L)
    return np.exp(-1j * np.pi * q * np.power(n, 2) / L)


def gen_qam16(length) -> np.ndarray:
    levels = np.array([-3.0, -1.0, 1.0, 3.0])
    L = length
    I = rng.choice(levels, size=L)
    Q = rng.choice(levels, size=L)
    return (I + 1j * Q) / np.sqrt(10.0)


def total_block_length(blocks):
    return sum(len(b) for b in blocks)


def generate_sc_fde_frame(number_of_data_blocks, data_block_size):
    parts = []
    uw_index = 0
    uw_start_indicies = []

    uw = zadoff_chu_unique_word(16)
    uw_start_indicies.append(uw_index)
    parts.append(uw)

    for _ in range(number_of_data_blocks):
        parts.append(gen_qam16(data_block_size))
        uw_index = total_block_length(parts)
        uw_start_indicies.append(uw_index)
        parts.append(uw)

    frame = np.concatenate(parts)
    return frame, uw_start_indicies


uw = zadoff_chu_unique_word(16)


def E(r, m, L) -> float:
    return float(np.sum(np.abs(r[m : m + L]) ** 2))


def c(r, m, L) -> complex:
    return np.sum(r[m : m + L] * np.conj(uw[:L]))


def correlate(signal, m) -> float:
    L_uw = len(uw)
    energy = E(signal, m, L_uw)
    cor = c(signal, m, L_uw)
    if energy == 0:
        return 0.0
    return float((np.abs(cor) ** 2) / (L_uw * energy))


frame, uw_starts = generate_sc_fde_frame(4, 112)
frame = frame * np.exp(1j * np.deg2rad(20))
valid_ms = np.arange(len(frame) - len(uw) + 1)
metrics = np.array([correlate(frame, m) for m in valid_ms])

plt.figure(figsize=(10, 4.5))
plt.plot(valid_ms, metrics, label="p(m)")

for i, idx in enumerate(uw_starts):
    plt.axvline(
        idx,
        color="red",
        linestyle="--",
        alpha=0.8,
        label="Start of UW in frame" if i == 0 else None,
    )

plt.scatter(uw_starts, metrics[uw_starts], color="red", zorder=5)
plt.title("Detection of UW in SC-FDE frame")
plt.xlabel("index m")
plt.ylabel("Normalized function p(m)")
plt.legend()
plt.grid(True, alpha=0.3)
plt.tight_layout()
plt.show()