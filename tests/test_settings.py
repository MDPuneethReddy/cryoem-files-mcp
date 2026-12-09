"""check_import_settings: every deliberately broken session must be caught; a clean one must pass.

All fixtures are generated at test time (no binary files in the repo). Movies are raw uint8 counts whose fixed
pattern is the gain (conftest.make_movie), so the orientation check has real signal.
"""

from __future__ import annotations

import numpy as np
import mrcfile
import pytest
import tifffile
from pydantic import ValidationError

from cryoem_files_mcp import settings as st
from cryoem_files_mcp.formats import FileProblem
from cryoem_files_mcp.settings import PlannedSettings, check_import_settings

from .conftest import make_gain, make_movie

PX = 0.83
FRAMES = 20
DOSE_PER_FRAME = 3.0
TOTAL = DOSE_PER_FRAME * FRAMES


def _mdoc(path, px=PX, dose=TOTAL, frames=FRAMES):
    path.write_text(f"PixelSpacing = {px}\nDataMode = 1\n\n[ZValue = 0]\nTiltAngle = 0\nPixelSpacing = {px}\n"
                    f"ExposureDose = {dose}\nNumSubFrames = {frames}\nBinning = 1\nExposureTime = 3\n")


def _write_gain_mrc(path, g, dtype=np.float32):
    with mrcfile.new(path, overwrite=True) as m:
        m.set_data(g.astype(dtype))
        m.voxel_size = PX


def session(root, k=0, flip=False, gain_shape=(256, 256), scale_to=None, defect="10 10 2 2\n", mdoc=True,
            gain_dtype=np.float32):
    """Movie + gain.mrc + defects.txt + mdoc. The movie's fixed pattern is transform(gain file, k, flip)."""
    g = make_gain(gain_shape)
    _write_gain_mrc(root / "gain.mrc", g, gain_dtype)
    make_movie(root / "movie_001.tif", g, k, flip, frames=FRAMES, dose=DOSE_PER_FRAME, scale_to=scale_to)
    if defect is not None:
        (root / "defects.txt").write_bytes(defect if isinstance(defect, bytes) else defect.encode())
    if mdoc:
        _mdoc(root / "movie_001.tif.mdoc")
    return root


# For an MRC gain and TIFF movies with an unrotated, unflipped pattern MotionCor3 needs -FlipGain 1, because it
# reads TIFF rows bottom-up and MRC rows as stored (TiffUtil/CLoadTiffImage.cpp). Same as gain._motioncor_flags.
GOOD = dict(pixel_size_A=PX, voltage_kV=300, cs_mm=2.7, total_dose_e_per_A2=TOTAL,
            dose_per_frame_e_per_A2=DOSE_PER_FRAME, gain_rotation=0, gain_flip=1, invert_gain=False)


def ids(r, severity=None):
    return {f["id"] for f in r["findings"] if severity is None or f["severity"] == severity}


# ------------------------------------------------------------------------------------------------ the clean case

def test_clean_session_passes(tmp_path):
    r = check_import_settings(session(tmp_path), PlannedSettings(**GOOD))
    assert r["counts"]["error"] == 0, r["findings"]
    assert r["counts"]["warning"] == 0, r["findings"]
    assert r["verdict"] == "no problems found"
    assert r["facts"]["orientation"]["required_motioncor_relion_flags"] == {"rot": 0, "flip": 1, "invert": False}
    mc = r["settings"]["motioncor3"]["command"]
    assert "-InTiff movie_001.tif" in mc and "-Gain gain.mrc -RotGain 0 -FlipGain 1" in mc
    assert "-PixSize 0.83" in mc and "-kV 300" in mc and "-FmDose 3" in mc and "-DefectFile defects.txt" in mc
    assert "-InvGain" not in mc
    rel = r["settings"]["relion"]
    assert "--angpix 0.83" in rel["import"] and "--kV 300" in rel["import"] and "--Cs 2.7" in rel["import"]
    assert "--gain_rot 0 --gain_flip 1" in rel["motioncorr"] and "--dose_per_frame 3" in rel["motioncorr"]
    cs = r["settings"]["cryosparc"]["import_movies"]
    assert cs["psize_A"] == PX and cs["total_dose_e_per_A2"] == TOTAL and cs["gainref_path"] == "gain.mrc"
    assert "Not covered" in r["settings"]["warp"]


