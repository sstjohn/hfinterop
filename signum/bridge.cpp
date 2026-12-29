// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <iostream>
#include <stdexcept>
#include <string>
#include <unistd.h>
#include "core_impl.hpp"
#include "native_flow.hpp"

static std::string hex(const std::string &s)
{
    static const char *digits = "0123456789abcdef";
    std::string out;
    for (unsigned char c : s) { out += digits[c >> 4]; out += digits[c & 15]; }
    return out;
}

static std::string unhex(const std::string &s)
{
    if (s.size() % 2) throw std::runtime_error("odd host frame");
    std::string out;
    for (size_t i = 0; i < s.size(); i += 2) {
        const std::string b = s.substr(i, 2);
        size_t used = 0;
        unsigned long n = std::stoul(b, &used, 16);
        if (used != 2) throw std::runtime_error("bad host frame");
        out += char(n);
    }
    return out;
}

static void reply(FILE *out, const std::string &s)
{
    const uint32_t n = uint32_t(s.size());
    const unsigned char header[4] = {uint8_t(n), uint8_t(n >> 8), uint8_t(n >> 16), uint8_t(n >> 24)};
    if (std::fwrite(header, 1, 4, out) != 4 || std::fwrite(s.data(), 1, n, out) != n || std::fflush(out))
        throw std::runtime_error("response pipe closed");
}

int main(int argc, char **argv)
{
    if (argc != 3) return 2;
    // Native diagnostics must never become framed transport bytes.
    FILE *out = fdopen(dup(STDOUT_FILENO), "wb");
    if (!out || dup2(STDERR_FILENO, STDOUT_FILENO) < 0) return 2;
    try {
        const int level = std::stoi(argv[2]);
        if (level < 1 || level > 4) return 2;
        fmodem::P2Config cfg;
        cfg.mycall = argv[1];
        cfg.amplitude = 4400.0f;
        cfg.inline_status = false;
        cfg.allow_p3 = level >= 3;
        cfg.p1_only = level == 1;
        cfg.p3_greeting = "\rSignum: P1/P2/P3/GQTor station\r";
        signum::HostParams par;
        signum::CoreImpl core(cfg, par, "2.1.0");
        core.st().set_debug(true);
        signum_bench::Flow flow;
        bool flow_enabled = false;
        uint64_t n = 0, serviced = 0;
        int16_t rx[24]{}, tx[24]{};
        core.log_out = [&](const std::string &s) {
            std::fprintf(stderr, "[native sample=%llu] %s", (unsigned long long)n, s.c_str());
        };
        // Level 4 also records the front panel's GQTor lamp, which lags the station by up to 480 samples.
        std::string lamp = "{}";
        if (level == 4) core.on_panel([&](const std::string &panel) {
            const size_t mode = panel.find("\"mode\":{");
            const size_t at = mode == std::string::npos ? mode : panel.find("\"gqtor\":", mode);
            if (at == std::string::npos) throw std::runtime_error("panel line without the GQTor lamp");
            lamp = "{\"gqtor\":" + std::to_string(std::stoi(panel.substr(at + 8))) + "}";
        });
        for (std::string line; std::getline(std::cin, line);) {
            if (line.rfind("T ", 0) == 0) {
                if (n && n % 24 == 0 && serviced != n) throw std::runtime_error("service boundary omitted");
                const long value = std::stol(line.substr(2));
                if (value < -32768 || value > 32767) throw std::runtime_error("RX outside int16");
                const size_t i = n % 24;
                rx[i] = int16_t(value);
                tx[i] = core.tick(rx[i]);
                ++n;
                if (flow_enabled) flow.observe(core.st());
                reply(out, "{\"tx\":" + std::to_string(tx[i]) + "}");
            } else if (line == "S") {
                if (!n || n % 24 || serviced == n) throw std::runtime_error("invalid service boundary");
                core.service(n, rx, tx, 24);
                serviced = n;
                if (flow_enabled) flow.observe(core.st());
                const auto state = core.link_state();
                const auto &station = core.st();
                // The panel refreshes every 480 native samples; a lamp from a finished link must not reach the next.
                if (state.state != signum::Core::LinkState::CONNECTED) lamp = "{}";
                std::string s = "{\"state\":" + std::to_string(int(state.state));
                s += ",\"caller\":" + std::string(state.caller ? "true" : "false");
                s += ",\"level\":" + std::to_string(state.plevel);
                s += ",\"speed\":" + std::to_string(station.speed_level());
                s += ",\"rx_speed\":" + std::to_string(station.rx_speed_level());
                s += ",\"sending\":" + std::string(station.sending() ? "true" : "false");
                s += ",\"pending\":" + std::to_string(state.tx_pending);
                s += ",\"remote\":" + jsonm::quote(state.remote);
                s += ",\"link\":" + core.link_json();
                if (level == 4) s += ",\"gqtor\":" + std::string(station.gqtor_active() ? "true" : "false") + ",\"lamp\":" + lamp;
                s += "}";
                reply(out, s);
            } else if (line.rfind("H ", 0) == 0) {
                const std::string data = unhex(line.substr(2));
                const auto encoder = core.st().rle_tx_;
                const size_t accepted = core.st().panel_stats().tx_text;
                core.input(0, reinterpret_cast<const uint8_t *>(data.data()), data.size());
                if (flow_enabled) {
                    std::string body;
                    for (size_t i = 2; i < data.size(); ++i) {
                        body += data[i];
                        if (uint8_t(data[i]) == 0xaa) ++i;
                    }
                    if (body.size() >= 5 && data.substr(0, 2) == "\xaa\xaa" && !(uint8_t(body[1]) & 1)) {
                        const size_t count = core.st().panel_stats().tx_text - accepted;
                        if (body.size() != count + 5 || (uint8_t(body[1]) & 1))
                            throw std::runtime_error("native admission differs from JHOST4 data");
                        flow.accept(core.st(), body.substr(3, count), encoder);
                    } else flow.observe(core.st());
                }
                reply(out, "{\"host\":\"" + hex(core.take_output(0)) + "\"}");
            } else if (line == "F") {
                flow_enabled = true;
                flow.observe(core.st());
                reply(out, flow.json(core.st()));
            } else if (line == "Q") {
                reply(out, core.settings_json());
            } else throw std::runtime_error("unknown seam request");
        }
    } catch (const std::exception &e) {
        std::fprintf(stderr, "signum seam: %s\n", e.what());
        return 1;
    }
    std::fclose(out);
    return 0;
}
