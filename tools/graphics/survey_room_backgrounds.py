#!/usr/bin/env python3
"""Survey every room for a backdrop colour that does not match the original art.

Compares each room's ORIGINAL EGA art (unpacked/**/LF_NNN/RO/BM.ppm) against
what the packed cart actually renders, and says which fix each mismatch wants.
See docs/toolchain.md, "Room Backdrop Colours".

Run from the repo root.  Samples a FIXED top strip, so confirm against the
room's real backdrop region before acting (room 019's top-left is rigging).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import sys, glob, collections, subprocess, os
from pathlib import Path
from PIL import Image
C64=[(0,0,0),(255,255,255),(136,0,0),(170,255,238),(204,68,204),(0,204,85),(0,0,170),(238,238,119),
     (221,136,85),(102,68,0),(255,119,119),(51,51,51),(119,119,119),(170,255,102),(0,136,255),(187,187,187)]
NAMES=['black','white','red','cyan','purple','green','blue','yellow','orange','brown',
       'ltred','dkgrey','grey','ltgreen','ltblue','ltgrey']
def near(rgb): return min(range(16), key=lambda c: sum((a-b)**2 for a,b in zip(rgb,C64[c])))

def render_single(path):
    d=open(path,'rb').read()
    bm,scr,col,bg=d[0:5760],d[5760:6480],d[6480:7200],d[7200]
    out={}
    for cy in range(18):
        for cx in range(40):
            ci=cy*40+cx; cols=[bg,(scr[ci]>>4)&15,scr[ci]&15,col[ci]&15]
            for row in range(8):
                b=bm[ci*8+row]
                for p in range(4):
                    out[(cx*4+p, cy*8+row)]=cols[(b>>(6-p*2))&3]
    return out, bg

def render_wide(path):
    d=open(path,'rb').read(); bg=d[0]; cd=d[1:]
    n=len(cd)//180; out={}
    for c in range(n):
        col=cd[c*180:(c+1)*180]
        for cy in range(18):
            cols=[bg,(col[144+cy]>>4)&15,col[144+cy]&15,col[162+cy]&15]
            for row in range(8):
                b=col[cy*8+row]
                for p in range(4):
                    out[(c*4+p, cy*8+row)]=cols[(b>>(6-p*2))&3]
    return out, bg

rows=[]
for d in sorted(Path('data/mi1-ega/rooms').iterdir()):
    if not d.is_dir(): continue
    nnn=d.name.split('_')[1]
    bmp=glob.glob(f'data/mi1-ega/unpacked/*/LE/LF_{nnn}/RO/BM.ppm')
    if not bmp: continue
    try: orig=Image.open(bmp[0]).convert('RGB')
    except Exception: continue
    W,H=orig.size
    # dominant colour of the top 24 rows of the ORIGINAL art
    top=collections.Counter(orig.crop((0,0,W,24)).getdata())
    ocol,ocount=top.most_common(1)[0]
    ofrac=ocount/(W*24)
    wide=list(d.glob('*.wide')); single=list(d.glob('*.view.zx2'))
    try:
        if wide: px,bg = render_wide(str(wide[0]))
        elif single:
            tmp='/tmp/_mi64_survey.bin'
            subprocess.run(['./tools/third_party/dzx02',str(single[0]),tmp],capture_output=True)
            px,bg = render_single(tmp)
        else: continue
    except Exception: continue
    shown=collections.Counter(px[(x,y)] for x in range(min(80,W//4)) for y in range(24) if (x,y) in px)
    if not shown: continue
    scol,scount=shown.most_common(1)[0]
    sfrac=scount/sum(shown.values())
    # is the shown backdrop bitpair 00 (i.e. it IS $D021)?
    is_bg = (scol == (bg & 15))
    rows.append((nnn, d.name, 'wide' if wide else 'single', ofrac, near(ocol), scol, bg, sfrac, is_bg))

print(f'{"room":24s} {"kind":7s} {"orig top":9s} {"shown":9s} {"$D021":6s}  verdict')
for nnn,name,kind,ofrac,onear,scol,bg,sfrac,is_bg in rows:
    if ofrac < 0.45 or onear == 0 or onear == scol: continue
    fix = []
    if scol == 1 or (scol != onear and scol not in (0,)): fix.append('-c yuv')
    if is_bg: fix.append('bgcolor:0' if kind=='single' else '(wide: auto)')
    print(f'{name:24s} {kind:7s} orig {NAMES[onear]:8s} -> shows {NAMES[scol]:8s} '
          f'({sfrac*100:3.0f}% uniform){"  IS-$D021" if is_bg else "":10s}  needs: {" + ".join(fix)}')