def test_values_come_from_metadata_when_not_planned(tmp_path):
    r = check_import_settings(session(tmp_path), None, check_orientation=False)
    assert r["facts"]["pixel_size_A"] == {"value": PX, "source": "mdoc PixelSpacing"}
    assert r["facts"]["dose"]["total_e_per_A2"] == TOTAL
    assert r["facts"]["dose"]["per_frame_e_per_A2"] == DOSE_PER_FRAME
    assert "values_missing" in ids(r, "info")  # voltage and Cs are not in an mdoc
    assert "<kV>" in r["settings"]["motioncor3"]["command"]


def test_deterministic(tmp_path):
    session(tmp_path)
    a = check_import_settings(tmp_path, PlannedSettings(**GOOD))
    b = check_import_settings(tmp_path, PlannedSettings(**GOOD))
    assert a == b


# ------------------------------------------------------------------------------------------------ gain orientation

def test_flipped_gain_caught(tmp_path):
    r = check_import_settings(session(tmp_path, k=0, flip=True), PlannedSettings(**GOOD))
    assert "gain_orientation_wrong" in ids(r, "error")
    assert r["facts"]["orientation"]["required_motioncor_relion_flags"]["rot"] == 0
    assert r["facts"]["orientation"]["required_motioncor_relion_flags"]["flip"] == 0
    assert "-RotGain 0 -FlipGain 0" in r["settings"]["motioncor3"]["command"]


@pytest.mark.parametrize("k", [1, 2, 3])
def test_rotated_gain_caught(tmp_path, k):
    r = check_import_settings(session(tmp_path, k=k), PlannedSettings(**GOOD))
    assert "gain_orientation_wrong" in ids(r, "error")
    req = r["facts"]["orientation"]["required_motioncor_relion_flags"]
    # MotionCor rotates counter-clockwise in its own (bottom-up for TIFF) view; equivalent to gain._motioncor_flags
    assert st.same_mc_transform((256, 256), (req["rot"], req["flip"]), ((4 - k) % 4, 1))


def test_non_square_gain_rotated_90_caught(tmp_path):
    r = check_import_settings(session(tmp_path, k=1, gain_shape=(192, 256)), PlannedSettings(**GOOD))
    errs = ids(r, "error")
    assert "gain_rotated_90" in errs and "gain_orientation_wrong" in errs
    req = r["facts"]["orientation"]["required_motioncor_relion_flags"]
    assert req["rot"] % 2 == 1


def test_divisive_gain_needs_invgain_1(tmp_path):
    g = make_gain()
    _write_gain_mrc(tmp_path / "gain.mrc", g)
    make_movie(tmp_path / "movie_001.tif", g, 0, False, convention="divide", frames=FRAMES, dose=DOSE_PER_FRAME)
    r = check_import_settings(tmp_path, PlannedSettings(**GOOD))
    assert "gain_inversion_wrong" in ids(r, "error")
    assert "-InvGain 1" in r["settings"]["motioncor3"]["command"]


def test_required_flags_match_existing_motioncor_flags():
    """The brute-force solver agrees with gain._motioncor_flags for MRC gains in every case."""
    from cryoem_files_mcp.gain import _motioncor_flags
    for shape in ((4, 4), (3, 5)):
        for mt in ("tiff", "mrc", "eer"):
            for k in range(4):
                for flip in (False, True):
                    rot, f = st.required_motioncor_flags(shape, k, flip, mt, "mrc")
                    words = _motioncor_flags(mt, k, flip, False).split()
                    exp = (int(words[1]), int(words[3]))
                    assert st.same_mc_transform(shape, (rot, f), exp), (shape, mt, k, flip)


