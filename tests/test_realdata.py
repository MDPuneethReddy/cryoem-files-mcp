"""Opt-in real-data checks for check_import_settings (see docs/real-data-tests.md).

Skipped unless CRYOEM_REALDATA points to a folder with the dataset subfolders described there. Never run in
default CI and never downloads anything.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from cryoem_files_mcp.paths import set_roots
from cryoem_files_mcp.settings import PlannedSettings, check_import_settings

ROOT = os.environ.get("CRYOEM_REALDATA")
pytestmark = pytest.mark.skipif(not ROOT, reason="set CRYOEM_REALDATA to run real-data tests")


def _dataset(name: str) -> Path:
    p = Path(ROOT or ".") / name
    if not p.is_dir():
        pytest.skip(f"{name} not present under CRYOEM_REALDATA")
    set_roots([str(p)])
    return p


def _errors(r):
    return {f["id"] for f in r["findings"] if f["severity"] == "error"}


def test_relion_tutorial_documented_settings():
    d = _dataset("relion_tutorial")
    plan = PlannedSettings(pixel_size_A=0.885, voltage_kV=200, cs_mm=1.4, dose_per_frame_e_per_A2=1.277,
                           gain_rotation=0, gain_flip=0)
    r = check_import_settings(d, plan, n_frames=50)
    assert not _errors(r), r["findings"]
    assert r["facts"]["orientation"]["required_motioncor_relion_flags"]["rot"] == 0
    assert r["facts"]["orientation"]["required_motioncor_relion_flags"]["flip"] == 0


def test_relion_tutorial_wrong_settings_caught():
    d = _dataset("relion_tutorial")
    plan = PlannedSettings(pixel_size_A=1.77, voltage_kV=200, cs_mm=1.4, dose_per_frame_e_per_A2=1.277,
                           gain_rotation=0, gain_flip=1)
    r = check_import_settings(d, plan, n_frames=50)
    assert "gain_orientation_wrong" in _errors(r)


def test_t20s_documented_settings():
    d = _dataset("t20s")
    plan = PlannedSettings(pixel_size_A=0.6575, voltage_kV=300, cs_mm=2.7, total_dose_e_per_A2=53)
    r = check_import_settings(d, plan, n_frames=50)
    assert not (_errors(r) & {"pixel_size_mismatch", "pixel_size_binning", "dose_mismatch", "gain_size_mismatch"})
    print("T20S orientation:", r["facts"].get("orientation"))


def test_empiar_10500_eer():
    d = _dataset("empiar_10500")
    plan = PlannedSettings(pixel_size_A=0.727, voltage_kV=300, total_dose_e_per_A2=40)
    r = check_import_settings(d, plan, n_frames=200)
    ids = {f["id"] for f in r["findings"]}
    assert "eer_gain_8k" in ids and "relion_eer_gain_convention" not in ids
    o = r["facts"].get("orientation") or {}
    assert o.get("best") == "rot0" and o.get("gain_convention", "").startswith("divide")


def test_empiar_11067_fractionation():
    d = _dataset("empiar_11067")
    plan = PlannedSettings(pixel_size_A=0.727, dose_per_frame_e_per_A2=0.02016, eer_frames_per_fraction=25)
    r = check_import_settings(d, plan, check_orientation=False)
    fr = r["facts"]["eer_fractionation"]
    assert fr["fractions"] == 50 and fr["leftover_eer_frames"] == 1
    assert "eer_fraction_dose" not in {f["id"] for f in r["findings"]}
