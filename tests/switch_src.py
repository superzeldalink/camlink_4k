"""The code under test for test_switch.c, cut from the firmware sources: switch_src.py FIRMWARE_DIR > switch_src.inc"""
import sys
d=sys.argv[1]; u=open(d+'/usb.c').read(); f=open(d+'/fx3.c').read()
def cut(s,a,b): i=s.index(a); return s[i:s.index(b,i)]
print('static enum usb_speed usb_speed = USB_SUPER_SPEED;')
if 'usb_pause_in_ep' not in u: print('void usb_pause_in_ep(uint8_t ep,int p){(void)ep;(void)p;}')
print('#include "freezelog.h"\n#define DMA_TIMEOUT_US 100')
print(cut(f,'static void dma_socket_wait_disabled','static void dma_fill_descriptor'))
print('''uint16_t dma_alloc_descriptor(void){return 1;}
void dma_fill_through(uint16_t d,uint32_t p,uint32_t c,volatile void*b,uint16_t s,uint16_t w,uint16_t r){}
void dma_fill_to_cpu(uint16_t d,uint32_t p,volatile void*b,uint16_t s,uint16_t n){}
void dma_fill_from_cpu(uint16_t d,uint32_t c,volatile void*b,uint16_t s,uint16_t n){}
uint32_t dma_descriptor_size(uint16_t d){return 0;}
void dma_commit(uint32_t s,uint16_t d,uint32_t z){}
void dma_release(uint32_t s,uint16_t d,uint32_t z){}
void cache_clean_dcache_range(const volatile void*p,uint32_t n){}
void cache_invalidate_dcache_range(const volatile void*p,uint32_t n){}
void dma_start_producer(uint32_t s,uint16_t d){}
void dma_start_consumer(uint32_t s,uint16_t d){reg_write(s+FX3_SCK_STATUS,FX3_SCK_STATUS_GO_ENABLE);}''')
print(cut(u,'void usb_reset_in_ep','/* Init ---'))
print('#include "%s/gpif.c"'%d)
