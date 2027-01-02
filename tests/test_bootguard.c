/* Boot guard: bootguard.c and spi_flash.c against a simulated flash chip (pin level), boot ROM, boot timer and
 * hosts. Every start is a child process (fresh .bss), the flash and the SRAM are shared. main() itself is
 * replaced by start() below, in the same order (checked by run.sh). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include "fx3.h"
#include <rdb/gpio.h>
#undef reg_read
#undef reg_write
static uint32_t rd(uint32_t a); static void wr(uint32_t a,uint32_t v);
#define reg_read(a) rd((uint32_t)(a))
#define reg_write(a,v) wr((uint32_t)(a),(uint32_t)(v))
enum { RESET=10, POWER=11, RUNNING=12 };
static struct shared { uint8_t flash[0x400000], sram[4096]; long ops, cut, bad; double total; int erases[64]; double boot_ms,dram_ms,loops_ms; } *w; static double B=3400,D=2400,L=205; /* Measured on the card. */
static double now, deadline=-1, unplug=1e9;
static void tick(double ms){ now+=ms; if(now>=unplug){ w->total+=now; _exit(POWER); } if(deadline>=0&&now>=deadline){ w->total+=now; ((uint32_t*)w->sram)[4]++; _exit(RESET); } }
void delay_us(uint32_t u){ tick(u/1000.); }
/* Flash chip. */
static int clk_,cs_=1,mosi,miso,nbits,wel; static uint32_t sh; static uint8_t buf[300]; static int nb; static double busy_until;
static void op(uint32_t block){ w->ops++; if(block!=0&&block!=0x3e) w->bad++; }
static int cut_now(void){ return w->cut&&w->ops==w->cut; }
static void chip_byte(uint8_t b){ if(nb<300) buf[nb]=b; nb++; }
static uint32_t addr_(void){ return (buf[1]<<16|buf[2]<<8|buf[3])&0x3fffff; }
static uint8_t chip_out(void){ if(buf[0]==5) return now<busy_until; if(buf[0]==3&&nb>=4) return w->flash[(addr_()+nb-4)&0x3fffff]; return 0xff; }
static void chip_end(void){ if(!nb||now<busy_until) return;
  if(buf[0]==6) wel=1;
  if(buf[0]==2&&wel&&nb>4){ uint32_t a=addr_(); op(a>>16); int cut=cut_now(); for(int i=0;i<nb-4;i++){ uint8_t d=buf[4+i]; if(cut) d|=rand(); w->flash[(a&~255u)|((a+i)&255)]&=d; } wel=0; busy_until=now+.7; if(cut) _exit(POWER); }
  if(buf[0]==0xd8&&wel){ uint32_t a=addr_()&~0xffffu; op(a>>16); w->erases[a>>16]++; int cut=cut_now(); for(int i=cut&&rand()%4?4096:0;i<65536;i++) if(!cut) w->flash[a+i]=0xff; else w->flash[a+i]|=rand()&rand(); wel=0; busy_until=now+500; if(cut) _exit(POWER); } }
static uint32_t rd(uint32_t a){ return a==FX3_GPIO_SIMPLE+(55<<2)&&miso?FX3_GPIO_SIMPLE_IN_VALUE:0; }
static void wr(uint32_t a,uint32_t v){ int p=(a-FX3_GPIO_SIMPLE)>>2, h=!!(v&FX3_GPIO_SIMPLE_OUT_VALUE); static int out;
  if(p==54){ if(h&&!cs_) chip_end(); if(!h&&cs_){ nb=nbits=0; } cs_=h; }
  if(p==56) mosi=h;
  if(p==53&&!cs_){ if(h&&!clk_){ if(nbits==0&&nb) out=chip_out(); miso=(out>>(7-nbits))&1; sh=sh<<1|mosi; if(++nbits==8){ chip_byte(sh); nbits=0; } } }
  if(p==53) clk_=h; }
