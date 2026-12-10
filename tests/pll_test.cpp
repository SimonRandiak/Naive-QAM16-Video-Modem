// DDPLL test harness: reads complex<float> symbols (1 sample/symbol, unit-power QAM16) from stdin,
// feeds them in random chunks and prints one line per symbol: "re,im,phase,integral,error".
// Usage: ./ddpll_test <BnTs> <max_chunk> [freeze_start freeze_end]   (symbol indices, end exclusive)
// Lines marked // TEST are test hooks only, not part of the algorithm.
#include <algorithm>
#include <array>
#include <cmath>
#include <complex>
#include <cstdlib>
#include <iostream>
#include <numbers>
#include <random>
#include <vector>

using cf32 = std::complex<float>;

// ---- from the receiver (Modem namespace) -----------------------------------------------------
namespace Modem
{
    struct PLLCoefficients
    {
        float K_P  = 0.0f;
        float K_I  = 0.0f;
        float K_D  = 1.0f;       // Gain needs to be computed by slope of S-Curve (simulation)
        float K_0  = 1.0f;
        float zeta = 0.7071f;

        void calculate(float BnTs)
        {
            float theta_n = (BnTs) / (zeta + 1.0f / (4.0f * zeta));

            K_P = (1.0f / (K_D * K_0)) * ((4.0f * zeta * theta_n) / (1.0f + 2.0f * zeta * theta_n + theta_n * theta_n));
            K_I = (1.0f / (K_D * K_0)) * ((4.0f * theta_n * theta_n) / (1.0f + 2.0f * zeta * theta_n + theta_n * theta_n));
        }
    };

    // STAND-IN: replace with your QAM16Constellation (unit-power rectangular 16QAM, slice per axis)
    struct QAM16Constellation
    {
        static cf32 slice(const cf32 &x)
        {
            constexpr float s = 0.31622777f;  // 1/sqrt(10)
            auto axis = [](float v) {
                const float l = std::clamp(std::round((v / s + 3.0f) / 2.0f), 0.0f, 3.0f);
                return (2.0f * l - 3.0f) * s;
            };
            return {axis(x.real()), axis(x.imag())};
        }
    };
}
using Modem::PLLCoefficients;
using Modem::QAM16Constellation;
// ---------------------------------------------------------------------------------------------

class DDPLL
{
public:
    // TEST: one record per symbol: phase used for derotation, integrator, phase detector output
    struct Trace { float phase; float integral; float error; };  // TEST
    std::vector<Trace> trace;                                    // TEST

    DDPLL(float BnTs, float kD = 1.0f)
    {
        _coeffs.K_D = kD;
        _coeffs.calculate(BnTs);
    }

    void process(const std::vector<cf32> &input, std::vector<cf32> &output)
    {
        output.clear();
        output.reserve(input.size());
        for (std::size_t i = 0; i < input.size(); i++)
        {
            cf32 current = input[i];
            cf32 derotated = current * std::polar(1.0f, -_phase);
            output.push_back(derotated);
            if (_freeze == true)
            {
                trace.push_back({_phase, _integral, 0.0f});  // TEST
                _phase += _integral;
                _wrap_phase();
                continue;
            }

            cf32 z = QAM16Constellation::slice(derotated);
            float error = _cross_product_normalized(derotated, z);
            trace.push_back({_phase, _integral, error});  // TEST
            // PLL related
            _integral += (_coeffs.K_I * error);

            _integral = std::clamp(_integral, -_frequency_clamp, _frequency_clamp);

            _phase += _integral + (_coeffs.K_P * error);
            _wrap_phase();
        }
    }

    void setBnTs(float BnTs, float kD = 1.0f)
    {
        _coeffs.K_D = kD;
        _coeffs.calculate(BnTs);
    }

    void reset()
    {
        _integral = 0;
        _phase = 0;
    }

    void freeze() { _freeze = true; }
    void unfreeze() { _freeze = false; }

private:
    PLLCoefficients _coeffs;
    float _integral = 0; // Frequency
    float _phase = 0;
    // 215 Hz is doppler frequency with 40 km/h + 5000Hz reserve for drift
    const float _frequency_clamp = 2 * std::numbers::pi_v<float> * ((215.0f + 5000.0f) / 300'000.0f);
    bool _freeze = false;

    float _cross_product(const cf32 &a, const cf32 &b)
    {
        return (b.real() * a.imag()) - (b.imag() * a.real());
    }

    float _cross_product_normalized(const cf32 &a, const cf32 &b)
    {
        float d = std::norm(b);
        return ((b.real() * a.imag()) - (b.imag() * a.real())) / d;
    }

    void _wrap_phase()
    {
        while (_phase >= 2 * std::numbers::pi_v<float>)
        {
            _phase -= 2 * std::numbers::pi_v<float>;
        }
        while (_phase < 0)
        {
            _phase += 2 * std::numbers::pi_v<float>;
        }
    }
};

int main(int argc, char **argv)
{
    const float bnts = argc > 1 ? std::strtof(argv[1], nullptr) : 0.02f;
    const std::size_t max_chunk = argc > 2 ? std::strtoul(argv[2], nullptr, 10) : 3000;
    const long f0 = argc > 4 ? std::strtol(argv[3], nullptr, 10) : -1;  // freeze window [f0, f1)
    const long f1 = argc > 4 ? std::strtol(argv[4], nullptr, 10) : -1;

    std::vector<cf32> iq;
    cf32 x;
    while (std::cin.read(reinterpret_cast<char *>(&x), sizeof x))
    {
        iq.push_back(x);
    }

    // Random data chunks; a chunk is also cut at the freeze boundaries so freeze() hits the exact symbol
    DDPLL pll(bnts);
    std::vector<cf32> out, all;
    std::mt19937 rng(1);
    std::uniform_int_distribution<std::size_t> chunk(1, max_chunk);
    for (std::size_t i = 0; i < iq.size();)
    {
        if (static_cast<long>(i) == f0) pll.freeze();
        if (static_cast<long>(i) == f1) pll.unfreeze();
        std::size_t k = std::min(chunk(rng), iq.size() - i);
        for (const long b : {f0, f1})
        {
            if (b > static_cast<long>(i) && b < static_cast<long>(i + k)) k = static_cast<std::size_t>(b) - i;
        }
        pll.process(std::vector<cf32>(iq.begin() + i, iq.begin() + i + k), out);
        all.insert(all.end(), out.begin(), out.end());
        i += k;
    }

    std::cout.precision(9);
    for (std::size_t i = 0; i < all.size(); i++)
    {
        const auto &tr = pll.trace[i];
        std::cout << all[i].real() << ',' << all[i].imag() << ',' << tr.phase << ',' << tr.integral << ',' << tr.error << '\n';
    }
}