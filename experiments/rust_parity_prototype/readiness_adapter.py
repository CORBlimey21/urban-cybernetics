# SPDX-License-Identifier: MPL-2.0
"""Canonical V3 codec only. Dynamics, retention and numerical aggregates are Rust."""
import ctypes as ct
import hashlib
from urban_cybernetics.compiler.model import canonical_json, stable_hash
from urban_cybernetics.extensions.discharge_readiness_fractional_service import DischargeReadinessEvidence

MODES=('no_demand','red_decay','green_recovery','uncontrolled_full_readiness')
class ReadinessRecord(ct.Structure):
    _fields_=[('tick',ct.c_uint64)]+[(n,ct.c_uint32) for n in ('link','mode','controlled','eligible','retained','service_record')]+[(n,ct.c_double) for n in ('opening','mean','closing','control')]
class ReadinessState(ct.Structure):
    _fields_=[(n,ct.c_uint32) for n in ('controlled','mode','eligible','has_transition')]+[('tick',ct.c_uint64)]+[(n,ct.c_double) for n in ('current','green_decay','green_integral','red_decay','red_integral','opening','mean','closing','control')]
class ReadinessAggregate(ct.Structure):
    _fields_=[(n,ct.c_uint64) for n in ('green','red','idle','whole','consumed','expired')]+[(n,ct.c_double) for n in ('sum_green','nominal','effective','lost','minimum','mean_green')]+[(n,ct.c_uint32) for n in ('active','previous_mode')]

class ReadinessCodec:
    def __init__(self,run):
        self.run=run;self.offset=0;self.service=[];self.readiness=[]
        self.hasher=hashlib.sha256(b'uc.discharge-readiness-logical-evidence.v1\0')
        self.count=0
    def digest_record(self,kind,payload):
        encoded=canonical_json(dict(record_kind=kind,payload=payload)).encode('utf-8')
        self.hasher.update(len(encoded).to_bytes(8,'big'));self.hasher.update(encoded);self.count+=1
    def sync(self):
        n=self.run;n.tick;n._all_service_evidence(encode=False)
        pointer=n.lib.pp_readiness_records(n._engine);cfg=n.service_config
        for i in range(self.offset,n.lib.pp_readiness_record_count(n._engine)):
            r=pointer[i];sending=n._service_evidence_cache[r.service_record];receiving=n._service_evidence_cache[r.service_record+1]
            record=None
            if r.controlled:
                domain=n.links[r.link].link_id
                record=DischargeReadinessEvidence(tick=r.tick,service_account_id=sending.service_account_id,
                    service_domain_id=domain,readiness_domain_id=domain,transition_mode=MODES[r.mode],
                    opening_readiness=r.opening,interval_mean_readiness_multiplier=r.mean,closing_readiness=r.closing,
                    gate_availability_factor=r.control,tau_green_seconds=cfg.tau_green_seconds,tau_red_seconds=cfg.tau_red_seconds,
                    tick_duration_seconds=sending.tick_duration_seconds,base_continuous_allowance=sending.base_continuous_allowance,
                    effective_continuous_allowance=sending.effective_continuous_allowance,
                    opening_fractional_credit=sending.opening_fractional_credit,whole_service_exposed=sending.whole_service_exposed,
                    physically_consumed_service=sending.physically_consumed_service,
                    expired_unconsumed_whole_service=sending.expired_unconsumed_whole_opportunity,
                    closing_fractional_credit=sending.closing_fractional_credit,eligible_demand_count=r.eligible,
                    relevant_movement_ids=sending.relevant_movement_ids,relevant_packet_ids=sending.relevant_packet_ids,
                    consumed_packet_ids=sending.consumed_packet_ids,policy_id=cfg.version,physical_config_hash=cfg.config_hash)
            self.digest_record('effective_rate_service',sending.to_dict())
            if record is not None:self.digest_record('discharge_readiness',record.to_dict())
            self.digest_record('effective_rate_service',receiving.to_dict())
            assert n.lib.pp_service_retained(n._engine,r.service_record)==r.retained
            assert n.lib.pp_service_retained(n._engine,r.service_record+1)==r.retained
            if r.retained:
                self.service.extend((sending,receiving))
                if record is not None:self.readiness.append(record)
        self.offset=n.lib.pp_readiness_record_count(n._engine)
        assert self.count==n.lib.pp_logical_record_count(n._engine)
        assert len(self.service)+len(self.readiness)==n.lib.pp_retained_record_count(n._engine)
    def digest(self):self.sync();return self.hasher.copy().hexdigest()
    def service_evidence(self):self.sync();return [v.to_dict() for v in self.service]
    def readiness_evidence(self):self.sync();return [v.to_dict() for v in self.readiness]
    def recorded_hash(self):
        self.sync();return stable_hash('discharge-readiness-recorded-evidence',dict(
            recording_config_hash=self.run.service_config.recording_config_hash,
            logical_evidence_digest=self.hasher.copy().hexdigest(),
            retained_service_records=[v.to_dict() for v in self.service],
            retained_readiness_records=[v.to_dict() for v in self.readiness]))
    def states(self):
        n=self.run;n.tick;result={}
        for i,l in enumerate(n.links):
            s=ReadinessState();n._call('pp_readiness_state',i,ct.byref(s))
            result[l.link_id]={key:getattr(s,key).hex() if t is ct.c_double else getattr(s,key) for key,t in s._fields_}
        return result
    def summary(self):
        self.sync();n=self.run;domains=[]
        for i,l in enumerate(n.links):
            a=ReadinessAggregate();n._call('pp_readiness_aggregate',i,ct.byref(a))
            if not a.active:continue
            pointer=n.lib.pp_readiness_restarts(n._engine,i);count=n.lib.pp_readiness_restart_count(n._engine,i)
            domains.append(dict(domain_id=l.link_id,green_ticks=a.green,red_ticks=a.red,no_demand_ticks=a.idle,
                nominal_enabled_allowance=a.nominal,effective_allowance=a.effective,startup_lost_service=a.lost,
                whole_service_exposed=a.whole,physically_consumed_service=a.consumed,expired_whole_service=a.expired,
                minimum_readiness=a.minimum,red_to_green_opening_readiness=[pointer[k] for k in range(count)],
                mean_readiness_during_green=None if not a.green else a.mean_green))
        for domain in domains:
            if not domain['green_ticks']:domain['sum_green_mean_readiness']=0.0
        cfg=n.service_config
        payload=dict(policy_id=cfg.version,physical_config_hash=cfg.config_hash,recording_config_hash=cfg.recording_config_hash,
            evidence_mode=cfg.evidence_mode,logical_evidence_digest=self.hasher.copy().hexdigest(),
            logical_evidence_record_count=n.lib.pp_logical_record_count(n._engine),
            retained_logical_evidence_record_count=n.lib.pp_retained_record_count(n._engine),domains=domains)
        return dict(**payload,summary_hash=stable_hash('discharge-readiness-summary',payload))
