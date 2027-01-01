#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fx3.h"
#undef reg_read
static uint32_t frame, uib; static uint32_t rr(uint32_t a){ return a==0xE0033428 ? frame : a==0xE0030000 ? uib : a==0xE0031C00 ? 0x10070000 : a; }
#undef reg_write
#define reg_read(a) rr((uint32_t)(a))
#define reg_write(a,v) ((void)(a),uib&=~(v))
static uint8_t A[65536],B[65536];
#define FLOG_COPY_A ((uintptr_t)A)
#define FLOG_COPY_B ((uintptr_t)B)
volatile uint32_t main_loops; void cache_clean_dcache_range(const volatile void*p,uint32_t n){(void)p;(void)n;}
#include "freezelog.c"
static void reset(void){memset(&log_,0,sizeof log_);dma_streak=status_streak=pending_streak=hdmi_ticks=hdmi_seen=answer_expected=trigger=saved=0;}
static void req(int ret,int status,int stall){frame+=8;main_loops+=10;flog_setup(0xa1,0x81,0x100,1,26);if(stall)flog_stall();else flog_ep0_done(0,ret);if(status)flog_status();}
static int bad; static void t(const char*n,int want){flog_service(); int ok=trigger==want&&saved==!!want; bad+=!ok; printf("%-4s %-38s trigger %d\n",ok?"ok":"BAD",n,trigger);}
int main(int c,char**v){(void)c;
  reset(); for(int i=0;i<5000;i++){req(0,1,0); if(i%7==0)req(0,0,1);} t("healthy, some stalls",0);
  reset(); for(int i=0;i<50;i++)req(0,1,0); for(int i=0;i<3;i++)req(-2,0,0); req(0,1,0); t("3 failures, then healthy",0); bad+=log_.regs_valid!=0;
  reset(); for(int i=0;i<50;i++)req(0,0,0); t("no status stages ever seen",0);
  reset(); for(int i=0;i<50;i++)req(0,1,0); for(int i=0;i<5;i++)req(0,0,0); t("answers never completed",FLT_NO_STATUS);
  reset(); for(int i=0;i<50;i++)flog_pending(i&1); t("pending now and then",0);
  reset(); for(int i=0;i<100;i++)flog_pending(1); t("request not noticed",FLT_PENDING);
  reset(); for(int i=0;i<1000;i++)flog_tick(1,0); t("HDMI never connected",0);
  reset(); flog_tick(1,1); for(int i=0;i<349;i++)flog_tick(1,0); flog_tick(1,1); t("HDMI out for under 10s",0);
  for(int i=0;i<350;i++)flog_tick(1,0); t("HDMI out for 10s",FLT_HDMI);
  reset(); flog_request(); t("asked from the Mac",FLT_REQUEST);
  reset(); for(int i=0;i<50;i++)req(0,1,0); uib=0x800; flog_service(); t("underrun repaired by the hardware",0); bad+=uib!=0;
  uib=0x1800; flog_service(); t("underrun not repaired",FLT_URUN); bad+=(log_.events[(log_.count-2)%512].event!=FL_URUN||log_.events[(log_.count-2)%512].a!=1); uib=0;
  reset(); for(int i=0;i<600;i++)req(0,1,0); flog(FL_COMMIT,2,83333); flog(FL_FLUSH,1,0x40000400); for(int i=0;i<4;i++)req(-2,0,0); t("answers not taken",FLT_DMA);
  uint32_t n=log_.count; flog(1,0,0); bad+=n!=log_.count; bad+=memcmp(A,B,sizeof log_)!=0;
  FILE*f=fopen(v[1],"wb"); fwrite(A,1,sizeof log_,f); fclose(f); printf("size %zu, fits %d\n",sizeof log_,sizeof log_<0x8000); return bad; }
