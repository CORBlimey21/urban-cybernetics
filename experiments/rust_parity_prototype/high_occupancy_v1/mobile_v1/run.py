# SPDX-License-Identifier: MPL-2.0
"""Heterogeneous-length control for sustained, rather than synchronized, activity.

Reuses the exact previously verified worker/library/auditor. Only immutable
synthetic physical parameters change; the regular-grid evidence is retained.
"""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from support import *
from prepare import write_case
import random,math
from statistics import median

def prepare(base,name):
    started=time.perf_counter();a,m=read_case(base);n=len(a['links'])
    rng=np.random.default_rng(20261025)
    lengths=rng.integers(90,151,size=n).astype('<f8');a['length_m']=lengths
    # Derive executable discrete lags from actual floating input geometry,
    # including ceil/floor effects; do not force a convenient travel-time lag.
    a['links']['lag']=np.ceil((lengths/10.)/.04).astype('<u4')
    a['physics']['lag']=np.ceil((lengths/5.)/.04).astype('<u4')
    a['links']['storage']=np.floor(.5*lengths*(1/10.+1/5.)).astype('<u4')
    m.update(kind='Synthetic heterogeneous periodic directed urban grid; not Cork or Los Angeles',
        physical_parameters=dict(length_m='Per-link length_m array: seeded integer metres from 90 through 150 inclusive',
            lanes=1,free_flow_mps=10.,backward_mps=5.,capacity_veh_hour=1800.,jam_density_veh_km=150.,
            storage_equation='floor(q_veh_s * length_m * (1/v + 1/w))',
            initial_receiving='Same deterministic 0.02..1.00 phase staggering as regular control; empty physical initial state.'),
        heterogeneity_seed=20261025,control_of=base,
        representativeness='Length heterogeneity spreads moving cohorts across ticks. Still a structured, unsignalized, eight-link synthetic experiment, not calibrated metropolitan traffic.')
    write_case(name,a,m,started)
    checks=[]
    for i in range(n):
        L=float(lengths[i]);lag=math.ceil((L/10.)/.04);back=math.ceil((L/5.)/.04);storage=math.floor(.5*L*(1/10.+1/5.))
        assert int(a['links']['lag'][i])==lag and int(a['physics']['lag'][i])==back and int(a['links']['storage'][i])==storage
    return dict(case=name,links=n,geometry_checks=n,minimum_length_m=float(lengths.min()),maximum_length_m=float(lengths.max()),
                mean_length_m=float(lengths.mean()),arrays_sha256=sha(case_path(name).with_suffix('.npz')))

def main():
    directory=OUTPUT/'mobile_v1';directory.mkdir(parents=True, exist_ok=False)
    prepared=[prepare('grid_100','mobile_100'),prepare('grid_250','mobile_250')]
    sources=source_identity();helper_sha=sha(Path(__file__));jobs=[('mobile_100',t,r) for t in (25000,50000,75000,100000) for r in (0,1)]+[('mobile_250',100000,r) for r in (0,1)]
    random.Random(20261025).shuffle(jobs);rows=[];seen={}
    for case,target,rep in jobs:
        output=directory/f'{case}_{target}_{rep}';started=time.perf_counter()
        with (directory/(output.name+'.log')).open('w') as log:
            subprocess.run([sys.executable,'-B',str(EXP/'worker.py'),'--case',case,'--target',str(target),'--output',str(output)],check=True,stdout=log,stderr=subprocess.STDOUT,cwd=ROOT)
        row=json.loads((output/'report.json').read_text());row.update(directory=str(output.relative_to(OUTPUT)),repetition=rep,worker_launch_to_exit_seconds=time.perf_counter()-started)
        with (directory/(output.name+'.audit.log')).open('w') as log:
            subprocess.run([sys.executable,'-B',str(EXP/'audit.py'),str(output)],check=True,stdout=log,stderr=subprocess.STDOUT,cwd=ROOT)
        row['verification']=json.loads((output/'verification.json').read_text());row['verified_launch_to_exit_seconds']=time.perf_counter()-started
        assert row['failure'] is None and row['verification']['status']=='passed'
        if (case,target) in seen:assert seen[case,target]==row['hashes']
        else:seen[case,target]=row['hashes']
        # This is the purpose of the length-heterogeneity control. A failure is
        # investigated, not relabelled as a sustained-activity success.
        assert row['transfer_active_tick_fraction']>=.95,('insufficient sustained activity',case,target,row['transfer_active_tick_fraction'])
        rows.append(row);dump(directory/'progress.json',rows)
        print(case,target,rep,'active',row['aggregate']['active'],'moving ticks',row['transfer_active_tick_fraction'],
              'transfers',row['aggregate']['transfers']['sum'],'physical s',row['window_physical_including_origin_release_seconds'],flush=True)
    assert source_identity()==sources and sha(Path(__file__))==helper_sha
    groups={}
    for row in rows:groups.setdefault((row['case'],row['target']),[]).append(row)
    table=['| Heterogeneous network | Active after release | Minimum before refill | Transfers | Physical window s | Archive E2E s | Events / physical s | Physical peak MiB |',
           '|---|---:|---:|---:|---:|---:|---:|---:|']
    for (case,target),runs in sorted(groups.items()):
        r=runs[0];med=lambda k:median(x[k] for x in runs)
        assert r['aggregate']['active']['minimum']==r['aggregate']['active']['maximum']==target
        table.append(f"| {case} | {target:,} | {r['aggregate']['active_before_refill']['minimum']:,} | {r['aggregate']['transfers']['sum']:,} | {med('window_physical_including_origin_release_seconds'):.3f} | {med('end_to_end_through_archive_seconds'):.3f} | {med('events_per_physical_second'):,.0f} | {med('physical_peak_rss_bytes')/2**20:.1f} |")
    (directory/'TABLE.md').write_text('\n'.join(table)+'\n')
    dump(directory/'report.json',dict(schema='uc.high-occupancy-mobile-control.v1',prepared=prepared,runs=rows,source_identity=sources,helper_sha256=helper_sha,
        purpose='Sustained heterogeneous-length activity control; original regular-length results are unchanged.',preservation=protection()))

if __name__=='__main__':main()
