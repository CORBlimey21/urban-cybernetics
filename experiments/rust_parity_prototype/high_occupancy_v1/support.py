# SPDX-License-Identifier: MPL-2.0
"""Experiment-local paths, ABI and preservation; established modules are read-only."""
from pathlib import Path
import sys,os,json,hashlib,ctypes as ct,subprocess,platform,time
sys.dont_write_bytecode=True
EXP=Path(__file__).resolve().parent
ROOT=EXP.parents[2]
sys.path.insert(0,str(ROOT/'src'))
sys.path.insert(0,str(EXP.parent/'pipeline_redesign_v1'))
import native as abi
sys.path.insert(0,str(EXP))
import numpy as np
NONE=2**32-1
LIB=Path(os.environ.get("UC_OCCUPANCY_LIBRARY", EXP/'target/release/libuc_rust_parity_prototype.dylib'))
OUTPUT=Path(os.environ.get("UC_OCCUPANCY_OUTPUT", EXP/"local-runs")).resolve()
ROW_NAMES='tick active_before_refill active admitted completed pending queued transfers exits origins events occupied_links transfer_links transfer_nodes sending_domains candidates trace_records step_ns refill_ns observer_ns'.split()
ROW_DTYPE=np.dtype([(n,'<u8') for n in ROW_NAMES])
EVENT_DTYPE=np.dtype([(n,t) for n,t in zip('sequence tick packet link downstream kind'.split(),['<u8','<u8','<u4','<u4','<u4','<u4'])])
PACKET_DTYPE=np.dtype([(n,t) for n,t in zip('demand position status queued entry_tick entry_sequence'.split(),['<u4']*4+['<u8']*2)])
DEMAND_DTYPE=np.dtype([('departure','<u8'),('source','<u4'),('reserved','<u4')])
PHYSICS_DTYPE=np.dtype([(n,t) for n,t in zip('sending_in sending_out receiving_in receiving_out entries exits raw_vacancy sending_integer receiving_integer receiving_slots backward_lag'.split(),['<f8']*4+['<u8']*2+['<i8']+['<u4']*4)])
INFO_NAMES='tick active admitted completed pending queued events rows measurement_start_row cohort_count cohort_exited cohort_transferred unique_exited unique_transferred event_capacity_bytes packet_capacity_bytes trace_capacity_bytes route_steps'.split()

def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        while chunk:=f.read(2**20):h.update(chunk)
    return h.hexdigest()

def dump(path,value):
    path=Path(path);temp=path.with_name(path.name+'.tmp')
    temp.write_text(json.dumps(value,indent=2,allow_nan=False)+'\n');os.replace(temp,path)

def source_identity():
    return {str(p.relative_to(EXP)):sha(p) for p in [*sorted(EXP.glob('*.py')),*sorted((EXP/'src').glob('*.rs')),EXP/'Cargo.toml',EXP/'Cargo.lock']}

def protection():
    expected = json.loads((EXP / "RUST_SOURCES.json").read_text())
    for name, digest in expected.items():
        if sha(EXP / name) != digest:
            raise ValueError(f"Occupancy native source identity mismatch: {name}")
    return {"verified_native_files": len(expected), "semantic_profile": "ltm_corrected_v1"}

def library():
    lib=abi.library(LIB);p=ct.c_void_p;u=ct.c_uint32;z=ct.c_uint64
    for name,(args,result) in {
        'ho_create':([p,ct.POINTER(u),ct.POINTER(u),u,ct.POINTER(u),z],p),
        'ho_step':([p,u],ct.c_int),'ho_mark':([p],ct.c_int),'ho_info':([p,ct.POINTER(z)],ct.c_int),
        'ho_export':([p,ct.c_char_p],ct.c_int),'ho_reconstruct':([p],ct.c_int),
        'ho_destroy':([p],None),'ho_error':([p],ct.c_char_p)}.items():
        getattr(lib,name).argtypes=args;getattr(lib,name).restype=result
    lib.pp_semantic_profile_id.argtypes=[p];lib.pp_semantic_profile_id.restype=ct.c_char_p
    return lib

def call(lib,ctx,name,*args):
    if getattr(lib,name)(ctx,*args):raise RuntimeError(lib.ho_error(ctx).decode())

def info(lib,ctx):
    raw=(ct.c_uint64*len(INFO_NAMES))();call(lib,ctx,'ho_info',raw)
    return dict(zip(INFO_NAMES,raw))

def create_engine(case,lib):
    ptr=lambda a,ty:a.ctypes.data_as(ct.POINTER(ty))
    c=case
    e=lib.xp_create_city(ptr(c['links'],abi.shared.CLink),ptr(c['physics'],abi.PhysicsInit),len(c['links']),
        ptr(c['nodes'],abi.NodeInit),len(c['nodes']),ptr(c['indices'],ct.c_uint32),len(c['indices']),
        ptr(c['movements'],abi.MovementConfig),len(c['movements']),1)
    if not e:raise ValueError('physical configuration rejected')
    try:
        lib.pp_semantic_profile_id.argtypes=[ct.c_void_p];lib.pp_semantic_profile_id.restype=ct.c_char_p
        if lib.pp_semantic_profile_id(e).decode()!='ltm_corrected_v1':raise ValueError('incorrect profile')
        if lib.np_start(e):raise ValueError(lib.np_error(e).decode())
        return e
    except BaseException:lib.np_destroy(e);raise

def create(case,lib,target):
    e=create_engine(case,lib);ptr=lambda a:a.ctypes.data_as(ct.POINTER(ct.c_uint32))
    try:
        ctx=lib.ho_create(e,ptr(case['route_offsets']),ptr(case['routes']),len(case['routes']),ptr(case['order']),target)
        if not ctx:raise ValueError('invalid workload configuration')
        return ctx
    except BaseException:lib.np_destroy(e);raise

def case_path(name):return OUTPUT/'cases'/name

def read_case(name):
    path=case_path(name)
    with np.load(path.with_suffix('.npz'),allow_pickle=False) as f:arrays={k:f[k] for k in f.files}
    meta=json.loads(path.with_suffix('.json').read_text())
    assert meta['arrays_sha256']==sha(path.with_suffix('.npz'))
    return arrays,meta
