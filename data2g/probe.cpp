// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
#include "native.hpp"
#include "arq/policy.hpp"
#include <filesystem>
#include <functional>
#include <limits>
#include <sstream>
#include <iostream>
#include <random>

struct Fixed:Policy {
    const Mode& m;int count;bool duplicate;
    Fixed(const Mode& mode,int n,bool dup):m(mode),count(n),duplicate(dup){}
    std::pair<std::string,int> choose(Station&,int) override{return {std::string(m.name),count};}
    int payload_bytes(const std::string&) override{return arq::payload_bytes(m);}
    int ctl_payload_bytes(const std::string&) override{return arq::ctl_payload_bytes(m);}
    int max_ctl(const std::string&) override{return arq::max_ctl(m);}
    int rv_cycle(const std::string&) override{return arq::rv_cycle(m);}
    bool want_dup() override{return duplicate;}
};

Bytes payload(int n,int seed) {
    std::mt19937 rng(static_cast<std::uint32_t>(seed));Bytes out(static_cast<std::size_t>(n));
    for(auto& x:out)x=static_cast<std::uint8_t>(rng());return out;
}
std::shared_ptr<Station> station(const Mode& m,int cap,int slots,bool dup,int bytes,int seed) {
    auto p=std::make_shared<Fixed>(m,slots,dup);
    auto s=std::make_shared<Station>(0,p,true,1234,std::nullopt,cap);
    s->compress=false;s->write(payload(bytes,seed));return s;
}

// The capabilities are those the native table names; cap_hz throws past the last.
int capabilities() {
    int caps=0;
    for(;;++caps)try{cap_hz(caps);}catch(const std::out_of_range&){return caps;}
}
bool selected(int cap,const Mode& m) {
    auto enabled=allowed(cap);
    return std::find(enabled.begin(),enabled.end(),&m)!=enabled.end()||is_robust(m.name)||m.name==ALT_POLL||m.name==NOD_MODE;
}
// Native keydown samples at 8 kHz, from the mode's burst duration or the nod's span.
std::int64_t duration(const TxBurst& b) {
    if(b.nod)return nod::span();
    return static_cast<std::int64_t>(std::ceil(burst_seconds(mode_at(b.submode),static_cast<int>(b.slots.size()),dup_ctl(b),has_front(b))*config::FS));
}
struct Fixture {
    int serial;const TxBurst& burst;const TxBurst* id;std::string row;
    std::vector<double> audio() const {
        auto x=full_scale(tx_audio(burst),&burst);
        if(id){auto lead=full_scale(tx_audio(*id),id);x.insert(x.begin(),lead.begin(),lead.end());}
        return x;
    }
};
// Every TX fixture in serial order; a fixture group wholly outside [first,end) is counted, not built.
void each(int first,int end,const std::function<void(const Fixture&)>& f) {
    const int caps=capabilities();int serial=0;
    const auto wanted=[&](int n){if(serial<end&&serial+n>first)return true;serial+=n;return false;};
    for(int cap=0;cap<caps;++cap)for(const auto& m:modes()) {
        if(!selected(cap,m))continue;
        for(int hint=0;hint<static_cast<int>(SIZE_S.size());++hint)for(int dup=0;dup<2;++dup) {
            const int n=slots_for(m,SIZE_S[static_cast<std::size_t>(hint)],true,dup);
            for(int control=0;control<2;++control)for(int seed=0;seed<(control?1:4);++seed) {
                if(!wanted(2*arq::rv_cycle(m)))continue;
                auto st=station(m,cap,n,dup,control?0:16384,seed);const auto fresh=st->build();
                const int bytes=control?0:static_cast<int>(16384-st->tx.queued().first);
                for(int rv=0;rv<arq::rv_cycle(m);++rv)for(int prefix=0;prefix<2;++prefix) {
                    TxBurst burst=*fresh;
                    for(auto& slot:burst.slots)if(slot.mask_id.seq<SEQ_MOD)slot.rv=rv;
                    TxBurstPtr id;
                    if(prefix){Engine e("N0CALL",configuration("N0CALL"));id=e.open_frame(cap,T_ID,pack_id("N0CALL",1234));}
                    auto geometry=shape(burst);geometry.pop_back();geometry+=",\"prefix_id\":"+std::string(prefix?"true":"false")+"}";
                    std::ostringstream row;
                    row<<cap<<'\t'<<m.name<<'\t'<<hint<<'\t'<<dup<<'\t'<<control<<'\t'<<seed<<'\t'<<rv<<'\t'<<bytes<<'\t'<<geometry;
                    f({serial++,burst,id.get(),row.str()});
                }
            }
        }
    }
    for(int cap=0;cap<caps;++cap) {
        Engine e("N0CALL",configuration("N0CALL"));
        for(int tag=0;tag<2;++tag) {
            const auto b=e.open_frame(cap,tag?T_CQ:T_ID,tag?pack_cq("N0CALL",cap):pack_id("N0CALL",1234));
            f({serial++,*b,nullptr,std::to_string(cap)+'\t'+b->submode+"\t-1\t0\t1\t0\t0\t0\t"+shape(*b)});
        }
        for(int meaning=0;meaning<nod::N_MEANINGS;++meaning)for(int direction=0;direction<2;++direction)for(int sent=0;sent<8;++sent)for(int acted=0;acted<8;++acted) {
            TxBurst b;b.submode=NOD_MODE;b.cap=cap;b.nod=std::pair{meaning,std::array<int,4>{1234,direction,sent,acted}};b.slots={Slot{ctl_mask(0,0,1234),0,Bytes{0}}};
            f({serial++,b,nullptr,std::to_string(cap)+'\t'+b.submode+"\t-2\t"+std::to_string(direction)+"\t1\t0\t0\t0\t"+shape(b)});
        }
    }
}
// The plan: each fixture's wire records, manifest row and native duration; no audio.
void plan(const std::string& directory) {
    std::filesystem::create_directories(directory);std::ofstream manifest(directory+"/manifest.tsv");
    each(0,std::numeric_limits<int>::max(),[&](const Fixture& x) {
        const auto name=std::to_string(x.serial);wire(directory+"/"+name+".wire",x.burst);
        if(x.id)wire(directory+"/"+name+".id.wire",*x.id);
        manifest<<name<<'\t'<<x.row<<'\t'<<duration(x.burst)+(x.id?duration(*x.id):0)<<'\n';
    });
    if(!manifest)throw std::runtime_error("manifest write failed");
}
// A range of the plan into DEST, so the bench can measure and drop each batch before the next.
void render(const std::string& directory,int first,int end,const std::string& dest) {
    each(first,end,[&](const Fixture& x) {
        if(x.serial>=first&&x.serial<end)save(dest+"/"+std::to_string(x.serial)+".f64le",x.audio());
    });
}

