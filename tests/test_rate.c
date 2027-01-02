/* it6802_track_changes(): active streams re-evaluated once per settled change, the frame rate included. */
#include <stdio.h>
#include "it6802.c"
static uint32_t period; static int bad;
uint32_t fpga_hdmi_frame_period(void){ return period; }
int fpga_csr_read(uint32_t a,uint32_t*v){ (void)a; *v=0; return 0; } int fpga_csr_write(uint32_t a,uint32_t v){ (void)a;(void)v; return 0; }
int i2c_write(uint8_t a,const uint8_t*p,uint8_t n,const uint8_t*d,uint16_t l){ (void)a;(void)p;(void)n;(void)d;(void)l; return -1; }
int i2c_read(uint8_t a,const uint8_t*p,uint8_t n,uint8_t*d,uint16_t l){ (void)a;(void)p;(void)n;(void)d;(void)l; return -1; }
void delay_us(uint32_t u){ (void)u; } void uvc_audio_resync(void){} 
static void t(const char*n,uint32_t want){ uint32_t g=status.generation; for(int i=0;i<12;i++) it6802_track_changes(); int ok=status.generation-g==want; bad+=!ok; printf("%-4s %-52s %u restart(s)\n",ok?"ok":"BAD",n,status.generation-g); }
int main(void){
  status.stable=1; status.hactive=1920; status.vactive=1080; period=0; t("signal, rate not measured yet",1);
  period=1666667; t("rate measured: 60",1); t("nothing changes",0);
  uint32_t g=status.generation; for(int i=0;i<500;i++){ period=i%2?1668335:1666000; it6802_track_changes(); } bad+=status.generation!=g; printf("%-4s %-52s\n",status.generation==g?"ok":"BAD","59.94 and 60.02 in turn");
  g=status.generation; for(int i=0;i<500;i++){ period=i%7?1666667:0; it6802_track_changes(); } bad+=status.generation!=g; printf("%-4s %-52s\n",status.generation==g?"ok":"BAD","one failed measurement in 7");
  period=833333; t("60 to 120, same size, loss not seen",1); period=1666667; t("back to 60",1); period=3333333; t("to 30",1);
  status.stable=0; t("signal lost",1); status.stable=1; period=1666667; t("signal back",1);
  return bad; }
