"""Command line for people who do not use an AI assistant.

    cryoem-files check-import /data/session --pixel-size 0.83 --kv 300 --cs 2.7 --total-dose 60 \
        --gain-rot 0 --gain-flip 1

Runs the same code as the MCP tool check_import_settings (settings.check_import_settings) and prints a readable
report, or the full result as JSON with --json. Read-only. Exit code: 0 no errors, 1 errors found, 2 the check
could not run (missing folder, unreadable movie, bad option).
"""

from __future__ import annotations

import argparse
import json
import sys
import textwrap
from pathlib import Path

from pydantic import ValidationError

from . import __version__
from .formats import FileProblem
from .paths import resolve, set_roots
from .settings import PlannedSettings, check_import_settings

PLANNED_OPTIONS = (
    # (option, PlannedSettings field, type, help)
    ("--pixel-size", "pixel_size_A", float, "pixel size of the movie frames as stored, A (EER: physical 4K pixel)"),
    ("--kv", "voltage_kV", float, "acceleration voltage, kV"),
    ("--cs", "cs_mm", float, "spherical aberration, mm"),
    ("--total-dose", "total_dose_e_per_A2", float, "total dose per movie, e/A2"),
    ("--dose-per-frame", "dose_per_frame_e_per_A2", float, "dose per stored frame (EER: per EER frame), e/A2"),
    ("--binning", "binning", float, "output binning (MotionCor -FtBin, RELION binning factor)"),
    ("--eer-group", "eer_frames_per_fraction", int, "EER frames per fraction (RELION EER fractionation)"),
    ("--eer-upsampling", "eer_upsampling", int, "EER upsampling, 1 (4K) or 2 (8K)"),
    ("--gain-rot", "gain_rotation", int, "planned MotionCor -RotGain / RELION --gain_rot (0-3)"),
    ("--gain-flip", "gain_flip", int, "planned MotionCor -FlipGain / RELION --gain_flip (0-2)"),
)

PROGRAMS = ("motioncor3", "relion", "cryosparc")


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="cryoem-files", description="Cryo-EM file checks (read-only).")
    ap.add_argument("--version", action="version", version=f"cryoem-files {__version__}")
    sub = ap.add_subparsers(dest="command", required=True)
    c = sub.add_parser(
        "check-import", help="check a session folder and planned settings before importing",
        description="Check the movies, gain, defect file and metadata in a session folder against the settings "
                    "you plan to use, and print paste-ready MotionCor3, RELION and CryoSPARC settings. "
                    "Every planned setting is optional.")
    c.add_argument("folder", help="session folder with the raw movies")
    for opt, _field, typ, hlp in PLANNED_OPTIONS:
        c.add_argument(opt, type=typ, default=None, help=hlp)
    inv = c.add_mutually_exclusive_group()
    inv.add_argument("--invert-gain", dest="invert_gain", action="store_true", default=None,
                     help="you plan to invert the gain (MotionCor -InvGain 1)")
    inv.add_argument("--no-invert-gain", dest="invert_gain", action="store_false",
                     help="you plan not to invert the gain")
    c.add_argument("--movie", help="check this movie instead of the first one found")
    c.add_argument("--gain", help="gain reference to use (default: the one found in the folder)")
    c.add_argument("--defect", help="defect file or map to use (default: the one found in the folder)")
    c.add_argument("--frames", type=int, default=20, help="frames summed for the orientation check (default 20)")
    c.add_argument("--no-orientation", action="store_true",
                   help="skip the gain orientation check (faster; orientation is then not verified)")
    c.add_argument("--program", choices=PROGRAMS + ("all",), default="all",
                   help="only print settings for this program")
    c.add_argument("--json", action="store_true", help="print the full result as JSON")
    return ap


def _wrap(text: str, indent: str) -> str:
    return textwrap.fill(text, width=100, initial_indent=indent, subsequent_indent=indent)


