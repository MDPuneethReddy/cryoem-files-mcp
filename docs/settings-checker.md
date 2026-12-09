# check_import_settings: what it checks and where each rule comes from

`check_import_settings(folder, planned=None, movie=None, gain=None, defect_file=None, n_frames=20, check_orientation=true)`
looks at a session folder before you import it into MotionCor3, RELION or CryoSPARC. It is read-only and
deterministic: the same files and settings always give the same findings, in the same order.

Command line (same code path, for users without an AI assistant):

```bash
cryoem-files check-import /data/session01 --pixel-size 0.83 --kv 300 --cs 2.7 --total-dose 60 \
    --gain-rot 0 --gain-flip 1            # add --json for the full result
```

Exit code 0 = no errors, 1 = errors found, 2 = the check could not run.

## Input

- `folder`: the session folder. Movies (`.tif .tiff .eer .mrc .mrcs`), gain references (name contains `gain`, or
  `.gain`, `.dm4`), defect files (name contains `defect`: `.txt` list or `.mrc/.tif` map), `.mdoc` and EPU `.xml`
  files are found up to 3 folder levels deep, in sorted order, without following symlinks. Pass `movie`, `gain`
  or `defect_file` to choose files yourself.
- `planned` (all optional): `pixel_size_A` (pixel of the frames as stored; EER: physical 4K pixel), `voltage_kV`,
  `cs_mm`, `total_dose_e_per_A2`, `dose_per_frame_e_per_A2` (per stored frame; EER: per EER frame), `binning`,
  `eer_frames_per_fraction`, `eer_upsampling` (1 or 2), `gain_rotation` (0-3) and `gain_flip` (0-2) in the
  MotionCor/RELION convention, `invert_gain`. Unknown fields are rejected.

## Output

- `verdict`, `counts` per severity.
- `findings`: `id`, `severity` (`error` = will give wrong results or fail; `warning` = check before going on;
  `info`), `title`, `evidence`, `fix`, `affects` (programs).
- `facts`: what was read and from where (movie format/size/frames, gain, mdoc, EPU XML, EER header, pixel size
  with its source, dose, orientation, EER fractionation).
- `settings`: `motioncor3.command` (+ `fmintfile_txt` for EER), `relion.import` and `relion.motioncorr`,
  `cryosparc.import_movies` (parameter dict), `warp` (not covered). Values that could not be found appear as
  `<...>` placeholders.

## Findings

| id | severity | when |
| --- | --- | --- |
| `pixel_size_binning` | error | planned pixel is 2x or 0.5x the metadata (binned vs unbinned, super-res vs physical) |
| `pixel_size_mismatch` | error > 10%, warning > 2% | planned pixel differs from mdoc / EPU / MRC header |
| `pixel_sources_disagree` | warning | metadata files disagree with each other by > 2% |
| `gain_rotated_90` | error (info if an odd rotation is planned) | gain is H x W, movie W x H |
| `gain_binning_mismatch` | error | gain twice the movie size (non-EER) |
| `eer_gain_8k` | warning | 8K gain with 4K EER rendering (MotionCor3 cannot shrink it) |
| `gain_half_size` | warning | gain half the movie size |
| `gain_size_mismatch` | error | any other size |
| `gain_not_float32` | error | gain not 32-bit float: MotionCor3 skips gain correction |
| `gain_dm4` | error | `.dm4` gain: RELION rejects it, MotionCor3 cannot read it |
| `gain_orientation_wrong` | error | planned (or default 0/0) rotation/flip does not match the orientation measured against one raw movie |
| `gain_inversion_wrong` | error | planned `invert_gain` disagrees with the measured multiply/divide convention |
| `relion_eer_gain_convention` | error | RELION would multiply/divide this EER gain the wrong way (it decides by file extension) |
| `gain_divisive_non_eer` | warning | divisive gain with TIFF/MRC movies (RELION multiplies) |
| `gain_no_match`, `gain_orientation_uncertain` | error, warning | from the orientation check |
| `dose_inconsistent` | error | dose per frame x frames differs from the planned total by > 10% |
| `dose_mismatch` | error at >= 1.5x, warning > 10% | planned dose vs mdoc / EPU / EER header |
| `dose_per_frame_high`, `dose_total_unusual` | warning | > 5 e/A2 per frame; total outside 5-200 e/A2 |
| `eer_fraction_dose` | warning | planned fractions outside 0.5-1.25 e/A2 |
| `eer_too_many_fractions` | warning | more than 200 fractions |
| `eer_leftover`, `eer_frame_count`, `eer_group_too_big` | info, warning, error | fractionation bookkeeping |
| `defect_empty`, `defect_encoding`, `defect_bom` | error, error, warning | file not plain UTF-8 text |
| `defect_serialem_format` | error | SerialEM keyword list (RELION: not supported; MotionCor3: silently skipped) |
| `defect_no_entries`, `defect_bad_lines`, `defect_nonpositive` | error, warning, error | lines that are not `x y w h` |
| `defect_outside_frame`, `defect_clipped`, `defect_coverage` | error, warning, warning | rectangles vs the frame |
| `defect_map_shape`, `defect_map_values` | error | defect map image not frame-sized or not 0/1 |
| `voltage_mismatch` | error | planned kV vs EPU XML |
| `float_movie`, `single_frame`, `movies_differ`, `several_gains`, `values_missing` | warning/error/info | session sanity |

