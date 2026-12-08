# SPDX-License-Identifier: MPL-2.0
"""Fresh-process physical/evolution/archival worker; no Python physical stepping."""
from support import *
import argparse,resource

def main():
    p=argparse.ArgumentParser();p.add_argument('--case',required=True);p.add_argument('--target',type=int,required=True)
    p.add_argument('--output',required=True);p.add_argument('--warmup-min',type=int);p.add_argument('--warmup-max',type=int)
    p.add_argument('--measure',type=int,default=4096);p.add_argument('--guard',type=float,default=120.)
    p.add_argument('--rss-limit-gib',type=float,default=4.);p.add_argument('--profile-gate',action='store_true');a=p.parse_args()
    started=time.perf_counter();directory=Path(a.output);directory.mkdir(parents=True,exist_ok=False)
    case,meta=read_case(a.case);lib=library();ctx=create(case,lib,a.target)
    preparation=time.perf_counter()-started
    warm_min=a.warmup_min if a.warmup_min is not None else (2000 if a.case=='cork' else 1200)
    warm_max=a.warmup_max if a.warmup_max is not None else (8000 if a.case=='cork' else 4000)
    status='complete';failure=None;phase='warmup';evolution_start=time.perf_counter();resource_samples=[]
    def sample_resources(phase):
        v=info(lib,ctx)
        resource_samples.append(dict(phase=phase,tick=v['tick'],active=v['active'],admitted=v['admitted'],events=v['events'],
            rss_high_water_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,event_capacity_bytes=v['event_capacity_bytes'],trace_capacity_bytes=v['trace_capacity_bytes']))
    def bounded():
        if time.perf_counter()-evolution_start>a.guard:raise TimeoutError('evolution wall guard')
        if resource.getrusage(resource.RUSAGE_SELF).ru_maxrss>a.rss_limit_gib*2**30:raise MemoryError('RSS guard')
    def phase_file(phase):dump(directory/'phase.json',dict(pid=os.getpid(),phase=phase,tick=info(lib,ctx)['tick']))
    try:
        phase_file('warmup')
        while (v:=info(lib,ctx))['tick']<warm_max and (v['tick']<warm_min or v['active']<a.target):
            bounded();call(lib,ctx,'ho_step',min(64,warm_max-v['tick']))
            if (now:=info(lib,ctx))['tick']%1024==0:
                sample_resources('warmup');print(a.case,a.target,'warmup',now['tick'],now['active'],flush=True)
        warm_info=info(lib,ctx);warmup_wall=time.perf_counter()-evolution_start
        call(lib,ctx,'ho_mark');phase_file('measurement');phase='measurement'
        if a.profile_gate:
            phase_file('ready_for_profiler');gate_start=time.perf_counter()
            while not (directory/'profile_go').exists():
                if time.perf_counter()-gate_start>30:raise TimeoutError('profile gate')
                time.sleep(.05)
            # External profiler setup/wait is outside evolution/resource guards.
            evolution_start+=time.perf_counter()-gate_start
        measurement_start=time.perf_counter()
        remaining=a.measure
        while remaining:
            bounded();ticks=min(64,remaining);call(lib,ctx,'ho_step',ticks);remaining-=ticks
            if (a.measure-remaining)%1024==0:sample_resources('measurement')
        measurement_wall=time.perf_counter()-measurement_start
        final=info(lib,ctx)
    except (RuntimeError,TimeoutError,MemoryError) as error:
        failure=dict(phase=phase,error=str(error));status='failed_or_resource_limited'
        final=info(lib,ctx);warm_info=locals().get('warm_info',final);warmup_wall=locals().get('warmup_wall',time.perf_counter()-evolution_start)
        measurement_wall=time.perf_counter()-locals().get('measurement_start',time.perf_counter())
    sample_resources('end');dump(directory/'resources.json',resource_samples)
    physical_peak=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    dump(directory/'phase.json',dict(pid=os.getpid(),phase='archive',tick=final['tick']))
    export_start=time.perf_counter();call(lib,ctx,'ho_export',str(directory).encode());export_seconds=time.perf_counter()-export_start
    rows=np.fromfile(directory/'ticks.bin',dtype=ROW_DTYPE);window=rows[final['measurement_start_row']:]
    aggregate={}
    for name in ROW_NAMES:
        if not len(window):aggregate[name]=dict(minimum=None,mean=None,maximum=None,sum=0);continue
        values=window[name];aggregate[name]=dict(minimum=int(values.min()),mean=float(values.mean()),maximum=int(values.max()),sum=int(values.sum()))
    events=np.memmap(directory/'events.bin',mode='r',dtype=EVENT_DTYPE)
    start_tick=int(window['tick'][0])-1 if len(window) else final['tick']
    is_transfer=(events['kind'][:-1]==2)&(events['kind'][1:]==1)&(events['packet'][:-1]==events['packet'][1:])&(events['tick'][:-1]>start_tick)
    transfer_up=events['link'][:-1][is_transfer]
    census=dict(distinct_transfer_links=int(len(np.unique(transfer_up))),distinct_transfer_nodes=int(len(np.unique(case['heads'][transfer_up]))))
    physical=sum(aggregate[k]['sum'] for k in ('step_ns','refill_ns'))/1e9
    step=aggregate['step_ns']['sum']/1e9
    event_count=aggregate['events']['sum'];transfers=aggregate['transfers']['sum']
    assert transfers==int(is_transfer.sum())
    hash_start=time.perf_counter()
    hashes={f.name:sha(f) for f in directory.glob('*.bin') if f.name!='ticks.bin'}
    scientific_ticks=np.column_stack([rows[n] for n in ROW_NAMES if not n.endswith('_ns')])
    hashes['deterministic_tick_metrics']=hashlib.sha256(scientific_ticks.tobytes()).hexdigest()
    hashing_seconds=time.perf_counter()-hash_start
    through_archive=time.perf_counter()-started
    native_reconstruction=None;replay_time=None
    if failure is None:
        replay_start=time.perf_counter()
        try:call(lib,ctx,'ho_reconstruct');native_reconstruction='passed'
        except RuntimeError as error:native_reconstruction=str(error);failure=dict(phase='native_reconstruction',error=str(error));status='failed'
        replay_time=time.perf_counter()-replay_start
    final_peak=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss;lib.ho_destroy(ctx)
    report=dict(schema='uc.high-occupancy-run.v1',case=a.case,target=a.target,semantic_profile='ltm_corrected_v1',status=status,failure=failure,
        library_sha256=sha(LIB),input_arrays_sha256=meta['arrays_sha256'],warmup=warm_info,final=final,
        window_start_tick=start_tick,measurement_ticks=len(window),tick_seconds=meta['tick_seconds'],
        aggregate=aggregate,census=census,transfer_active_tick_fraction=float(np.mean(window['transfers']>0)) if len(window) else None,
        initial_cohort_exit_fraction=final['cohort_exited']/final['cohort_count'] if final['cohort_count'] else None,
        initial_cohort_transfer_fraction=final['cohort_transferred']/final['cohort_count'] if final['cohort_count'] else None,
        window_physical_step_seconds=step,window_physical_including_origin_release_seconds=physical,
        transfers_per_physical_second=transfers/physical if physical else None,events_per_physical_second=event_count/physical if physical else None,
        transfers_per_simulated_second=transfers/(len(window)*meta['tick_seconds']) if len(window) else None,
        real_time_factor=len(window)*meta['tick_seconds']/physical if physical else None,
        preparation_seconds=preparation,source_preparation_seconds=meta['preparation_seconds'],warmup_evolution_wall_seconds=warmup_wall,
        measurement_evolution_wall_seconds=measurement_wall,export_seconds=export_seconds,hashing_seconds=hashing_seconds,
        end_to_end_through_archive_seconds=through_archive,native_reconstruction_seconds=replay_time,
        end_to_end_including_native_reconstruction_seconds=time.perf_counter()-started,
        physical_peak_rss_bytes=physical_peak,peak_rss_including_reconstruction_bytes=final_peak,
        native_reconstruction=native_reconstruction,hashes=hashes,
        timing='After imports; prepared-case load/config through full portable archive/hashes. Source preparation reported separately. Physical step is unchanged Engine.advance; origin-release time includes input controller and submit_demand. Observer overhead reported in ticks. Native reconstruction is separate. Independent verification runs later in a separate process.',
        synthetic_uncalibrated=True)
    dump(directory/'report.json',report)
    print(a.case,a.target,status,'active',aggregate['active'],'transfers',transfers,'physical_s',physical,flush=True)
    if failure is not None:raise SystemExit(1)

if __name__=='__main__':main()