void gpio_setup_output(uint8_t n,uint8_t v){ wr(FX3_GPIO_SIMPLE+(n<<2),v?FX3_GPIO_SIMPLE_OUT_VALUE:0); } void gpio_setup_input(uint8_t n){ (void)n; }
void gctl_hard_reset(void){ w->total+=now; _exit(RESET); }
int boot_watchdog_start(uint32_t t){ deadline=now+t/32.768; return 0; } void boot_watchdog_stop(void){ deadline=-1; }
void cache_clean_dcache_range(const volatile void*p,uint32_t n){ (void)p;(void)n; }
#define BOOT_TRACE_PTR ((struct boot_trace *)w->sram)
#include "spi_flash.c"
#include "bootguard.c"
enum host { GOOD, SLOW, NEVER, NOBODY, HANG, HANG_USB, CRASH };
static uint8_t image[65536];
static int start(enum host h,double off){ unplug=off; srand(w->ops*7+w->cut);
  boot_trace_init(); boot_watchdog_start(10*32768); spi_flash_init(); uint32_t t=boot_guard_start(); boot_watchdog_start(t);
  if(h==HANG) for(;;) tick(10);
  tick(w->boot_ms); if(h==HANG_USB) for(;;) tick(10);
  double t0=now, loops=0; int armed=1, dram=0;
  for(;;){ if(!dram){ dram=1; tick(w->dram_ms); } tick(10); loops+=w->loops_ms*10; double s=now-t0; int seen=h==GOOD||h==CRASH?s>300:h==SLOW||h==NEVER?s>500:0, conf=h==GOOD||h==CRASH?s>600:h==SLOW?s>25000:0;
    if(conf&&armed){ boot_watchdog_stop(); armed=0; }
    boot_guard_service(conf,seen,1,loops);
    if(h==CRASH&&s>w->dram_ms+1500){ w->total+=now+4000; _exit(RESET); } /* FPGA watchdog. */
    if(s>4000000){ w->total+=now; _exit(RUNNING); }
    if(boot_trace.step==BOOT_CONFIRMED) _exit(RUNNING); } }
/* Signature without the right content: not relied on, whatever the boot ROM does then. */
static int doubtful; static int rom(void){ int same=!memcmp(w->flash,image,65536); if(!same&&w->flash[0]=='C'&&w->flash[1]=='Y') doubtful++; return same; }
static int run(enum host h,double off){ pid_t p=fork(); if(!p) start(h,off); int s; waitpid(p,&s,0); if(!WIFEXITED(s)||WEXITSTATUS(s)<RESET){ printf("child died\n"); exit(1); } return WEXITSTATUS(s); }
static void fresh(void){ memset(w,0,sizeof *w); w->boot_ms=B; w->dram_ms=D; w->loops_ms=L; memset(w->flash,0xff,sizeof w->flash); memcpy(w->flash,image,65536); memset(w->flash+0x100000,0x55,0x1000); w->flash[0x3f0000]=7; for(int i=0;i<4096;i++) w->sram[i]=rand(); }
/* One plug in: resets until it runs, waits, loses power or is in the bootloader (0). */
static int starts; static int plug(enum host h,double off,int keep_sram){ if(!keep_sram) for(int i=0;i<4096;i++) w->sram[i]=rand();
  for(int i=0;i<200;i++){ if(!rom()) return 0; starts++; int r=run(h,off); if(r!=RESET) return r; } printf("BAD  endless restarts\n"); exit(1); }
