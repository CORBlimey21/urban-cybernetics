# SPDX-License-Identifier: MPL-2.0
"""Explicit semantic selection over the preserved opt-in configuration bridges."""
from pathlib import Path
import sys,ctypes as ct,subprocess,hashlib,json,weakref
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'city_scale'))
from bridge import ParityRun,CityRun,load_library,protection,ROOT

PROFILES={'python_v1_compat':0,'ltm_corrected_v1':1}

def build():
    cargo='/opt/homebrew/opt/rustup/bin/cargo'
    subprocess.run([cargo,'build','--release','--offline','--manifest-path',str(HERE/'Cargo.toml')],check=True)
    return str(HERE/'target/release/libuc_rust_parity_prototype.dylib')

class SemanticMixin:
    def _select(self,profile):
        try:
            self.lib.pp_select_semantics.argtypes=[ct.c_void_p,ct.c_uint32]
            self.lib.pp_select_semantics.restype=ct.c_int
            self.lib.pp_semantic_profile.argtypes=[ct.c_void_p]
            self.lib.pp_semantic_profile.restype=ct.c_uint32
            self.lib.pp_semantic_profile_id.argtypes=[ct.c_void_p]
            self.lib.pp_semantic_profile_id.restype=ct.c_char_p
            self._call('pp_select_semantics',PROFILES[profile])
            assert self.semantic_profile==profile
        except BaseException:
            self.close();raise

    @property
    def semantic_profile(self):
        self.tick
        return self.lib.pp_semantic_profile_id(self._engine).decode('ascii')

    def execution_identity(self):
        return dict(semantic_profile_id=self.semantic_profile,
            specification_sha256=hashlib.sha256((HERE/'SEMANTICS.md').read_bytes()).hexdigest(),
            service_evidence_phase='physical_step_finalization',
            late_origin_accounting='Canonical link-entry events; corrected profile immediately debits closing credit after step finalization.',
            reconstruction='read_only_physical_state; historical credit/readiness/allocator diagnostics unavailable')

class SemanticRun(SemanticMixin,ParityRun):
    def __init__(self,reference,demands=(),*,library,semantic_profile):
        if semantic_profile not in PROFILES:raise ValueError('unknown semantic profile')
        if semantic_profile=='ltm_corrected_v1' and reference.model_profile_id!='parity_ltm_v1':
            raise ValueError('corrected profile requires explicit parity_ltm_v1 physical configuration')
        super().__init__(reference,demands,library=load_library(library) if isinstance(library,(str,Path)) else library)
        if self.readiness_enabled:
            self._readiness_codec.run=weakref.proxy(self)
        self._select(semantic_profile)

class SemanticCityRun(SemanticMixin,CityRun):
    def __init__(self,reference,*,library,semantic_profile):
        if semantic_profile not in PROFILES:raise ValueError('unknown semantic profile')
        super().__init__(reference,library=library)
        self._select(semantic_profile)

def preserved():
    baseline=json.loads((HERE/'preserved_baseline.json').read_text())
    for group in ('files','original_libraries'):
        for name,expected in baseline[group].items():
            assert hashlib.sha256((ROOT/name).read_bytes()).hexdigest()==expected,name
    return dict(**protection(),prior_prototype_files_checked=len(baseline['files']),original_libraries_checked=2)
