# SPDX-License-Identifier: MPL-2.0
"""Isolated Paper I comparison utilities; no frozen execution code is edited."""
from pathlib import Path
import sys,json,hashlib,gzip,platform,subprocess,os
ROOT=Path(__file__).resolve().parents[2]
CODE=Path(__file__).resolve().parent
HERE=Path(os.environ.get('UC_PAPER1_COMPARISON_OUTPUT',str(CODE))).resolve()
SEM=ROOT/'experiments/rust_parity_prototype/semantic_profiles_v1'
sys.path.insert(0,str(ROOT/'src'));sys.path.insert(0,str(SEM))
from backend import SemanticRun,SemanticCityRun
from run import DemandSpec
from urban_cybernetics.authority_system.native import library_path
LIB = library_path()
VERSION='uc.paper1-corrected-rust-comparison.v1'
def digest(x):return hashlib.sha256(json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def write(path,x):
 path=Path(path);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(x,sort_keys=True,indent=2,allow_nan=False)+'\n')
def archive(path,rows):
 path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
 with gzip.open(path,'wt') as f:
  for r in rows:f.write(json.dumps(r,sort_keys=True,separators=(',',':'))+'\n')
def protected():
 files={}
 for name,expected in json.loads((SEM/'PUBLIC_NATIVE_SOURCES.json').read_text()).items():
  actual=hashlib.sha256((ROOT/name).read_bytes()).hexdigest()
  if actual != expected:raise ValueError(f'Native source identity mismatch: {name}')
  files[name]=actual
 for p in (ROOT/'src').rglob('*.py'):files[str(p.relative_to(ROOT))]=hashlib.sha256(p.read_bytes()).hexdigest()
 return files

def refuse_sealed():
 if (HERE/'MANIFEST.json').exists():raise RuntimeError('Evidence is sealed; choose a fresh UC_PAPER1_COMPARISON_OUTPUT directory')

def git_head():
 if not (ROOT / '.git').exists():return None
 return subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()

def retained_baseline(path):
 roots = Path(os.environ.get('UC_PAPER1_BASELINE_ROOT', ROOT))
 candidate = roots / path
 index = json.loads((CODE / 'BASELINE_INPUTS.json').read_text())
 digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
 if digest != index[path]['sha256']:
  raise ValueError(f'Baseline identity mismatch: {path}')
 return candidate

def provenance():return dict(harness_sha256={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(CODE.glob('*.py'))},version=VERSION,git_head=git_head(),python=sys.version,platform=platform.platform(),library_sha256=hashlib.sha256(LIB.read_bytes()).hexdigest(),semantic_profile='ltm_corrected_v1',specification_sha256=hashlib.sha256((SEM/'SEMANTICS.md').read_bytes()).hexdigest())

def event_dicts(n):
 return [dict(sequence_number=s,packet_id=p,event_type=k,entity_id=l,physical_tick=t) for s,p,k,l,t in n.events()]
def python_events(e):
 return [dict(sequence_number=x.sequence_number,packet_id=x.packet_id,event_type=x.event_type.value,entity_id=x.entity_id,physical_tick=x.physical_tick) for x in e.event_log]
def vehicle_rows(events,demands,packet_demand,horizon):
 rows={d.demand_id:dict(demand_id=d.demand_id,departure=d.departure,route=list(d.route),admission=None,completion=None,queue_ticks=0,queue_episodes=0,queue=[] ) for d in demands}
 queue={}
 for x in events:
  d=rows[packet_demand[x['packet_id']]];t=x['physical_tick'];k=x['event_type']
  if k=='instantiated':d['admission']=t
  elif k=='completed':d['completion']=t
  elif k=='queue_entry':queue[x['packet_id']]=t;d['queue_episodes']+=1
  elif k=='queue_exit':q=queue.pop(x['packet_id']);d['queue_ticks']+=t-q;d['queue'].append([q,t])
 for p,t in queue.items():d=rows[packet_demand[p]];d['queue_ticks']+=horizon-t;d['queue'].append([t,None])
 for d in rows.values():
  d['origin_wait_observed']=max(0,(d['admission'] if d['admission'] is not None else horizon)-d['departure']);d['origin_wait_censored']=d['admission'] is None
 return rows