static int bad; static void t(const char*n,int ok){ bad+=!ok; printf("%-4s %-66s starts %d, %.0f s\n",ok?"ok":"BAD",n,starts,w->total/1000); starts=0; }
static uint8_t last(void){ int i=0; while(i<65536&&w->flash[0x3e0000+i]!=0xff)i++; return i?w->flash[0x3e0000+i-1]:0xff; }
static int nohost(int n){ for(int i=0;i<n;i++) if(w->flash[0x3e0000+i]!=3) return 0; return w->flash[0x3e0000+n]==0xff; }
static int others(void){ for(int i=0;i<0x1000;i++) if(w->flash[0x100000+i]!=0x55) return 0; return w->flash[0x3f0000]==7&&!w->bad; }
int main(void){ w=mmap(0,sizeof *w,PROT_READ|PROT_WRITE,MAP_SHARED|MAP_ANON,-1,0); for(int i=0;i<65536;i++) image[i]=i<32000?rand():0xff; image[0]='C'; image[1]='Y';
  int r,ok;
  fresh(); r=plug(GOOD,1e9,0); t("normal start",r==RUNNING&&starts==1&&last()==0&&others()&&w->ops==2);
  fresh(); for(int i=0;i<300;i++) if(plug(GOOD,1e9,0)!=RUNNING) break; t("300 normal starts, never erased",rom()&&starts==300&&!w->erases[0]&&!w->erases[0x3e]);
  fresh(); r=plug(NEVER,1e9,0); t("never configured: ends in recovery mode by itself",r==0&&starts==9&&others());
  fresh(); r=plug(HANG,1e9,0); t("hangs early: ends in recovery mode",r==0&&others());
  fresh(); r=plug(HANG_USB,1e9,0); t("hangs at the USB start: ends in recovery mode",r==0&&others());
  fresh(); r=plug(CRASH,1e9,0); t("crashes right after being configured: ends in recovery mode",r==0&&others());
  fresh(); ok=1; for(int i=0;i<7;i++) ok&=plug(NEVER,8000,0)==POWER; ok&=plug(GOOD,1e9,0)==RUNNING&&last()==0; for(int i=0;i<7;i++) ok&=plug(NEVER,8000,0)==POWER; t("7 failures, a good start, 7 failures: kept",ok&&rom());
  fresh(); r=plug(SLOW,1e9,0); t("host needing 25 s: works, kept",r==RUNNING&&rom()&&last()==0);
  fresh(); r=plug(NOBODY,1e9,0); t("charger for over an hour: waits, kept",r==RUNNING&&rom()&&starts==4&&nohost(4));
  for(int k=0;k<4;k++){ L=(double[]){130,160,285,400}[k]; fresh(); r=plug(NOBODY,1e9,0); char n[80]; sprintf(n,"charger, main loop at %.0fk/s: no start counted as failed",L); t(n,r==RUNNING&&rom()&&starts==4&&nohost(4)); } L=205;
  B=4200; D=3500; fresh(); r=plug(NOBODY,1e9,0); t("charger, slow start (4.2 s + 3.5 s): no start counted as failed",r==RUNNING&&nohost(4)); B=3400;
  D=14000; fresh(); ok=1; for(int i=0;i<12;i++) ok&=plug(NOBODY,90000,0)==POWER; ok&=plug(GOOD,1e9,0)==RUNNING; t("video memory failing for 14 s, 12 times on a charger: kept",ok&&rom()); D=2400;
  fresh(); ok=1; for(int i=0;i<15;i++) ok&=plug(NOBODY,60000,0)==POWER; ok&=plug(GOOD,1e9,0)==RUNNING; t("15 times on a charger, then a computer: works",ok&&rom()&&last()==0);
  fresh(); for(r=1,ok=0;r&&ok<100;ok++) r=plug(NOBODY,60000,0); printf("     USB never works: recovery after %d replugs\n",ok); t("USB never sees any host: recovery by replugging",!r&&ok<=24);
  fresh(); for(r=1,ok=0;r&&ok<100;ok++) r=plug(GOOD,3000,0); printf("     unplugged after 3 s: recovery at plug %d\n",ok); t("by hand: 8 quick unplugs, then plugged",!r&&ok==9);
  /* New image after a recovery: counts from 0. */
  memcpy(w->flash,image,65536); r=plug(GOOD,1e9,0); t("image written again after a recovery: works",r==RUNNING&&starts==1);
  fresh(); memset(w->flash+0x3e0000,0,65536); r=plug(GOOD,1e9,0); t("full log: erased, works",r==RUNNING&&others()&&w->erases[0x3e]==1&&last()==0);
  fresh(); memset(w->flash+0x3e0000,0,65536); r=plug(NEVER,1e9,0); t("full log, never configured: recovery",r==0&&others());
  for(int i=0,n=0;i<200;i++){ fresh(); int k=rand()%3; for(int j=0;j<65536;j++) w->flash[0x3e0000+j]=k==0?rand():k==1?0x0f:0x03; r=plug(NEVER,1e9,0); n+=r==0; if(i==199) t("200 damaged logs, never configured: recovery",n==200); }
  /* Firmware in RAM, boot block blank: no flash write at all. */
  fresh(); memset(w->flash,0xff,65536); r=run(GOOD,1e9); starts=1; t("loaded to RAM, blank boot block: flash not written",r==RUNNING&&!w->ops);
  /* Power cut at every flash write of a firmware that never works, then left plugged in. */
  fresh(); plug(NEVER,1e9,0); long n=w->ops; starts=0; int good=0; 
  for(long c=1;c<=n;c++){ fresh(); w->cut=c; r=plug(NEVER,1e9,0); if(r!=POWER) break; w->cut=0; r=plug(NEVER,1e9,0); good+=r==0&&others()&&!doubtful; }
  doubtful=0; for(int i=0;i<40;i++){ fresh(); w->cut=n-i%3; srand(i); w->sram[0]=i; plug(NEVER,1e9,0); rom(); } int d1=doubtful; starts=0;
  printf("     %ld writes, cut at each\n",n); t("power cut at any write: still ends in recovery",good==n);
  fresh(); plug(GOOD,1e9,0); n=w->ops; good=0; starts=0; for(long c=1;c<=n;c++){ fresh(); w->cut=c; plug(GOOD,1e9,0); w->cut=0; r=plug(GOOD,1e9,0); good+=r==RUNNING&&rom()&&last()==0; } t("power cut at any write of a good start: works next time",good==n);
  t("the erase never leaves a half image with a valid signature",!d1);
  return bad; }
