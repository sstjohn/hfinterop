// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
#pragma once
#include "arq/engine.hpp"
#include "host/host.hpp"
#include "util/pool.hpp"
#include <cstdlib>
#include <algorithm>
#include <cmath>
#include <fstream>
#include <stdexcept>
using namespace data2g;
using namespace data2g::arq;

inline EngineConfig configuration(const std::string& call) {
    setenv("DATA2G_THREADS","1",1);pool::set_threads(1);
    EngineConfig c;
    c.ptt_delay_s=0;
    c.dd_budget_s=std::nullopt;
    c.worker=false;
    c.tx_prebuffer_s=0;
    c.seed=call=="N0CALL" ? 1 : 2;
    return c;
}
inline std::string hex(ByteView x) {
    constexpr char digits[]="0123456789abcdef";
    std::string out;
    for(auto v:x){out+=digits[v>>4];out+=digits[v&15];}
    return out;
}
inline Bytes unhex(const std::string& x) {
    if(x.size()%2)throw std::runtime_error("odd hex input");
    Bytes out;
    for(std::size_t i=0;i<x.size();i+=2)out.push_back(static_cast<std::uint8_t>(std::stoul(x.substr(i,2),nullptr,16)));
    return out;
}
inline void save(const std::string& path,std::span<const double> x) {
    std::ofstream f(path,std::ios::binary);
    f.write(reinterpret_cast<const char*>(x.data()),static_cast<std::streamsize>(x.size()*sizeof(double)));
    if(!f)throw std::runtime_error("capture write failed");
}
inline std::string shape(const TxBurst& b) {
    int rv=0;
    const auto& m=mode_at(b.submode);
    const double delta=burst_seconds(m,2,false,b.front)-burst_seconds(m,1,false,b.front);
    if(!(delta>0))throw std::runtime_error("native symbol duration differs");
    const auto rate=static_cast<int>(std::ceil(16.0*std::max(payload_bytes(m),ctl_payload_bytes(m))/std::min(delta,burst_seconds(m,1,false,b.front))));
    for(const auto& s:b.slots)rv=std::max(rv,s.rv);
    return "{\"mode\":"+json_str(b.submode)+",\"slots\":"+std::to_string(b.slots.size())+
        ",\"rv\":"+std::to_string(rv)+",\"nod\":"+(b.nod?"true":"false")+",\"cap\":"+std::to_string(b.cap)+",\"rate_ceiling_bps\":"+std::to_string(std::max(1,rate))+"}";
}
inline void wire(const std::string& path,const TxBurst& b) {
    std::ofstream f(path);
    f<<b.submode<<' '<<b.cap<<' '<<b.slots.size()<<' '<<(b.nod?1:0)<<'\n';
    if(b.nod){f<<b.nod->first;for(auto x:b.nod->second)f<<' '<<x;f<<'\n';}
    for(const auto& s:b.slots)f<<s.mask_id.key<<' '<<s.mask_id.direction<<' '<<s.mask_id.seq<<' '<<s.rv<<' '<<hex(s.payload)<<'\n';
    if(!f)throw std::runtime_error("wire write failed");
}
inline TxBurst load_wire(const std::string& path) {
    std::ifstream f(path);TxBurst b;std::size_t n;bool nod;
    f>>b.submode>>b.cap>>n>>nod;
    if(n>512)throw std::runtime_error("wire slots bound");
    if(nod){int key;std::array<int,4> values;f>>key;for(auto& x:values)f>>x;b.nod=std::pair{key,values};}
    for(std::size_t i=0;i<n;++i){Slot s;std::string h;f>>s.mask_id.key>>s.mask_id.direction>>s.mask_id.seq>>s.rv>>h;s.payload=unhex(h);b.slots.push_back(std::move(s));}
    if(!f)throw std::runtime_error("wire read failed");return b;
}
