/* Model of the video endpoint during a switch: the host keeps reading (bursts of 40us) unless the endpoint is
 * paused; the data feed cut while a burst is on the wire is an underrun. Simplified: it checks the order, not the chip. */
#include <stdio.h>
#include <string.h>
#include "fx3.h"
#include "gpif.h"
#include "usb_desc.h"
#include <rdb/uib.h>
#include <rdb/dma.h>
#undef reg_read
#undef reg_write
static uint32_t mem[65536]; static uint32_t now,burst_end; static int urun,cuts;
#define IDX(a) ((((uint32_t)(a)>>2)*2654435761u)>>16)
#define CS1 (FX3_PROT_EPI_CS1+(USB_DESC_EP_STREAM<<2))
#define SCK (DMA_UIB_SCK(USB_DESC_EP_STREAM)+FX3_SCK_STATUS)
static uint32_t cs1,cs2,sck;
static uint32_t *loc(uint32_t a){ return a==CS1?&cs1:a==SCK?&sck:&mem[IDX(a)]; }
static void host(void){ if(now>=burst_end && !(cs1&2) && (sck>>31)) burst_end=now+40; }
static uint32_t rd(uint32_t a){ if(a==SCK) return (sck&~FX3_SCK_STATUS_ENABLED)|((sck>>31)?FX3_SCK_STATUS_ENABLED:0); return *loc(a); }
static void wr(uint32_t a,uint32_t v){ host(); if(a==SCK && (sck>>31) && !(v>>31)){ cuts++; if(now<burst_end) urun=1; } *loc(a)=v; host(); }
#define reg_read(a) rd((uint32_t)(a))
#define reg_write(a,v) wr((uint32_t)(a),(uint32_t)(v))
void delay_us(uint32_t u){ while(u--){ now++; host(); } }
#include "switch_src.inc"
static int run(int phase,int seq){ memset(mem,0,sizeof mem); cs1=1; sck=0; now=burst_end=0; urun=cuts=0; gpif_running=1; gpif_threads=0;
  gpif_thread_dma(0,1); delay_us(1000+phase);
  if(seq==0) gpif_thread_restart(0,1); else if(seq==1) gpif_thread_restart(0,0); else { usb_reset_in_ep(USB_DESC_EP_STREAM); delay_us(50); gpif_thread_restart(0,0); gpif_thread_restart(0,1); }
  int stuck=(cs1&2)!=0, off=(seq!=1)&&!(sck>>31); return urun|stuck<<1|off<<2|(!cuts)<<3; }
int main(void){ int n[3]={0},other=0; for(int s=0;s<3;s++)for(int p=0;p<80;p++){int r=run(p,s); n[s]+=r&1; other+=r>>1;}
  printf("video cut in a packet: restart %d/80, stop %d/80, clear+stop+start %d/80; left paused/off: %d\n",n[0],n[1],n[2],other); return n[0]||n[1]||n[2]||other; }
