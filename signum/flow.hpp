// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
#pragma once
#include <algorithm>
#include <cstdint>
#include <deque>
#include <stdexcept>
#include <string>

namespace signum_bench {

struct Token {
    std::string wire;
    size_t originals;
    bool framed = false;
};

class Queue {
    std::deque<Token> tokens;
    std::string wire;
    size_t held = 0;
    size_t admitted = 0;

public:
    static std::deque<Token> encoded(const std::string &text, bool p1)
    {
        std::deque<Token> result;
        for (size_t i = 0; i < text.size();) {
            size_t width = 1, originals = 1;
            const auto c = uint8_t(text[i]);
            if (!p1 && c == 0x1d) {
                width = 3;
                if (i + width > text.size()) throw std::runtime_error("incomplete native run token");
                const auto n = uint8_t(text[i + 2]);
                originals = n >= 0x61 ? n - 0x60 : n;
            } else if (c == 0x1c) {
                width = 2;
                if (i + width > text.size() || uint8_t(text[i + 1]) < 0x61)
                    throw std::runtime_error("unexpected native host escape");
            }
            result.push_back({text.substr(i, width), originals});
            i += width;
        }
        return result;
    }

    void append(const std::string &text, bool p1)
    {
        for (auto &token : encoded(text, p1)) tokens.push_back(std::move(token));
        wire += text;
    }

    void accept(const std::string &text, bool p1, size_t count, size_t new_held)
    {
        size_t generated = 0;
        for (const auto &token : encoded(text, p1)) generated += token.originals;
        if (generated + new_held != count + held)
            throw std::runtime_error("native encoding differs from original-byte admission");
        append(text, p1);
        held = new_held;
        admitted += count;
    }

    void consume(size_t n)
    {
        if (n > wire.size()) throw std::runtime_error("native retirement exceeds observed queue");
        wire.erase(0, n);
        while (n) {
            auto &token = tokens.front();
            const size_t take = std::min(n, token.wire.size());
            token.wire.erase(0, take);
            n -= take;
            if (token.wire.empty()) tokens.pop_front();
            else token.framed = true;
        }
    }

    void sync(const std::string &actual, const std::string &flush, size_t new_held, bool p1)
    {
        // A native flush moves already admitted originals out of its held run.
        if (!flush.empty()) {
            size_t generated = 0;
            const bool literal_runs = !p1 && held >= 4 && flush == std::string(held, char(0x1d));
            if (literal_runs) generated = held;
            else for (const auto &token : encoded(flush, p1)) generated += token.originals;
            if (generated != held || new_held)
                throw std::runtime_error("native held-run accounting differs");
            if (literal_runs) {
                // Provenance follows native literal output even when that output is not a valid run token.
                for (char c : flush) tokens.push_back({std::string(1, c), 1});
                wire += flush;
            } else append(flush, p1);
            held = 0;
        }
        if (actual != wire) {
            if (actual.size() <= wire.size() &&
                wire.compare(wire.size() - actual.size(), actual.size(), actual) == 0) {
                consume(wire.size() - actual.size());
            } else if (actual.size() > wire.size()) {
                const size_t added = actual.size() - wire.size();
                size_t at = 0;
                auto it = tokens.begin();
                for (;;) {
                    if (actual.compare(0, at, wire, 0, at) == 0 &&
                        actual.compare(at + added, wire.size() - at, wire, at) == 0) break;
                    if (it == tokens.end()) throw std::runtime_error("unrecognized native queue insertion");
                    at += it->wire.size();
                    ++it;
                }
                // Native identification and system text consume storage, never host credit.
                tokens.insert(it, Token{actual.substr(at, added), 0});
                wire = actual;
            } else {
                throw std::runtime_error("unrecognized native queue retirement");
            }
        }
        if (held != new_held) {
            if (!actual.empty() || new_held)
                throw std::runtime_error("unobserved native held-run change");
            held = 0;
        }
    }

    void frame(size_t n)
    {
        if (n > wire.size()) throw std::runtime_error("native frame exceeds observed queue");
        for (auto &token : tokens) {
            if (!n) break;
            token.framed = true;
            n -= std::min(n, token.wire.size());
        }
    }

    size_t pending() const
    {
        size_t count = held;
        for (const auto &token : tokens) if (!token.framed) count += token.originals;
        return count;
    }
    size_t arq() const
    {
        size_t count = 0;
        for (const auto &token : tokens) if (token.framed) count += token.originals;
        return count;
    }
    size_t framed() const
    {
        size_t n = 0;
        for (const auto &token : tokens) if (token.framed) n += token.wire.size();
        return n;
    }
    size_t accepted() const { return admitted; }
    size_t storage() const { return wire.capacity() + tokens.size() * sizeof(Token) + wire.size(); }
    const std::string &bytes() const { return wire; }

    size_t take()
    {
        if (held) throw std::runtime_error("native held run packed");
        const size_t count = pending() + arq();
        tokens.clear();
        wire.clear();
        return count;
    }
};

// GQTor packs its whole plain queue into deflate records, so originals are
// released only when every record byte they became is acknowledged.
class Records {
    struct Record { uint64_t begin, end; size_t originals; };
    std::deque<Record> records;
    uint64_t plain = 0, wire = 0, acked = 0, framed = 0;

    size_t count(bool sent) const
    {
        size_t n = 0;
        for (const auto &r : records) if ((r.begin < framed) == sent) n += r.originals;
        return n;
    }

public:
    // Native stream counters restart with each link; what remains left with it.
    void restart(uint64_t plain_in, uint64_t wire_out)
    {
        if (plain_in < plain || wire_out < wire) {
            records.clear();
            plain = wire = acked = framed = 0;
        }
    }
    uint64_t packed(uint64_t plain_in) const { return plain_in - plain; }
    void pack(uint64_t plain_in, uint64_t wire_out, size_t originals)
    {
        if (wire_out <= wire) throw std::runtime_error("GQTor packing produced no record");
        records.push_back({wire, wire_out, originals});
        plain = plain_in;
        wire = wire_out;
    }
    void retire(uint64_t wire_out, size_t unacked, size_t sent)
    {
        if (wire_out != wire) throw std::runtime_error("unobserved GQTor packing");
        if (unacked > wire || wire - unacked < acked || wire - unacked + sent > wire)
            throw std::runtime_error("unrecognized GQTor acknowledgement");
        acked = wire - unacked;
        framed = acked + sent;
        while (!records.empty() && records.front().end <= acked) records.pop_front();
    }
    size_t pending() const { return count(false); }
    size_t arq() const { return count(true); }
    size_t storage() const { return records.size() * sizeof(Record); }
};

}
