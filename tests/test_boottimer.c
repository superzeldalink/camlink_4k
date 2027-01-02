/* Boot timer start (fx3.c, boottimer.inc) against the always-on registers: writes land after a few 32kHz cycles,
 * TIMER0 only while the timer is disabled. Two readings of the chip: reads return the landed or the last written
 * value. Must never end with the FIQ enabled and the timer about to expire. */
#include <stdio.h>
#include <string.h>
#include "fx3.h"
#include "bootguard.h"
#include <rdb/gctl.h>
#include <rdb/vic.h>
#undef reg_read
#undef reg_write
struct reg { uint32_t v,next; double at; } ; static struct reg cs,tm; static double us,acc; static int shadow,intr,dead; static uint32_t vic; static double lat;
struct boot_trace boot_trace; void boot_trace_save(void){}
static void step(double d){ for(;d>0;d-=10){ double k=d<10?d:10; us+=k;
  if(tm.at&&us>=tm.at){ tm.at=0; if((cs.v&3)==3) tm.v=tm.next; }
  if(cs.at&&us>=cs.at){ cs.at=0; if(cs.next&4) intr=0; cs.v=cs.next&~4u; }
  if((cs.v&3)==1&&!dead){ acc+=k*.032768; while(acc>=1){ acc-=1; if(tm.v) tm.v--; if(!tm.v) intr=1; } } } }
static uint32_t rd(uint32_t a){ step(.1); if(a==FX3_GCTL_WATCHDOG_CS) return ((shadow&&cs.at?cs.next:cs.v)&~4u)|(intr?4:0); if(a==FX3_GCTL_WATCHDOG_TIMER0) return shadow&&tm.at?tm.next:tm.v; return vic; }
static void wr(uint32_t a,uint32_t v){ step(.1); if(a==FX3_GCTL_WATCHDOG_CS){ cs.next=v; cs.at=us+lat; } else if(a==FX3_GCTL_WATCHDOG_TIMER0){ tm.next=v; tm.at=us+lat; } else if(a==FX3_VIC_INT_CLEAR) vic&=~v; else if(a==FX3_VIC_INT_ENABLE) vic|=v; }
#define reg_read(a) rd((uint32_t)(a))
#define reg_write(a,v) wr((uint32_t)(a),(uint32_t)(v))
void delay_us(uint32_t u){ step(u); }
#include "boottimer.inc"
int main(void){ int bad=0,armed=0,n=0; for(shadow=0;shadow<2;shadow++) for(int mode=0;mode<4;mode++) for(int left=0;left<3;left++) for(int st=0;st<2;st++) for(int l=0;l<3;l++) for(dead=0;dead<2;dead++){
    memset(&cs,0,sizeof cs); memset(&tm,0,sizeof tm); vic=0; cs.v=mode; tm.v=left==0?0:left==1?100000:~0u; intr=st; lat=l==0?30:l==1?92:150; us=acc=0;
    boot_watchdog_start(10*32768); double t0=us; int on=vic!=0, early=0; for(int i=0;i<900;i++){ step(10000); if(intr&&vic) early=1; } int late=0; for(int i=0;i<300;i++){ step(10000); if(intr&&vic) late=1; }
    n++; bad+=early||(on&&!dead&&!late); armed+=on&&late; (void)t0; }
  printf("boot timer: %d power up states, %d early or missing resets, armed in %d of %d with a working clock\n",n,bad,armed,n/2); return bad||armed!=n/2; }
