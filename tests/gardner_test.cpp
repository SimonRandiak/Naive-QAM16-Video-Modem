// GardnerTED test harness: reads complex<float> MF output (sps samples/symbol) from stdin,
// feeds it in random chunks and prints one line per output symbol: "t_abs,re,im,e,v,integral".
// Usage: ./gardner_test <sps> <BnTs> <max_chunk>
// Lines marked // TEST are test hooks only, not part of the algorithm.
#include <algorithm>
#include <cmath>
#include <complex>
#include <cstdlib>
#include <iostream>
#include <random>
#include <vector>

using cf32 = std::complex<float>;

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

    inline cf32 lerp(const cf32 &a, const cf32 &b, float t)
    {
        return { a.real() + t * (b.real() - a.real()), a.imag() + t * (b.imag() - a.imag()) };
    }
}
using Modem::PLLCoefficients;

class GardnerTED
{
public:
    // TEST: one record per output symbol: absolute position in the input stream, TED error, v
    struct Trace { double t_abs; float e; float v; float integral; };  // TEST
    std::vector<Trace> trace;                         // TEST

    GardnerTED(float BnTs, float sps, float kD = 1.0f) : _sps(sps)
    {
        _coeffs.K_D = kD;
        _coeffs.calculate(BnTs);
        _t = sps;
        _t_prev = 0.0f;
    }

    void process(const std::vector<cf32> &input, std::vector<cf32> &output)
    {
        _working_buffer.insert(_working_buffer.end(), input.begin(), input.end());
        output.clear();
        while (_t + 1.0f < static_cast<float>(_working_buffer.size()))
        {
            const cf32 y = interp(_t);
            output.push_back(y);
            const cf32 mid = interp(0.5f * (_t_prev + _t));
            if (_freeze == true)
            {
                trace.push_back({_t + static_cast<double>(_dropped), 0.0f, _v, _integral});  // TEST
                _prev_symbol = y;
                _t_prev = _t;
                _t += _sps / (1.0f + _v);
                continue;
            }
            float e = (y.real() - _prev_symbol.real()) * mid.real() + (y.imag() - _prev_symbol.imag()) * mid.imag();

            _integral = std::clamp(_integral + _coeffs.K_I * e, -_vmax, _vmax);
            _v = std::clamp(_coeffs.K_P * e + _integral, -_vmax, _vmax);
            trace.push_back({_t + static_cast<double>(_dropped), e, _v, _integral});  // TEST

            _prev_symbol = y;
            _t_prev = _t;
            _t += _sps / (1.0f + _v);
        }

        const size_t drop = static_cast<size_t>(_t_prev);
        _working_buffer.erase(_working_buffer.begin(), _working_buffer.begin() + drop);
        _t -= static_cast<float>(drop);
        _t_prev -= static_cast<float>(drop);
        _dropped += drop;  // TEST
    }

    void setBnTs(float BnTs, float kD = 1.0f)
    {
        _coeffs.K_D = kD;
        _coeffs.calculate(BnTs);
    }

    void freeze() { _freeze = true; }
    void unfreeze() { _freeze = false; }

    void reset()
    {
        _v = 0.0f;
        _integral = 0.0f;
        _prev_symbol = {0.0f, 0.0f};
        _t = _sps;
        _t_prev = 0;
        _working_buffer.clear();
    }

private:
    cf32 interp(double t) const
    {
        const size_t i = static_cast<size_t>(t);
        return Modem::lerp(_working_buffer[i], _working_buffer[i + 1], t - static_cast<double>(i));
    }

    PLLCoefficients _coeffs;
    float _sps;
    double _t, _t_prev;
    float _v = 0.0f, _integral = 0.0f, _vmax = 0.05f;
    cf32 _prev_symbol{0.0f, 0.0f};
    std::vector<cf32> _working_buffer;
    bool _freeze = false;
    std::size_t _dropped = 0;  // TEST: samples erased so far, gives absolute t
};

int main(int argc, char **argv)
{
    const float sps = argc > 1 ? std::strtof(argv[1], nullptr) : 8.0f;
    const float bnts = argc > 2 ? std::strtof(argv[2], nullptr) : 0.01f;
    const std::size_t max_chunk = argc > 3 ? std::strtoul(argv[3], nullptr, 10) : 3000;

    std::vector<cf32> iq;
    cf32 x;
    while (std::cin.read(reinterpret_cast<char *>(&x), sizeof x))
    {
        iq.push_back(x);
    }

    // Random data chunks, like ZMQ messages of arbitrary size
    GardnerTED ted(bnts, sps);
    std::vector<cf32> out, all;
    std::mt19937 rng(1);
    std::uniform_int_distribution<std::size_t> chunk(1, max_chunk);
    for (std::size_t i = 0; i < iq.size();)
    {
        const std::size_t k = std::min(chunk(rng), iq.size() - i);
        ted.process(std::vector<cf32>(iq.begin() + i, iq.begin() + i + k), out);
        all.insert(all.end(), out.begin(), out.end());
        i += k;
    }

    std::cout.precision(10);
    for (std::size_t i = 0; i < all.size(); i++)
    {
        const auto &tr = ted.trace[i];
        std::cout << tr.t_abs << ',' << all[i].real() << ',' << all[i].imag() << ',' << tr.e << ',' << tr.v << ',' << tr.integral << '\n';
    }
}