"""Generate transparent UI icons from original vector-inspired geometry, no third-party artwork."""
import math, struct, zlib
from pathlib import Path
root=Path(__file__).resolve().parents[1]
out=root/'plugin/MooshMCPBridge/res'
out.mkdir(exist_ok=True)
def col(s):
    s=s.lstrip('#');return tuple(int(s[i:i+2],16) for i in (0,2,4))+(255,)
def inside(p,poly):
    x,y=p; c=False
    for (ax,ay),(bx,by) in zip(poly,poly[1:]+poly[:1]):
        if (ay>y)!=(by>y) and x<(bx-ax)*(y-ay)/(by-ay)+ax:c=not c
    return c
def segdist(p,a,b):
    x,y=p; ax,ay=a;bx,by=b; dx,dy=bx-ax,by-ay
    t=max(0,min(1,((x-ax)*dx+(y-ay)*dy)/(dx*dx+dy*dy or 1)))
    return math.hypot(x-ax-t*dx,y-ay-t*dy)
def stroke(p,pts,w):
    return any(segdist(p,a,b)<=w/2 for a,b in zip(pts,pts[1:]))
cube=[(16,3),(28,10),(28,22),(16,29),(4,22),(4,10)]
top=[(16,3),(28,10),(16,17),(4,10)]
right=[(16,17),(28,10),(28,22),(16,29)]
left=[(4,14),(15,20),(15,28),(4,22)]
def sample(p,accent):
    v=(0,0,0,0)
    if inside(p,cube):v=col('#344b67')
    if inside(p,top):v=col('#75b9e6')
    if inside(p,right):v=col('#536f9a')
    if inside(p,left):v=col('#213143')
    if stroke(p,cube+cube[:1],1.5) or stroke(p,[(4,10),(16,17),(28,10)],1.3) or stroke(p,[(16,17),(16,29)],1.1):v=col('#9ad8ff')
    if stroke(p,[(7.5,16.8),(11,20.6),(7.5,21.4)],1.65) or stroke(p,[(11.8,23.7),(14,24.9)],1.65):v=col(accent)
    return v
def png(file,size,accent):
    aa=4; rows=[]
    for y in range(size):
        row=bytearray()
        for x in range(size):
            samples=[sample(((x+(i+.5)/aa)*32/size,(y+(j+.5)/aa)*32/size),accent) for i in range(aa) for j in range(aa)]
            alpha=sum(v[3] for v in samples)
            row.extend(tuple(round(sum(v[k]*v[3] for v in samples)/alpha) if alpha else 0 for k in range(3))+(round(alpha/(aa*aa)),))
        rows.append(b'\x00'+row)
    def chunk(kind,data):
        return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data)&0xffffffff)
    file.write_bytes(b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',size,size,8,6,0,0,0))+chunk(b'IDAT',zlib.compress(b''.join(rows),9))+chunk(b'IEND',b''))
for name,accent in {'start':'#91e9a3','stop':'#ff8c82','write':'#ffd18a','console':'#ffd18a','test':'#d5befd'}.items():png(out/(name+'.png'),32,accent)
png(root/'artwork/moosh-mcp-preview.png',256,'#ffd18a')
