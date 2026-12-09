"""Pre-import settings checker: compare a session's files and metadata with the settings a user is about to type
into MotionCor3, RELION or CryoSPARC, and report what is inconsistent before any processing runs.

Read-only and deterministic: the same folder and settings always give the same findings in the same order.

Conventions used here, and where each one comes from (never guessed; see docs/settings-checker.md):

MotionCor3 (github.com/czimaginginstitute/MotionCor3, read at commit dd8b6831, 2025-10-03)
  * Flags: CInput.cpp (-InMrc -InTiff -InEer -Gain -DefectFile -DefectMap -FtBin -InitDose -FmDose -PixSize -kV
    -RotGain -FlipGain -InvGain -FmIntFile -EerSampling ...). Tags are matched case-insensitively
    (Util/CParseArgs.cpp uses strcasecmp), so -kV and -Kv are the same flag.
  * -RotGain: "Rotate gain reference counter-clockwise" 0/1/2/3 = 0/90/180/270; -FlipGain "after gain rotation":
    1 upside down, 2 left right; -InvGain is applied after rotate and flip (CInput.cpp help text). In array view
    (row 0 at the top) -RotGain k is numpy.rot90(g, -k): see gain.py.
  * -InvGain takes a value ("-InvGain 1"); a bare "-InvGain" leaves the default 0 (CParseArgs FindVals/GetVals).
  * Gain must be 32-bit float, else "Gain reference will not be loaded ... correction will be skipped"
    (CLoadRefs.cpp sCheckMode). MRC, TIFF and .gain files are read (CLoadRefs.cpp mGetFileType); TIFF rows are
    read bottom-up (TiffUtil/CLoadTiffImage.cpp mReadByStrip), MRC rows as stored.
  * Gain and frame sizes: equal, or the frame an exact integer multiple of the gain (same factor in x and y), which
    MotionCor3 upsamples (CLoadRefs.cpp AugmentRefs); anything else: "Error: Gain and frame dimensions mismatch!
    Motion correction skipped." (CProcessThread.cpp mCheckGain).
  * Defect file: lines of four integers x y w h; any other line is skipped silently (BadPixel/CDetectMain.cpp
    mLoadDefectFile, sscanf != 4 -> continue); regions are clipped to the frame.
  * EER: -EerSampling 1/2/3 = 1x/2x/4x upsampling; final pixel size = PixSize x FtBin / sampling factor
    (CInput.cpp GetFinalPixelSize), so -PixSize is the physical (4K) pixel for EER.
  * -FmIntFile: three columns per line: number of raw frames, raw frames summed per rendered frame, dose per raw
    frame (MotionCor2 User Manual v1.5.0, 31 May 2022, sections 9.2 and 14). The manual recommends "ideally less
    than 200 rendered frames" for EER.
RELION (github.com/3dem/relion master: src/motioncorr_runner.cpp, src/pipeline_jobs.cpp; relion.readthedocs.io
release-4.0 SPA tutorial "Preprocessing" and Reference "Movie Compression")
  * relion_import --do_movies --optics_group_name --angpix --kV --Cs --Q0 --beamtilt_x --beamtilt_y --i --odir
    --ofile (pipeline_jobs.cpp import job).
  * relion_run_motioncorr --gain_rot: "same as MotionCor2's RotGain"; --gain_flip: "same as MotionCor2's FlipGain"
    (motioncorr_runner.cpp option help). --defect_file: MotionCor2-style text (x y w h) or a defect map (1 = bad);
    "defect text files produced by SerialEM are NOT supported" (tutorial). .dm* gains are rejected
    (prepareGainReference).
  * EER: import the physical pixel size for 4K rendering and half of it for 8K (--eer_upsampling 2); fractions of
    about 0.5-1.25 e/A2; leftover EER frames beyond the last whole fraction are ignored; MRC gain = divide,
    .gain = multiply; 4K or 8K gains are resampled to the rendering size (Movie Compression page).
CryoSPARC (tools.cryosparc.com custom-workflow example and session parameter reference; Import Movies job text
quoted on discuss.cryosparc.com thread 8169)
  * Import Movies parameters blob_paths, gainref_path, defect_path, psize_A, accel_kv, cs_mm, total_dose_e_per_A2,
    gainref_flip_x, gainref_flip_y, gainref_rotate_num; "Raw pixel size" for EER is the physical 4K pixel.
  * NOT established: the array-view direction of CryoSPARC's gain rotation, and how it orders TIFF rows. The
    checker therefore never converts an orientation into CryoSPARC flip/rotate values.
Warp: not covered (its gain conventions were not verified from official documentation).
"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Annotated, Literal

import mrcfile
import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from . import gain as gain_mod
from . import meta
from .formats import FORMAT_NAMES, FileProblem, Movie, detect_format, plural
from .paths import display

# ------------------------------------------------------------------------------------------------ planned settings


class PlannedSettings(BaseModel):
    """What the user intends to enter. Every field is optional; missing values are taken from the files' metadata
    (with the source named) or shown as a placeholder."""

    model_config = ConfigDict(extra="forbid")

    pixel_size_A: Annotated[float, Field(gt=0, lt=20, description=(
        "Pixel size of the movie frames as stored, in A (the super-resolution pixel for super-resolution movies; "
        "the physical 4K pixel for EER)."))] | None = None
    voltage_kV: Annotated[float, Field(ge=60, le=400)] | None = None
    cs_mm: Annotated[float, Field(ge=0, le=10)] | None = None
    total_dose_e_per_A2: Annotated[float, Field(gt=0, le=1000)] | None = None
    dose_per_frame_e_per_A2: Annotated[float, Field(gt=0, le=100, description=(
        "Dose per movie frame as stored (per EER frame for EER movies)."))] | None = None
    binning: Annotated[float, Field(ge=1, le=8, description="Fourier binning of the output (MotionCor -FtBin).")] \
        | None = None
    eer_frames_per_fraction: Annotated[int, Field(ge=1, le=10_000, description=(
        "EER frames summed into one fraction (RELION 'EER fractionation').")) ] | None = None
    eer_upsampling: Literal[1, 2] | None = None
    gain_rotation: Annotated[int, Field(ge=0, le=3, description=(
        "MotionCor -RotGain / RELION --gain_rot value you plan to use (they are the same convention)."))] | None = None
    gain_flip: Annotated[int, Field(ge=0, le=2, description="MotionCor -FlipGain / RELION --gain_flip value.")] \
        | None = None
    invert_gain: bool | None = None


# ------------------------------------------------------------------------------------------------ constants

SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}
MAX_FILES = 20_000  # directory entries looked at, at most
MAX_DEPTH = 3  # folder levels searched for movies, gains, defect and metadata files
MOVIES_COMPARED = 5  # movies whose headers are compared with the first one
PIXEL_TOL = 0.02  # relative pixel-size disagreement that is reported
DOSE_TOL = 0.10  # relative dose disagreement that is reported
DOSE_BAD = 1.5  # ratio at which a dose disagreement is an error, not a warning
# Detector sizes in pixels (x, y): Gatan K2 / K3 counting and super-resolution, Falcon 4K. From the camera
# geometry the checker itself measures (gain vs movie), only used to word hints, never to decide a finding.
KNOWN_PHYSICAL = {(3838, 3710): "Gatan K2", (5760, 4092): "Gatan K3", (4096, 4096): "Falcon / 4K"}
MOVIE_SUFFIXES = (".tif", ".tiff", ".eer", ".mrc", ".mrcs")
EPU_NS_HINT = "schemas.datacontract.org/2004/07/Fei"
SERIALEM_DEFECT_KEYS = ("CameraSizeX", "CameraSizeY", "BadColumns", "PartialBadCol", "BadRows", "PartialBadRow",
                        "BadPixels", "UsableArea", "K2Type", "RotationFlip", "WasScaled")


def _finding(fid: str, severity: str, title: str, evidence: str, fix: str, programs=("all",)) -> dict:
    return {"id": fid, "severity": severity, "title": title, "evidence": evidence, "fix": fix,
            "affects": list(programs)}


def _rel(a: float, b: float) -> float:
    return abs(a - b) / max(abs(a), abs(b), 1e-12)


def _r(x: float, n: int = 4) -> float:
    return float(f"{x:.{n}g}")


# ------------------------------------------------------------------------------------------------ discovery


def _looks_like_gain(name: str) -> bool:
    low = name.lower()
    return "gain" in low or low.endswith((".dm4", ".dm3"))


def discover(folder: Path, max_depth: int = MAX_DEPTH, limit: int = MAX_FILES) -> dict:
    """Find movies, gain references, defect files, mdoc and EPU XML files, sorted, without following symlinks
    out of the tree. Deterministic: entries are visited in sorted order."""
    found = {"movies": [], "gains": [], "defects": [], "mdocs": [], "xmls": []}
    seen = 0
    truncated = False
    stack = [(folder, 1)]
    while stack:
        d, depth = stack.pop(0)
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            continue
        for e in entries:
            seen += 1
            if seen > limit:
                truncated = True
                break
            try:
                if e.is_symlink():
                    continue
                if e.is_dir():
                    if depth < max_depth and not e.name.startswith("."):
                        stack.append((Path(e.path), depth + 1))
                    continue
                if not e.is_file():
                    continue
            except OSError:
                continue
            p = Path(e.path)
            low = e.name.lower()
            if low.endswith(".gain") or (_looks_like_gain(e.name) and low.endswith((".mrc", ".tif", ".tiff", ".eer",
                                                                                    ".dm4", ".dm3"))):
                found["gains"].append(p)
            elif "defect" in low and low.endswith((".txt", ".mrc", ".tif", ".tiff")):
                found["defects"].append(p)
            elif low.endswith(".mdoc"):
                found["mdocs"].append(p)
            elif low.endswith(".xml"):
                found["xmls"].append(p)
            elif low.endswith(MOVIE_SUFFIXES):
                found["movies"].append(p)
        if truncated:
            break
    for k in found:
        found[k].sort(key=lambda p: str(p))
    found["entries_seen"] = min(seen, limit)
    found["truncated"] = truncated
    return found


# ------------------------------------------------------------------------------------------------ metadata readers


def eer_metadata(path: Path) -> dict:
    """Acquisition metadata of an EER file: TIFF tag 65001 on the first page, an XML string of
    <item name=... unit=...>value</item> entries (Thermo Fisher 'EER file format' document, acquisition
    metadata: numberOfFrames, totalDose [e/pixel], exposureTime [s], sensorImageWidth/Height [pixels],
    sensorPixelSize.width/height [m] = the physical sensor pixel, not the specimen pixel)."""
    import tifffile

    out: dict = {}
    try:
        with tifffile.TiffFile(path) as t:
            tag = t.pages.first.tags.get(65001)
            raw = tag.value if tag is not None else None
    except Exception:  # noqa: BLE001 - damaged files are reported by Movie(), not here
        return out
    if raw is None:
        return out
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    raw = str(raw).strip().rstrip("\x00")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        out["unparsed"] = True
        return out
    items = {}
    for it in root.iter():
        if it.tag.split("}")[-1] == "item" and it.get("name"):
            items[it.get("name")] = ((it.text or "").strip(), it.get("unit"))
    for key in ("numberOfFrames", "totalDose", "exposureTime", "sensorImageWidth", "sensorImageHeight",
                "commercialName", "cameraName"):
        if key in items:
            val, unit = items[key]
            try:
                num = float(val)
                out[key] = int(num) if key in ("numberOfFrames", "sensorImageWidth", "sensorImageHeight") else num
            except ValueError:
                out[key] = val
            if unit:
                out[key + "_unit"] = unit
    return out


def _local(tag: str) -> str:
    return tag.split("}")[-1]


def epu_metadata(path: Path) -> dict | None:
    """Read an EPU per-exposure XML (root <MicroscopeImage> in the Fei.SharedObjects data contract namespace).
    Field paths follow a real EPU 3.5 file (Magellon test data CoreService/tests/Example1.xml, Apache-2.0):
    SpatialScale/pixelSize/x/numericValue in metres; microscopeData/gun/AccelerationVoltage in volts; CustomData
    key/value pairs such as Detectors[<name>].TotalDose, .CommercialName, .ElectronCounted, .EerGainReference;
    CameraSpecificInput SuperResolutionFactor. Returns None when the file is not an EPU image XML."""
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
        if b"MicroscopeImage" not in head:
            return None
        text = path.read_bytes()
        root = ET.fromstring(text)
    except (OSError, ET.ParseError):
        return None
    if _local(root.tag) != "MicroscopeImage":
        return None
    out: dict = {"file": path.name}
    for el in root.iter():
        name = _local(el.tag)
        if name == "pixelSize":
            for x in el:
                if _local(x.tag) == "x":
                    for v in x:
                        if _local(v.tag) == "numericValue":
                            try:
                                out["pixel_size_A"] = _r(float(v.text) * 1e10, 6)
                            except (TypeError, ValueError):
                                pass
        elif name == "AccelerationVoltage":
            try:
                out["voltage_kV"] = _r(float(el.text) / 1000, 6)
            except (TypeError, ValueError):
                pass
        elif name == "KeyValueOfstringanyType":
            key = val = None
            for c in el:
                if _local(c.tag) == "Key":
                    key = (c.text or "").strip()
                elif _local(c.tag) == "Value":
                    val = (c.text or "").strip()
            if not key or val is None:
                continue
            short = key.split("].")[-1] if key.startswith("Detectors[") else key
            if short == "TotalDose":
                try:
                    out["total_dose"] = float(val)
                except ValueError:
                    pass
            elif short in ("CommercialName", "EerGainReference"):
                out[short] = val
            elif short == "ElectronCounted":
                out["electron_counted"] = val.lower() == "true"
            elif key == "SuperResolutionFactor":
                try:
                    out["super_resolution_factor"] = int(float(val))
                except ValueError:
                    pass
    return out


def mrc_pixel_size(path: Path) -> float | None:
    """Pixel size from an MRC header, or None when it is unset (0) or the placeholder 1.0."""
    try:
        with mrcfile.open(path, header_only=True, permissive=True) as m:
            v = float(m.voxel_size.x)
    except Exception:  # noqa: BLE001
        return None
    return None if v <= 0 or v == 1.0 or not np.isfinite(v) else _r(v, 6)


def gain_dtype(path: Path, fmt: str) -> str | None:
    try:
        if fmt == "mrc":
            with mrcfile.open(path, header_only=True, permissive=True) as m:
                return {0: "int8", 1: "int16", 2: "float32", 6: "uint16", 12: "float16"}.get(int(m.header.mode),
                                                                                             f"mode {int(m.header.mode)}")
        if fmt in ("tiff", "bigtiff"):
            import tifffile
            with tifffile.TiffFile(path) as t:
                return str(t.pages.first.dtype)
    except Exception:  # noqa: BLE001
        return None
    return None


def mdoc_binning(path: Path) -> float | None:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    m = re.search(r"^\s*Binning\s*=\s*([0-9.]+)", text, re.M)
    return float(m.group(1)) if m else None


# ------------------------------------------------------------------------------------------------ defect files


def parse_defect_text(path: Path) -> dict:
    """Classify a defect text file. MotionCor format: lines of 4 integers x y w h (MotionCor2 manual section 17;
    MotionCor3 BadPixel/CDetectMain.cpp). SerialEM writes keyword lines (CameraSizeX, BadColumns, BadPixels, ...),
    which RELION does not support and MotionCor3 skips without a message."""
    raw = path.read_bytes()
    out: dict = {"file": path.name, "bytes": len(raw), "rects": [], "keyword_lines": 0, "bad_lines": [],
                 "has_bom": raw.startswith(b"\xef\xbb\xbf")}
    try:
        text = raw.decode("utf-8")
        out["utf8"] = True
    except UnicodeDecodeError as e:
        out["utf8"] = False
        out["decode_error_at_byte"] = e.start
        text = raw.decode("latin-1")
    if "\x00" in text:
        out["nul_bytes"] = True
    for i, line in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        tok = s.split()
        if len(tok) == 4 and all(re.fullmatch(r"-?\d+", t) for t in tok):
            out["rects"].append([int(t) for t in tok] + [i])
        elif tok[0] in SERIALEM_DEFECT_KEYS:
            out["keyword_lines"] += 1
        else:
            out["bad_lines"].append(f"line {i}: '{s[:40]}'")
    return out


def _defect_findings(path: Path, shape_yx: tuple | None) -> list[dict]:
    fx: list[dict] = []
    fmt = detect_format(path)
    if fmt in ("mrc", "tiff", "bigtiff"):
        from .formats import read_2d
        a, _ = read_2d(path)
        vals = np.unique(a[:: max(1, a.shape[0] // 512), :: max(1, a.shape[1] // 512)])
        if not set(np.round(vals, 6).tolist()) <= {0.0, 1.0}:
            fx.append(_finding("defect_map_values", "error", "Defect map is not a 0/1 image",
                               f"{path.name} holds values {vals[:6].tolist()}...; RELION and MotionCor expect 0 = good, "
                               "1 = bad (RELION tutorial, --defect_file help).",
                               "Use the defect map written with this session, or a MotionCor-style x y w h text file.",
                               ("motioncor3", "relion")))
        if shape_yx and tuple(a.shape) != tuple(shape_yx):
            fx.append(_finding("defect_map_shape", "error", "Defect map size does not match the movie frames",
                               f"{path.name} is {a.shape[1]}x{a.shape[0]}, movie frames are {shape_yx[1]}x{shape_yx[0]}.",
                               "Use the defect map recorded for this detector mode (counting vs super-resolution).",
                               ("motioncor3", "relion")))
        return fx
    if fmt == "empty":
        return [_finding("defect_empty", "error", "Defect file is empty", f"{path.name} has 0 bytes.",
                         "Re-copy it from the acquisition PC, or leave the defect file out.")]
    d = parse_defect_text(path)
    if not d["utf8"] or d.get("nul_bytes"):
        where = f" (first bad byte at offset {d['decode_error_at_byte']})" if "decode_error_at_byte" in d else ""
        fx.append(_finding("defect_encoding", "error", "Defect file is not plain UTF-8 text",
                           f"{path.name} is not valid UTF-8{where}" + (" and contains NUL bytes" if d.get("nul_bytes")
                                                                       else "") + ". CryoSPARC users report Import "
                           "Movies failing on such files (discuss.cryosparc.com thread 8169).",
                           "Re-save it as plain ASCII/UTF-8 text (for example iconv -f UTF-16 -t UTF-8), or "
                           "regenerate it.", ("cryosparc", "motioncor3", "relion")))
    if d["has_bom"]:
        fx.append(_finding("defect_bom", "warning", "Defect file starts with a byte-order mark",
                           f"{path.name} begins with EF BB BF (UTF-8 BOM); a parser that does not expect it can "
                           "misread the first line.", "Remove the BOM (for example sed -i '1s/^\\xEF\\xBB\\xBF//').",
                           ("cryosparc", "motioncor3", "relion")))
    rects = d["rects"]
    if d["keyword_lines"] and not rects:
        fx.append(_finding(
            "defect_serialem_format", "error", "SerialEM-style defect list given to MotionCor/RELION",
            f"{path.name} has {plural(d['keyword_lines'], 'keyword line')} (BadColumns, BadPixels, ...) and no "
            "'x y w h' lines. RELION: 'defect text files produced by SerialEM are NOT supported' (RELION 4 tutorial). "
            "MotionCor3 skips every line that is not four integers without a message (BadPixel/CDetectMain.cpp), "
            "so no defect would be corrected.",
            "Convert it to a defect map with IMOD (as the RELION tutorial suggests) and pass that, or write a "
            "MotionCor-style file with one 'x y w h' rectangle per line.", ("motioncor3", "relion")))
    elif not rects and not d["keyword_lines"] and d["utf8"]:
        fx.append(_finding("defect_no_entries", "error", "Defect file has no defect entries",
                           f"{path.name}: no 'x y w h' lines found" + (f"; unreadable lines: {'; '.join(d['bad_lines'][:3])}"
                                                                      if d["bad_lines"] else "") + ".",
                           "Use the defect file written with this session, or leave it out.",
                           ("motioncor3", "relion")))
    if d["bad_lines"] and rects:
        fx.append(_finding("defect_bad_lines", "warning", "Some defect lines will be ignored",
                           f"{plural(len(d['bad_lines']), 'line')} in {path.name} are not four integers "
                           f"({'; '.join(d['bad_lines'][:3])}); MotionCor3 skips them silently.",
                           "Fix or delete those lines.", ("motioncor3", "relion")))
    if rects:
        bad_size = [r for r in rects if r[2] <= 0 or r[3] <= 0]
        if bad_size:
            fx.append(_finding("defect_nonpositive", "error", "Defect rectangles with zero or negative size",
                               f"{plural(len(bad_size), 'rectangle')} with w or h <= 0, e.g. line {bad_size[0][4]}: "
                               f"{bad_size[0][:4]}. Columns are x y w h (MotionCor2 manual section 17).",
                               "Check the column order (x y width height) and regenerate the file.",
                               ("motioncor3", "relion")))
        if shape_yx:
            h, w = shape_yx
            outside = [r for r in rects if r[0] >= w or r[1] >= h or r[0] + r[2] <= 0 or r[1] + r[3] <= 0]
            partly = [r for r in rects if r not in outside and (r[0] < 0 or r[1] < 0 or r[0] + r[2] > w or r[1] + r[3] > h)]
            if outside:
                fx.append(_finding(
                    "defect_outside_frame", "error", "Defect entries lie outside the movie frame",
                    f"{plural(len(outside), 'rectangle')} fall completely outside the {w}x{h} frame, e.g. line "
                    f"{outside[0][4]}: {outside[0][:4]}. This usually means the file is for another detector "
                    "mode (super-resolution vs counting) or has x and y swapped.",
                    "Use the defect file recorded for this detector mode; RELION: coordinates are those of the input "
                    "movie before binning, rotation or flipping (tutorial).", ("motioncor3", "relion")))
            elif partly:
                fx.append(_finding("defect_clipped", "warning", "Defect entries extend past the frame edge",
                                   f"{plural(len(partly), 'rectangle')} extend past the {w}x{h} frame, e.g. line "
                                   f"{partly[0][4]}: {partly[0][:4]}; MotionCor3 clips them.",
                                   "Check that the file is for this detector mode.", ("motioncor3", "relion")))
            area = sum(max(0, min(r[0] + r[2], w) - max(r[0], 0)) * max(0, min(r[1] + r[3], h) - max(r[1], 0))
                       for r in rects)
            if area > 0.05 * w * h:
                fx.append(_finding("defect_coverage", "warning", "Defect file masks a large part of the sensor",
                                   f"The rectangles cover {100 * area / (w * h):.1f}% of the frame (normally well "
                                   "under 1%).", "Check that x y w h are not swapped with x0 y0 x1 y1 coordinates.",
                                   ("motioncor3", "relion")))
    return fx


# ------------------------------------------------------------------------------------------------ orientation maths


def _mc_transform(a: np.ndarray, rot: int, flip: int) -> np.ndarray:
    """What MotionCor3 does to the gain as read: -RotGain rot (numpy.rot90(g, -rot) in array view), then
    -FlipGain flip (1 = upside down, 2 = left-right). RELION's --gain_rot/--gain_flip are the same."""
    t = np.rot90(a, -rot)
    return np.flipud(t) if flip == 1 else (np.fliplr(t) if flip == 2 else t)


