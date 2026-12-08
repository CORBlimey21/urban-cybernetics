# SPDX-License-Identifier: MPL-2.0
"""Build journal-width vector figures directly from the numerical evidence."""
import json
from pathlib import Path
import statistics

from reportlab import rl_config
from reportlab.graphics import renderPDF, renderSVG
from reportlab.graphics.shapes import Drawing, Line, PolyLine, Polygon, Rect, String
from reportlab.lib.colors import HexColor, white

HERE = Path(__file__).resolve().parent
rl_config.invariant = 1
BLUE = HexColor("#125583")
ORANGE = HexColor("#a44e22")
TEAL = HexColor("#0c7566")
INK = HexColor("#1c2730")
GRID = HexColor("#dce4e9")
FAINT = HexColor("#e4f0f7")
GREY = HexColor("#566471")


def label(d, x, y, value, *, size=8, anchor="start", bold=False, colour=INK):
    d.add(String(x,y,value,fontName="Helvetica-Bold" if bold else "Helvetica",fontSize=size,
                 textAnchor=anchor,fillColor=colour))


def plot(d, box, extent, xticks, yticks, title, *, xunit=None, yunit=None):
    x,y,w,h = box
    xmin,xmax,ymin,ymax = extent
    def point(a,b):
        return x+w*(a-xmin)/(xmax-xmin),y+h*(b-ymin)/(ymax-ymin)
    for v in yticks:
        _,py = point(xmin,v)
        d.add(Line(x,py,x+w,py,strokeColor=GRID,strokeWidth=.5))
        label(d,x-5,py-2.5,f"{v:g}",anchor="end")
    for v in xticks:
        px,_ = point(v,ymin)
        d.add(Line(px,y,px,y-3,strokeColor=INK,strokeWidth=.6))
        label(d,px,y-13,f"{v:g}",anchor="middle")
    d.add(Line(x,y,x+w,y,strokeColor=INK,strokeWidth=.6))
    d.add(Line(x,y,x,y+h,strokeColor=INK,strokeWidth=.6))
    label(d,x,y+h+9,title,size=9,bold=True)
    if xunit:
        label(d,x+w/2,y-27,xunit,anchor="middle")
    if yunit:
        label(d,x-29,y+h-5,yunit,size=7)
    return point


def line(d, point, xs, ys, colour, *, dash=None, width=1.1, step=False):
    points = []
    for i,(x,y) in enumerate(zip(xs,ys,strict=True)):
        if step and i:
            points.extend(point(x,ys[i-1]))
        points.extend(point(x,y))
    d.add(PolyLine(points,strokeColor=colour,strokeWidth=width,strokeDashArray=dash))


def legend(d, x, y, words, colour, dash=None):
    d.add(Line(x,y+3,x+18,y+3,strokeColor=colour,strokeWidth=1.25,strokeDashArray=dash))
    label(d,x+22,y,words,size=8)


def save(d, name):
    renderPDF.drawToFile(d,str(HERE/"figures"/f"{name}.pdf"))
    renderSVG.drawToFile(d,str(HERE/"figures"/f"{name}.svg"))


def benchmarks(value):
    d = Drawing(504,406)
    legend(d,50,12,"Corrected Rust, V2",INK)
    legend(d,178,12,"ABMMeso discrete",INK,[3,2])
    legend(d,325,12,"Stochastic min–max (UC)",FAINT)
    label(d,475,399,"Vehicles",size=8,anchor="end",colour=GREY)
    cells = [
        ("lane_drop_dt1","A  Lane drop",("F1","G2"),(BLUE,ORANGE),80,"F1 upstream entry · G2 exit"),
        ("lane_drop_dt1","B  Lane drop storage",("N1","N2"),(BLUE,ORANGE),20,"N1 upstream · N2 downstream"),
        ("diverge_dt1","C  Deterministic diverge",("F2","F3"),(BLUE,ORANGE),60,"F2 major · F3 minor branch"),
        (None,"D  Stochastic diverge",("F2","F3"),(BLUE,ORANGE),60,"F2 major · F3 minor branch"),
        ("merge_equal_dt1","E  Equal-priority merge",("G1","G2"),(BLUE,ORANGE),40,"G1 input 1 · G2 input 2"),
        ("merge_priority_dt1","F  Asymmetric-priority merge",("G1","G2"),(BLUE,ORANGE),40,"G1 input 1 · G2 input 2"),
    ]
    for i,(key,title,fields,colours,upper,sub) in enumerate(cells):
        x,y = 50+i%2*245,315-i//2*123
        xmax = value["cases"][key]["horizon_s"] if key else 120
        point = plot(d,(x,y,180,69),(0,xmax,0,upper),tuple(range(0,xmax+1,30)),
                     [i*upper/4 for i in range(5)],title)
        for column,(part,colour) in enumerate(zip(sub.split(" · "),colours)):
            label(d,x+column*92,y-24,part,size=7,colour=colour)
        if i>=4:
            label(d,x+90,y-40,"Time (s)",anchor="middle")
        for field,colour in zip(fields,colours):
            if key:
                a = value["cases"][key]
                model = a["policies"]["legacy_v2"]["curves"][field]
                ref = a["reference_curves"][field]
            else:
                summary = value["stochastic_summary"][field]
                model,ref = summary["mean"],summary["reference_mean"]
                vertices = [point(t,v) for t,v in enumerate(summary["min"])]
                vertices += [point(t,v) for t,v in reversed(list(enumerate(summary["max"])))]
                d.add(Polygon([c for item in vertices for c in item],strokeColor=None,fillColor=FAINT))
            line(d,point,list(range(len(ref))),ref,colour,dash=[3,2],width=.85,step=bool(key))
            line(d,point,list(range(len(model))),model,colour,width=1.0,step=bool(key))
    save(d,"canonical_comparison")


