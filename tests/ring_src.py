"""switch_src.inc for the ring model: the real descriptor code of fx3.c instead of the empty stubs. ring_src.py FIRMWARE_DIR < switch_src.inc"""
import sys,re
s=sys.stdin.read(); f=open(sys.argv[1]+'/fx3.c').read()
s=re.sub(r'uint16_t dma_alloc_descriptor\(void\)\{.*?\}','static uint16_t next_d=1; uint16_t dma_alloc_descriptor(void){return next_d++;}',s)
def cut(a,b): i=f.index(a); return f[i:f.index(b,i)]
real=cut('static void dma_fill_descriptor','static void dma_socket_start')+cut('void dma_fill_through','void dma_start_producer')
for n in ('dma_fill_through','dma_fill_to_cpu','dma_fill_from_cpu','dma_descriptor_size','dma_commit','dma_release'):
    s,k=re.subn(r'(?:void|uint32_t) '+n+r'\([^)]*\)\{[^}]*\}','',s); assert k==1,n
i=s.index('void dma_start_producer'); print(s[:i]+real+s[i:])
