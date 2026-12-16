// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
#include <fstream>
#include <iostream>
#include "native_flow.hpp"

int main(int argc, char **argv)
{
    if (argc != 3) return 2;
    try {
        const int ceiling = std::stoi(argv[1]);
        if (ceiling < 1 || ceiling > 3) return 2;
        std::ofstream out(argv[2]);
        if (!out) throw std::runtime_error("cannot open native fixture capture");
        out << "{\"schema\":\"hfinterop.signum-round-demand/1\",\"rows\":[";
        bool first = true;
        for (int mode = 1; mode <= ceiling; ++mode)
        for (int speed = 1; speed <= (mode == 1 ? 2 : mode == 2 ? 4 : 6); ++speed)
        for (int lng = 0; lng <= (mode != 1); ++lng)
        for (int turn = 0; turn <= (mode == 3 ? 2 : 1); ++turn)
        for (int pattern = 0; pattern < 3; ++pattern)
        for (int available : {16384, 65536}) {
            fmodem::P2Config cfg;
            cfg.mycall = "N0CALL";
            cfg.compress = false;
            cfg.allow_p3 = ceiling == 3;
            cfg.p1_only = ceiling == 1;
            cfg.amplitude = 4400.0f;
            cfg.p3_greeting = "\rSignum: P1/P2/P3/GQTor station\r";
            fmodem::P2Station station(cfg);
            // Component fixtures reach every reader without changing live session negotiation.
            if (mode == 1) {
                station.p1_new(0);
                station.state_ = fmodem::P2Station::ST_P1;
                station.p1_->fast_ = speed == 2;
            } else {
                station.state_ = fmodem::P2Station::ST_ISS;
                station.p3_ = mode == 3;
                station.level_ = speed;
                station.long_ = lng;
                station.p3_level_ = speed;
                station.p3_long_ = lng;
                station.greet_long_ = lng;
            }
            std::string payload;
            for (int i = 0; i < available; ++i)
                payload += char(pattern == 0 ? i % 256 : pattern == 1 ? (i % 2 ? 0x1e : 0x1d) : 'X');
            signum_bench::Flow flow;
            flow.observe(station);
            const auto encoder = station.rle_tx_;
            station.send_text(payload);
            flow.accept(station, payload, encoder);
            if (mode == 1) {
                if (turn) station.p1_->send_bk(10000);
                else station.p1_->build_packet(true);
            } else if (turn == 2) {
                station.my_bk(true);
                station.send_greeting(10000);
            } else if (turn) station.send_bk(10000);
            else station.build_packet(true);
            flow.observe(station);
            if (!first) out << ',';
            first = false;
            out << "{\"mode\":" << mode << ",\"speed\":" << speed
                << ",\"long\":" << lng << ",\"turn\":" << turn
                << ",\"pattern\":" << pattern << ",\"available\":" << available
                << ",\"flow\":" << flow.json(station) << '}';
        }
        out << "]}\n";
        if (!out) throw std::runtime_error("native fixture capture write failed");
    } catch (const std::exception &e) {
        std::cerr << "signum fixtures: " << e.what() << '\n';
        return 1;
    }
    return 0;
}
