"""Audit FHWA trajectory completeness and derive cut/residence observations."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

HERE=Path(__file__).resolve().parent
FT=.3048
DT=.1
PERIODS=("1600","1700","1715")
BINS=np.arange(0,901,15)
DTYPE=np.dtype([("clock","i8"),("vehicle","i4"),("frame","i4"),("length","f4"),
                ("x","f4"),("y","f4"),("lane","i2"),("class","i2"),("declared","i4")])


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def read_source(directory):
    chunks=[]
    for path in sorted(directory.glob("i-80_[0-9]*.csv")):
        receipt=json.loads(path.with_suffix(".csv.receipt.json").read_text())
        if digest(path)!=receipt["sha256"]:
            raise ValueError(f"source hash changed {path}")
        with path.open() as f:
            reader=csv.DictReader(f)
            fields=("global_time","vehicle_id","frame_id","v_length","local_x","local_y","lane_id","v_class","total_frames")
            chunks.append(np.fromiter((tuple(r[k] for k in fields) for r in reader),dtype=DTYPE))
    rows=np.concatenate(chunks)
    expected=int(next(csv.DictReader((directory/"i80_count.csv").open()))["count"])
    if len(rows)!=expected:
        raise ValueError(f"API export incomplete: {len(rows)} rows vs {expected}")
    return rows


def crossing_times(t,y,cut):
    """Report interpolated forward/reverse events across adjacent frame samples."""
    eligible=np.isclose(t[1:]-t[:-1],DT,atol=1e-8,rtol=0)
    sides=y>=cut
    idx=np.where((sides[1:]!=sides[:-1]) & eligible)[0]
    return [(float(t[i]+DT*(cut-y[i])/(y[i+1]-y[i])),1 if sides[i+1] else -1,int(i)) for i in idx]


def add_residence(t,y,cuts,residence,displacement):
    step=t[1:]-t[:-1]
    eligible=np.isclose(step,DT,atol=1e-8,rtol=0)
    ta,tb=t[:-1][eligible],t[1:][eligible]
    ya,yb=y[:-1][eligible],y[1:][eligible]
    dy=yb-ya
    for cell,(lower,upper) in enumerate(zip(cuts,cuts[1:])):
        lower_f=np.divide(lower-ya,dy,out=np.zeros_like(dy),where=dy!=0)
        upper_f=np.divide(upper-ya,dy,out=np.ones_like(dy),where=dy!=0)
        f0=np.maximum(0,np.minimum(lower_f,upper_f))
        f1=np.minimum(1,np.maximum(lower_f,upper_f))
        include=((dy!=0) & (f1>f0)) | ((dy==0) & (ya>=lower)&(ya<upper))
        a=np.maximum(0,ta[include]+DT*f0[include])
        b=np.minimum(BINS[-1],ta[include]+DT*f1[include])
        d=dy[include]*FT/DT
        valid=b>a
        a,b,d=a[valid],b[valid],d[valid]
        slot=(a//15).astype(int)
        first=np.minimum(b,(slot+1)*15)-a
        np.add.at(residence[cell],slot,first)
        np.add.at(displacement[cell],slot,first*d)
        tail=b-a-first
        valid=tail>1e-9
        np.add.at(residence[cell],slot[valid]+1,tail[valid])
        np.add.at(displacement[cell],slot[valid]+1,tail[valid]*d[valid])


def measure(rows, cuts, offset):
    order=np.lexsort((rows["frame"],rows["vehicle"]))
    rows=rows[order]
    breaks=np.where(np.diff(rows["vehicle"]))[0]+1
    tracks=np.split(rows,breaks)
    quality=Counter()
    lane_hist=Counter()
    lane_extents={}
    boundary_names=[str(c) for c in cuts]
    residence=np.zeros((len(cuts)-1,len(BINS)-1))
    displacement=np.zeros_like(residence)
    stock=np.zeros((len(cuts)-1,len(BINS)),dtype=int)
    flux=np.zeros((len(cuts),len(BINS)-1),dtype=int)
    crossings=defaultdict(list)
    accepted={}
    anomalies=[]
    classes=Counter()
    for track in tracks:
        pid=int(track["vehicle"][0])
        t=(track["clock"]-offset)/1000
        y=track["y"].astype(float)
        lanes=track["lane"]
        quality["duplicate_frame_keys"]+=int(np.sum(np.diff(track["frame"])==0))
        quality["gaps_between_samples"]+=int(np.sum(np.diff(track["frame"])>1))
        quality["tracks_with_total_frames_disagreement"]+=len(track)!=int(track["declared"][0])
        classes[int(track["class"][0])]+=1
        for lane in np.unique(lanes):
            subset=y[lanes==lane]
            lo,hi=lane_extents.get(int(lane),(float("inf"),float("-inf")))
            lane_extents[int(lane)]=[min(lo,float(subset.min())),max(hi,float(subset.max()))]
            lane_hist[int(lane)]+=len(subset)
        forward={}
        for i,cut in enumerate(cuts):
            obs=crossing_times(t,y,cut)
            forward[cut]=[event[0] for event in obs if event[1]==1]
            for stamp,direction,j in obs:
                if 0<=stamp<BINS[-1]:
                    flux[i,int(stamp//15)]+=direction
                    crossings[boundary_names[i]].append([pid,stamp,direction,int(lanes[j+1])])
        if len(forward[cuts[0]])==1:
            start=forward[cuts[0]][0]
            accepted[pid]={"in":start,"cuts":{str(x):v[0] for x,v in forward.items() if len(v)==1 and v[0]>=start}}
        if any(len(v)>1 for v in forward.values()):
            quality["tracks_with_repeated_forward_cut"]+=1
        inside=(y>=cuts[0])&(y<cuts[-1])
        if np.any(inside & ~np.isin(lanes,[1,2,3,4,5,6])):
            quality["tracks_with_side_lane_samples_inside"]+=1
        if inside[0] or inside[-1]:
            anomalies.append([pid,float(t[0]),float(y[0]),float(t[-1]),float(y[-1]),bool(inside[0]),bool(inside[-1])])
        queue=np.searchsorted(t,BINS)
        ix=np.where(queue<len(t))[0]
        j=queue[ix]
        exact=t[j]==BINS[ix]
        for c,(a,b) in enumerate(zip(cuts,cuts[1:])):
            select=exact&(y[j]>=a)&(y[j]<b)
            stock[c,ix[select]]+=1
        add_residence(t,y,cuts,residence,displacement)
    balances=np.diff(stock,axis=1)-flux[:-1]+flux[1:]
    # Exact cut-time events are compared with at-time samples; ties may shift one bin.
    sl=slice(16,44)
    full=stock.sum(axis=0)
    cumulative_balance=full[16:45]-full[16]-np.r_[0,np.cumsum((flux[0]-flux[-1])[sl])]
    speeds=np.divide(displacement,residence,out=np.zeros_like(displacement),where=residence>0)
    in_window=[r for r in crossings[str(cuts[0])] if 240<=r[1]<660 and r[2]==1]
    out_window=[r for r in crossings[str(cuts[-1])] if 240<=r[1]<660 and r[2]==1]
    unexplained_in=sum(240<=a<660 and first for _,a,_,_,_,first,_ in anomalies)
    unexplained_out=sum(240<=b<660 and last for _,_,_,b,_,_,last in anomalies)
    return {
        "rows":len(rows),"vehicles":len(tracks),"clock_zero_epoch_ms":int(offset),
        "clock_zero_pacific":datetime.fromtimestamp(offset/1000,ZoneInfo("America/Los_Angeles")).isoformat(),
        "frame_range":[int(rows["frame"].min()),int(rows["frame"].max())],
        "quality":quality,"vehicle_classes":classes,"lane_sample_counts":lane_hist,"lane_y_extents_ft":lane_extents,
        "interior_start_end_records":anomalies,"mainline_cuts_ft":cuts,"bin_edges_s":BINS.tolist(),
        "signed_cut_flux":flux.tolist(),"observed_stock_at_bin_edges":stock.tolist(),"cell_residual":balances.tolist(),
        "observed_vehicle_seconds":residence.tolist(),"edie_speed_mps":speeds.tolist(),
        "crossings":crossings,"unambiguous_entry_cohort":accepted,
        "window":{"in":len(in_window),"out":len(out_window),"interior_appearances":unexplained_in,"interior_losses":unexplained_out,
                  "opening_stock":int(full[16]),"closing_stock":int(full[44]),
                  "max_abs_cumulative_residual":int(np.abs(cumulative_balance).max()),
                  "end_residual":int(cumulative_balance[-1]),"cell_min_edie_speed_mps":speeds[:,sl].min(axis=1).tolist(),
                  "cells_seconds_below_15_mps":(15*((speeds[:,sl]<15)&(residence[:,sl]>0)).sum(axis=1)).astype(int).tolist(),
                  "cut_forward_through_counts":[sum(240<=r[1]<660 and r[2]==1 for r in crossings[name]) for name in boundary_names]},
    }


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path)
    parser.add_argument("output",type=Path)
    opt=parser.parse_args()
    protocol=json.loads((HERE/"protocol.json").read_text())
    rows=read_source(opt.source)
    offsets=rows["clock"]-rows["frame"].astype("i8")*100
    epochs,counts=np.unique(offsets,return_counts=True)
    print("offset clusters",list(zip(epochs.tolist(),counts.tolist()))[:40],flush=True)
    if len(epochs)!=3:
        raise ValueError("Check archival clock clusters before assigning periods")
    opt.output.mkdir(exist_ok=False)
    cuts=protocol["candidate_mainline_cuts_ft"]
    for period,offset in zip(PERIODS,epochs,strict=True):
        item=measure(rows[offsets==offset],cuts,offset)
        (opt.output/f"{period}.json").write_text(json.dumps(item,indent=2,allow_nan=False)+"\n")
        print(period,item["window"],{k:v for k,v in item["lane_y_extents_ft"].items() if k>=7},flush=True)


if __name__=="__main__":
    main()