def methods(items):
    d = Drawing(504,186)
    p = plot(d,(48,44,181,99),(0,24,110,180),(0,4,8,12,16,20,24),(120,135,150,165,180),
             "A  Isolated journey, fixed 1.2 km",xunit="Links in route",yunit="s")
    chosen = items[:4]
    xs = [i["links"] for i in chosen]
    for policy,colour in (("legacy_v2",ORANGE),("uc.bounded-open-sending.v1",BLUE)):
        vals = [i["policies"][policy]["first_journey_s"] for i in chosen]
        line(d,p,xs,vals,colour)
        for a,b in zip(xs,vals):
            x,y = p(a,b)
            d.add(Rect(x-1.6,y-1.6,3.2,3.2,strokeColor=None,fillColor=colour))
    label(d,54,51,"Grid free flow = 120 s",size=7,colour=GREY)
    p = plot(d,(295,44,179,99),(.5,4.5,0,40),(1,2,3,4),(0,10,20,30,40),
             "B  Saturated green–green–red–red",xunit="Signal phase (offset ticks)",yunit="veh")
    # Integer arithmetic at rate 1/4; phase positions labelled from zero.
    seen = []
    for offset in range(4):
        clock = aware = units = 0
        for t in range(1,161):
            green = (t+offset)%4 < 2
            units += int(green)
            clock += ((t%4)==0) and green
        aware = units//4
        seen.append((clock,aware))
    for j,(clock,aware) in enumerate(seen,1):
        for count,colour,shift in ((clock,ORANGE,-.16),(aware,BLUE,.16)):
            x,y=p(j+shift,count); _,base=p(j,0)
            d.add(Rect(x-5,base,10,max(y-base,.4),strokeColor=None,fillColor=colour))
        x,y=p(j,0)
        d.add(Rect(x-5,y-15,10,10,strokeColor=None,fillColor=white))
        label(d,x,y-13,str(j-1),anchor="middle")
    legend(d,51,8,"Gate-aware V2",ORANGE)
    legend(d,153,8,"Bounded open",BLUE)
    legend(d,299,8,"Clock-driven",ORANGE)
    legend(d,397,8,"Gate-aware V2",BLUE)
    save(d,"discrete_service")


def junction(value):
    d = Drawing(504,202)
    shorts = ["Shared", "Movement", "Lane group"]
    colour = (GREY,TEAL,BLUE)
    for panel,(title,key,maximum,step) in enumerate((
        ("Completion by evaluation tick","completed",60,15),
        ("Queue-episode delay","mean_queue_delay",20,5),
        ("Time to clear","clearance_tick",540,135),
    )):
        x = 33+panel*165
        point = plot(d,(x,47,135,103),(0,7,0,maximum),(),range(0,maximum+1,step),title)
        for j,case in enumerate(value["cases"]):
            cluster,index = divmod(j,3)
            xpos = .9+index*.8+3.4*cluster
            number = case["corrected"][key]
            px,py = point(xpos,number)
            _,base = point(xpos,0)
            d.add(Rect(px-5,base,10,py-base,strokeColor=None,fillColor=colour[index]))
            label(d,px,py+3,f"{number:.1f}" if isinstance(number,float) else str(number),size=6,anchor="middle")
        for cluster, (name, x_label) in enumerate((("Moderate", x+33), ("Stress", x+98))):
            label(d,x_label,32,name,anchor="middle")
            if panel < 2:
                tick = value["cases"][3*cluster]["evaluation_horizon"]
                label(d,x_label,21,f"Tick {tick}",size=7,anchor="middle")
        label(d,x+66,174,"Vehicles" if panel==0 else "Ticks",size=7,anchor="middle",colour=GREY)
    for j,name in enumerate(shorts):
        legend(d,103+j*104,8,name,colour[j])
    save(d,"junction_representation")


def sioux():
    d=Drawing(504,192)
    pops=(10000,50000,100000,200000)
    rows=[[json.loads((HERE/"results/sioux"/f"{n}-{i}.json").read_bytes()) for i in (1,2)] for n in pops]
    xs=[n/1000 for n in pops]
    p=plot(d,(52,43,173,101),(0,200,0,205),(0,50,100,150,200),(0,50,100,150,200),
           "A  Population (thousands of vehicles)",xunit="Requested (thousands)")
    p2=plot(d,(296,43,174,101),(0,200,0,5),(0,50,100,150,200),(0,1,2,3,4,5),
            "B  Measured wall time",xunit="Requested (thousands)",yunit="s")
    for field,name,colour,dash in (("completed","Completed",BLUE,None),("peak_end_tick_active","Peak active",TEAL,[3,2])):
        line(d,p,xs,[r[0]["final"][field]/1000 for r in rows],colour,dash=dash)
        legend(d,49 if not dash else 148,8,name,colour,dash)
    for field,name,colour,dash in (("physical_s","Stepping",BLUE,None),("end_to_end_s","Through export",TEAL,[3,2])):
        line(d,p2,xs,[statistics.median(r[field] for r in pair) for pair in rows],colour,dash=dash)
        legend(d,294 if not dash else 388,8,name,colour,dash)
    save(d,"sioux_scalability")


def main():
    report=json.loads((HERE/"results/canonical/canonical.json").read_bytes())
    benchmarks(report)
    methods(json.loads((HERE/"results/methods.json").read_bytes()))
    junction(json.loads((HERE.parent/"paper1_corrected_rust_comparison_v1/evidence/table3/summary.json").read_bytes()))
    sioux()


if __name__=="__main__":
    main()
