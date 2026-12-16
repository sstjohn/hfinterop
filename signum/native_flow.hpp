// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
#pragma once
#include "signum/p2_station.hpp"
#include "flow.hpp"

namespace signum_bench {

class Flow {
    Queue queue;
    fmodem::text::RleCompressor previous;

    static bool p1(const fmodem::P2Station &s) { return s.state_ == fmodem::P2Station::ST_P1; }
    static const std::string &wire(const fmodem::P2Station &s) { return p1(s) ? s.p1_->txq_ : s.txq_; }
    static size_t held(const fmodem::P2Station &s) { return p1(s) ? 0 : s.rle_tx_.count; }

public:
    void accept(const fmodem::P2Station &s, const std::string &payload,
                fmodem::text::RleCompressor encoder)
    {
        const auto encoded = p1(s) ? fmodem::P1Station::escape(payload) : encoder.feed(payload);
        queue.accept(encoded, p1(s), payload.size(), held(s));
        previous = s.rle_tx_;
        observe(s);
    }

    void observe(const fmodem::P2Station &s)
    {
        if (s.gqtor_active_) throw std::runtime_error("unexpected native protocol outside PACTOR setting");
        auto old = previous;
        const auto flushed = previous.count && !held(s) && !wire(s).empty() ? old.flush() : std::string();
        queue.sync(wire(s), flushed, held(s), p1(s));
        previous = s.rle_tx_;
        size_t framed = s.tx_unacked();
        if (!p1(s) && s.greet_q_) {
            const size_t sent = s.p3_greet_off_ + s.greet_used_;
            framed = std::max(framed, std::min(s.greet_q_, sent > s.cfg_.p3_greeting.size() ? sent - s.cfg_.p3_greeting.size() : 0));
        }
        queue.frame(framed);
    }

    std::string json(const fmodem::P2Station &s) const
    {
        const size_t pending = queue.pending(), arq = queue.arq();
        if (pending + arq > 65536) throw std::runtime_error("native original storage exceeds bound");
        size_t storage = queue.storage() + s.txq_.capacity() + s.pending_data_.capacity() + s.bk_tx_.capacity() + s.greet_txt_.capacity();
        // Outstanding render futures reserve their maximum storage without waiting on compute.
        constexpr size_t render_bound = 1048576;
        for (const auto &b : s.tx_) {
            const size_t bytes = b.audio.capacity() * sizeof(float) + b.sy.capacity() * sizeof(float);
            if (bytes > render_bound) throw std::runtime_error("native render exceeds reserved storage");
            storage += bytes + (b.fut.valid() || b.prog ? render_bound : 0);
        }
        storage += s.premod_.size() * render_bound;
        if (s.p1_) {
            storage += s.p1_->txq_.capacity() + sizeof(s.p1_->pending_data_);
            for (const auto &b : s.p1_->bursts_) {
                storage += b.segs.capacity() * sizeof(fmodem::P1Station::Seg);
                for (const auto &segment : b.segs) storage += segment.bits.capacity();
            }
        }
        if (storage > 67108864) throw std::runtime_error("native encoded storage exceeds bound");
        return "{\"host_pending\":" + std::to_string(pending) +
               ",\"native_arq\":" + std::to_string(arq) +
               ",\"native_free\":" + std::to_string(65536 - pending - arq) +
               ",\"admitted\":" + std::to_string(queue.accepted()) +
               ",\"encoded_storage\":" + std::to_string(storage) + "}";
    }
};

}