def required_motioncor_flags(gain_shape: tuple, k: int, flip: bool, movie_type: str, gain_fmt: str) -> tuple | None:
    """MotionCor/RELION (-RotGain, -FlipGain) that make the ORIGINAL gain file line up with the movie, given the
    orientation found by check_gain_orientation (movie = flipud?(rot90(gain_file, k)) in file order).
    MotionCor3 reads TIFF rows (movie or gain) bottom-up and MRC/EER rows as stored. Solved by brute force on a
    probe array of the gain's aspect, so no hand-derived sign can be wrong. None if the gain format is not one
    MotionCor3 reads (it reads .mrc, .tif/.tiff, .gain)."""
    if gain_fmt not in ("mrc", "tiff", "bigtiff"):
        return None
    h, w = gain_shape
    ph, pw = (3, 5) if h != w else (4, 4)
    if h > w:
        ph, pw = pw, ph
    probe = np.arange(ph * pw, dtype=float).reshape(ph, pw)
    movie_file = gain_mod.transform(probe, k, flip)
    movie_read = np.flipud(movie_file) if movie_type == "tiff" else movie_file
    gain_read = np.flipud(probe) if gain_fmt in ("tiff", "bigtiff") else probe
    for rot in range(4):
        for f in (0, 1, 2):
            t = _mc_transform(gain_read, rot, f)
            if t.shape == movie_read.shape and np.array_equal(t, movie_read):
                return rot, f
    return None  # unreachable for the 8 variants


