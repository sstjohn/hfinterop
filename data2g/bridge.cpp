// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
#include "native.hpp"
#include <cstring>

struct Owner {
    Engine engine;
    host::Host host;
    std::uint64_t admitted=0;
    std::string rows="[";
    std::vector<double> burst;
    explicit Owner(const std::string& call,int cap):engine(call,configuration(call)),host(engine,0) {
        host.cap=cap;
        host.command("LISTEN ON");
        engine.set_on_send([this](const TxBurstPtr& b){note("\"event\":\"NATIVE-TX-SHAPE\",\"shape\":"+shape(*b));});
        set_log_sink({[](const char*,int level){return level>=20;},[this](const char*,int,const std::string& s){
            note("\"event\":\"NATIVE-JOURNAL\",\"note\":"+json_str(s));
        }});
    }
    void note(const std::string& s) {
        if(rows.size()>65536)throw std::runtime_error("native event bound");
        if(rows.size()>1)rows+=",";
        rows+="{"+s+"}";
    }
    void drain() {
        for(auto& line:host.out_cmd)note("\"event\":\"NATIVE-HOST\",\"line\":"+json_str(line));
        host.out_cmd.clear();
        if(!host.out_data.empty())note("\"data_hex\":"+json_str(hex(host.out_data)));
        host.out_data.clear();host.out_kiss_refs.clear();
    }
};
static thread_local std::string failure;
template<class F> int checked(F f){try{failure.clear();f();return 0;}catch(const std::exception& e){failure=e.what();return -1;}}
extern "C" {
const char* d2_error(){return failure.c_str();}
void* d2_new(const char* call,int cap){try{return new Owner(call,cap);}catch(const std::exception& e){failure=e.what();return nullptr;}}
void d2_free(void* p){set_log_sink({});delete static_cast<Owner*>(p);}
int d2_command(void* p,const char* line,std::uint64_t sample){return checked([&]{
    auto& o=*static_cast<Owner*>(p);
    const auto n=o.engine.n();o.engine.set_n(static_cast<std::int64_t>(sample/6));
    o.host.command(line);o.engine.set_n(n);o.drain();
});}
int d2_offer(void* p,const std::uint8_t* data,std::size_t count){return checked([&]{
    auto& o=*static_cast<Owner*>(p);const auto q=o.engine.session().queued_bytes();
    if(!count||count>256||q.unacked+static_cast<std::int64_t>(count)>65536)
        throw std::runtime_error("native input bound");
    o.host.data_in(ByteView(data,count));
    const auto after=o.engine.session().queued_bytes();
    if(after.unacked-q.unacked!=static_cast<std::int64_t>(count))throw std::runtime_error("ambiguous native admission");
    o.admitted+=count;
});}
int d2_step(void* p,const double* input,double* output,std::size_t count){return checked([&]{
    auto& o=*static_cast<Owner*>(p);
    if(count!=80)throw std::runtime_error("native cadence differs");
    const auto result=o.engine.step(std::span<const double>(input,count));
    if(result.audio.size()!=count)throw std::runtime_error("native output count differs");
    if(result.tx_burst){
        if(result.tx_burst->ready()!=result.tx_burst->size())throw std::runtime_error("asynchronous TX builder");
        const auto x=result.tx_burst->view();o.burst.assign(x.begin(),x.end());
    }
    std::copy(result.audio.begin(),result.audio.end(),output);
    o.host.after_step(result.ptt);o.drain();
});}
int d2_flow(void* p,std::uint64_t* out){return checked([&]{
    auto& o=*static_cast<Owner*>(p);const auto q=o.engine.session().queued_bytes();
    if(q.unsent<0||q.unacked<q.unsent||q.unacked>65536)throw std::runtime_error("native queue accounting differs");
    out[0]=static_cast<std::uint64_t>(q.unsent);out[1]=static_cast<std::uint64_t>(q.unacked-q.unsent);out[2]=o.admitted;
});}
int d2_events(void* p,char* out,std::size_t capacity){return checked([&]{
    auto& o=*static_cast<Owner*>(p);o.drain();const auto rows=o.rows+"]";
    if(rows.size()+1>capacity)throw std::runtime_error("event capture bound");
    std::memcpy(out,rows.c_str(),rows.size()+1);o.rows="[";
});}
std::size_t d2_burst_size(void* p){return static_cast<Owner*>(p)->burst.size();}
int d2_burst(void* p,double* out,std::size_t count){return checked([&]{
    auto& o=*static_cast<Owner*>(p);if(count!=o.burst.size())throw std::runtime_error("burst capture size");
    std::copy(o.burst.begin(),o.burst.end(),out);o.burst.clear();
});}
}
