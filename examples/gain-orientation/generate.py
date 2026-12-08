#!/usr/bin/env python3
"""Generate the deterministic fixture for gain-orientation-check.

A synthetic 64x64 counting detector: a per-pixel sensitivity pattern (6 % variation) and 8 raw
Poisson frames at 15 e/px/frame. The gain reference is the multiplicative gain (1 / sensitivity),
stored in a different orientation from the movie: applying numpy.rot90(gain, 1) and then
numpy.flipud recovers the movie orientation ("rot90+flip_y" in the tool's array-view naming).
A second, unrelated gain (different seed, same statistics) is included as a decoy that must
come back as no_match.

Seed is fixed, so every run writes byte-identical input.json, movie.tif, gain.mrc and decoy_gain.mrc
next to this script (the same data as the emskills entry's fixtures/sample/input.json).
"""
import json
from pathlib import Path

import numpy as np

SEED = 0
SIZE = 64
N_FRAMES = 8
DOSE = 15.0  # electrons per pixel per frame
GAIN_SIGMA = 0.06
TRUE_K, TRUE_FLIP = 1, True


def to_movie_orientation(g, k, flip):
    out = np.rot90(g, k)
    return np.flipud(out) if flip else out


def from_movie_orientation(g, k, flip):
    if flip:
        g = np.flipud(g)
    return np.rot90(g, -k)


def main() -> None:
    rng = np.random.default_rng(SEED)
    sensitivity = 1.0 + GAIN_SIGMA * rng.standard_normal((SIZE, SIZE))
    gain_movie_orient = 1.0 / sensitivity  # multiplicative: raw x gain = normalised
    frames = rng.poisson(DOSE * sensitivity, size=(N_FRAMES, SIZE, SIZE)).astype(int)
    gain_file = from_movie_orientation(gain_movie_orient, TRUE_K, TRUE_FLIP)
    assert np.allclose(to_movie_orientation(gain_file, TRUE_K, TRUE_FLIP), gain_movie_orient)

    decoy = 1.0 / (1.0 + GAIN_SIGMA * np.random.default_rng(SEED + 1).standard_normal((SIZE, SIZE)))

    fixture = {
        "description": "Synthetic raw counting movie + gain reference in a rotated/flipped orientation",
        "shape": [SIZE, SIZE],
        "frames": frames.tolist(),
        "gain": np.round(gain_file, 6).tolist(),
        "decoy_gain": np.round(decoy, 6).tolist(),
        "ground_truth": {
            "best": "rot90+flip_y",
            "rot90_ccw": TRUE_K,
            "flip_y": TRUE_FLIP,
            "gain_convention": "multiply (raw x gain)",
            "confidence": "high",
            "decoy_confidence": "no_match",
        },
    }
    sample = Path(__file__).parent
    sample.mkdir(exist_ok=True)
    out = sample / "input.json"
    out.write_text(json.dumps(fixture) + "\n")
    print(f"wrote {out}")

    # The same data as real files, for calling the MCP tool itself (examples/invoke.json):
    # an uncompressed uint16 TIFF movie (rows as stored) and a float32 MRC gain reference.
    import mrcfile
    import tifffile

    tifffile.imwrite(sample / "movie.tif", frames.astype(np.uint16), photometric="minisblack")
    for name, arr in (("gain.mrc", gain_file), ("decoy_gain.mrc", decoy)):
        with mrcfile.new(sample / name, overwrite=True) as m:
            m.set_data(arr.astype(np.float32))
            m.header.label[0] = b""  # drop mrcfile's creation-time label so reruns are byte-identical
            m.header.nlabl = 0
    print(f"wrote {sample / 'movie.tif'}, {sample / 'gain.mrc'}, {sample / 'decoy_gain.mrc'}")


if __name__ == "__main__":
    main()