def same_mc_transform(shape: tuple, a: tuple, b: tuple) -> bool:
    h, w = shape
    ph, pw = (3, 5) if h != w else (4, 4)
    if h > w:
        ph, pw = pw, ph
    probe = np.arange(ph * pw, dtype=float).reshape(ph, pw)
    ta, tb = _mc_transform(probe, *a), _mc_transform(probe, *b)
    return ta.shape == tb.shape and np.array_equal(ta, tb)


# ------------------------------------------------------------------------------------------------ the checker


def _value(planned, key, sources: list[tuple[str, float | None]]):
    """Planned value if given, else the first metadata source that has one. Returns (value, source)."""
    v = getattr(planned, key) if planned is not None else None
    if v is not None:
        return v, "planned"
    for name, val in sources:
        if val is not None:
            return val, name
    return None, None


def check_import_settings(folder: Path, planned: PlannedSettings | None = None, movie: Path | None = None,
                          gain: Path | None = None, defect: Path | None = None, n_frames: int = 20,
                          check_orientation: bool = True) -> dict:
    """Check a session folder and planned import settings; return findings and paste-ready settings."""
    if not folder.is_dir():
        raise FileProblem(folder, "is not a folder.", fix="pass the session folder that holds the movies")
    planned = planned or PlannedSettings()
    found = discover(folder)
    findings: list[dict] = []
    facts: dict = {}

    # ---- pick files
    movies = [movie] if movie else found["movies"]
    if not movies:
        raise FileProblem(folder, f"has no movies (.tif/.tiff/.eer/.mrc/.mrcs) within {MAX_DEPTH} folder levels.",
                          fix="pass the folder that holds the raw movies, or movie= one movie")
    gain_path = gain or (found["gains"][0] if found["gains"] else None)
    defect_path = defect or (found["defects"][0] if found["defects"] else None)
    if not gain and len(found["gains"]) > 1:
        findings.append(_finding("several_gains", "warning", "More than one gain reference found",
                                 f"{len(found['gains'])} candidates: " + ", ".join(p.name for p in found["gains"][:5])
                                 + f". Checked: {found['gains'][0].name}.",
                                 "Pass gain= the one recorded with these movies (same date / session)."))
    facts["files"] = {
        "movies_found": len(found["movies"]),
        "movie_checked": display(movies[0]),
        "gain": display(gain_path) if gain_path else None,
        "defect_file": display(defect_path) if defect_path else None,
        "mdoc_files": len(found["mdocs"]),
        "xml_files": len(found["xmls"]),
    }
    if found["truncated"]:
        facts["files"]["note"] = f"stopped after {MAX_FILES} directory entries; pass movie= and gain= to be exact"

    # ---- movie facts (first movie), plus header consistency over a few more
    m0 = movies[0]
    with Movie(m0) as mv:
        movie_fmt = mv.format
        movie_type = gain_mod.MOVIE_TYPES[movie_fmt]
        shape = tuple(int(x) for x in mv.shape)
        nfr = int(mv.n_frames)
        dtype = mv.dtype
    if movie_fmt == "bigtiff" and m0.suffix.lower() == ".eer":
        movie_type = "eer"
    facts["movie"] = {"format": FORMAT_NAMES.get(movie_fmt, movie_fmt), "frames": nfr,
                      "frame_size_xy": [shape[1], shape[0]], "dtype": dtype}
    if nfr == 1:
        findings.append(_finding("single_frame", "error", "The 'movie' has a single frame",
                                 f"{m0.name} has 1 frame: it is a micrograph, not a movie.",
                                 "Import it as micrographs (RELION: 'Are these multi-frame movies?' = No), or point "
                                 "the checker at the raw movies."))
    if dtype.startswith("float"):
        findings.append(_finding("float_movie", "warning", "Movie frames are floating point",
                                 f"{m0.name} stores {dtype} frames: they are probably already gain-normalised.",
                                 "Do not apply a gain to gain-normalised movies; check with the acquisition settings "
                                 "(SerialEM/EPU 'gain normalised' option)."))
    others = [p for p in movies[1:MOVIES_COMPARED + 1]]
    mismatch = []
    for p in others:
        try:
            with Movie(p) as mv:
                if tuple(mv.shape) != shape or mv.n_frames != nfr:
                    mismatch.append(f"{p.name}: {mv.shape[1]}x{mv.shape[0]}, {mv.n_frames} frames")
        except FileProblem as e:
            findings.append(_finding("movie_damaged", "error", "A movie is damaged", str(e),
                                     "Re-copy the file; run identify_file on it for details."))
    if mismatch:
        findings.append(_finding("movies_differ", "warning", "Movies in the folder differ",
                                 f"{m0.name}: {shape[1]}x{shape[0]}, {nfr} frames; but " + "; ".join(mismatch[:3]) + ".",
                                 "Import different modes/frame counts as separate optics groups (RELION) or exposure "
                                 "groups (CryoSPARC), each with its own dose per frame."))
    eer = eer_metadata(m0) if movie_type == "eer" else {}
    if eer:
        facts["eer_header"] = eer
        if isinstance(eer.get("numberOfFrames"), int) and eer["numberOfFrames"] != nfr:
            findings.append(_finding("eer_frame_count", "warning", "EER header frame count differs from the file",
                                     f"header numberOfFrames = {eer['numberOfFrames']}, pages in file = {nfr}.",
                                     "Trust the page count (RELION: check with relion_convert_to_tiff, which prints "
                                     "'Found X raw frames'; old EPU versions displayed one seventh of the real number).",
                                     ("relion", "motioncor3", "cryosparc")))

    # ---- metadata sources
    mdoc = None
    mdoc_path = None
    stem = m0.name
    for p in found["mdocs"]:
        if p.name.startswith(stem) or p.stem == m0.stem:
            mdoc_path = p
            break
    mdoc_path = mdoc_path or (found["mdocs"][0] if found["mdocs"] else None)
    if mdoc_path:
        try:
            mdoc = meta.parse_mdoc(mdoc_path)
            mdoc["binning"] = mdoc_binning(mdoc_path)
            facts["mdoc"] = {k: mdoc[k] for k in ("file", "acquisition", "pixel_size_A", "frames_per_tilt",
                                                  "dose_per_tilt", "total_dose_e_per_A2", "binning") if k in mdoc}
        except FileProblem as e:
            findings.append(_finding("mdoc_unreadable", "warning", "mdoc file could not be read", str(e),
                                     "Fix or re-export the mdoc; values were not taken from it."))
            mdoc = None
    epu = None
    for p in found["xmls"][:50]:
        epu = epu_metadata(p)
        if epu:
            facts["epu_xml"] = epu
            break
    header_px = mrc_pixel_size(m0) if movie_fmt == "mrc" else None
    if header_px:
        facts["movie"]["header_pixel_size_A"] = header_px

    # Pixel size: compare every source with every other one and with the plan.
    px_sources = []
    if mdoc and mdoc.get("pixel_size_A"):
        px_sources.append(("mdoc PixelSpacing", float(mdoc["pixel_size_A"])))
    if epu and epu.get("pixel_size_A"):
        px_sources.append(("EPU XML pixelSize", float(epu["pixel_size_A"])))
    if header_px:
        px_sources.append(("MRC header", header_px))
    for i in range(len(px_sources)):
        for j in range(i + 1, len(px_sources)):
            (na, a), (nb, b) = px_sources[i], px_sources[j]
            if _rel(a, b) > PIXEL_TOL:
                findings.append(_finding("pixel_sources_disagree", "warning", "Metadata disagree on the pixel size",
                                         f"{na} = {a} A, {nb} = {b} A.",
                                         "Use the calibrated pixel size from the facility; check which file is "
                                         "for this session."))
    px, px_src = _value(planned, "pixel_size_A", px_sources)
    if planned.pixel_size_A is not None and px_sources:
        ref_name, ref = px_sources[0]
        ratio = planned.pixel_size_A / ref
        if abs(ratio - 2) < 0.05 or abs(ratio - 0.5) < 0.025:
            findings.append(_finding(
                "pixel_size_binning", "error", "Planned pixel size is off by exactly a factor of 2",
                f"planned {planned.pixel_size_A} A vs {ref_name} {ref} A (ratio {ratio:.3g}). This is the binned "
                "vs unbinned (or super-resolution vs physical) pixel mixed up.",
                f"Enter the pixel size of the movie frames as stored ({ref} A per {ref_name}) and set binning "
                "separately (MotionCor -FtBin, RELION 'Binning factor'). For EER: physical pixel for 4K; RELION "
                "with --eer_upsampling 2 needs half of it at import (Movie Compression page)."))
        elif _rel(planned.pixel_size_A, ref) > PIXEL_TOL:
            findings.append(_finding(
                "pixel_size_mismatch", "error" if _rel(planned.pixel_size_A, ref) > 0.1 else "warning",
                "Planned pixel size differs from the metadata",
                f"planned {planned.pixel_size_A} A vs {ref_name} {ref} A ({100 * _rel(planned.pixel_size_A, ref):.1f}% "
                "apart).",
                "A wrong pixel size scales the CTF and the map. Use the calibrated value; if your facility's "
                "calibration differs from the nominal one, keep it and ignore this finding."))
    facts["pixel_size_A"] = {"value": px, "source": px_src}

    # Super-resolution / binning
    sr_epu = epu.get("super_resolution_factor") if epu else None
    if planned.binning and planned.binning > 1 and px:
        out_px = px * planned.binning / (2 if (movie_type == "eer" and planned.eer_upsampling == 2) else 1)
        facts["output_pixel_size_A"] = _r(out_px, 5)

    # ---- gain
    g_info = None
    orient = None
    if gain_path:
        try:
            g_info = gain_mod.inspect_gain(gain_path)
        except FileProblem as e:
            findings.append(_finding("gain_unreadable", "error", "Gain reference cannot be read", str(e),
                                     "Re-copy the gain from the acquisition PC."))
    gain_fmt = None
    if g_info:
        gain_fmt = detect_format(gain_path)
        gh, gw = g_info["shape_yx"]
        facts["gain"] = {"file": g_info["file"], "format": g_info["format"], "size_xy": [gw, gh],
                         "dtype": gain_dtype(gain_path, gain_fmt),
                         "zero_or_defect_pixels_pct": g_info["zero_or_defect_pixels_pct"]}
        for prob in g_info.get("problems", []):
            findings.append(_finding("gain_content", "warning", "Gain reference looks unusual",
                                     f"{gain_path.name}: {prob}.", "Check the gain with inspect_gain."))
        dt = facts["gain"]["dtype"]
        if dt and dt != "float32" and gain_fmt in ("mrc", "tiff", "bigtiff"):
            findings.append(_finding("gain_not_float32", "error", "Gain is not 32-bit float",
                                     f"{gain_path.name} is {dt}. MotionCor3 loads only 32-bit float gains and "
                                     "otherwise skips gain correction with a warning (CLoadRefs.cpp sCheckMode).",
                                     "convert_gain(...) writes a float32 MRC.", ("motioncor3",)))
        if gain_fmt in ("dm4", "dm3"):
            findings.append(_finding("gain_dm4", "error", "Gatan .dm4 gain",
                                     "RELION rejects .dm* gain references (motioncorr_runner.cpp "
                                     "prepareGainReference); CryoSPARC users report it cannot read them "
                                     "(forum, 2023); MotionCor3 reads only MRC/TIFF/.gain (CLoadRefs.cpp).",
                                     "convert_gain to MRC, using the orientation from check_gain_orientation.",
                                     ("relion", "cryosparc", "motioncor3")))
        # size vs movie, incl. a 90-degree rotation and 2x factors
        mh, mw = shape
        if (gh, gw) == (mh, mw):
            size_rel = "same"
        elif (gh, gw) == (mw, mh):
            size_rel = "rotated"
            needs_odd = planned.gain_rotation is None or planned.gain_rotation % 2 == 0
            findings.append(_finding(
                "gain_rotated_90", "error" if needs_odd else "info",
                "Gain is rotated 90 degrees relative to the movies",
                f"gain {gw}x{gh}, movie frames {mw}x{mh}: the axes are swapped."
                + (" Planned gain rotation is " + str(planned.gain_rotation) + ", which keeps them swapped; MotionCor3 "
                   "would stop with 'Gain and frame dimensions mismatch' (CProcessThread.cpp)." if needs_odd and
                   planned.gain_rotation is not None else ""),
                "Use gain rotation 1 or 3 (which one: see the orientation finding), or convert_gain with the "
                "orientation found.", ("motioncor3", "relion", "cryosparc")))
        elif (gh, gw) == (2 * mh, 2 * mw) or (gh, gw) == (2 * mw, 2 * mh):
            size_rel = "gain_2x"
            if movie_type == "eer":
                if planned.eer_upsampling != 2:
                    findings.append(_finding(
                        "eer_gain_8k", "warning", "8K gain with 4K EER rendering",
                        f"gain {gw}x{gh}, EER frames {mw}x{mh}. RELION resamples EER gains to the rendering size "
                        "itself (Movie Compression page). MotionCor3 cannot shrink a gain: it only enlarges by an "
                        "integer factor (CLoadRefs.cpp AugmentRefs) and otherwise skips the movie. CryoSPARC users "
                        "report it needs a 4096x4096 gain for EER (forum, 2021).",
                        "For MotionCor3 either render at 8K (-EerSampling 2) or bin the gain: convert_gain(bin=2, ...). "
                        "For CryoSPARC: convert_gain(bin=2, ...).", ("motioncor3", "cryosparc")))
            else:
                findings.append(_finding(
                    "gain_binning_mismatch", "error", "Gain is twice the movie size (binning mismatch)",
                    f"gain {gw}x{gh}, movie frames {mw}x{mh}: the gain is super-resolution, the movies are counting "
                    "mode (or binned). MotionCor3 stops with 'Gain and frame dimensions mismatch' (it can only "
                    "enlarge a gain, CLoadRefs.cpp AugmentRefs).",
                    "convert_gain(bin=2, ...) (exact call: check_gain_orientation next_step), or use the gain "
                    "recorded in counting mode. Keep the pixel size of the movies as stored.",
                    ("motioncor3", "relion", "cryosparc")))
        elif (2 * gh, 2 * gw) == (mh, mw) or (2 * gh, 2 * gw) == (mw, mh):
            size_rel = "gain_half"
            findings.append(_finding(
                "gain_half_size", "warning", "Gain is half the movie size (super-resolution movies)",
                f"gain {gw}x{gh}, movie frames {mw}x{mh}. MotionCor3 enlarges a gain by an exact integer factor "
                "(CLoadRefs.cpp AugmentRefs), so it will run; this checker has not verified what RELION's own "
                "implementation and CryoSPARC do with it.",
                "Prefer the gain recorded at the movies' super-resolution size. Check one movie before the whole "
                "dataset.", ("relion", "cryosparc")))
        else:
            size_rel = "mismatch"
            findings.append(_finding(
                "gain_size_mismatch", "error", "Gain does not fit the movies",
                f"gain {gw}x{gh}, movie frames {mw}x{mh}: not equal, not rotated, not a factor of 2.",
                "Use the gain reference recorded with this detector and mode (same session folder).",
                ("motioncor3", "relion", "cryosparc")))
        facts["gain"]["size_vs_movie"] = size_rel

        # orientation against one movie (heavy; only for raw integer movies and fitting sizes)
        if check_orientation and size_rel != "mismatch" and not dtype.startswith("float") and nfr > 1:
            try:
                orient = gain_mod.check_orientation(gain_path, m0, n_frames)
            except FileProblem as e:
                findings.append(_finding("orientation_failed", "warning", "Gain orientation could not be checked",
                                         str(e), "Run check_gain_orientation on another raw movie."))
        if orient:
            facts["orientation"] = {k: orient.get(k) for k in ("confidence", "best", "z_best", "z_gap",
                                                                "gain_convention", "scaling")}
            conf = orient["confidence"]
            if conf == "no_match":
                findings.append(_finding("gain_no_match", "error", "Gain does not match the movies",
                                         orient.get("problem", "no orientation scores above chance."),
                                         "Find the gain reference recorded with these movies.",
                                         ("motioncor3", "relion", "cryosparc")))
            elif conf in ("low", "medium"):
                findings.append(_finding("gain_orientation_uncertain", "warning",
                                         "Gain orientation is not certain",
                                         orient.get("warning", f"confidence {conf}"),
                                         "Re-run with more frames (n_frames=50+) or another raw movie before "
                                         "trusting the gain settings below.", ("motioncor3", "relion", "cryosparc")))
            if conf in ("high", "medium"):
                k, flip = orient["rot90_ccw"], orient["flip_y"]
                divisive = orient["gain_convention"].startswith("divide")
                req = None if orient.get("scaling") else required_motioncor_flags(
                    (gh, gw), k, flip, movie_type, gain_fmt)
                facts["orientation"]["required_motioncor_relion_flags"] = (
                    {"rot": req[0], "flip": req[1], "invert": divisive} if req else None)
                if req is not None:
                    pr = planned.gain_rotation if planned.gain_rotation is not None else 0
                    pf = planned.gain_flip if planned.gain_flip is not None else 0
                    if not same_mc_transform((gh, gw), (pr, pf), req):
                        given = "planned" if (planned.gain_rotation is not None or planned.gain_flip is not None) \
                            else "default (none planned)"
                        findings.append(_finding(
                            "gain_orientation_wrong", "error", "Gain rotation/flip is wrong for these movies",
                            f"{given}: rotation {pr}, flip {pf}; the gain matches the movie as "
                            f"{orient['best']} (z = {orient['z_best']}, confidence {conf}), which for "
                            f"{FORMAT_NAMES.get(gain_fmt, gain_fmt)} gain + {movie_type.upper()} movies means "
                            f"MotionCor -RotGain {req[0]} -FlipGain {req[1]} (= RELION --gain_rot {req[0]} "
                            f"--gain_flip {req[1]}). A wrong orientation leaves the detector pattern in every "
                            "micrograph.",
                            f"Use -RotGain {req[0]} -FlipGain {req[1]} (RELION 'Gain rotation' {req[0]}, 'Gain flip' "
                            f"{req[1]}), or bake it in with the convert_gain call from check_gain_orientation.",
                            ("motioncor3", "relion")))
                    if planned.invert_gain is not None and planned.invert_gain != divisive:
                        findings.append(_finding(
                            "gain_inversion_wrong", "error", "Gain inversion setting is wrong",
                            f"planned invert_gain={planned.invert_gain}, but the gain is "
                            f"{orient['gain_convention']} for these movies.",
                            "MotionCor: " + ("add -InvGain 1." if divisive else "drop -InvGain."), ("motioncor3",)))
                # RELION decides multiply/divide for EER by extension (Movie Compression page)
                if movie_type == "eer":
                    is_dotgain = gain_path.name.lower().endswith(".gain")
                    relion_divides = not is_dotgain
                    if relion_divides != divisive:
                        findings.append(_finding(
                            "relion_eer_gain_convention", "error", "RELION will apply this EER gain the wrong way",
                            f"RELION divides EER movies by any gain that is not a .gain file and multiplies by a "
                            f".gain file (Movie Compression page); {gain_path.name} is "
                            f"{orient['gain_convention']} for these movies.",
                            "Use the original Falcon .gain, or give RELION a divisive MRC: the convert_gain call in "
                            "check_gain_orientation next_step.relion.", ("relion",)))
                elif divisive:
                    findings.append(_finding(
                        "gain_divisive_non_eer", "warning", "Divisive gain for non-EER movies",
                        f"{gain_path.name} is divisive for these {movie_type.upper()} movies; RELION multiplies "
                        "TIFF/MRC movies by the gain.", "For RELION invert it: convert_gain(invert=true, ...).",
                        ("relion",)))

    # ---- EER fractionation
    total_sources = []
    if mdoc and mdoc.get("dose_per_tilt"):
        # ExposureDose is per exposure (= per movie); for a tilt series each movie is one tilt
        total_sources.append(("mdoc ExposureDose (per exposure)", float(mdoc["dose_per_tilt"])))
    if epu and epu.get("total_dose"):
        total_sources.append(("EPU XML TotalDose", float(epu["total_dose"])))
    if eer.get("totalDose") and px:
        # totalDose is e/pixel (Thermo Fisher EER spec); the pixel is the physical 4K pixel = the EER px here
        total_sources.append(("EER header totalDose / pixel area", _r(eer["totalDose"] / (px * px), 4)))
    total, total_src = _value(planned, "total_dose_e_per_A2", total_sources)
    if planned.total_dose_e_per_A2 is None and planned.dose_per_frame_e_per_A2 is not None and nfr > 1:
        total, total_src = planned.dose_per_frame_e_per_A2 * nfr, "planned dose per frame x frames"
    per_frame = planned.dose_per_frame_e_per_A2 if planned.dose_per_frame_e_per_A2 is not None else (
        total / nfr if total and nfr else None)
    facts["dose"] = {"total_e_per_A2": _r(total, 4) if total else None, "total_source": total_src,
                     "per_frame_e_per_A2": _r(per_frame, 4) if per_frame else None, "frames": nfr}

    # Dose checks
    if planned.dose_per_frame_e_per_A2 is not None and planned.total_dose_e_per_A2 is not None and nfr > 1:
        implied = planned.dose_per_frame_e_per_A2 * nfr
        if _rel(implied, planned.total_dose_e_per_A2) > DOSE_TOL:
            findings.append(_finding(
                "dose_inconsistent", "error", "Dose per frame x frames does not equal the total dose",
                f"{planned.dose_per_frame_e_per_A2} e/A2 x {nfr} frames = {implied:.4g} e/A2, but the planned total "
                f"is {planned.total_dose_e_per_A2} e/A2." + (" For EER, the dose is per EER frame (Scipion RELION "
                                                              "plugin notes), not per fraction." if movie_type == "eer"
                                                              else ""),
                f"Dose per frame should be {planned.total_dose_e_per_A2 / nfr:.4g} e/A2 for {nfr} frames.",
                ("motioncor3", "relion", "cryosparc")))
    planned_total = planned.total_dose_e_per_A2 if planned.total_dose_e_per_A2 is not None else (
        planned.dose_per_frame_e_per_A2 * nfr if planned.dose_per_frame_e_per_A2 is not None and nfr > 1 else None)
    if planned_total is not None and total_sources:
        ref_name, ref = total_sources[0]
        ratio = planned_total / ref if ref else float("inf")
        if _rel(planned_total, ref) > DOSE_TOL:
            findings.append(_finding(
                "dose_mismatch", "error" if (ratio >= DOSE_BAD or ratio <= 1 / DOSE_BAD) else "warning",
                "Planned dose differs from the acquisition metadata",
                f"planned total {planned_total:.4g} e/A2 vs {ref_name} {ref} e/A2 (ratio {ratio:.3g}). Dose "
                "weighting with the wrong dose filters the micrographs too much or too little.",
                f"Use {ref} e/A2 total ({ref / nfr:.4g} e/A2 per frame for {nfr} frames) unless you measured the "
                "dose yourself.", ("motioncor3", "relion", "cryosparc")))
    if per_frame is not None and movie_type != "eer" and per_frame > 5:
        findings.append(_finding("dose_per_frame_high", "warning", "Very high dose per frame",
                                 f"{per_frame:.3g} e/A2 per frame; typical movies have about 0.5-2.",
                                 "Check that the total dose (not the per-frame dose) was not entered per frame."))
    if total is not None and not 5 <= total <= 200:
        findings.append(_finding("dose_total_unusual", "warning", "Unusual total dose",
                                 f"total {total:.4g} e/A2 (from {total_src}); single-particle exposures are usually "
                                 "about 30-80 e/A2.", "Check the units (e/A2, not e/pixel or e/A2/s)."))

    # EER fractionation
    eer_plan = None
    if movie_type == "eer":
        grp = planned.eer_frames_per_fraction
        if grp is None and per_frame:
            # smallest group giving >= 0.5 e/A2 per fraction (RELION: aim for about 0.5-1.25 e/A2)
            grp = max(1, int(np.ceil(0.5 / per_frame)))
            grp_src = "suggested"
        else:
            grp_src = "planned" if grp else None
        if grp:
            nfrac = nfr // grp
            left = nfr - nfrac * grp
            dose_frac = per_frame * grp if per_frame else None
            eer_plan = {"eer_frames_per_fraction": grp, "source": grp_src, "fractions": nfrac,
                        "leftover_eer_frames": left,
                        "dose_per_fraction_e_per_A2": _r(dose_frac, 4) if dose_frac else None}
            facts["eer_fractionation"] = eer_plan
            if nfrac == 0:
                findings.append(_finding("eer_group_too_big", "error", "EER fraction size exceeds the frame count",
                                         f"{grp} EER frames per fraction but the file has {nfr}.",
                                         "Use a smaller EER fractionation.", ("relion", "motioncor3", "cryosparc")))
            else:
                if dose_frac and not 0.5 <= dose_frac <= 1.25 and grp_src == "planned":
                    findings.append(_finding(
                        "eer_fraction_dose", "warning", "EER fractions outside RELION's recommended dose",
                        f"{grp} EER frames x {per_frame:.4g} e/A2 = {dose_frac:.3g} e/A2 per fraction; RELION "
                        "recommends about 0.5-1.25 (Movie Compression page).",
                        f"Try {max(1, int(np.ceil(0.5 / per_frame)))}-{max(1, int(1.25 / per_frame))} EER frames "
                        "per fraction.", ("relion", "motioncor3", "cryosparc")))
                if nfrac > 200:
                    findings.append(_finding("eer_too_many_fractions", "warning", "Very many EER fractions",
                                             f"{nfrac} fractions; the MotionCor2 manual recommends ideally fewer than "
                                             "200 rendered frames (section 14).", "Group more EER frames per fraction.",
                                             ("motioncor3", "relion")))
                if left:
                    findings.append(_finding("eer_leftover", "info", "Some EER frames will be dropped",
                                             f"{nfr} = {nfrac} x {grp} + {left}: RELION ignores the last {left} EER "
                                             "frames (Movie Compression page).",
                                             "Fine for most data; pick a fraction size that divides the frame count "
                                             "to keep them.", ("relion",)))

    # ---- defect file
    if defect_path:
        try:
            findings.extend(_defect_findings(defect_path, shape))
        except FileProblem as e:
            findings.append(_finding("defect_unreadable", "error", "Defect file cannot be read", str(e),
                                     "Re-copy it or leave it out."))

    # ---- voltage
    kv_sources = [("EPU XML AccelerationVoltage", epu.get("voltage_kV"))] if epu else []
    kv, kv_src = _value(planned, "voltage_kV", kv_sources)
    if planned.voltage_kV is not None and epu and epu.get("voltage_kV") and \
            _rel(planned.voltage_kV, epu["voltage_kV"]) > 0.01:
        findings.append(_finding("voltage_mismatch", "error", "Planned voltage differs from the microscope",
                                 f"planned {planned.voltage_kV} kV, EPU XML {epu['voltage_kV']} kV.",
                                 f"Use {epu['voltage_kV']} kV.", ("motioncor3", "relion", "cryosparc")))
    cs = planned.cs_mm

    # ---- missing values
    missing = [name for name, v in (("pixel size", px), ("voltage", kv), ("total dose", total),
                                    ("spherical aberration (Cs)", cs)) if v is None]
    if missing:
        findings.append(_finding("values_missing", "info", "Some values could not be found",
                                 "Not in the plan or the metadata: " + ", ".join(missing) + ".",
                                 "Fill in the <...> placeholders in the settings below (from the facility or the "
                                 "acquisition log)."))

    findings.sort(key=lambda f: (SEVERITY_ORDER[f["severity"]], f["id"]))
    settings = build_settings(movie_type, movies[0], gain_path, gain_fmt, defect_path, px, kv, cs, total, per_frame,
                              nfr, planned, orient, eer_plan, facts)
    counts = {s: sum(1 for f in findings if f["severity"] == s) for s in ("error", "warning", "info")}
    verdict = ("fix the errors before importing" if counts["error"] else
               "check the warnings, then import" if counts["warning"] else "no problems found")
    return {
        "verdict": verdict,
        "counts": counts,
        "findings": findings,
        "facts": facts,
        "settings": settings,
        "check_first": gain_mod.VERIFY_FIRST,
    }


