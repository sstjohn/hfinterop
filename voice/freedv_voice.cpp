// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
//
// FreeDV 3.0.0's RADE V2 transmit and receive steps, WAV in and WAV out.
//   freedv_voice tx SPEECH.wav MODEM.wav CALLSIGN
//   freedv_voice rx MODEM.wav SPEECH.wav EVENTS.json
// Speech is 16 kHz and the modem audio 8 kHz, both 16-bit mono. The steps,
// the text channel and the end of over are FreeDV's, driven as its TX and RX
// threads drive them, in 20 ms blocks.
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <memory>
#include <string>
#include <vector>

#include "rade_api.h"
#include "rade_speech.h"
#include "rade_text.h"
#include "RADEReceiveStep.h"
#include "RADETransmitStep.h"

namespace {

std::vector<short> read_wav(const char* path, int rate)
{
    FILE* f = std::fopen(path, "rb");
    if (!f) throw std::string("can't open ") + path;
    std::vector<unsigned char> bytes;
    unsigned char buffer[65536];
    for (size_t n; (n = std::fread(buffer, 1, sizeof buffer, f)) > 0;) bytes.insert(bytes.end(), buffer, buffer + n);
    std::fclose(f);
    auto u16 = [&](size_t at) { return bytes[at] | bytes[at + 1] << 8; };
    auto u32 = [&](size_t at) { return uint32_t(u16(at)) | uint32_t(u16(at + 2)) << 16; };
    if (bytes.size() < 12 || std::memcmp(&bytes[0], "RIFF", 4) || std::memcmp(&bytes[8], "WAVE", 4))
        throw std::string(path) + ": not a WAV file";
    bool format = false;
    for (size_t at = 12; at + 8 <= bytes.size();)
    {
        uint32_t size = u32(at + 4);
        if (!std::memcmp(&bytes[at], "fmt ", 4))
        {
            if (u16(at + 8) != 1 || u16(at + 10) != 1 || int(u32(at + 12)) != rate || u16(at + 22) != 16)
                throw std::string(path) + ": want 16-bit PCM mono at " + std::to_string(rate) + " Hz";
            format = true;
        }
        else if (!std::memcmp(&bytes[at], "data", 4) && format)
        {
            size = std::min<size_t>(size, bytes.size() - at - 8);
            std::vector<short> pcm(size / 2);
            for (size_t i = 0; i < pcm.size(); i++) pcm[i] = short(u16(at + 8 + 2 * i));
            return pcm;
        }
        at += 8 + size + (size & 1);
    }
    throw std::string(path) + ": no PCM data";
}

void write_wav(const char* path, const std::vector<short>& pcm, int rate)
{
    FILE* f = std::fopen(path, "wb");
    if (!f) throw std::string("can't write ") + path;
    auto put = [&](uint32_t value, int bytes) { for (int i = 0; i < bytes; i++) std::fputc(value >> 8 * i & 0xff, f); };
    uint32_t data = pcm.size() * 2;
    std::fwrite("RIFF", 1, 4, f); put(36 + data, 4); std::fwrite("WAVEfmt ", 1, 8, f);
    put(16, 4); put(1, 2); put(1, 2); put(rate, 4); put(rate * 2, 4); put(2, 2); put(16, 2);
    std::fwrite("data", 1, 4, f); put(data, 4);
    for (short s : pcm) put(uint16_t(s), 2);
    if (std::fclose(f)) throw std::string("can't write ") + path;
}

std::string quoted(const std::string& text)
{
    std::string out = "\"";
    for (unsigned char c : text)
    {
        if (c == '"' || c == '\\') { out += '\\'; out += char(c); }
        else if (c < 0x20 || c > 0x7e) { char hex[8]; std::snprintf(hex, sizeof hex, "\\u%04x", c); out += hex; }
        else out += char(c);
    }
    return out + "\"";
}

struct Received
{
    long at = 0;
    std::vector<std::pair<double, std::string>> texts;
};

void on_text(rade_text_t, const char* text, int length, void* state)
{
    auto* received = static_cast<Received*>(state);
    received->texts.emplace_back(double(received->at) / RADE_MODEM_SAMPLE_RATE, std::string(text, length));
}

int transmit(const char* in, const char* out, const char* callsign, struct rade* dv, rade_text_t text)
{
    auto speech = read_wav(in, RADE_SPEECH_SAMPLE_RATE);
    rade_speech_enc* enc = rade_speech_enc_open();
    rade_text_generate_tx_string(text, callsign, std::strlen(callsign));
    std::vector<short> modem;
    {
        RADETransmitStep tx(dv, enc, text);
        const int block = RADE_SPEECH_SAMPLE_RATE / 50;
        speech.resize((speech.size() + block - 1) / block * block);
        for (size_t at = 0; at < speech.size(); at += block)
        {
            int n = 0;
            short* got = tx.execute(&speech[at], block, &n);
            modem.insert(modem.end(), got, got + n);
        }
        // Releasing PTT: FreeDV restarts the vocoder, which queues the end of over, then drains it.
        tx.restartVocoder();
        int n = 0;
        short* got = tx.execute(nullptr, 0, &n);
        modem.insert(modem.end(), got, got + n);
    }
    rade_speech_enc_close(enc);
    write_wav(out, modem, RADE_MODEM_SAMPLE_RATE);
    return 0;
}

int receive(const char* in, const char* out, const char* events, struct rade* dv, rade_text_t text)
{
    auto modem = read_wav(in, RADE_MODEM_SAMPLE_RATE);
    rade_speech_dec* dec = rade_speech_dec_open();
    Received received;
    rade_text_set_rx_callback(text, on_text, &received);
    std::vector<short> speech;
    std::vector<std::pair<double, int>> sync;
    std::vector<int> snr;
    {
        RADEReceiveStep rx(dv, dec, text, +[](RADEReceiveStep*) FREEDV_NONBLOCKING {}, +[]() FREEDV_NONBLOCKING { return 0.0f; });
        const int block = RADE_MODEM_SAMPLE_RATE / 50;
        modem.resize((modem.size() + block - 1) / block * block);
        int last = 0;
        for (size_t at = 0; at < modem.size(); at += block)
        {
            received.at = at + block;
            int n = 0;
            short* got = rx.execute(&modem[at], block, &n);
            speech.insert(speech.end(), got, got + n);
            if (rx.getSync() != last)
            {
                last = rx.getSync();
                sync.emplace_back(double(at + block) / RADE_MODEM_SAMPLE_RATE, last);
            }
            if (last) snr.push_back(rx.getSnr());
        }
    }
    rade_speech_dec_close(dec);
    write_wav(out, speech, RADE_SPEECH_SAMPLE_RATE);
    FILE* f = std::fopen(events, "w");
    if (!f) throw std::string("can't write ") + events;
    std::fprintf(f, "{\"sync\": [");
    for (size_t i = 0; i < sync.size(); i++)
        std::fprintf(f, "%s{\"at_s\": %.2f, \"in_sync\": %s}", i ? ", " : "", sync[i].first, sync[i].second ? "true" : "false");
    std::fprintf(f, "], \"text\": [");
    for (size_t i = 0; i < received.texts.size(); i++)
        std::fprintf(f, "%s{\"at_s\": %.2f, \"text\": %s}", i ? ", " : "", received.texts[i].first, quoted(received.texts[i].second).c_str());
    double mean = 0;
    for (int s : snr) mean += s;
    std::fprintf(f, "], \"snr_db_mean_in_sync\": ");
    if (snr.empty()) std::fprintf(f, "null}\n"); else std::fprintf(f, "%.1f}\n", mean / snr.size());
    if (std::fclose(f)) throw std::string("can't write ") + events;
    return 0;
}

} // namespace

int main(int argc, char** argv)
{
    std::string mode = argc > 1 ? argv[1] : "";
    if (argc != 5 || (mode != "tx" && mode != "rx"))
    {
        std::fprintf(stderr, "usage: freedv_voice tx SPEECH.wav MODEM.wav CALLSIGN\n"
                             "       freedv_voice rx MODEM.wav SPEECH.wav EVENTS.json\n");
        return 2;
    }
    rade_initialize();
    char model[1] = {0};
    struct rade* dv = rade_open(model, RADE_USE_C_ENCODER | RADE_USE_C_DECODER | RADE_MODE_V2 | RADE_VERBOSE_0);
    rade_text_t text = rade_text_create();
    int status = 2;
    try
    {
        status = mode == "tx" ? transmit(argv[2], argv[3], argv[4], dv, text) : receive(argv[2], argv[3], argv[4], dv, text);
    }
    catch (const std::string& error)
    {
        std::fprintf(stderr, "freedv_voice: %s\n", error.c_str());
    }
    rade_text_destroy(text);
    rade_close(dv);
    rade_finalize();
    return status;
}
