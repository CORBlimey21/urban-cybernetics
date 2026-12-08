# SPDX-License-Identifier: MPL-2.0
from pathlib import Path
import sys,json,hashlib,subprocess,os,platform,ctypes as ct
HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
sys.path.insert(0,str(ROOT/'src'))
sys.path.insert(0,str(HERE.parent/'semantic_profiles_v1'))
from backend import SemanticCityRun,SemanticRun,load_library,PROFILES
from urban_cybernetics.topology.cork import load_cork_canonical_network
from urban_cybernetics.demand.cork_synthetic import build_cork_synthetic_demand,resolve_cork_weighted_routes
from urban_cybernetics.demand.scheduled_loading import ScheduledDemandLoader
from urban_cybernetics.experiments.cork_city_scale import _build_engine
from adapter import DemandSpec
from run import digest
GRAPH=Path(os.environ.get('UC_CORK_GRAPHML', ROOT/'external/pinned/cork_full_drive.graphml'))
FROZEN_LIB=HERE.parent/'semantic_profiles_v1/target/release/libuc_rust_parity_prototype.dylib'
# The preserved bridges adjust sys.path for their own modules. Prefer this
# experiment for uniquely local orchestration/cache/benchmark module imports.
sys.path.insert(0,str(HERE))

def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()

def preservation():
    v=json.loads((HERE/'preservation.json').read_text())
    for group in ('files','libraries'):
        for name,expected in v[group].items():assert sha(ROOT/name)==expected,name
    assert subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()==v['git_head']
    status=subprocess.check_output(['git','status','--porcelain=v1','--untracked-files=all'],cwd=ROOT,text=True)
    remove=lambda s:'\n'.join(l for l in s.splitlines() if not l[3:].startswith(str(HERE.relative_to(ROOT))+'/'))
    assert remove(status)==remove(v['initial_status'])
    return dict(files=len(v['files']),libraries=len(v['libraries']),unchanged=True,git_head=v['git_head'])

def build_native():
    cargo='/opt/homebrew/opt/rustup/bin/cargo'
    subprocess.run([cargo,'build','--offline','--release','--manifest-path',str(HERE/'Cargo.toml')],check=True)
    return HERE/'target/release/libuc_rust_parity_prototype.dylib'

def event_line(row):
    return (json.dumps(dict(zip(('sequence_number','packet_id','event_type','entity_id','physical_tick'),row)),sort_keys=True,separators=(',',':'))+'\n').encode()

def python_events_output(n,path):
    events=n.events();h=hashlib.sha256();first={};done=[];exposure=0;cancelled=0
    with Path(path).open('wb') as f:
        for row in events:
            line=event_line(row);h.update(line);f.write(line)
            _,p,kind,_,tick=row
            if kind=='instantiated':first[p]=tick
            elif kind=='completed':done.append(tick-first.pop(p))
            elif kind=='cancelled':first.pop(p);cancelled+=1
    exposure=sum(n.tick-t for t in first.values())
    return dict(event_stream_sha256=h.hexdigest(),events=len(events),admitted=len(first)+len(done)+cancelled,
        completed=len(done),cancelled=cancelled,active=len(first),completed_travel_ticks=sum(done),
        completed_min_ticks=min(done) if done else None,completed_max_ticks=max(done) if done else None,
        right_censored_exposure_ticks=exposure,bytes=Path(path).stat().st_size,
        full_system_travel_ticks=sum(done) if not first and not cancelled and not n.snapshot()['pending'] else None)