def test_motioncor_invgain_has_a_value():
    """MotionCor3 reads the value after -InvGain (CParseArgs FindVals); a bare flag means 0, no inversion."""
    from cryoem_files_mcp.gain import _motioncor_flags
    assert "-FlipGain 1 -InvGain 1 " in _motioncor_flags("tiff", 0, False, True)
    assert "InvGain" not in _motioncor_flags("tiff", 0, False, False)


# ------------------------------------------------------------------------------------------------ pixel size / binning

def test_pixel_size_off_by_two_caught(tmp_path):
    r = check_import_settings(session(tmp_path), PlannedSettings(**{**GOOD, "pixel_size_A": 2 * PX}),
                              check_orientation=False)
    assert "pixel_size_binning" in ids(r, "error")
    r = check_import_settings(tmp_path, PlannedSettings(**{**GOOD, "pixel_size_A": PX / 2}), check_orientation=False)
    assert "pixel_size_binning" in ids(r, "error")


def test_wrong_pixel_size_caught(tmp_path):
    r = check_import_settings(session(tmp_path), PlannedSettings(**{**GOOD, "pixel_size_A": 1.06}),
                              check_orientation=False)
    assert "pixel_size_mismatch" in ids(r, "error")
    r = check_import_settings(tmp_path, PlannedSettings(**{**GOOD, "pixel_size_A": 0.85}), check_orientation=False)
    assert "pixel_size_mismatch" in ids(r, "warning")


def test_metadata_sources_disagree(tmp_path):
    session(tmp_path)
    with mrcfile.new(tmp_path / "movie_000.mrc") as m:
        m.set_data(np.zeros((3, 256, 256), np.int16))
        m.voxel_size = 1.2
    r = check_import_settings(tmp_path, PlannedSettings(**GOOD), movie=tmp_path / "movie_000.mrc",
                              check_orientation=False)
    assert "pixel_sources_disagree" in ids(r, "warning")


def test_gain_twice_movie_size_caught(tmp_path):
    r = check_import_settings(session(tmp_path, scale_to="half"), PlannedSettings(**GOOD))
    assert "gain_binning_mismatch" in ids(r, "error")
    assert r["facts"]["gain"]["size_vs_movie"] == "gain_2x"


def test_gain_wrong_size_caught(tmp_path):
    session(tmp_path)
    _write_gain_mrc(tmp_path / "gain.mrc", make_gain((200, 300)))
    r = check_import_settings(tmp_path, PlannedSettings(**GOOD))
    assert "gain_size_mismatch" in ids(r, "error")


def test_gain_not_float32_caught(tmp_path):
    g = (make_gain() * 1000).astype(np.int16)
    session(tmp_path)
    with mrcfile.new(tmp_path / "gain.mrc", overwrite=True) as m:
        m.set_data(g)
    r = check_import_settings(tmp_path, PlannedSettings(**GOOD), check_orientation=False)
    assert "gain_not_float32" in ids(r, "error")


def test_two_gains_warned(tmp_path):
    session(tmp_path)
    _write_gain_mrc(tmp_path / "old_gain.mrc", make_gain(seed=5))
    r = check_import_settings(tmp_path, PlannedSettings(**GOOD), check_orientation=False)
    assert "several_gains" in ids(r, "warning")


# ------------------------------------------------------------------------------------------------ defect files

