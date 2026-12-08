"""Vector figures and machine-readable field metrics from the fixed evaluation."""
import csv
import json
from pathlib import Path
import sys
import numpy as np
from reportlab.graphics import renderPDF, renderSVG
from reportlab.graphics.shapes import Drawing

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"paper1_submission_rc1"))
from figures import BLUE, GREY, INK, ORANGE, label, legend, line, plot

MODELS = (("Observation",INK,None),("Gate-aware V2",BLUE,None),
          ("Bounded open",ORANGE,[4,2]),("Free flow",GREY,[1,2]))
BIN_TIME = np.arange(0,421,15)


def save(drawing,name):
    renderPDF.drawToFile(drawing,str(HERE/"figures"/f"{name}.pdf"))
    renderSVG.drawToFile(drawing,str(HERE/"figures"/f"{name}.svg"))


def draw(scores):
    d = Drawing(504,393)
    cases = ((0,"A  Count", "counts",(0,200,400,600,800)),
             (1,"B  Count", "counts",(0,200,400,600,800)),
             (2,"C  Count", "counts",(0,200,400,600,800)),
             (0,"D  Mean stock, 1100–1250 ft", "stock",(0,5,10,15,20,25)),
             (1,"E  Mean stock, 1250–1400 ft", "stock",(0,5,10,15,20,25)))
    for panel,(i,title,key,yticks) in enumerate(cases):
        x,y = 43+165*(panel%3), 255-165*(panel//3)
        upper = 1000 if key=="counts" else 26
        if key=="counts":
            title = f"{title}, {scores[0][key][i]['cut_ft']} ft"
        label(d,x,y+125,"Vehicles",size=7)
        point = plot(d,(x,y,119,99),(0,420,0,upper),(0,140,280,420),yticks,title,xunit="Scoring window (s)")
        for j,(_,colour,dash) in enumerate(MODELS):
            row = scores[max(0,j-1)][key][i]
            values = np.asarray(row["observed" if j==0 else "predicted"])[16:44]
            if key=="counts":
                values = np.r_[0,np.cumsum(values)]
            else:
                values = np.r_[values,values[-1]]
            line(d,point,BIN_TIME,values,colour,dash=dash,step=True,width=1.22 if j==0 else .95)
    cut = str(scores[0]["counts"][-1]["cut_ft"])
    label(d,373,215,"Empirical CDF",size=7)
    point = plot(d,(373,90,119,99),(0,100,0,1),(0,25,50,75,100),(.25,.5,.75,1),
                 f"F  Entry to {cut} ft",xunit="Traversal time (s)")
    maps = [{x[0]:x[2:] for x in s["time"][cut]["paired"]} for s in scores]
    common = set.intersection(*(set(m) for m in maps))
    for j,(_,colour,dash) in enumerate(MODELS):
        source = maps[max(0,j-1)]
        values = sorted(source[p][0 if j==0 else 1] for p in common)
        xs = [0,*values,100]
        ys = np.r_[0,np.arange(1,len(common)+1)/len(common),1]
        line(d,point,xs,ys,colour,dash=dash,step=True,width=1.22 if j==0 else .95)
    label(d,373,46,f"{len(common)} mutually uncensored vehicles",size=7)
    for x,(name,colour,dash) in zip((43,153,269,391),MODELS,strict=True):
        legend(d,x,18,name,colour,dash)
    save(d,"i80_heldout")


def main():
    source = json.loads((HERE/"verified_runs/evaluation.json").read_text())
    scores = [p["primary"] for p in source["policies"].values()] + [source["free_flow_baseline"]]
    (HERE/"figures").mkdir(exist_ok=True)
    draw(scores)
    with (HERE/"metrics.csv").open("w") as stream:
        writer = csv.writer(stream)
        writer.writerow(["model","test","quantity","location_ft","n","observed_mean","model_mean",
                         "mae","rmse","bias","total_difference"])
        runs = [(name,"primary",value) for (name,_,_),value in zip(MODELS[1:],scores)]
        for (name,_,_),run in zip(MODELS[1:3],source["policies"].values()):
            runs.extend((name,key,item["scores"]) for key,item in run["sensitivities"].items())
        for model,test,score in runs:
            rows = [("vehicles/15 s",item["cut_ft"],item["metrics"]) for item in score["counts"]]
            rows.extend(("vehicles",":".join(map(str,item["limits_ft"])),item["metrics"]) for item in score["stock"])
            rows.extend(("seconds, paired",cut,item["metrics_s"]) for cut,item in score["time"].items())
            for kind,loc,m in rows:
                writer.writerow([model,test,kind,loc,*m.values()])
    common = {}
    for cut in scores[0]["time"]:
        pairing = [{x[0]:x[2:] for x in s["time"][cut]["paired"]} for s in scores]
        ids = set.intersection(*(set(p) for p in pairing))
        observed = np.asarray([pairing[0][p][0] for p in sorted(ids)])
        stats = {"paired_n":len(ids),"observed_p10_median_p90_s":np.quantile(observed,[.1,.5,.9]).tolist()}
        for (name,_,_),pairs in zip(MODELS[1:],pairing):
            predicted = np.asarray([pairs[p][1] for p in sorted(ids)])
            stats[name] = {"p10_median_p90_s":np.quantile(predicted,[.1,.5,.9]).tolist(),
                           "mae_s":float(np.abs(predicted-observed).mean()),
                           "bias_s":float((predicted-observed).mean())}
        common[cut] = stats
    for cut in common:
        maps = {}
        for (name,_,_), run in zip(MODELS[1:3],source["policies"].values()):
            for step,result in (("0.1 s",run["primary"]),("0.05 s",run["sensitivities"]["half_timestep"]["scores"])):
                maps[f"{name}, {step}"] = {p:(obs,model) for p,_,obs,model in result["time"][cut]["paired"]}
        ids = sorted(set.intersection(*(set(m) for m in maps.values())))
        common[cut]["matched_timestep_sensitivity"] = {
            "paired_n":len(ids),
            "mae_s":{name:float(np.mean([abs(m[p][1]-m[p][0]) for p in ids])) for name,m in maps.items()},
        }
    (HERE/"common_traversal_cohort.json").write_text(json.dumps(common,indent=2)+"\n")


if __name__=="__main__":
    main()
