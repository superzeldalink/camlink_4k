#include <stdio.h>
#include <string.h>
#include "it6802.c"
static uint8_t flag; static uint32_t smp,sil; static int resets,csr_err;
int i2c_write(uint8_t a,const uint8_t*p,uint8_t pl,const uint8_t*d,uint16_t l){(void)a;(void)pl;(void)l; if(p[0]==REG_RST_CTRL&&d[0]==RST_AUDIO)resets++; return 0;}
int i2c_read(uint8_t a,const uint8_t*p,uint8_t pl,uint8_t*d,uint16_t l){(void)a;(void)pl; memset(d,0,l); if(p[0]==REG_AUD_STATUS)d[0]=flag?0x0f:0x07; return 0;}
int fpga_csr_write(uint32_t a,uint32_t v){(void)a;(void)v;return 0;}
int fpga_csr_read(uint32_t a,uint32_t*v){ if(csr_err)return -1; *v=a==CSR_AUDIO_SAMPLES?smp:sil; return 0;}
void delay_us(uint32_t u){(void)u;}
static int run(int ds,int dq,int flicker){ flag=0; for(int i=0;i<4;i++){it6802_update_audio(); smp+=ds; sil+=dq;} resets=0; for(int i=0;i<40;i++){ flag=flicker?(i%4==0):1; it6802_update_audio(); smp+=ds; sil+=dq; } return resets; }
int main(void){ int a=run(2400,0,1),b=run(2400,2400,0),c=run(0,0,0); csr_err=1; int d=run(2400,0,0);
  printf("resets: flicker with sound %d, silent restart %d, stream off %d, register errors %d\n",a,b,c,d); return !(a==0&&b==1&&c==1&&d==1); }