@pytest.mark.parametrize("content, fid", [
    (b"", "defect_empty"),
    ("10 10 2 2\n".encode("utf-16"), "defect_encoding"),
    (b"CameraSizeX 256\nCameraSizeY 256\nBadColumns 12 40\nBadPixels 3 4\n", "defect_serialem_format"),
    (b"5000 5000 2 2\n", "defect_outside_frame"),
    (b"10 10 0 5\n", "defect_nonpositive"),
    (b"hello world\n", "defect_no_entries"),
    (b"0 0 200 200\n", None),  # coverage warning
])
def test_bad_defect_file_caught(tmp_path, content, fid):
    r = check_import_settings(session(tmp_path, defect=content), PlannedSettings(**GOOD), check_orientation=False)
    if fid is None:
        assert "defect_coverage" in ids(r, "warning")
    else:
        assert fid in ids(r, "error"), r["findings"]


def test_defect_bad_lines_and_bom_warned(tmp_path):
    r = check_import_settings(session(tmp_path, defect=b"\xef\xbb\xbf10 10 2 2\nnot a line\n"),
                              PlannedSettings(**GOOD), check_orientation=False)
    assert {"defect_bom", "defect_bad_lines"} <= ids(r, "warning")


def test_defect_map_checked(tmp_path):
    session(tmp_path, defect=None)
    tifffile.imwrite(tmp_path / "defect_map.tif", np.zeros((128, 128), np.uint8))
    r = check_import_settings(tmp_path, PlannedSettings(**GOOD), check_orientation=False)
    assert "defect_map_shape" in ids(r, "error")
    assert "-DefectMap defect_map.tif" in r["settings"]["motioncor3"]["command"]


# ------------------------------------------------------------------------------------------------ dose

def test_dose_per_frame_inconsistent_caught(tmp_path):
    r = check_import_settings(session(tmp_path), PlannedSettings(**{**GOOD, "dose_per_frame_e_per_A2": 1.0}),
                              check_orientation=False)
    assert "dose_inconsistent" in ids(r, "error")


def test_wrong_total_dose_caught(tmp_path):
    plan = {**GOOD, "total_dose_e_per_A2": 2 * TOTAL, "dose_per_frame_e_per_A2": 2 * DOSE_PER_FRAME}
    r = check_import_settings(session(tmp_path), PlannedSettings(**plan), check_orientation=False)
    assert "dose_mismatch" in ids(r, "error")
    plan = {**GOOD, "total_dose_e_per_A2": 1.2 * TOTAL, "dose_per_frame_e_per_A2": 1.2 * DOSE_PER_FRAME}
    r = check_import_settings(tmp_path, PlannedSettings(**plan), check_orientation=False)
    assert "dose_mismatch" in ids(r, "warning")


def test_total_entered_as_per_frame_caught(tmp_path):
    plan = {**GOOD, "total_dose_e_per_A2": None, "dose_per_frame_e_per_A2": TOTAL}
    r = check_import_settings(session(tmp_path), PlannedSettings(**plan), check_orientation=False)
    assert "dose_mismatch" in ids(r, "error") and "dose_per_frame_high" in ids(r, "warning")


# ------------------------------------------------------------------------------------------------ EER and EPU

def _eer_like(path, frames=200, total_dose_e_per_px=25.6, header_frames=None, shape=(64, 64)):
    """A BigTIFF with the EER acquisition-metadata tag 65001 (Thermo Fisher EER spec). Frames are not
    EER-compressed; with a .eer name the checker treats it as EER, as real EER files are BigTIFF too."""
    xml = ("<metadata>"
           f'<item name="numberOfFrames">{header_frames or frames}</item>'
           f'<item name="totalDose" unit="e/pixel">{total_dose_e_per_px}</item>'
           '<item name="exposureTime" unit="s">5.0</item>'
           '<item name="commercialName">Falcon 4i</item>'
           "</metadata>")
    rng = np.random.default_rng(0)
    data = rng.poisson(0.1, size=(frames, *shape)).astype(np.uint8)
    tifffile.imwrite(path, data, bigtiff=True, extratags=[(65001, "s", 0, xml, True)])


def test_eer_header_read(tmp_path):
    _eer_like(tmp_path / "a.eer")
    m = st.eer_metadata(tmp_path / "a.eer")
    assert m["numberOfFrames"] == 200 and m["totalDose"] == 25.6 and m["totalDose_unit"] == "e/pixel"


