// Native programmable-codec HST connection experiment.
#include "../src/hst_codec.hpp"
#include "../src/hst_supervisor.hpp"
#include <filesystem>
#include <memory>
#include <cstdlib>
#include <fstream>
#include <vector>
#include <cstring>
#include <charconv>
namespace {
void le(std::ostream& o,uint32_t v,unsigned n){while(n--){o.put(char(v&255));v>>=8;}}
bool wave(const std::filesystem::path& p,const std::vector<int16_t>& x){
    if(x.size()>(UINT32_MAX-36)/2)return false;
    std::ofstream o(p,std::ios::binary);o.write("RIFF",4);le(o,36+uint32_t(x.size()*2),4);
    o.write("WAVEfmt ",8);le(o,16,4);le(o,1,2);le(o,1,2);le(o,9600,4);le(o,19200,4);le(o,2,2);le(o,16,2);
    o.write("data",4);le(o,uint32_t(x.size()*2),4);for(auto v:x)le(o,uint16_t(v),2);return bool(o);
}
}
int main(int argc,char**argv){
    if(argc<4){std::fprintf(stderr,"usage: courier_hst_variable_pair SUP-ROM DSP-ROM TRACE-DIR [--hst-check CALLER-FILE ANSWERER-FILE] [--benchmark] [--legacy-frame-clock] [--require-hst-rate BPS] [--delay-ms MS] [--gain G] [--highpass-hz HZ] [--tail-steps N] [--payload-size N] [--dte-baud N] [--caller-mhz 10|12.5|16] [--answerer-mhz 10|12.5|16] [--caller-setup AT...] [--answerer-setup AT...]\n");return 2;}
    bool benchmark=false, files=false, legacy=false;
    unsigned required_rate=0,controller_hz[2]={10000000,10000000};
    unsigned tail=14000000,payload_size=0,baud=4800;double gain=.5,delay=.02,hp=100;
    std::vector<std::string> setup[2];
    std::string payload[2];
    for(int j=4;j<argc;++j){const std::string arg=argv[j];
        if(arg=="--legacy-frame-clock"){legacy=true;continue;}
        if(arg=="--benchmark"){benchmark=true;continue;}
        if(j+1>=argc)return 2;
        if(arg=="--hst-check"){
            if(j+2>=argc || files)return 2;
            files=true;
            for(auto& bytes:payload){
                if(!std::strcmp(argv[++j],"-"))continue;
                std::ifstream file(argv[j],std::ios::binary|std::ios::ate);
                const auto size=file.tellg();
                if(size<=0 || size>16777216){
                    std::fprintf(stderr,"Expected 1..16777216 bytes in %s\n",argv[j]);
                    return 2;
                }
                bytes.resize(size_t(size));
                if(!file.seekg(0).read(bytes.data(),size))return 2;
            }
            continue;
        }
        if(arg=="--caller-setup"||arg=="--answerer-setup"){setup[arg=="--answerer-setup"].push_back(argv[++j]);continue;}
        const char*s=argv[++j];
        if(arg=="--require-hst-rate"){
            const auto end=s+std::strlen(s);
            const auto parsed=std::from_chars(s,end,required_rate);
            if(parsed.ec!=std::errc{}||parsed.ptr!=end||!required_rate)return 2;
            continue;
        }
        if(arg=="--caller-mhz"||arg=="--answerer-mhz"){
            const std::string v=s;const unsigned hz=v=="10"?10000000:v=="12.5"?12500000:v=="16"?16000000:0;
            if(!hz)return 2;
            controller_hz[arg=="--answerer-mhz"]=hz;continue;
        }
        if(arg=="--gain"||arg=="--delay-ms"||arg=="--highpass-hz"){char*end=nullptr;double v=std::strtod(s,&end);if(end==s||*end||!std::isfinite(v)||v<0)return 2;if(arg=="--gain")gain=v;else if(arg=="--highpass-hz")hp=v;else delay=v/1000.;}
        else if(arg=="--tail-steps"||arg=="--payload-size"||arg=="--dte-baud"){
            auto& dest=arg=="--dte-baud"?baud:arg=="--payload-size"?payload_size:tail;
            auto r=std::from_chars(s,s+std::strlen(s),dest);if(r.ec!=std::errc{}||*r.ptr)return 2;
        }
        else return 2;
    }
    if(!baud||baud>115200||hp>2000||gain>1||delay<.003||delay>1||tail<300000||tail>1000000000||payload_size>16777216)return 2;
    if(files && (payload_size || (payload[0].empty() && payload[1].empty())))return 2;
    if(benchmark && !files && !payload_size)return 2;
    for(unsigned i=0;i<2;++i){
        uint32_t state=0x12345678u^(i*0x9e3779b9u);
        for(unsigned n=0;n<payload_size;++n){
            state^=state<<13;state^=state>>17;state^=state<<5;
            payload[i].push_back(char(n<256?(i?255-n:n):state&255));
        }
    }
    for(auto& v:setup)if(v.empty())v.push_back("ATX4&A3");
    setup[0].push_back("ATDT123");setup[1].push_back("ATA");
    courier_hst::Hst board[2]; for(unsigned i=0;i<2;++i){board[i].clock_hz=controller_hz[i];if(!board[i].load(argv[1]))return 2;}
    std::ifstream in(argv[2],std::ios::binary);std::vector<uint8_t> rom(131072);
    if(!in.read(reinterpret_cast<char*>(rom.data()),rom.size())||in.peek()!=EOF)return 2;
    const std::filesystem::path dir=argv[3];std::error_code ec;if(!std::filesystem::create_directory(dir,ec))return 2;
    using File=std::unique_ptr<FILE,decltype(&std::fclose)>;
    File logs[2]={{std::fopen((dir/"board-0.log").string().c_str(),"w"),std::fclose},{std::fopen((dir/"board-1.log").string().c_str(),"w"),std::fclose}};
    courier_hst::VariableDsp d[2];std::array<uint8_t,512> profile;profile.fill(255);
    std::vector<char*> cmds[2];
    for(unsigned i=0;i<2;++i){if(!logs[i])return 2;d[i].init(rom,logs[i].get());d[i].join(d[1-i],delay,gain);d[i].dialtone(i==0);d[i].highpass(hp);}
    for(auto& x:d){
        x.use_legacy_frame_clock(legacy);
        x.run(26000);
    }
    int last[2]={-1,-1};
    for(unsigned i=0;i<2;++i){for(auto& c:setup[i])cmds[i].push_back(c.data());
        board[i].set_hst_payload(payload[i],baud,files && payload[i].empty());
        board[i].set_native_link([&,i](uint16_t word){const auto t=d[i].seconds();
            if(word!=0x7f3f)std::fprintf(logs[i].get(),"%.4f send %04x\n",t,word);
            if(!i&&word==0x0d3f)d[i].dialtone(false);
            int reply=d[i].exchange(word);
            if(reply!=0x3f7f&&reply!=last[i])std::fprintf(logs[i].get(),"%.4f reply %04x\n",t,reply);
            if(reply!=0x3f7f)last[i]=reply;return reply;
        },profile,logs[i].get());
        if(board[i].begin(board[i].message_period(),true,int(cmds[i].size()),cmds[i].data(),tail))return 2;
    }
    unsigned drained=0;
    while(!board[0].finished()||!board[1].finished()){
        for(unsigned i=0;i<2;++i){
            if(board[i].finished())d[i].run(courier_hst::VariableDsp::clock/2400);
            else board[i].advance();
        }
        if(!benchmark)continue;
        // Continue for two seconds after delivery to catch trailing output.
        bool complete=true;
        for(unsigned i=0;i<2;++i)
            complete &= board[i].hst_transmitted()==payload[i].size() &&
                        board[1-i].hst_payload().size()>=payload[i].size();
        if(complete && ++drained>=4800){
            for(auto& b:board)if(!b.finished())b.finish();
            break;
        }
    }
    bool stable=true;
    for(unsigned i=0;i<2;++i){auto rate=d[i].rates();const auto result=board[i].connect_result();
        std::printf("side %u: %s; status %d; %.2f s; DSP resets %u faults %llu wire underruns %llu; tx/rx %.1f/%.1f Hz\n",i,result.empty()?"NO CONNECT":result.c_str(),board[i].status(),d[i].seconds(),d[i].resets(),(unsigned long long)d[i].faults(),(unsigned long long)d[i].gaps(),rate.first,rate.second);
        std::fprintf(logs[i].get(),"DSP frame clock %s, maximum overrun %.0f cycles\n",
                     legacy?"legacy":"cumulative",d[i].max_frame_overrun());
        stable &= !result.empty() && board[i].connected() && board[i].status()==0 && !d[i].resets() && !d[i].faults() && !d[i].gaps();
        // Check the ROM's report independently of the requested &N profile.
        if(required_rate && (result.rfind("CONNECT "+std::to_string(required_rate)+"/",0)!=0 ||
                             result.find("/HST/")==std::string::npos)){
            std::fprintf(stderr,"side %u did not report %u bps HST\n",i,required_rate);
            stable=false;
        }
        stable &= wave(dir/("board-"+std::to_string(i)+".wav"),d[i].waveform());
        if(files || payload_size){
            const auto& rx=board[i].hst_payload();
            const auto& expected=payload[1-i];
            const auto sent=board[i].hst_transmitted();
            std::ofstream out(dir/("board-"+std::to_string(i)+".rx"),std::ios::binary);
            out.write(rx.data(),rx.size());
            out.close();
            std::ofstream tx(dir/("board-"+std::to_string(i)+".tx"),std::ios::binary);
            tx.write(payload[i].data(),payload[i].size());tx.close();
            std::printf("side %u DTE sent %zu/%zu received %zu/%zu %s\n",i,sent,payload[i].size(),
                        rx.size(),expected.size(),rx==expected?"byte-exact":"mismatch");
            stable &= out.good() && tx.good() && sent==payload[i].size() && rx==expected &&
                      result.find("/HST/")!=std::string::npos;
        }
    }
    if(benchmark && stable){
        double start=1e9, end=0;
        for(unsigned i=0;i<2;++i){
            if(payload[i].empty())continue;
            const auto first=board[i].first_tx(), last=board[1-i].last_rx();
            // The boards run in step, but count at their own clocks.
            const double elapsed=last*board[1-i].step_seconds()-first*board[i].step_seconds();
            if(elapsed<=0)return 1;
            start=std::min(start,first*board[i].step_seconds());
            end=std::max(end,last*board[1-i].step_seconds());
            std::printf("DTE %u->%u first_tx_step=%u last_rx_step=%u bytes=%zu seconds=%.7f bps=%.2f\n",
                        i,1-i,first,last,payload[i].size(),elapsed,8.0*payload[i].size()/elapsed);
        }
        const double elapsed=end-start;
        std::printf("aggregate seconds=%.7f bps=%.2f\n",elapsed,
                    8.0*(payload[0].size()+payload[1].size())/elapsed);
    }
    // A historical CONNECT followed by a reset is not a passed call.
    return stable?0:1;
}
