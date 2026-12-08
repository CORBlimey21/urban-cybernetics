# SPDX-License-Identifier: MPL-2.0
"""Compile immutable junction metadata once per topology node."""
from urban_cybernetics.topology.canonical import CanonicalNode

class CachedCanonicalNode(CanonicalNode):
    def junction_spec(self):
        value=self.__dict__.get('_junction')
        if value is None:
            value=super().junction_spec();object.__setattr__(self,'_junction',value)
        return value
