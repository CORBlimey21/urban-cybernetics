"""Small regressions for the empirical operators and outlet ceiling."""
import numpy as np
import pytest

from evaluate import assert_boundary, mean_stock, released
from observations import BINS, FT, add_residence, crossing_times


def test_crossing_sign_and_gaps():
    assert crossing_times(np.array([0., .1, .2, .4]), np.array([9.,11.,9.,11.]),10.) == [
        (.05,1,0),(.15000000000000002,-1,1)]
    assert crossing_times(np.array([0., .2]),np.array([9.,11.]),10.) == []


def test_observed_residence_splits_at_space_and_time_boundaries():
    stock = np.zeros((2,len(BINS)-1))
    displacement = np.zeros_like(stock)
    add_residence(np.array([14.95,15.05]),np.array([0.,2.]),[0.,1.,2.],stock,displacement)
    assert np.allclose(stock[:,:2],[[.05,0],[0,.05]])
    assert np.allclose(displacement[:,:2],[[FT,0],[0,FT]])


def test_stock_operator_includes_censoring_and_half_open_membership():
    occupied = mean_stock({"a": 14., "b": 15., "c": 718.},{"a": 16., "b": 30.})
    assert np.allclose(occupied[:3],[1/15,16/15,0])
    assert occupied[-1] == pytest.approx(2/15)


def test_outlet_opportunities_expire_and_cannot_be_borrowed():
    assert [released(t,4,2) for t in range(8)] == [0,1,1,2,0,1,1,2]
    event = lambda i,t: (i,i,"link_entry","OUT",t)
    assert assert_boundary([event(0,3),event(1,3)], [2,0],4,6) == 2
    with pytest.raises(AssertionError):
        assert_boundary([event(0,2),event(1,2)],[2,0],4,6)
    with pytest.raises(AssertionError):
        assert_boundary([event(0,4)],[2,0],4,6)