def test_eer_fractionation(tmp_path):
    _eer_like(tmp_path / "FoilHole_1_fractions.eer", header_frames=210)
    plan = PlannedSettings(pixel_size_A=0.8, voltage_kV=300, cs_mm=2.7, eer_frames_per_fraction=20)
    r = check_import_settings(tmp_path, plan, check_orientation=False)
    # totalDose 25.6 e/pixel / 0.8^2 A2 = 40 e/A2; 0.2 e/A2 per EER frame; 20 frames per fraction = 4 e/A2
    assert r["facts"]["dose"]["total_e_per_A2"] == 40
    assert r["facts"]["eer_fractionation"]["fractions"] == 10
    assert r["facts"]["eer_fractionation"]["dose_per_fraction_e_per_A2"] == 4
    assert "eer_fraction_dose" in ids(r, "warning") and "eer_frame_count" in ids(r, "warning")
    assert "-InEer" in r["settings"]["motioncor3"]["command"]
    assert r["settings"]["motioncor3"]["fmintfile_txt"] == "200 20 0.2"
    assert "--eer_grouping 20" in r["settings"]["relion"]["motioncorr"]


def test_eer_suggested_grouping_and_leftover(tmp_path):
    _eer_like(tmp_path / "x.eer")
    r = check_import_settings(tmp_path, PlannedSettings(pixel_size_A=0.8), check_orientation=False)
    fr = r["facts"]["eer_fractionation"]
    assert fr["source"] == "suggested" and fr["eer_frames_per_fraction"] == 3
    assert fr["fractions"] == 66 and fr["leftover_eer_frames"] == 2
    assert "eer_leftover" in ids(r, "info")


def test_eer_relion_import_pixel_halved_for_8k(tmp_path):
    _eer_like(tmp_path / "x.eer")
    r = check_import_settings(tmp_path, PlannedSettings(pixel_size_A=0.8, eer_upsampling=2), check_orientation=False)
    assert "--angpix 0.4" in r["settings"]["relion"]["import"]
    assert "--eer_upsampling 2" in r["settings"]["relion"]["motioncorr"]
    assert "-PixSize 0.8" in r["settings"]["motioncor3"]["command"]


EPU_XML = """<?xml version="1.0" encoding="utf-8"?>
<MicroscopeImage xmlns="http://schemas.datacontract.org/2004/07/Fei.SharedObjects"
 xmlns:i="http://www.w3.org/2001/XMLSchema-instance">
 <SpatialScale><pixelSize><x><numericValue>{px_m}</numericValue></x><y><numericValue>{px_m}</numericValue></y>
 </pixelSize></SpatialScale>
 <microscopeData><gun><AccelerationVoltage>{volts}</AccelerationVoltage></gun></microscopeData>
 <CustomData xmlns:a="http://schemas.microsoft.com/2003/10/Serialization/Arrays">
  <a:KeyValueOfstringanyType><a:Key>Detectors[BM-Falcon].TotalDose</a:Key><a:Value>{dose}</a:Value>
  </a:KeyValueOfstringanyType>
  <a:KeyValueOfstringanyType><a:Key>Detectors[BM-Falcon].CommercialName</a:Key><a:Value>Falcon 4i</a:Value>
  </a:KeyValueOfstringanyType>
 </CustomData>
</MicroscopeImage>
"""


def test_epu_xml_read_and_voltage_checked(tmp_path):
    session(tmp_path, mdoc=False)
    (tmp_path / "FoilHole_1_Data_2.xml").write_text(EPU_XML.format(px_m="8.3e-11", volts="200000", dose=TOTAL))
    r = check_import_settings(tmp_path, PlannedSettings(**GOOD), check_orientation=False)
    epu = r["facts"]["epu_xml"]
    assert epu["pixel_size_A"] == 0.83 and epu["voltage_kV"] == 200 and epu["total_dose"] == TOTAL
    assert "voltage_mismatch" in ids(r, "error")


