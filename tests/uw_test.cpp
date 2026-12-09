// UwBlockSync test harness: reads complex<float> IQ from stdin, feeds it in random chunks
// and prints the SEARCH rho trace as "index,rho" plus events as "# lock/track/lost ...".
// Lines marked // TEST are test hooks only, not part of the algorithm.
#include <algorithm>
#include <array>
#include <bit>
#include <cmath>
#include <complex>
#include <cstdint>
#include <iostream>
#include <limits>
#include <random>
#include <span>
#include <type_traits>
#include <utility>
#include <vector>

using cf32 = std::complex<float>;
using std::size_t;
using std::uint64_t;

std::vector<cf32> zadoff_chu_unique_word(std::size_t length, int q)
{
    std::vector<cf32> uw(length);
    for (std::size_t n = 0; n < length; n++)
    {
        uw[n] = std::polar(1.0f, static_cast<float>(-M_PI * q * double(n * n) / double(length)));
    }
    return uw;
}

template <typename T, std::size_t N>
    requires std::is_trivially_copyable_v<T>
class RingBuffer
{
    static_assert(std::has_single_bit(N));
    public:
        constexpr void push(const T& x) noexcept
        {
            uint64_t write_index = (_w & _mask); // Modulo but in binary see below
            _buf[write_index] = x;
            _buf[write_index + N] = x;
            _w += 1;
        }

        [[nodiscard]] constexpr bool available(uint64_t n, std::size_t len) const noexcept
        {
            if (n + len > _w || n + N < _w)
            {
                return false;
            }

            return true;
        }

        [[nodiscard]] constexpr std::span<const T> window(uint64_t n, std::size_t len) const noexcept
        {
            uint64_t offset = n & _mask;
            return std::span<const T>(_buf).subspan(offset, len);
        }

        [[nodiscard]] constexpr uint64_t written() const noexcept
        {
            return _w;
        }
    private:
        static constexpr uint64_t _mask = N - 1; // (n & _mask) is equal to n % N but only when power of 2
        std::array<T, 2 * N> _buf{};
        uint64_t _w = 0; // Global index
};


class UwBlockSync
{
    public:
        enum class State
        {
            SEARCH = 0,
            TRACK = 1
        };

        // TEST: event log. kind: 'L' lock (p, Lambda), 'T' track (p, rho, delta, hit), 'X' lost (written)
        struct Event { char kind; uint64_t p; double value; int delta; bool hit; };  // TEST
        std::vector<Event> events;                                                   // TEST
        std::vector<std::pair<uint64_t, double>> rho_trace;                          // TEST

        void process(const std::vector<cf32> &input)
        {
            constexpr auto argmax = [](const auto& range) {
                auto it = std::ranges::max_element(range);
                return std::pair{std::ranges::distance(std::ranges::begin(range), it), *it};
                    };
                std::array<float, 128> lambda;
            for (std::size_t n = 0; n < input.size(); n++)
            {
                _working_buffer.push(input[n]);
                if (_working_buffer.available(_search_start_index, _need) && _state == State::SEARCH)
                {
                    lambda.fill(0.0f);
                    for (std::size_t i = 0; i < 128; i++)
                    {
                        for (std::size_t j = 0; j < _k; j++)
                        {
                            auto data = _working_buffer.window(_search_start_index + i + _block_length * j, _uw_length);
                            double r = p(data);
                            rho_trace.emplace_back(_search_start_index + i + _block_length * j, r);  // TEST
                            lambda[i] += r;
                        }
                    }
                    auto [m, value] = argmax(lambda);

                    if (value > _k * _threshold) // becausee tresholds adds up
                    {
                        _p = _search_start_index + m + (_k-1) * 128; // k-1 because it's the last seen block
                        _state = State::TRACK;
                        events.push_back({'L', _p, value, 0, true});  // TEST
                    }
                    else
                    {
                        _search_start_index += _k * 128; // Move to new data
                    }
                }
                else if (_state == State::TRACK)
                {
                    uint64_t p_k = _p + _block_length;

                    if (_working_buffer.available(p_k - 1, _uw_length + 2))
                    {
                        auto data = _working_buffer.window(p_k - 1, _uw_length + 2);

                        int best_delta = 0;
                        double best_rho = -std::numeric_limits<double>::infinity();

                        for (int delta : {-1, 0, 1})
                        {
                            auto current_data = data.subspan(delta + 1, _uw_length);

                            double current_rho = p(current_data);

                            if (current_rho > best_rho)
                            {
                                best_rho = current_rho;
                                best_delta = delta;
                            }
                        }
                        if (best_delta != 0 && best_rho > _threshold)
                        {
                            p_k += best_delta; // Gardner symbol slip
                        }

                        if (best_rho < _threshold)
                        {
                            _error_count += 1;
                        }
                        else
                        {
                            _error_count = 0;
                        }
                        events.push_back({'T', p_k, best_rho, best_delta, best_rho >= _threshold});  // TEST

                        if (_error_count > _error_T)
                        {
                            _error_count = 0;
                            _state = State::SEARCH;
                            _search_start_index = _working_buffer.written();
                            events.push_back({'X', _search_start_index, 0.0, 0, false});  // TEST
                        }
                        else
                        {
                            _p = p_k;
                        }
                    }
                }

            }
        }
    private:

