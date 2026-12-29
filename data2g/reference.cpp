// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
#include "native.hpp"
#include <sstream>
#include <cstring>
#include <filesystem>
#include <iostream>

int main(int argc,char** argv) {
    try {
        setenv("DATA2G_THREADS","1",1);
        if(argc==6&&std::string(argv[1])=="--render") {
            // A range of the plan into DEST, so the bench can measure and drop each batch before the next.
            const std::string root=argv[2],dest=argv[5];std::ifstream manifest(root+"/manifest.tsv");std::string line;
            const int first=std::stoi(argv[3]),end=std::stoi(argv[4]);
            for(int i=0;i<end&&std::getline(manifest,line);++i) {
                if(i<first)continue;
                const auto name=line.substr(0,line.find('\t'));const auto b=load_wire(root+"/"+name+".wire");
                auto x=full_scale(tx_audio(b),&b);
                if(std::filesystem::exists(root+"/"+name+".id.wire")){
                    const auto id=load_wire(root+"/"+name+".id.wire");auto lead=full_scale(tx_audio(id),&id);
                    x.insert(x.begin(),lead.begin(),lead.end());
                }
                save(dest+"/"+name+".ordinary.f64le",x);
            }
            if(!manifest)throw std::runtime_error("reference manifest missing");return 0;
        }
        if(argc!=5)throw std::runtime_error("reference TRACE CALL CAP OUTPUT");
        setenv("DATA2G_COMPRESS","0",1);
        const std::string call=argv[2];
        Engine engine(call,configuration(call));
        host::Host host(engine,0);host.cap=std::stoi(argv[3]);host.command("LISTEN ON");
        std::vector<std::string> notes;
        engine.set_on_send([&](const TxBurstPtr& b){notes.push_back("{\"event\":\"NATIVE-TX-SHAPE\",\"shape\":"+shape(*b)+"}");});
        set_log_sink({[](const char*,int level){return level>=20;},[&](const char*,int,const std::string& s){
            notes.push_back("{\"event\":\"NATIVE-JOURNAL\",\"note\":"+json_str(s)+"}");
        }});
        std::ifstream trace(argv[1]);std::ofstream output(std::string(argv[4])+".f64le",std::ios::binary);
        std::ofstream events(std::string(argv[4])+".jsonl");
        std::string line;
        while(std::getline(trace,line)) {
            std::istringstream in(line);char op;std::uint64_t sample;std::string raw;
            in>>op>>sample>>raw;
            if(op=='C') {
                const auto bytes=unhex(raw);const std::string command(bytes.begin(),bytes.end());
                const auto n=engine.n();engine.set_n(static_cast<std::int64_t>(sample/6));
                host.command(command);engine.set_n(n);
            } else if(op=='O') {
                const auto bytes=unhex(raw);host.data_in(bytes);
            } else if(op=='S') {
                const auto bytes=unhex(raw);
                if(bytes.size()!=80*sizeof(double))throw std::runtime_error("reference input count");
                std::vector<double> input(80);std::memcpy(input.data(),bytes.data(),bytes.size());
                const auto out=engine.step(input);
                output.write(reinterpret_cast<const char*>(out.audio.data()),static_cast<std::streamsize>(out.audio.size()*8));
                host.after_step(out.ptt);
            } else if(op=='D') {
                for(const auto& s:host.out_cmd)notes.push_back("{\"event\":\"NATIVE-HOST\",\"line\":"+json_str(s)+"}");
                if(!host.out_data.empty())notes.push_back("{\"data_hex\":"+json_str(hex(host.out_data))+"}");
                events<<"[";
                for(std::size_t i=0;i<notes.size();++i)events<<(i?",":"")<<notes[i];
                events<<"]\n";notes.clear();host.out_cmd.clear();host.out_data.clear();host.out_kiss_refs.clear();
            } else throw std::runtime_error("unknown reference trace operation");
        }
        if(!trace.eof()||!output||!events)throw std::runtime_error("reference IO failed");
        set_log_sink({});return 0;
    } catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 2;}
}
