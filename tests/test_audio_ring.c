/* The real forwarding and repair code of gpif.c against a model of the two DMA sockets, with late or lost
 * interrupts, a slow main loop and a stalling host. Every packet carries its number in the left channel. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include "fx3.h"
#include "gpif.h"
#include "usb_desc.h"
#include <rdb/uib.h>
#include <rdb/dma.h>
#undef reg_read
#undef reg_write
#undef DMA_DESCRIPTOR
static volatile struct dma_descriptor D[64];
#define DMA_DESCRIPTOR(n) (&D[n])
static uint32_t mem[65536]; static int ev[64], evbad, notified; static uint16_t cons_d, prod_d; static int race;
#define IDX(a) ((((uint32_t)(a)>>2)*2654435761u)>>16)
#define CONS DMA_UIB_SCK(USB_DESC_EP_AUDIO)
static void host_poll(void); static int polls;
static uint32_t rd(uint32_t a){ if(a==CONS+FX3_SCK_DSCR){ uint32_t v=cons_d; if(race&&!(rand()%race)) host_poll(); return v; } return mem[IDX(a)]; }
static int pev[64], blocked;
static void wr(uint32_t a,uint32_t v){ int d=v&0xffff;
  if(a==CONS+FX3_EVENT){ if(!(v>>16&1)||ev[d]) evbad++; ev[d]=1; }
  if(a==DMA_PIB_SCK(1)+FX3_EVENT){ if(v>>16&1) evbad++; pev[d]=1; }
  if((a==CONS+FX3_EVENT||a==DMA_PIB_SCK(1)+FX3_EVENT)&&race&&!(rand()%race)) host_poll();
  mem[IDX(a)]=v; }
#define reg_read(a) rd((uint32_t)(a))
#define reg_write(a,v) wr((uint32_t)(a),(uint32_t)(v))
void delay_us(uint32_t u){ (void)u; }
#include "switch_src.inc.h"
static int seq_in, seq_out, lost, wrong, missed, damaged, empty; static uint32_t want[4096][48]; static int err;
static int16_t sig(int n){ return (int16_t)(9000*sin(n*0.05)+6000*sin(n*0.013+1)); }
/* The sockets as seen on the card: a producer without EN_PROD_EVENT neither marks the buffer nor tells anyone; a
 * consumer does not take a buffer whose descriptor names someone else; a socket waiting for a buffer needs an event. */
static void produce(void){ volatile struct dma_descriptor*d=&D[prod_d];
  if(d->size&FX3_DSCR_SIZE_BUFFER_OCCUPIED){ if(!blocked) pev[prod_d]=0; blocked=1; lost++; return; }
  if(blocked&&!pev[prod_d]){ lost++; return; } blocked=0;
  int b=0; while(audio_desc[b]!=prod_d) b++; uint32_t*w=(uint32_t*)audio_buf[b]; if(d->buffer!=(uint32_t)(uintptr_t)w||(d->size&0xfff0)!=192) evbad++;
  for(int i=0;i<48;i++){ uint32_t r=(uint16_t)sig(seq_in*48+i), v=(uint16_t)seq_in|r<<16; want[seq_in&4095][i]=v; if(err&&(v>>29&1)&&!(rand()%err)){ v&=~(1u<<29); damaged++; } w[i]=v; }
  seq_in++; uint32_t sy=d->sync; if((sy>>24&63)!=DMA_SCK_IP(DMA_PIB_SCK(1))||(sy>>16&255)!=1) evbad++;
  int to_usb=(sy>>8&63)==DMA_SCK_IP(CONS)&&(sy&255)==DMA_SCK_NUM(CONS);
  if(!(sy&FX3_DSCR_SYNC_EN_PROD_EVENT)){ prod_d=d->chain>>16; return; }
  if(to_usb) ev[prod_d]=1; else if((sy>>8&63)==0x3f) notified=1;
  d->size=(d->size&0xffff)|192u<<16|FX3_DSCR_SIZE_BUFFER_OCCUPIED; prod_d=d->chain>>16; }
static void host_poll(void){ polls++; int c=cons_d; uint32_t sy=D[c].sync;
  if(!ev[c]||(sy>>8&63)!=DMA_SCK_IP(CONS)||(sy&255)!=DMA_SCK_NUM(CONS)){ empty++; return; }
  if(!(D[c].size&FX3_DSCR_SIZE_BUFFER_OCCUPIED)||D[c].size>>16!=192) evbad++;
  int b=0; while(b<16&&(audio_manual?audio_cdesc[b]:audio_desc[b])!=c) b++; if(b==16){ evbad++; return; }
  uint32_t*w=(uint32_t*)audio_buf[b]; if(D[c].buffer!=(uint32_t)(uintptr_t)w) evbad++;
  int n=(uint16_t)w[0]; if(n!=(uint16_t)seq_out) wrong++; for(int i=0;i<48;i++) missed+=w[i]!=want[n&4095][i];
  seq_out=n+1; ev[c]=0; D[c].size&=0xffff&~FX3_DSCR_SIZE_BUFFER_OCCUPIED;
  if((sy>>24&63)!=0x3f){ if((sy>>24&63)!=DMA_SCK_IP(DMA_PIB_SCK(1))||(sy>>16&255)!=1||!(sy&FX3_DSCR_SYNC_EN_CONS_EVENT)) evbad++; pev[c]=1; }
  cons_d=D[c].chain&0xffff; }
