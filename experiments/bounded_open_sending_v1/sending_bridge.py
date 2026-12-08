# SPDX-License-Identifier: MPL-2.0
"""Explicit bounded sending selection over either native receiving profile."""

import ctypes
import hashlib
from pathlib import Path

from urban_cybernetics.authority_system import native
from urban_cybernetics.extensions.bounded_open_sending import BOUNDED_OPEN_SENDING_POLICY
from urban_cybernetics.extensions.gate_aware_fractional_service import GateAwareFractionalServiceLoadingEngine


_historical = native.load()
DemandSpec = _historical.DemandSpec


class _BoundedOpenSending:
    def _enable_bounded_sending(self):
        try:
            self.lib.pp_enable_bounded_open_sending.argtypes = [ctypes.c_void_p]
            self.lib.pp_enable_bounded_open_sending.restype = ctypes.c_int
            self.lib.pp_sending_policy_id.argtypes = [ctypes.c_void_p]
            self.lib.pp_sending_policy_id.restype = ctypes.c_char_p
            self._call("pp_enable_bounded_open_sending")
            if self.sending_policy_id != BOUNDED_OPEN_SENDING_POLICY:
                raise RuntimeError("native library did not select bounded open sending")
        except BaseException:
            self.close()
            raise

    @property
    def sending_policy_id(self):
        self.tick
        return self.lib.pp_sending_policy_id(self._engine).decode("ascii")

    def execution_identity(self):
        return {
            **super().execution_identity(),
            "sending_policy_id": self.sending_policy_id,
            "sending_spec_sha256": hashlib.sha256(Path(__file__).with_name("POLICY.md").read_bytes()).hexdigest(),
            "service_evidence_phase": "canonical physical events; historical V2 service ledger disabled",
            "late_origin_accounting": (
                "corrected native receiving" if self.semantic_profile == "ltm_corrected_v1"
                else "historical Python compatibility receiving"
            ),
        }


class BoundedOpenSendingRun(_BoundedOpenSending, _historical.SemanticRun):
    """Native dense execution configured by a pristine constant-rate V2 engine."""

    def __init__(self, reference, demands=(), *, library, semantic_profile):
        if type(reference) is not GateAwareFractionalServiceLoadingEngine:
            raise TypeError("bounded sending requires pristine V2 configuration")
        super().__init__(reference, demands, library=library, semantic_profile=semantic_profile)
        self._enable_bounded_sending()


class BoundedOpenSendingCityRun(_BoundedOpenSending, _historical.SemanticCityRun):
    """Native sparse city execution configured by a pristine city V2 engine."""

    def __init__(self, reference, *, library, semantic_profile):
        super().__init__(reference, library=library, semantic_profile=semantic_profile)
        self._enable_bounded_sending()
