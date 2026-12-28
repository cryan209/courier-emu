// In-process two-board SUP0305/DSP0529 experiment. No subprocesses or Python.
#include "../src/hst_supervisor.hpp"
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <memory>
#include <vector>
#include <algorithm>

struct DSP;
using SampleCallback = int32_t(*)(void*, uint32_t, int16_t);
extern "C" {
DSP* hst_new(const uint8_t*, size_t, int, int, SampleCallback, void*);
void hst_free(DSP*);
int hst_exchange(DSP*, uint16_t);
void hst_clock_serial(DSP*);
}
namespace {
constexpr unsigned rate = 9600;
struct Line {
    struct Port { Line* line; unsigned side; };
    Port ports[2]{{this,0},{this,1}};
    std::vector<int16_t> tx[2];
    uint64_t received[2]{}, underrun[2]{}, longest[2]{}, run[2]{};
    unsigned delay = 2048;
    double gain = 0.5;
    bool dialtone = true;
    static int32_t sample(void* context, uint32_t n, int16_t value) {
        auto& p = *static_cast<Port*>(context);
        auto& l = *p.line;
        const auto i = p.side;
        l.tx[i].push_back(value);
        if (!i && l.dialtone) {
            constexpr double pi = 3.14159265358979323846;
            return int32_t(std::nearbyint(2400 * (std::sin(2*pi*350*n/rate) + std::sin(2*pi*440*n/rate))));
        }
        if (n < l.delay) return 0;
        const auto source = n - l.delay;
        if (source >= l.tx[1-i].size()) { ++l.underrun[i]; return 0; }
        ++l.received[i];
        return int32_t(std::nearbyint(l.tx[1-i][source]*l.gain));
    }
    int exchange(unsigned side, DSP* dsp, uint16_t word, FILE* log) {
        if (!side && word == 0x0d3f) dialtone = false;
        const int reply = hst_exchange(dsp, word);
        if (reply >= 0) {
            if ((reply >> 8) == 0x0b) {
                if ((reply & 0x41) == 0x41) longest[side] = std::max(longest[side], ++run[side]);
                else run[side] = 0;
            }
            if (word != 0x7f3f || (reply & 0xff3f) != 0x3f3f)
                std::fprintf(log, "%u at %.4f: %04x => %04x\n", side, double(tx[side].size())/rate, word, reply);
        }
        return reply;
    }
};
void little(std::ostream& out, uint32_t value, unsigned bytes) {
    while (bytes--) { out.put(char(value & 255)); value >>= 8; }
}
bool wav(const std::filesystem::path& path, const std::vector<int16_t>& pcm) {
    if (pcm.size() > (UINT32_MAX-36)/2) return false;
    std::ofstream out(path, std::ios::binary);
    out.write("RIFF",4); little(out,36+uint32_t(pcm.size()*2),4);
    out.write("WAVEfmt ",8); little(out,16,4); little(out,1,2); little(out,1,2);
    little(out,rate,4); little(out,rate*2,4); little(out,2,2); little(out,16,2);
    out.write("data",4); little(out,uint32_t(pcm.size()*2),4);
    for (auto v : pcm) little(out,uint16_t(v),2);
    return bool(out);
}
std::string decode_v21(const std::string& bits) {
    std::string result;
    size_t pos=0;
    while (true) {
        auto edge=bits.find("10",pos);
        if (edge==std::string::npos || edge+77>=bits.size()) return result;
        const auto start=edge+1;
        pos=start;
        if (bits[start+4]=='0' && bits[start+76]=='1') {
            unsigned value=0;
            for (unsigned j=0;j<8;++j) value|=unsigned(bits[start+12+8*j]=='1')<<j;
            result.push_back(char(value)); pos=start+76;
        }
    }
}
}
int main(int argc, char** argv) {
    if (argc < 4) {
        std::fprintf(stderr,"usage: courier_hst_pair SUP0305_ROM DSP0529_ROM TRACE_DIR [--clock-serial] [--tail-steps N] [--delay N] [--gain G] [--caller-setup AT...] [--answerer-setup AT...] [--v21-check CALLER ANSWERER]\n");
        return 2;
    }
    Line line;
    unsigned tail=10000000;
    bool clock_serial=false;
    std::vector<std::string> setup[2];
    courier_hst::Hst b[2];
    for (int j=4;j<argc;++j) {
        const std::string arg=argv[j];
        if (arg=="--clock-serial") { clock_serial=true; continue; }
        if (arg=="--v21-check" && j+2<argc) {
            b[0].v21_tx=argv[++j]; b[1].v21_tx=argv[++j];
            if (b[0].v21_tx.empty() || b[1].v21_tx.empty()) return 2;
            clock_serial=true; setup[0].push_back("ATS27=1"); setup[1].push_back("ATS27=1"); continue;
        }
        if (j+1>=argc) return 2;
        if (arg=="--caller-setup" || arg=="--answerer-setup") { setup[arg=="--answerer-setup"].push_back(argv[++j]); continue; }
        if (arg=="--gain") {
            char* end=nullptr; const char* value=argv[++j];
            line.gain=std::strtod(value,&end);
            if (end==value || *end || !std::isfinite(line.gain) || line.gain<0 || line.gain>1) return 2;
            continue;
        }
        if (arg=="--tail-steps" || arg=="--delay") {
            unsigned v=0; const char* s=argv[++j]; auto r=std::from_chars(s,s+std::strlen(s),v);
            if (r.ec!=std::errc{} || *r.ptr) return 2;
            if (arg=="--delay") line.delay=v; else tail=v;
            continue;
        }
        return 2;
    }
    if (line.delay<16 || tail<300000 || tail>50000000) return 2;
    for (auto& board : b) if (!board.load(argv[1])) return 2;
    std::ifstream input(argv[2],std::ios::binary);
    std::vector<uint8_t> rom(131072);
    if (!input.read(reinterpret_cast<char*>(rom.data()),rom.size()) || input.peek()!=EOF) return 2;
    const std::filesystem::path dir=argv[3];
    std::error_code ec;
    if (!std::filesystem::create_directory(dir,ec)) { std::fprintf(stderr,"Trace directory must be new\n"); return 2; }
    using File=std::unique_ptr<FILE,decltype(&std::fclose)>;
    File logs[2]={{std::fopen((dir/"board-0.log").string().c_str(),"w"),std::fclose},{std::fopen((dir/"board-1.log").string().c_str(),"w"),std::fclose}};
    using Dsp=std::unique_ptr<DSP,decltype(&hst_free)>;
    Dsp dsp[2]={{hst_new(rom.data(),rom.size(),1,1,Line::sample,&line.ports[0]),hst_free},{hst_new(rom.data(),rom.size(),1,1,Line::sample,&line.ports[1]),hst_free}};
    std::array<uint8_t,512> profile; profile.fill(255);
    setup[0].push_back("ATDT123"); setup[1].push_back("ATA");
    std::vector<char*> cmds[2];
    for (unsigned i=0;i<2;++i) {
        if (!dsp[i] || !logs[i]) return 2;
        if (clock_serial) hst_clock_serial(dsp[i].get());
        for (auto& c:setup[i]) cmds[i].push_back(c.data());
        b[i].set_native_link([&,i](uint16_t w){return line.exchange(i,dsp[i].get(),w,logs[i].get());},profile,logs[i].get());
        if (b[i].begin(4096,true,int(cmds[i].size()),cmds[i].data(),tail)) return 2;
    }
    while (!b[0].finished() || !b[1].finished()) {
        for (auto& board:b) board.advance();
    }
    bool ok=!line.dialtone;
    for (unsigned i=0;i<2;++i) {
        std::printf("side %u status %d CONNECT %d samples %zu wire %llu underrun %llu longest 0B run %llu\n",i,b[i].status(),b[i].connected(),line.tx[i].size(),(unsigned long long)line.received[i],(unsigned long long)line.underrun[i],(unsigned long long)line.longest[i]);
        ok &= b[i].status()==0 && b[i].connected() && !line.underrun[i];
        ok &= wav(dir/("board-"+std::to_string(i)+".wav"),line.tx[i]);
        if (!b[i].v21_tx.empty()) {
            auto rx=decode_v21(b[i].v21_rx);
            std::ofstream out(dir/("board-"+std::to_string(i)+".rx"),std::ios::binary); out.write(rx.data(),rx.size());
            const bool match=rx==b[1-i].v21_tx;
            std::printf("side %u payload %zu/%zu bytes %s\n",i,rx.size(),b[1-i].v21_tx.size(),match?"exact":"mismatch");
            ok &= match && bool(out);
        }
    }
    return ok?0:1;
}
