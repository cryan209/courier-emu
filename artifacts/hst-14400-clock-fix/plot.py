"""Render measured 1 KiB receive checkpoints on a common simulated time axis."""
from pathlib import Path
import csv
from xml.etree import ElementTree as ET

root = Path(__file__).resolve().parent
with (root/'progress.csv').open() as f:
    rows = list(csv.DictReader(f))
svg = ET.Element('svg', xmlns='http://www.w3.org/2000/svg', viewBox='0 0 920 710', width='920', height='710')
def add(tag, **kw):
    return ET.SubElement(svg, tag, **{k.replace('_','-'):str(v) for k,v in kw.items()})
def label(x,y,text,size=14,color='#445873',weight=400,align='start'):
    add('text',x=x,y=y,font_family='Arial, sans-serif',font_size=size,fill=color,
        font_weight=weight,text_anchor=align).text=text
add('rect',width=920,height=710,fill='white')
label(35,40,'Courier HST at 14,400 bps',26,'#112946',700)
label(35,67,'Received payload in KiB  /  19,200 baud serial input  /  20 ms line delay',16)
colors=['#006f78','#b5491c']
for i,desc in enumerate(['Caller → answerer','Answerer → caller']):
    x=470+212*i
    add('rect',x=x,y=28,width=22,height=4,fill=colors[i])
    label(x+30,35,desc,15,colors[i],600)
for top,limit,duration,ids,desc in [
    (127,128,150,['caller','answerer'],'One file at a time  ·  separate calls'),
    (420,64,310,['duplex'],'Both files together  ·  74 channel reversals')]:
    label(35,top-21,desc,18,'#112946',600)
    left,wide,high=74,808,203
    def x(t):return left+wide*t/duration
    def y(b):return top+high*(1-b/limit)
    for v in range(0,limit+1,limit//4):
        add('line',x1=left,x2=left+wide,y1=y(v),y2=y(v),stroke='#d5dfe9')
        label(left-12,y(v)+5,str(v),align='end')
    for t in range(0,duration+1,30 if duration==150 else 60):
        label(x(t),top+high+22,f'{t} s',align='middle')
    series=[r for r in rows if r['run'] in ids]
    start=min(int(r['rx_step'])*1.2e-6-float(r['seconds_from_first_tx']) for r in series)
    for i,c in enumerate(colors):
        path=f'M {left} {y(0)}'
        for row in series:
            if int(row['sender'])!=i:continue
            t=int(row['rx_step'])*1.2e-6-start if duration==310 else float(row['seconds_from_first_tx'])
            b=int(row['received_bytes'])/1024
            path+=f' H {x(t):.2f} V {y(b):.2f}'
            ET.SubElement(add('circle',cx=x(t),cy=y(b),r=2,fill=c),'title').text=f'{b:g} KiB at {t:.2f} s'
        add('path',d=path,fill='none',stroke=c,stroke_width=2,stroke_opacity=.87)
label(35,685,'Elapsed simulated seconds from first input byte. Each step marks a 1 KiB receive checkpoint.',15)
ET.ElementTree(svg).write(root/'progress.svg',encoding='utf-8')
