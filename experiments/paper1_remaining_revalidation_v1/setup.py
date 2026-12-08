# SPDX-License-Identifier: MPL-2.0
"""Reuse the sealed comparison infrastructure without changing it."""
import os,sys
from pathlib import Path
CODE_REMAINING=Path(__file__).resolve().parent
OUT=Path(os.environ.get('UC_PAPER1_REVALIDATION_OUTPUT', CODE_REMAINING)).resolve()
BASE=CODE_REMAINING.parent/'paper1_corrected_rust_comparison_v1'
os.environ['UC_PAPER1_COMPARISON_OUTPUT']=str(OUT)
sys.path.insert(0,str(BASE))
from common import *
VERSION_REMAINING='uc.paper1-remaining-revalidation.v1'