def format_report(r: dict, program: str = "all") -> str:
    """Human-readable report of a check_import_settings result."""
    out = []
    f = r["facts"]
    files = f.get("files", {})
    mv = f.get("movie", {})
    out.append(f"Movie:   {files.get('movie_checked')} ({mv.get('format')}, {mv.get('frame_size_xy', ['?', '?'])[0]}x"
               f"{mv.get('frame_size_xy', ['?', '?'])[1]}, {mv.get('frames')} frames, {mv.get('dtype')}); "
               f"{files.get('movies_found')} movie(s) in the folder")
    if f.get("gain"):
        g = f["gain"]
        out.append(f"Gain:    {files.get('gain')} ({g.get('format')}, {g['size_xy'][0]}x{g['size_xy'][1]}, "
                   f"{g.get('dtype')}, {g.get('size_vs_movie')})")
    else:
        out.append("Gain:    none found")
    out.append(f"Defects: {files.get('defect_file') or 'none found'}")
    px = f.get("pixel_size_A") or {}
    dose = f.get("dose") or {}
    out.append(f"Pixel:   {px.get('value')} A ({px.get('source') or 'unknown'});  dose: "
               f"{dose.get('total_e_per_A2')} e/A2 total ({dose.get('total_source') or 'unknown'}), "
               f"{dose.get('per_frame_e_per_A2')} per frame")
    o = f.get("orientation")
    if o:
        req = o.get("required_motioncor_relion_flags")
        flags = f", needs -RotGain {req['rot']} -FlipGain {req['flip']}" + (" -InvGain 1" if req["invert"] else "") \
            if req else ""
        out.append(f"Orientation: {o.get('best')} (confidence {o.get('confidence')}, z={o.get('z_best')}){flags}")
    c = r["counts"]
    out.append("")
    out.append(f"Result: {r['verdict'].upper()}  ({c['error']} error(s), {c['warning']} warning(s), {c['info']} note(s))")
    for sev, label in (("error", "ERROR"), ("warning", "WARNING"), ("info", "NOTE")):
        for x in (x for x in r["findings"] if x["severity"] == sev):
            out.append("")
            out.append(f"[{label}] {x['title']}  ({x['id']})")
            out.append(_wrap(x["evidence"], "    "))
            out.append(_wrap("Fix: " + x["fix"], "    "))
    s = r["settings"]
    out.append("")
    out.append("Settings (values in <...> could not be found; fill them in):")
    if program in ("all", "motioncor3"):
        out.append("")
        out.append("  MotionCor3:")
        out.append("    " + s["motioncor3"]["command"])
        if "fmintfile_txt" in s["motioncor3"]:
            out.append("    fmint.txt: " + s["motioncor3"]["fmintfile_txt"])
        for n in s["motioncor3"]["notes"]:
            out.append(_wrap("- " + n, "    "))
    if program in ("all", "relion"):
        out.append("")
        out.append("  RELION:")
        out.append("    " + s["relion"]["import"])
        out.append("    " + s["relion"]["motioncorr"])
        for n in s["relion"]["notes"]:
            out.append(_wrap("- " + n, "    "))
    if program in ("all", "cryosparc"):
        out.append("")
        out.append("  CryoSPARC (Import Movies):")
        for k, v in s["cryosparc"]["import_movies"].items():
            out.append(f"    {k} = {v}")
        for n in s["cryosparc"]["notes"]:
            out.append(_wrap("- " + n, "    "))
    if program == "all":
        out.append("")
        out.append("  Warp: " + s["warp"])
    out.append("")
    out.append(_wrap(r["check_first"], ""))
    return "\n".join(out)


def check_import(args) -> int:
    folder = Path(args.folder).expanduser()
    # The command line reads only what it is pointed at: the folder and any file passed explicitly.
    roots = [str(folder)] + [str(Path(p).expanduser().resolve().parent) for p in (args.movie, args.gain, args.defect)
                             if p]
    set_roots(roots)
    try:
        planned = PlannedSettings(**{field: getattr(args, opt[2:].replace("-", "_"))
                                     for opt, field, _t, _h in PLANNED_OPTIONS
                                     if getattr(args, opt[2:].replace("-", "_")) is not None},
                                  **({"invert_gain": args.invert_gain} if args.invert_gain is not None else {}))
    except ValidationError as e:
        msgs = "; ".join(f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in e.errors())
        print(f"cryoem-files: invalid setting: {msgs}", file=sys.stderr)
        return 2
    if not 1 <= args.frames <= 10_000:
        print("cryoem-files: --frames must be between 1 and 10000", file=sys.stderr)
        return 2
    try:
        r = check_import_settings(
            resolve(str(folder)), planned,
            movie=resolve(args.movie) if args.movie else None,
            gain=resolve(args.gain) if args.gain else None,
            defect=resolve(args.defect) if args.defect else None,
            n_frames=args.frames, check_orientation=not args.no_orientation)
    except (FileProblem, ValueError, OSError) as e:
        print(f"cryoem-files: {e}", file=sys.stderr)
        return 2
    if args.json:
        from .server import safe
        print(json.dumps(safe(r), indent=2))
    else:
        print(format_report(r, args.program))
    return 1 if r["counts"]["error"] else 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "check-import":
        return check_import(args)
    return 2  # unreachable: subcommand is required


def entry() -> None:
    sys.exit(main())
