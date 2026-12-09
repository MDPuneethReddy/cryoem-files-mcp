#!/usr/bin/env python3
"""Reproducibility check for gain-orientation-check, run with the real cryoem-files-mcp tool.

Writes the fixture (input.json) out as the files the tool reads -- an uncompressed uint16 TIFF movie and
float32 MRC gain references -- into a temporary folder, then calls the check_gain_orientation tool of the
installed cryoem-files-mcp package through the same MCP server object the stdio server uses (argument
validation, the tool body and JSON serialisation included). Nothing outside the temporary folder is read
or written.

Checks the fixture's ground truth: the true gain must come back as rot90+flip_y, multiplicative, with high
confidence, and the unrelated decoy gain as no_match. The tool is deterministic; --seed is accepted for
interface parity with the other emskills registry entries and unused.
"""
import argparse
import json
import tempfile
from pathlib import Path

import anyio
import mrcfile
import numpy as np
import tifffile

from cryoem_files_mcp import __version__, server
from cryoem_files_mcp.paths import set_roots


def write_inputs(data: dict, folder: Path) -> int:
    frames = np.array(data["frames"], dtype=np.uint16)
    tifffile.imwrite(folder / "movie.tif", frames, photometric="minisblack")
    for name, key in (("gain.mrc", "gain"), ("decoy_gain.mrc", "decoy_gain")):
        with mrcfile.new(folder / name, overwrite=True) as m:
            m.set_data(np.array(data[key], dtype=np.float32))
    return int(frames.shape[0])


async def check_gain_orientation(gain: str, movie: str, n_frames: int) -> dict:
    res = await server.mcp.call_tool("check_gain_orientation", {"gain": gain, "movie": movie, "n_frames": n_frames})
    return json.loads(res.content[0].text)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", default="fixtures/sample")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()

    data = json.loads((Path(args.fixture) / "input.json").read_text())
    truth = data["ground_truth"]

    with tempfile.TemporaryDirectory() as tmp:
        n_frames = write_inputs(data, Path(tmp))
        set_roots([tmp])  # the tool only reads inside this folder, like `cryoem-files-mcp --root <tmp>`
        result = anyio.run(check_gain_orientation, "gain.mrc", "movie.tif", n_frames)
        decoy = anyio.run(check_gain_orientation, "decoy_gain.mrc", "movie.tif", n_frames)

    checks = {
        "best_variant": result.get("best") == truth["best"],
        "convention": result.get("gain_convention") == truth["gain_convention"],
        "confidence": result.get("confidence") == truth["confidence"],
        "decoy_no_match": decoy.get("confidence") == truth["decoy_confidence"],
    }
    ok = all(checks.values())
    print(json.dumps({
        "ok": ok,
        "tool": f"cryoem-files-mcp {__version__} check_gain_orientation",
        "result": result,
        "diagnostics": {"decoy": {k: decoy.get(k) for k in ("confidence", "z_best", "z_gap")},
                        "checks_vs_fixture": checks},
    }, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
