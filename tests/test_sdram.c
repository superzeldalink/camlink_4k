/* sdram.c against a DRAM model of the unit: delays 1-4 pass, delays 5-7 desync the read path, reads at delay 0 resync it. */
#include <stdio.h>
#include <string.h>
#include "sdram.c"
static uint32_t reg[0x10000/4], mem[64][4]; static int dly[2], sel_, lost[2], pend_col, bist_good, col;
void delay_us(uint32_t u){(void)u;} void fpga_watchdog_kick(void){}
int fpga_csr_write(uint32_t a,uint32_t v){
  if(a==CSR_DDRPHY_DLY_SEL)sel_=v;
  for(int m=0;m<2;m++)if(sel_>>m&1){ if(a==CSR_DDRPHY_RDLY_DQ_RST)dly[m]=0; if(a==CSR_DDRPHY_RDLY_DQ_INC)dly[m]++; if(a==CSR_DDRPHY_RDLY_DQ_BITSLIP_RST)reg[9000+m]=0; if(a==CSR_DDRPHY_RDLY_DQ_BITSLIP)reg[9000+m]++; }
  reg[a/4]=v;
  for(int p=0;p<4;p++) if(a==pi_command_issue[p]){ uint32_t c=reg[pi_command[p]/4],ad=reg[pi_address[p]/4]/8%64;
    if(c==(DFII_COMMAND_CAS|DFII_COMMAND_WE|DFII_COMMAND_CS|DFII_COMMAND_WRDATA)&&p==SDRAM_WRPHASE)for(int n=0;n<4;n++)mem[ad][n]=reg[pi_wrdata[n]/4];
    if(c==(DFII_COMMAND_CAS|DFII_COMMAND_CS|DFII_COMMAND_RDDATA)&&p==SDRAM_RDPHASE){ int ok[2];
      for(int m=0;m<2;m++){ if(dly[m]>=5)lost[m]=1; if(dly[m]==0)lost[m]=0; ok[m]=!lost[m]&&dly[m]>=1&&dly[m]<=4&&!reg[9000+m]&&!(reg[CSR_DDRPHY_RATE/4]>>1&1); }
      for(int n=0;n<4;n++)reg[pi_rddata[n]/4]=mem[ad][n]^(ok[0]?0:0x00a500a5)^(ok[1]?0:0x5a005a00); } }
  if(a==CSR_SDRAM_CHECKER_START)bist_good=!lost[0]&&!lost[1]&&dly[0]>=1&&dly[0]<=4&&dly[1]>=1&&dly[1]<=4&&reg[CSR_DDRPHY_RATE/4]==1;
  return 0;}
int fpga_csr_read(uint32_t a,uint32_t*v){ *v=reg[a/4]; if(a==CSR_SDRAM_CHECKER_DONE||a==CSR_SDRAM_GENERATOR_DONE)*v=1; if(a==CSR_SDRAM_CHECKER_ERRORS)*v=bist_good?0:65536; return 0;}
int main(void){ int r=sdram_init(); printf("%s attempts %d delay %d,%d window %d,%d rate %d\n",r?"FAILED":"OK",sdram_status.attempts,sdram_status.delay[0],sdram_status.delay[1],sdram_status.window[0],sdram_status.window[1],sdram_status.rate); return r!=0; }
