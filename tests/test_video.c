#include <stdio.h>
#include <string.h>
#include "uvc.c"
#include "usb_desc.h"
static struct it6802_status st; static uint32_t period; static struct fpga_video last; static int batch,div_;
void gpif_clock(int d,int dr){(void)dr;div_=d;}
int fpga_csr_write(uint32_t a,uint32_t v){(void)a;(void)v;return 0;} int fpga_csr_read(uint32_t a,uint32_t*v){(void)a;*v=0;return 0;}
void fpga_stream_start(const struct fpga_video*v){last=*v;} void fpga_stream_stop(void){} void fpga_gpif_control(int v,int a,int b){(void)v;(void)a;batch=b;} void fpga_audio_control(int e,int t){(void)e;(void)t;}
uint32_t fpga_hdmi_frame_period(void){return period;} const struct it6802_status*it6802_get_status(void){return &st;}
int gpif_stream_running(void){return 0;} void gpif_stream_start(int v,int a){(void)v;(void)a;} void gpif_thread_restart(int t,int e){(void)t;(void)e;}
int usb_ep0_in(const volatile void*b,uint16_t l){(void)b;(void)l;return 0;} int usb_ep0_out(volatile void*b,uint16_t l){(void)b;return l;} void delay_us(uint32_t u){(void)u;}
struct sdram_status sdram_status={.state=SDRAM_STATE_OK}; static int bad;
static int fmt=3; static void t(const char*n,int fi,uint32_t iv,int w,int h,int ht,int vt,int fps,int cs,int ef,int ehdmi,int eswap,int ediv){
  st=(struct it6802_status){.stable=1,.htotal=ht,.hactive=w,.vtotal=vt,.vactive=h,.colorspace=cs}; period=fps?100000000u/fps:0;
  memset(&commit,0,sizeof commit); commit.bFormatIndex=fmt; commit.bFrameIndex=fi; commit.dwFrameInterval=iv; uvc_probe_fixup(&commit); streaming=1; streams_apply(1,0);
  int ok=(int)last.fps==ef&&last.hdmi==ehdmi&&last.c_swap==eswap&&last.nv12==(fmt==3)&&div_==ediv; int unused=(!last.hdmi?10:last.width>2560||(last.width==1920&&last.fps==120)?8:last.width==2560&&last.fps==60?9:10); bad+=!ok;
  printf("%-4s %-26s -> %dx%d@%d hdmi %d swap %d audio batch %d size %u bus %.1f MHz\n",ok?"ok":"BAD",n,last.width,last.height,last.fps,last.hdmi,last.c_swap,batch,commit.dwMaxVideoFrameSize,806.4/div_);}
int main(int c,char**v){
  t("4K30",1,333333,3840,2160,4400,2250,30,2,30,1,0,8); t("4K asked at 60",1,166666,3840,2160,4400,2250,30,2,30,1,0,8);
  t("1080p60 YCbCr",2,166666,1920,1080,2200,1125,60,2,60,1,1,10); t("1080p60 RGB",2,166666,1920,1080,2200,1125,60,0,60,1,0,10);
  t("1080p120",2,83333,1920,1080,2200,1125,120,2,120,1,0,8); t("1440p60",3,166666,2560,1440,2720,1481,60,2,60,1,1,9);
  t("1440p asked at 120",3,83333,2560,1440,2720,1481,60,2,60,1,1,9); t("4K signal, 1080p asked",2,166666,3840,2160,4400,2250,30,2,60,0,0,10);
  t("720p120 RGB",4,83333,1280,720,1650,750,120,0,120,1,0,10); t("720p120 YCbCr",4,83333,1280,720,1650,750,120,2,120,1,1,10); t("720p60 RGB",4,166666,1280,720,1650,750,60,0,60,1,0,10); t("1080p signal, 720p asked",4,83333,1920,1080,2200,1125,60,0,120,0,0,10);
  /* Frame rate asked for and sent by the source differ: the source's counts. */
  t("1440p60, 30 asked",3,333333,2560,1440,2720,1481,60,2,30,1,1,9); t("1080p60, 120 asked",2,83333,1920,1080,2200,1125,60,0,120,1,0,10); t("1080p120, 60 asked",2,166666,1920,1080,2200,1125,120,0,60,1,0,8); t("1440p30, 60 asked",3,166666,2560,1440,2720,1481,30,0,60,1,0,10);
  t("1440p59, 60 asked",3,166666,2560,1440,2720,1481,59,0,60,1,0,9); t("1440p, rate unknown, 30 asked",3,333333,2560,1440,2720,1481,0,0,30,1,0,9); t("no such rate (1000 fps)",2,166666,1920,1080,2200,1125,1000,0,60,1,0,8);
  fmt=1; t("YUY2 1080p60",1,166666,1920,1080,2200,1125,60,0,60,1,0,10); t("YUY2 1080p120, 60 asked",1,166666,1920,1080,2200,1125,120,0,60,1,0,8); fmt=3;
  uvc_set_c_swap(2); t("1440p60 forced swap",3,166666,2560,1440,2720,1481,60,2,60,1,1,9); uvc_set_c_swap(1); t("1080p60 forced natural",2,166666,1920,1080,2200,1125,60,2,60,1,0,10);
  uvc_set_c_swap(0); uvc_set_clock(12,2); streams_apply(1,0); bad+=div_!=12; uvc_set_clock(7,0); streams_apply(1,0); bad+=div_!=(period<1250000?8:10); uvc_set_clock(0,0); streaming=0; streams_apply(1,1); bad+=div_!=10;
  for(int s=0;s<2;s++){const uint8_t*d=usb_desc_get(2,0,s?USB_SUPER_SPEED:USB_HIGH_SPEED); FILE*f=fopen(v[1+s],"wb"); fwrite(d,1,usb_desc_length(d),f); fclose(f);} (void)c; return bad; }
