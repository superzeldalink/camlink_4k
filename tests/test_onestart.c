/* ONE_START test build: started from the flash once, gone before anything else can go wrong. */
#define ONE_START
#define main guard_main
#include "test_bootguard.c"
#undef main
static int blank0(void){ for(int i=0;i<65536;i++) if(w->flash[i]!=0xff) return 0; return 1; }
int main(void){ w=mmap(0,sizeof *w,PROT_READ|PROT_WRITE,MAP_SHARED|MAP_ANON,-1,0); for(int i=0;i<65536;i++) image[i]=i<32000?rand():0xff; image[0]='C'; image[1]='Y';
  int r,ok; (void)guard_main;
  fresh(); r=plug(GOOD,1e9,0); t("one start: runs, boot block blank, log good",r==RUNNING&&starts==1&&blank0()&&last()==0&&others()); r=plug(GOOD,1e9,0); t("next plug: recovery mode",r==0);
  enum host h[]={NEVER,NOBODY,HANG,HANG_USB,CRASH}; const char*n[]={"never configured","charger","hangs after the guard","hangs at the USB start","crashes"};
  for(int i=0;i<5;i++){ fresh(); r=plug(h[i],60000,0); ok=blank0(); r=plug(GOOD,1e9,0); char s[80]; sprintf(s,"%s: recovery mode, 1 start at most",n[i]); t(s,ok&&r==0&&starts<=1&&others()); }
  fresh(); plug(GOOD,1e9,0); long k=w->ops; int good=0; starts=0;
  for(long c=1;c<=k;c++){ fresh(); w->cut=c; plug(GOOD,1e9,0); w->cut=0; r=plug(GOOD,1e9,0); if(r==RUNNING) r=plug(GOOD,1e9,0); good+=r==0&&others()&&!doubtful; }
  printf("     %ld writes, cut at each\n",k); t("power cut at any write: recovery mode at the latest one start later",good==k);
  for(int i=0;i<200;i++){ fresh(); for(int j=0;j<65536;j++) w->flash[0x3e0000+j]=rand(); plug(NEVER,1e9,0); if(rom()) break; if(i==199) t("200 damaged logs: recovery mode",1); }
  fresh(); memset(w->flash,0xff,65536); r=run(GOOD,1e9); starts=1; t("loaded to RAM, blank boot block: flash not written",r==RUNNING&&!w->ops);
  return bad; }