def test_non_epu_xml_ignored(tmp_path):
    session(tmp_path)
    (tmp_path / "other.xml").write_text("<root><a>1</a></root>")
    r = check_import_settings(tmp_path, PlannedSettings(**GOOD), check_orientation=False)
    assert "epu_xml" not in r["facts"]


# ------------------------------------------------------------------------------------------------ inputs

def test_planned_settings_validation():
    with pytest.raises(ValidationError):
        PlannedSettings(pixel_size_A=-1)
    with pytest.raises(ValidationError):
        PlannedSettings(gain_flip=3)
    with pytest.raises(ValidationError):
        PlannedSettings(pixelsize=1.0)  # unknown field: extra=forbid


def test_folder_without_movies(tmp_path):
    (tmp_path / "notes.txt").write_text("x")
    with pytest.raises(FileProblem, match="has no movies"):
        check_import_settings(tmp_path)


def test_float_movie_warned(tmp_path):
    session(tmp_path)
    tifffile.imwrite(tmp_path / "movie_001.tif", np.ones((4, 256, 256), np.float32))
    r = check_import_settings(tmp_path, PlannedSettings(**GOOD))
    assert "float_movie" in ids(r, "warning") and "orientation" not in r["facts"]


def test_server_tool_listed():
    import anyio

    from cryoem_files_mcp import server
    tools = {t.name: t for t in anyio.run(server.mcp.list_tools)}
    t = tools["check_import_settings"]
    assert t.annotations.read_only_hint is True
    schema = t.input_schema if hasattr(t, "input_schema") else t.inputSchema
    assert {"folder", "planned", "movie", "gain", "defect_file", "n_frames"} <= set(schema["properties"])


# ------------------------------------------------------------------------------------------------ command line

def test_cli_report_and_exit_codes(tmp_path, capsys):
    import json

    from cryoem_files_mcp import cli
    session(tmp_path)
    good = ["check-import", str(tmp_path), "--pixel-size", "0.83", "--kv", "300", "--cs", "2.7", "--total-dose", "60",
            "--dose-per-frame", "3", "--gain-rot", "0", "--gain-flip", "1", "--no-invert-gain"]
    assert cli.main(good) == 0
    out = capsys.readouterr().out
    assert "Result: NO PROBLEMS FOUND" in out and "-RotGain 0 -FlipGain 1" in out and "relion_import" in out
    assert cli.main(good[:-5] + ["--gain-rot", "0", "--gain-flip", "0"]) == 1
    out = capsys.readouterr().out
    assert "[ERROR]" in out and "gain_orientation_wrong" in out
    assert cli.main(good + ["--json", "--no-orientation", "--program", "relion"]) == 0
    r = json.loads(capsys.readouterr().out)
    assert r["counts"]["error"] == 0 and "motioncor3" in r["settings"]


def test_cli_same_result_as_tool(tmp_path, capsys):
    import json

    from cryoem_files_mcp import cli
    session(tmp_path)
    cli.main(["check-import", str(tmp_path), "--pixel-size", "1.66", "--no-orientation", "--json"])
    via_cli = json.loads(capsys.readouterr().out)
    direct = check_import_settings(tmp_path, PlannedSettings(pixel_size_A=1.66), check_orientation=False)
    assert via_cli["findings"] == direct["findings"]


def test_cli_errors_exit_2(tmp_path, capsys):
    from cryoem_files_mcp import cli
    assert cli.main(["check-import", str(tmp_path / "missing")]) == 2
    (tmp_path / "empty").mkdir()
    assert cli.main(["check-import", str(tmp_path / "empty")]) == 2
    assert "has no movies" in capsys.readouterr().err
    session(tmp_path)
    assert cli.main(["check-import", str(tmp_path), "--gain-flip", "5"]) == 2
    assert "invalid setting" in capsys.readouterr().err