# ------------------------------------------------------------------------------------------------ settings output


def _fmt(v, placeholder: str) -> str:
    if v is None:
        return placeholder
    return f"{v:.6g}" if isinstance(v, float) else str(v)


def build_settings(movie_type, movie, gain_path, gain_fmt, defect_path, px, kv, cs, total, per_frame, nfr, planned,
                   orient, eer_plan, facts) -> dict:
    """Paste-ready settings. Values the checker could not establish are shown as <placeholders>."""
    req = (facts.get("orientation") or {}).get("required_motioncor_relion_flags")
    divisive = bool(orient and orient.get("gain_convention", "").startswith("divide"))
    rot = req["rot"] if req else (planned.gain_rotation or 0)
    flip = req["flip"] if req else (planned.gain_flip or 0)
    gain_note = None
    if gain_path and not req:
        gain_note = ("Gain rotation/flip below are the planned values (or 0): the orientation was not established "
                     "for this gain file as is. Run check_gain_orientation and use its next_step.")
    up = planned.eer_upsampling or 1
    binning = planned.binning or 1
    in_flag = {"tiff": "-InTiff", "eer": "-InEer", "mrc": "-InMrc"}[movie_type]
    mc = [f"MotionCor3 {in_flag} {movie.name} -OutMrc {movie.stem}_sum.mrc"]
    if gain_path:
        mc.append(f"-Gain {gain_path.name} -RotGain {rot} -FlipGain {flip}" + (" -InvGain 1" if divisive else ""))
    mc.append(f"-PixSize {_fmt(px, '<pixel size A>')} -kV {_fmt(kv, '<kV>')}")
    fmint = None
    if movie_type == "eer":
        mc.append(f"-EerSampling {up}")
        if eer_plan and per_frame:
            fmint = f"{nfr} {eer_plan['eer_frames_per_fraction']} {per_frame:.6g}"
            mc.append("-FmIntFile fmint.txt")
        else:
            mc.append("-FmIntFile fmint.txt")
    else:
        mc.append(f"-FmDose {_fmt(per_frame, '<e/A2 per frame>')}")
    if binning > 1:
        mc.append(f"-FtBin {binning:g}")
    if defect_path:
        mc.append(("-DefectFile " if defect_path.suffix.lower() == ".txt" else "-DefectMap ") + defect_path.name)
    mc.append("-Patch 5 5 -Gpu 0")
    motioncor3 = {"command": " ".join(mc),
                  "notes": ["-PixSize is the pixel of the movie frames as stored; for EER the physical 4K pixel "
                            "(final pixel = PixSize x FtBin / EER sampling, CInput.cpp GetFinalPixelSize).",
                            "Add -Serial 1 with a folder for -InTiff/-InMrc/-InEer to process a whole folder."]}
    if movie_type == "eer":
        motioncor3["fmintfile_txt"] = fmint or "<EER frames> <EER frames per fraction> <dose per EER frame>"
        motioncor3["notes"].append("fmint.txt columns: raw frames, raw frames per rendered frame, dose per raw frame "
                                   "(MotionCor2 manual sections 9.2 and 14).")
    if gain_note:
        motioncor3["notes"].append(gain_note)
    if gain_path and gain_fmt in ("dm4", "dm3"):
        motioncor3["notes"].append("This gain is .dm4: convert it first (convert_gain); MotionCor3 reads MRC/TIFF.")

    # RELION: import pixel for EER 8K rendering is half the physical pixel (Movie Compression page)
    relion_px = (px / 2 if (movie_type == "eer" and up == 2 and px) else px)
    ext = movie.suffix
    imp = (f'relion_import --do_movies --optics_group_name "opticsGroup1" --angpix {_fmt(relion_px, "<pixel size A>")} '
           f'--kV {_fmt(kv, "<kV>")} --Cs {_fmt(cs, "<Cs mm>")} --Q0 0.1 --beamtilt_x 0 --beamtilt_y 0 '
           f'--i "Movies/*{ext}" --odir Import/job001/ --ofile movies.star')
    rm = ["relion_run_motioncorr --i Import/job001/movies.star --o MotionCorr/job002/ --first_frame_sum 1 "
          "--last_frame_sum -1 --use_own --j 12"]
    rm.append(f"--bin_factor {binning:g} --bfactor 150 --patch_x 5 --patch_y 5")
    if movie_type == "eer":
        if eer_plan:
            dfrac = eer_plan.get("dose_per_fraction_e_per_A2")
            rm.append(f"--dose_per_frame {_fmt(dfrac, '<e/A2 per fraction>')} --preexposure 0 "
                      f"--eer_grouping {eer_plan['eer_frames_per_fraction']}")
        else:
            rm.append("--dose_per_frame <e/A2 per fraction> --preexposure 0 --eer_grouping <EER frames per fraction>")
        if up == 2:
            rm.append("--eer_upsampling 2")
    else:
        rm.append(f"--dose_per_frame {_fmt(per_frame, '<e/A2 per frame>')} --preexposure 0")
    if gain_path:
        rm.append(f"--gainref {gain_path.name} --gain_rot {rot} --gain_flip {flip}")
    if defect_path:
        rm.append(f"--defect_file {defect_path.name}")
    rm.append("--dose_weighting")
    relion = {"import": imp, "motioncorr": " ".join(rm),
              "notes": ["RELION's --gain_rot/--gain_flip are the same as MotionCor's -RotGain/-FlipGain "
                        "(motioncorr_runner.cpp).",
                        "In the GUI: Pixel size, Voltage, Spherical aberration on Import; Dose per frame, EER "
                        "fractionation, Gain rotation/flip, Defect file on Motion correction ('Group frames' must be "
                        "1 for EER)."]}
    if movie_type == "eer":
        relion["notes"].append("For EER, --dose_per_frame is the dose per fraction (RELION Movie Compression page, "
                               "step 2 and 4); import the physical pixel for 4K, half of it for --eer_upsampling 2.")
        if gain_path and not gain_path.name.lower().endswith(".gain"):
            relion["notes"].append("RELION divides EER movies by an MRC gain and multiplies by a .gain file; see the "
                                   "relion_eer_gain_convention finding if present.")
    if gain_note:
        relion["notes"].append(gain_note)

    cryosparc = {"import_movies": {
        "blob_paths": f"<folder>/*{ext}",
        "gainref_path": gain_path.name if gain_path else None,
        "defect_path": defect_path.name if defect_path else None,
        "psize_A": px,
        "accel_kv": kv,
        "cs_mm": cs,
        "total_dose_e_per_A2": _r(total, 4) if total else None,
        "gainref_flip_x": False,
        "gainref_flip_y": False,
        "gainref_rotate_num": 0,
    }, "notes": [
        "Parameter names as in cryosparc-tools examples (Import Movies job). 'Raw pixel size' is the movie's pixel "
        "as stored; for EER the physical 4K pixel, not the upsampled one.",
        "Gain flip/rotate are left at 0 on purpose: the direction of CryoSPARC's gain rotation and its TIFF row order "
        "were not verified, so the orientation found for MotionCor/RELION is not translated. Import, run motion "
        "correction on one movie, and if the corrected sum shows the detector pattern, try 'Flip gain ref in Y' "
        "first.",
    ]}
    if movie_type == "eer":
        cryosparc["notes"].append(
            "EER: set 'EER Number of Fractions'" + (f" = {eer_plan['fractions']}" if eer_plan else "") +
            " and 'EER Upsampling Factor' = " + str(up) + " in Import Movies. Users report CryoSPARC needs a "
            "4096x4096 gain for EER (forum, 2021).")
    if gain_path and gain_fmt in ("dm4", "dm3"):
        cryosparc["notes"].append("This gain is .dm4: users report CryoSPARC cannot read it; convert_gain to MRC.")
    return {"motioncor3": motioncor3, "relion": relion, "cryosparc": cryosparc,
            "warp": "Not covered: Warp's gain and EER conventions were not verified from official documentation.",
            "values": {"pixel_size_A": facts.get("pixel_size_A"), "voltage_kV": kv,
                       "total_dose_e_per_A2": facts["dose"]["total_e_per_A2"],
                       "dose_per_frame_e_per_A2": facts["dose"]["per_frame_e_per_A2"]}}
