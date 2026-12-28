// Optional native C25 adapter for the original HST board test harness.
#include "../src/c25.hpp"
#include <algorithm>
#include <cstdio>
#include <memory>
#include <cstddef>
#include <cstdint>
using callback_t=int32_t(*)(void*,uint32_t,int16_t);
struct DSP {
  using Core=courier_board::C25<DSP>;
  Core cpu{*this};
  uint64_t next_edge=0;
  unsigned remaining=0,sent=0,phase=0;
  uint16_t command=0x7f3f,shift_in=0,shift_out=0;
  int reply=-1;
  callback_t callback=nullptr;
  void* user=nullptr;
  uint32_t samples=0;
  bool preserve=true;
  uint16_t in(unsigned p){
    if(p==6){
      if(!remaining){shift_in=uint16_t(((command>>8)&0x7f)<<6)|(command&0x3f);command=0x7f3f;remaining=13;}
      return (shift_in>>--remaining&1)<<15;
    }
    return 0xffff;
  }
  void out(unsigned p,uint16_t v){
    if(p!=5)return;
    shift_out=uint16_t((shift_out<<1)|(v>>15));
    if(++sent==13){reply=((shift_out>>7)<<8)|(shift_out&(preserve?0x7f:0x3f));shift_out=0;sent=0;}
  }
  bool bio_low(){return false;}
  static uint16_t codec(void* p,uint16_t old){
    auto& d=*static_cast<DSP*>(p);
    uint16_t word=d.cpu.data[Core::DXR];
    int16_t tx=(word&3)?0:int16_t(word);
    if(!d.callback)return old;
    int32_t val=d.callback(d.user,d.samples++,tx);
    return uint16_t(std::clamp(val,-32768,32767))&0xfffc;
  }
  void run(unsigned n){while(n--&&!cpu.faults)cpu.step();}
  int exchange(uint16_t w){
    command=w;reply=-1;
    for(unsigned n=0;n<64;n++){
      auto mask=cpu.read(Core::IMR);
      // Match the original experiment's external IRQ scheduling; do not
      // let the native timer's separate pending interrupt block codec IRQs.
      if (!(cpu.ifr & mask & (Core::XINT | Core::RINT | Core::INT1))) {
        if((mask&16)&&(phase&1))cpu.request(Core::RINT);
        else if(mask&32){
          // The serializer shifts even when the receive ISR skips DRR.
          if(next_edge)cpu.data[Core::DRR]=codec(this,cpu.data[Core::DRR]);
          cpu.request(Core::XINT);
        }
        else if(mask&2)cpu.request(Core::INT1);
      }
      if(next_edge){
        // Eight serial half-periods per 8064-cycle DSP timer period.
        // Carry instruction overshoot into the next interval.
        next_edge+=1008;
        while(cpu.cycles<next_edge&&!cpu.faults)cpu.step();
      }else run(600);
      phase++;
      if(cpu.faults)return -2;
      if(reply>=0)return reply;
    }
    return -1;
  }
};
extern "C" {
DSP* hst_new(const uint8_t* bytes,size_t n,int preserve,int timer, callback_t cb, void* user){
  if(n!=131072)return nullptr;
  auto d=std::make_unique<DSP>();
  d->preserve=preserve;
  for(size_t i=0;i<65536;i++)d->cpu.program[i]=uint16_t(bytes[2*i]<<8)|bytes[2*i+1];
  d->cpu.shared_from=0xe000;
  d->cpu.reset();
  d->cpu.timer_enabled=timer;
  // Emulate the legacy reset-status defaults in non-timer comparisons.
  if(!timer){d->cpu.carry=false;d->cpu.fsm=false;d->cpu.xf=false;d->cpu.data[DSP::Core::TIM]=d->cpu.data[DSP::Core::PRD]=0;}
  d->run(26000);
  if(d->cpu.faults){fprintf(stderr,"C25 boot fault at %04x\n",d->cpu.fault_pc);return nullptr;}
  d->callback=cb;d->user=user;d->cpu.drr_read=DSP::codec;d->cpu.drr_context=d.get();
  return d.release();
}
void hst_clock_serial(DSP* d){
  d->cpu.drr_read=nullptr;
  d->next_edge=d->cpu.cycles;
}
int hst_exchange(DSP* d,uint16_t w){return d->exchange(w);}
unsigned hst_read(DSP* d,unsigned addr){return d->cpu.read(uint16_t(addr));}
unsigned hst_pc(DSP* d){return d->cpu.pc;}
unsigned hst_fault_pc(DSP* d){return d->cpu.fault_pc;}
unsigned hst_ifr(DSP* d){return d->cpu.ifr;}
uint64_t hst_cycles(DSP* d){return d->cpu.cycles;}
unsigned hst_samples(DSP* d){return d->samples;}
void hst_free(DSP* d){delete d;}
}