int main(int argc,char** argv) {
    try {
        setenv("DATA2G_COMPRESS","0",1);setenv("DATA2G_THREADS","1",1);
        if(argc<2)throw std::runtime_error("probe demand|flow|tx");
        const std::string action=argv[1];
        if(action=="flow") {
            Engine engine("N0CALL",configuration("N0CALL"));host::Host host(engine,0);
            host.data_in(payload(16384,0));auto q=engine.session().queued_bytes();
            if(q.unsent!=16384||q.unacked!=16384)throw std::runtime_error("host pending witness failed");
            const auto& m=mode_at("w48-qpsk-r1/2");
            auto s=station(m,2,slots_for(m,SIZE_S.back()),false,16384,1);s->build();
            const auto [unsent,unacked]=s->tx.queued();
            if(unsent>=unacked||unacked!=16384)throw std::runtime_error("native retained witness failed");
            s->write(payload(static_cast<int>(16384-7-unsent),2));s->write(payload(7,3));
            const auto [pending,held]=s->tx.queued();
            if(pending!=16384||held-pending!=unacked-unsent)throw std::runtime_error("refill retired native ownership");
            std::cout<<"FLOW "<<q.unsent<<' '<<unacked-unsent<<" 7\n";return 0;
        }
        if(action=="tx"&&argc==3)return plan(argv[2]),0;
        if(action=="render"&&argc==6)return render(argv[2],std::stoi(argv[3]),std::stoi(argv[4]),argv[5]),0;
        if(action!="demand")throw std::runtime_error("probe demand|flow|tx DIRECTORY|render DIRECTORY FIRST END DEST");
        const int caps=capabilities();
        // The rounds below cover exactly this: the size hints, then each capability's name and modes.
        std::cout<<"INVENTORY "<<SIZE_S.size();
        for(int cap=0;cap<caps;++cap) {
            std::cout<<' '<<cap<<'='<<bw_name(cap)<<':';const char* sep="";
            for(const auto& m:modes())if(selected(cap,m)){std::cout<<sep<<m.name;sep=",";}
        }
        std::cout<<'\n';
        for(int cap=0;cap<caps;++cap)for(const auto& m:modes()) {
            if(!selected(cap,m))continue;
            for(int hint=0;hint<static_cast<int>(SIZE_S.size());++hint)for(int dup=0;dup<2;++dup) {
                const int n=slots_for(m,SIZE_S[static_cast<std::size_t>(hint)],true,dup);
                auto a=station(m,cap,n,dup,16384,0),b=station(m,cap,n,dup,65536,0);
                const auto x=a->build(),y=b->build();
                std::cout<<cap<<'\t'<<m.name<<'\t'<<hint<<'\t'<<dup<<'\t'<<16384-a->tx.queued().first<<'\t'<<65536-b->tx.queued().first
                    <<'\t'<<x->slots.size()<<'\t'<<y->slots.size()<<'\t'<<arq::rv_cycle(m)<<'\n';
            }
        }
        return 0;
    } catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 2;}
}
