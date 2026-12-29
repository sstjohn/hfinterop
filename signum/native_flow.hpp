// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
#pragma once
#include "signum/p2_station.hpp"
#include "flow.hpp"

namespace signum_bench {

class Flow {
    Queue queue, gqtor;
    Records records;
    fmodem::text::RleCompressor previous;
    size_t admitted = 0;
    bool engaged = false;

    static bool p1(const fmodem::P2Station &s) { return s.state_ == fmodem::P2Station::ST_P1; }
    static const std::string &wire(const fmodem::P2Station &s) { return p1(s) ? s.p1_->txq_ : s.txq_; }
    static size_t held(const fmodem::P2Station &s) { return p1(s) ? 0 : s.rle_tx_.count; }
    static size_t sent(const fmodem::P2Station &s)
    {
        if (s.gqtor_active_) return 0;
        size_t framed = s.tx_unacked();
        if (!p1(s) && s.greet_q_) {
            const size_t done = s.p3_greet_off_ + s.greet_used_;
            framed = std::max(framed, std::min(s.greet_q_, done > s.cfg_.p3_greeting.size() ? done - s.cfg_.p3_greeting.size() : 0));
        }
        return framed;
    }

    // The upgrade moves P3's queue past the acknowledged packet, then its held run, to the front of GQTor's,
    // and GQTor may pack it into a record before the next observation.
    void engage(const fmodem::P2Station &s)
    {
        if (!gqtor.bytes().empty()) throw std::runtime_error("GQTor queue observed before the upgrade");
        auto old = previous;
        const std::string flushed = previous.count ? old.flush() : std::string();
        queue.sync(queue.bytes() + flushed, flushed, 0, false);
        previous = s.rle_tx_;
        const std::string &moved = queue.bytes();
        const size_t carried = s.gqtor_plain_.size() + s.gqtor_stx_.plain_in();
        if (carried > moved.size() || moved.size() - carried > queue.framed() ||
            (!s.gqtor_stx_.plain_in() && moved.compare(moved.size() - carried, carried, s.gqtor_plain_)))
            throw std::runtime_error("P3 queue did not carry over to GQTor");
        queue.consume(moved.size() - carried);
        std::swap(queue, gqtor);
    }

    void observe_gqtor(const fmodem::P2Station &s)
    {
        const auto &stream = s.gqtor_stx_;
        records.restart(stream.plain_in(), stream.wire_out());
        if (const uint64_t n = records.packed(stream.plain_in())) {
            if (n < gqtor.bytes().size()) throw std::runtime_error("GQTor packed part of its queue");
            records.pack(stream.plain_in(), stream.wire_out(), gqtor.take());
        }
        gqtor.sync(s.gqtor_plain_, "", 0, false);
        records.retire(stream.wire_out(), s.gqtor_tx_pending_.size(), s.gqtor_framed());
    }

public:
    void accept(const fmodem::P2Station &s, const std::string &payload,
                fmodem::text::RleCompressor encoder)
    {
        if (s.gqtor_active_) {
            auto encoded = encoder.feed(payload);
            encoded += encoder.flush();
            gqtor.accept(encoded, false, payload.size(), 0);
        } else {
            const auto encoded = p1(s) ? fmodem::P1Station::escape(payload) : encoder.feed(payload);
            queue.accept(encoded, p1(s), payload.size(), held(s));
        }
        admitted += payload.size();
        previous = s.rle_tx_;
        observe(s);
    }

    void observe(const fmodem::P2Station &s)
    {
        // Signum moves P3's queue before its first GQTor burst, which can still decline to engage.
        if (!s.gqtor_active_ && !s.gqtor_plain_.empty()) throw std::runtime_error("GQTor carry-over without engagement");
        if (s.gqtor_active_ && !engaged) engage(s);
        engaged = s.gqtor_active_;
        auto old = previous;
        const auto flushed = previous.count && !held(s) && !wire(s).empty() ? old.flush() : std::string();
        queue.sync(wire(s), flushed, held(s), p1(s));
        previous = s.rle_tx_;
        queue.frame(sent(s));
        observe_gqtor(s);
    }

    std::string json(const fmodem::P2Station &s) const
    {
        const size_t pending = queue.pending() + gqtor.pending() + records.pending();
        const size_t arq = queue.arq() + gqtor.arq() + records.arq();
        if (pending + arq > 65536) throw std::runtime_error("native original storage exceeds bound");
        size_t storage = queue.storage() + s.txq_.capacity() + s.pending_data_.capacity() + s.bk_tx_.capacity() + s.greet_txt_.capacity();
        storage += gqtor.storage() + records.storage() + s.gqtor_plain_.capacity() + s.gqtor_tx_pending_.capacity();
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
               ",\"admitted\":" + std::to_string(admitted) +
               ",\"encoded_storage\":" + std::to_string(storage) + "}";
    }
};

}