## Sources for every convention

MotionCor3: github.com/czimaginginstitute/MotionCor3, read at commit `dd8b6831ae66ef016fb7ef3b9b6172f8b56c79aa`
(2025-10-03), BSD-3-Clause.

- Flag names and help texts: `CInput.cpp`. Flags are matched case-insensitively (`Util/CParseArgs.cpp`, `strcasecmp`).
- `-RotGain` "Rotate gain reference counter-clockwise" 0-3; `-FlipGain` "after gain rotation", 1 upside down,
  2 left right; `-InvGain` after rotate and flip.
- `-InvGain` takes a value. `CParseArgs::FindVals` counts only the values after the tag, so a bare `-InvGain`
  keeps the default 0. (Fixed in this package's flags in 0.2.0.)
- Gain must be float32 (`CLoadRefs.cpp` `sCheckMode`: "Gain reference will not be loaded"). Gain file types
  MRC / TIFF / `.gain` (`CLoadRefs.cpp`). TIFF rows are read bottom-up (`TiffUtil/CLoadTiffImage.cpp`).
- Gain size: `CLoadRefs.cpp` `AugmentRefs` enlarges a gain by an integer factor; `CProcessThread.cpp`
  `mCheckGain`: "Gain and frame dimensions mismatch! ... Motion correction skipped."
- Defect file: `BadPixel/CDetectMain.cpp` `mLoadDefectFile` reads `%d %d %d %d` per line and skips other lines;
  regions are clipped to the frame.
- EER: `GetFinalPixelSize` = PixSize x FtBin / (1, 2, 4 for `-EerSampling` 1, 2, 3).

MotionCor2 User Manual v1.5.0 (31 May 2022),
https://hpcwebapps.cit.nih.gov/apps/RELION/MotionCor2-UserManual-05-31-2022.pdf: dose weighting needs `-Kv`,
`-PixSize` and `-FmDose`; `-FmIntFile` has three columns (raw frames, raw frames per rendered frame, dose per raw
frame); "ideally less than 200 rendered frames" for EER; defect file `x y w h` with x, y the lower-left corner.

RELION: github.com/3dem/relion (master): `src/motioncorr_runner.cpp` option help (`--gain_rot` and `--gain_flip`
"same as MotionCor2's RotGain/FlipGain"; `--eer_grouping`, `--eer_upsampling`, `--defect_file`; `.dm*` gains
rejected); `src/pipeline_jobs.cpp` (the exact `relion_import` and `relion_run_motioncorr` arguments the GUI
writes). RELION 4.0 docs: SPA tutorial "Preprocessing"
(https://relion.readthedocs.io/en/release-4.0/SPA_tutorial/Preprocessing.html: defect files, "SerialEM defect
text files are NOT supported") and "Movie Compression"
(https://relion.readthedocs.io/en/release-4.0/Reference/MovieCompression.html: EER fractions of 0.5-1.25 e/A2,
leftover frames ignored, physical pixel for 4K / half for 8K, MRC gain divides and `.gain` multiplies, gains
resampled).

CryoSPARC: Import Movies parameter names from cryosparc-tools
(https://tools.cryosparc.com/examples/custom-workflow.html; session parameters at
https://tools.cryosparc.com/api/cryosparc.models.session_params.html). EER 4K gain and `.dm4` statements are
CryoSPARC forum reports, not the official guide. **Not established:** the direction of CryoSPARC's gain rotation
and how it orders TIFF rows, so `gainref_flip_x/flip_y/rotate_num` are left at their defaults with a note.

EER header: Thermo Fisher "EER file format" (https://documents.thermofisher.com/TFS-Assets/MSD/Support-Files/eer-file-format.pdf):
TIFF tag 65001 holds XML items such as `numberOfFrames`, `totalDose` (e/pixel), `exposureTime`. The checker
divides `totalDose` by the physical pixel area to get e/A2.

EPU XML: field paths from a real EPU 3.5 file (Magellon test data `CoreService/tests/Example1.xml`). The unit of
`Detectors[...].TotalDose` is not stated in the file; the checker assumes e/A2 and says so.

SerialEM defect keywords (`CameraSizeX`, `BadColumns`, `BadPixels`, ...):
http://bio3d.colorado.edu/SerialEM/stableHlp/html/about_properties.htm.

Warp: not covered; its gain and EER conventions were not verified from official documentation.

## Orientation maths

The orientation check (`check_gain_orientation`) finds `movie = flipud?(rot90(gain_file, k))` in file order. The
checker then solves for the MotionCor `-RotGain r -FlipGain f` that reproduces this for the gain file as it is,
by brute force over all 12 (r, f) pairs on a small probe array, taking into account that MotionCor3 reads TIFF
rows (movie or gain) bottom-up. A test checks it agrees with `motioncor_flags_for_original_gain` for MRC gains in
all cases. Equal transforms (for example rotate 2 + flip 1 = flip 2) are treated as the same setting.

## Known limits

- Tested on synthetic sessions only; see [real-data-tests.md](real-data-tests.md) for the real-data plan.
- Only the first movie is checked in depth (up to 5 more are compared by size and frame count).
- EER test files in CI are BigTIFFs with the EER metadata tag but no EER compression.