        double E(std::span<const cf32> input)
        {
            double energy = 0;

            for (size_t n = 0; n < _uw_length; n++)
            {
                energy += std::norm(input[n]);
            }

            return energy;
        }

        cf32 correlation(std::span<const cf32> input)
        {
            cf32 c = 0;

            for (size_t n = 0; n < _uw_length; n++)
            {
                c += input[n] * std::conj(_uw[n]);
            }

            return c;
        }

        double p(std::span<const cf32> input)
        {
            double e = E(input);
            cf32 c = correlation(input);
            return e > 1e-12 ? std::norm(c) / (_uw_length * e) : 0.0f;
        }

        RingBuffer<cf32, 1024> _working_buffer;
        static constexpr std::size_t _block_length = 128;
        static constexpr std::size_t _uw_length = 16;
        static constexpr std::size_t _data_length = _block_length - _uw_length;
        static constexpr std::size_t _k = 4;
        static constexpr std::uint64_t _need = 127 + ((_k-1) * _block_length) + _uw_length;
        static constexpr double _threshold = 0.35;
        static constexpr std::size_t _uw_search_block_length = _k * _block_length;
        static constexpr uint64_t _error_T = 4;
        uint64_t _search_start_index = 0;
        uint64_t _p = 0;
        uint64_t _error_count = 0;
        std::vector<cf32> _uw = zadoff_chu_unique_word(_uw_length, 1);
        State _state = State::SEARCH;
};

int main()
{
    std::vector<cf32> iq;
    cf32 x;
    while (std::cin.read(reinterpret_cast<char*>(&x), sizeof x))
    {
        iq.push_back(x);
    }

    // Random data chunks
    UwBlockSync sync;
    std::mt19937 rng(1);
    std::uniform_int_distribution<std::size_t> chunk(1, 3000);
    for (std::size_t i = 0; i < iq.size();)
    {
        std::size_t k = std::min(chunk(rng), iq.size() - i);
        sync.process(std::vector<cf32>(iq.begin() + i, iq.begin() + i + k));
        i += k;
    }

    for (auto [idx, rho] : sync.rho_trace)
    {
        std::cout << idx << ',' << rho << '\n';
    }
    for (const auto& e : sync.events)
    {
        switch (e.kind)
        {
            case 'L': std::cout << "# lock "  << e.p << ' ' << e.value << '\n'; break;
            case 'T': std::cout << "# track " << e.p << ' ' << e.value << ' ' << e.delta << ' ' << e.hit << '\n'; break;
            case 'X': std::cout << "# lost "  << e.p << '\n'; break;
        }
    }
}