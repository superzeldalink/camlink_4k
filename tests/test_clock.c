/* gpif_clock(): divider only changed with the clock stopped, no PIB/GPIF register access meanwhile, interrupts off, restarted. */
#include <stdio.h>
#include <string.h>
#include "fx3.h"
#include "gpif.h"
#include "usb_desc.h"
#include <rdb/uib.h>
#include <rdb/gctl.h>
#include <rdb/pib.h>
#include <rdb/dma.h>
#undef reg_read
#undef reg_write
#define EN FX3_GCTL_PIB_CORE_CLK_CLK_EN
static uint32_t clk,ds,bad,stops,stopped_us; static int test;
static uint32_t rd(uint32_t a){ if(a==FX3_GCTL_PIB_CORE_CLK) return clk; if(a==FX3_GCTL_DS) return ds; if((a>>16)==0xE001&&test&&!(clk&EN)) bad|=1; return a==FX3_PIB_POWER?~0u:0; }
static void wr(uint32_t a,uint32_t v){ if(a==FX3_GCTL_PIB_CORE_CLK){ if(((clk^v)&0x7ff)&&(clk&EN)) bad|=2; if(((clk^v)&0x7ff)&&(v&EN)) bad|=4; if((clk&EN)&&!(v&EN)) stops++; clk=v; } else if(a==FX3_GCTL_DS) ds=v; else if((a>>16)==0xE001&&test&&!(clk&EN)) bad|=1; }
#define reg_read(a) rd((uint32_t)(a))
#define reg_write(a,v) wr((uint32_t)(a),(uint32_t)(v))
void delay_us(uint32_t u){ if(test&&!(clk&EN)) stopped_us+=u; }
#include "switch_src.inc"
int main(void){ int f=0; ds=0x2aaaa;
  for(int d=8;d<=16;d++) for(int e=8;e<=16;e++){ gpif_running=0; test=0; gpif_clock(d,0); pib_start(pib_div_x2); uint32_t c0=clk; gpif_running=1; test=1; stops=stopped_us=bad=0; gpif_clock(e,0);
    uint32_t want=EN|(3UL<<FX3_GCTL_PIB_CORE_CLK_SRC_SHIFT)|((e>>1)-1)|((e&1)?FX3_GCTL_PIB_CORE_CLK_HALFDIV:0);
    if(bad||clk!=want||stops!=(d!=e)||stopped_us>5||!(c0&EN)){ f++; printf("BAD %d->%d bad %u clk %08x want %08x stops %u\n",d,e,bad,clk,want,stops);} }
  uint32_t c=clk; gpif_clock(7,0); gpif_clock(17,0); gpif_clock(0,5); f+=clk!=c||ds!=0x2aaaa; gpif_clock(0,4); f+=ds!=0x2aaab; gpif_clock(0,1); f+=ds!=0x2aaa8;
  printf("bus clock: 81 changes, stopped at most 2 us, %d problems\n",f); return f!=0; }