static int bad;
static void run(const char*name,int late,int noirq,int loop,int stall,int errors,int batch,int rc){
  for(int seed=0;seed<20;seed++){ srand(seed); memset(ev,0,sizeof ev); memset(pev,0,sizeof pev); blocked=0; evbad=seq_in=seq_out=lost=wrong=missed=damaged=empty=0; err=errors; race=0; next_d=1;
    memset(audio_desc,0,sizeof audio_desc); memset(audio_cdesc,0,sizeof audio_cdesc); memset((void*)gpif_audio_stats,0,16); gpif_threads=0; gpif_thread_dma(1,1); prod_d=audio_desc[0]; cons_d=audio_cdesc[0]; race=rc;
    int pend=-1, st=0, irqs=0, late_in=0;
    for(int t=0;t<20000;t++){ /* 0.1 ms */ if(t==15000) late_in=seq_in;
      if(t%(10*batch)==0) for(int k=0;k<batch;k++){ notified=0; produce(); if(notified&&pend<0&&!noirq&&rand()%50) pend=late?rand()%late:0; }
      if(pend>=0&&pend--==0){ gpif_audio_service(); irqs++; }
      if(loop&&t%loop==0) gpif_audio_service();
      if(stall&&!st&&rand()%4000==0) st=rand()%stall; if(st) st--;
      if(!st&&t%10==5&&!(rc&&rand()%2)) host_poll(); }
    int held=seq_in-seq_out; int ok=!evbad&&!wrong&&!missed&&held<=GPIF_AUDIO_FIX_COUNT&&(stall||rc||late>=60||loop>=100||lost==0)&&(!errors||damaged>50)&&(int)gpif_audio_stats[1]==damaged-0;
    /* repairs still in the ring count as done: allow for packets not forwarded yet */
    if(!ok&&!evbad&&!wrong&&!missed&&held<=GPIF_AUDIO_FIX_COUNT&&abs((int)gpif_audio_stats[1]-damaged)<=GPIF_AUDIO_FIX_COUNT*48&&(stall||rc||late>=60||loop>=100||lost==0)) ok=1;
    if(seq_in-late_in<3*GPIF_AUDIO_FIX_COUNT) ok=0; /* Ring refilled several times: sound must still be flowing at the end, whatever was lost before. */
    bad+=!ok; if(seed==0||!ok) printf("%s %-44s in %d out %d lost %d repeated/order %d double %d errors %d repaired %u left %d empty polls %d\n",ok?"ok  ":"BAD ",name,seq_in,seq_out,lost,wrong,evbad,damaged,gpif_audio_stats[1],missed,empty);
    gpif_thread_dma(1,0); if(audio_manual) bad++; } }
int main(void){
  if(audio_mode!=1){ printf("BAD  the repair must be on by default\n"); bad++; } gpif_audio_mode(1);
  pib_div_x2=8;
  run("prompt interrupt",0,0,0,0,60,1,0); run("prompt interrupt, batches of 4",0,0,0,0,60,4,0);
  run("interrupt up to 3 ms late",30,0,0,0,60,1,0); run("batches of 4, up to 3 ms late",30,0,20,0,60,4,0);
  /* A full ring raises no more interrupts: the main loop restarts it, however slow (without it: silence). */
  run("interrupt up to 20 ms, main loop every 50 ms",200,0,500,0,60,4,0); run("main loop only, every 50 ms",0,1,500,0,60,4,0); run("no interrupt, main loop every 2 ms",0,1,20,0,60,4,0);
  run("host stalls up to 50 ms",5,0,10,500,60,4,0); run("host reads in the middle of the check",5,0,3,100,60,4,3);
  pib_div_x2=10; run("slow bus, no errors: nothing changed",0,0,0,0,0,1,0);
  int a=gpif_audio_stats[1]; bad+=a!=0;
  gpif_audio_mode(0); next_d=1; memset(audio_desc,0,sizeof audio_desc); memset(audio_cdesc,0,sizeof audio_cdesc); memset(ev,0,sizeof ev); memset(pev,0,sizeof pev); blocked=0; evbad=seq_in=seq_out=lost=wrong=missed=err=race=0; gpif_thread_dma(1,1); cons_d=prod_d=audio_desc[0];
  for(int t=0;t<500;t++){ produce(); gpif_audio_service(); host_poll(); } int z=audio_manual||evbad||wrong||missed||lost||seq_out!=500; bad+=z; if(z) printf("BAD  mode 0\n"); else printf("ok   mode 0: automatic DMA as before\n");
  /* on, off and on again on the same descriptors, stopped at any moment: each start must work */
  int w0=0; for(int k=0;k<300;k++){ int m=rand()%3; gpif_thread_dma(1,0); race=0; gpif_audio_mode(m); memset(ev,0,sizeof ev); memset(pev,0,sizeof pev); blocked=evbad=seq_in=seq_out=lost=wrong=missed=0; gpif_thread_dma(1,1);
    prod_d=audio_desc[0]; cons_d=m?audio_cdesc[0]:audio_desc[0]; int n=rand()%40; for(int t=0;t<n;t++){ produce(); gpif_audio_service(); if(rand()%4) host_poll(); } for(int t=0;t<40;t++){ host_poll(); gpif_audio_service(); }
    w0+=evbad||wrong||missed||seq_out!=seq_in||audio_manual!=(m!=0); }
  printf("%s repair switched on and off 300 times: %d problems, %d descriptors used\n",w0?"BAD ":"ok  ",w0,next_d-1); bad+=w0;
  return bad!=0; }
