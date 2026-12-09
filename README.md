# cryoem-files-mcp

<!-- mcp-name: io.github.MDPuneethReddy/cryoem-files-mcp -->

[![PyPI](https://img.shields.io/pypi/v/cryoem-files-mcp)](https://pypi.org/project/cryoem-files-mcp/)

An MCP server that lets Claude (or any MCP client) inspect, validate and convert cryo-EM files on your own machine. It returns short summaries instead of gigabytes of pixels, and it fixes the most common silent mistake in preprocessing: a gain reference in the wrong format, orientation or convention.

Runs locally over stdio. Nothing is uploaded; there is no server to host. Published on [PyPI](https://pypi.org/project/cryoem-files-mcp/) and listed in the official [MCP Registry](https://registry.modelcontextprotocol.io/) as `io.github.MDPuneethReddy/cryoem-files-mcp`.

## Tools

| Tool | What it does | Writes? |
| --- | --- | --- |
| `identify_file` | Real format from file contents (MRC, TIFF, EER, DM4, STAR, mdoc) + role guess | No |
| `inspect_mrc` | Header, pixel size, stats, MRC2014 validation | No |
| `inspect_movie` | Frames, size, compression, counts/pixel/frame, gain-normalised guess (TIFF, EER, MRC) | No |
| `inspect_gain` | Size, value range, defect pixels, convention hints | No |
| `check_gain_orientation` | Scores all 8 rotations/flips of the gain against raw frames; reports the best match with a significance-based confidence (`high`, `medium`, `low`, `no_match`) and the multiply-vs-divide convention | No |
| `convert_gain` | Float32 MRC gain with rotate/flip/2x-bin/invert baked in (applied in that order), plus the row flip TIFF movies need (`movie_type='tiff'`) | New file (overwrites only with `overwrite=true`) |
| `summarize_star` | RELION STAR blocks, optics groups, defocus/CTF/class stats | No |
| `parse_mdoc` | SerialEM tilt range, step, dose, pixel size | No |
| `check_import_settings` | Before import: checks a session folder (movies, gain, defect file, mdoc, EPU XML, EER/MRC headers) against the settings you plan to type (pixel size, voltage, Cs, dose, binning, EER fractionation, gain rotation/flip/inversion). Returns findings with severity, evidence and fix, plus paste-ready MotionCor3, RELION and CryoSPARC settings. See [docs/settings-checker.md](docs/settings-checker.md) | No |
| `scan_directory` | File counts by type, gain references found, obvious problems. `max_depth` (default 8 folder levels), `limit` (default 20,000 files); names the flagged files (`flagged_files`) and reports what it skipped | No |

Also: resources `cryoem://formats` (gain conventions cheat sheet) and `cryoem://config` (the folders the server may read), and prompts `diagnose_dataset`, `prepare_for`.

All checks are deterministic: no random sampling, so the same files give the same result every run (`scan_directory` lists folders in sorted order).

## Install

Requires Python 3.10 or newer. The configs below use [uv](https://docs.astral.sh/uv/) (provides `uvx`); the first run downloads the package, after that it runs offline.

Easiest, as a Claude Code plugin (asks for your data folder, adds a file-checking skill). The plugin starts `uvx cryoem-files-mcp==0.2.0`. Add the marketplace, then install:

```
/plugin marketplace add MDPuneethReddy/cryoem-files-mcp
/plugin install cryoem-files@cryoem-files-mcp
```

On Claude Code v2.1.275 or later, one step also works: `/plugin install cryoem-files --marketplace MDPuneethReddy/cryoem-files-mcp`. The plugin targets Claude Code: Claude Cowork does not prompt for the data folder, and Claude chat does not run local servers.

Or the package directly:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install cryoem-files-mcp==0.2.0
# optional, Gatan .dm4 gains: pip install "ncempy>=1.11"
cryoem-files-mcp --root /data/cryoem    # --root is required
```

The server speaks MCP over stdio, so started by hand it waits silently for a client; stop it with Ctrl-C. Normally your MCP client starts it (configs below).

Claude Code (without the plugin):

```bash
claude mcp add cryoem-files -- uvx cryoem-files-mcp==0.2.0 --root /data/cryoem
```

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "cryoem-files": {
      "command": "uvx",
      "args": ["cryoem-files-mcp==0.2.0", "--root", "/data/cryoem"]
    }
  }
}
```

Replace `/data/cryoem` with the folder that holds your data (not your home folder). Add more folders with more `--root` arguments.

`--root` (repeatable; or `CRYOEM_MCP_ROOTS`, folders separated by `:`, or `;` on Windows, used only when no `--root` is given) sets which folders the tools can read. It is required: the server does not fall back to the current directory, because MCP clients often start servers in `/` or your home folder. The server refuses to start (exit code 2, reason on stderr) if no root is given, or a root does not exist or is not a folder.

`--timeout` (or `CRYOEM_MCP_TIMEOUT`, default 300 seconds) is the longest a single tool call may run before it returns an error.

## Try it on the sample data

`examples/gain-orientation/generate.py` writes a small synthetic sample: a 64x64 counting movie (8 frames, `movie.tif`), its multiplicative gain stored rotated and flipped (`gain.mrc`), and an unrelated decoy gain (`decoy_gain.mrc`). The files are binary, so they are not committed; create them (seed 0, byte-identical on every run) and start the server on that folder. From a clone of this repository:

```bash
pip install numpy mrcfile tifffile
python3 examples/gain-orientation/generate.py
cryoem-files-mcp --root examples/gain-orientation
```

Then call:

```json
{"tool": "check_gain_orientation", "arguments": {"gain": "gain.mrc", "movie": "movie.tif", "n_frames": 8}}
```

Expected (from the emskills reference implementation of the same scoring, `verify.py`; not yet confirmed by a run of this server): `confidence: high`, `best: rot90+flip_y`, `gain_convention: multiply (raw x gain)`, `z_best` about 34.6 with every other variant below 2. With `"gain": "decoy_gain.mrc"` the answer is `no_match`. The same sample is the fixture of the [emskills](https://emskills.org) entry `gain-orientation-check`.

## Damaged files

Every reader checks the file before trusting the library, because the libraries fail silently on common damage (a truncated TIFF opens with fewer frames and no error). Problems come back with what is wrong, where (byte or frame), the likely cause and the fix. `identify_file` never fails on a damaged file; it reports `integrity: damaged` and the problems. See [docs/error-messages.md](docs/error-messages.md) for the exact message for each kind of damage.

## Checking settings before import

`check_import_settings(folder, planned=...)` catches the setting mistakes that otherwise surface hours later as a bad map:

- pixel size that differs from the mdoc / EPU XML / MRC header, including the exact factor-2 binning or super-resolution mix-up;
- gain that does not fit the movies: axes swapped (90 degree rotation), twice or half the movie size, other size, not 32-bit float (MotionCor3 then skips gain correction), `.dm4`;
- wrong gain rotation, flip or inversion, measured against one raw movie with the orientation check and translated into MotionCor `-RotGain/-FlipGain/-InvGain 1` (= RELION `--gain_rot/--gain_flip`) for the gain file as it is;
- dose per frame that does not add up to the total, or a total that differs from the metadata; EER fractions outside RELION's recommended 0.5-1.25 e/A2, too many fractions, dropped frames, an 8K gain with 4K rendering;
- defect files that are empty, not UTF-8, SerialEM keyword lists (not supported by RELION, silently skipped by MotionCor3), rectangles outside the frame or covering most of it, defect maps of the wrong size.

### Without an AI assistant: `cryoem-files check-import`

The same check runs as a plain command (installed with the package; same code as the MCP tool):

```bash
pip install cryoem-files-mcp==0.2.0
cryoem-files check-import /data/session01 \
    --pixel-size 0.83 --kv 300 --cs 2.7 --total-dose 60 --gain-rot 0 --gain-flip 1
```

It prints the files it used, each problem with its evidence and fix, and paste-ready MotionCor3, RELION and CryoSPARC settings. All settings are optional (missing ones are taken from the mdoc / EPU XML / headers, or shown as `<...>`). Other options: `--dose-per-frame`, `--binning`, `--eer-group`, `--eer-upsampling`, `--invert-gain` / `--no-invert-gain`, `--movie`, `--gain`, `--defect`, `--frames`, `--no-orientation` (faster, skips the gain orientation check), `--program motioncor3|relion|cryosparc`, and `--json` for the full result. Exit code 0 = no errors, 1 = errors found, 2 = the check could not run. It reads only the folder (and files) you name and never writes anything. `cryoem-files check-import --help` lists everything.

Every convention it uses is cited from MotionCor3 / RELION source code or official docs in [docs/settings-checker.md](docs/settings-checker.md). CryoSPARC gain flip/rotation values are not derived (its convention is not documented well enough) and Warp is not covered. Real-data validation plan: [docs/real-data-tests.md](docs/real-data-tests.md).

## How the orientation check works

Raw (not gain-normalised) frames carry the detector's fixed pixel pattern. The tool sums N frames, high-pass filters both the sum and each of the 8 rotated/flipped gains (also removing row/column offsets and clipping hot pixels), and correlates them. The right variant correlates strongly; the rest sit near zero. A negative correlation means a multiplicative gain (K2/K3, Falcon TIFF `.gain`); a positive one means divisive (older Falcon MRC gains for EER).

Confidence is a significance test, not a fixed correlation cut-off. For a gain that does not belong to the movie, the correlation r over n compared pixels is about N(0, 1/sqrt(n)), so the tool reports z = |r| x sqrt(n) for every variant:

| Verdict | Rule | What to do |
| --- | --- | --- |
| `no_match` | best z < 6 | The gain does not belong to these movies (or the movie is already gain-normalised). No orientation is suggested. |
| `low` | z gap to the runner-up < 3 | The gain matches, but two variants tie. Use more frames or another raw movie. |
| `medium` | otherwise | Probably right; confirm with more frames before converting. |
| `high` | best z >= 10 and gap >= 6 | Convert as suggested. |

Calibration on simulated data (`python3 scripts/calibrate_orientation.py --full`): 120 unrelated same-size gains gave best z of at most 3.1 (all `no_match`; 50 more with strong shared row/column stripes, at most 3.0); correct gains with 2% and 1% pixel variation at 0.5 e/px/frame, 20 frames, 512x512 gave z of about 32 and 16 (all `high`); a Falcon-style 8K gain with 4% variation against a 4K movie gave z = 88 (`high`).

Variant names are in array view: `rot90` means `numpy.rot90(gain, 1)`, counter-clockwise with row 0 at the top. MotionCor's `-RotGain k` turns the other way in that view (its help assumes y pointing up), so the tool's `rotate=k` corresponds to `-RotGain (4-k)%4`.

`convert_gain` can then bake the winning orientation (and the inversion, if needed) into a new MRC, so MotionCor runs with `-RotGain 0 -FlipGain 0` and no `-InvGain`. (When the gain is used as it is and must be inverted, the flag is `-InvGain 1`: MotionCor3 reads a value after the flag, and a bare `-InvGain` leaves inversion off. Fixed in 0.2.0.) Two program details matter, both from the MotionCor3 and RELION source code:

- **Row order.** MotionCor and RELION read TIFF movie rows bottom-up, but MRC (and EER) rows as stored. A gain matched to a TIFF movie is therefore written upside down (`movie_type='tiff'`). EER and MRC movies need no flip.
- **RELION and EER.** RELION picks the gain convention for EER movies from the file extension: it multiplies by a `.gain` file and divides by anything else, MRC included. For RELION with EER, keep the original `.gain` or write a divisive MRC. For TIFF and MRC movies RELION multiplies, like MotionCor.

`check_gain_orientation` returns the exact `convert_gain` call for MotionCor and for RELION in `next_step`. When the gain is twice the movie frame size (8K gain, 4K movie), those calls include `bin=2` where the program needs a same-size gain. `next_step.cryosparc` is a hedged suggestion only: CryoSPARC's gain row-order handling has not been researched, so check one movie and use its "Flip gain ref in Y" option if the detector pattern remains.

## Safety

- Read tools never modify files.
- `convert_gain` writes a new file and overwrites an existing output only with `overwrite=true`. It never overwrites its input, even with `overwrite=true`. NaN or infinite gain pixels are set to 0 (defects) and reported under `problems`.
- Paths outside the allowed roots are refused, including through symlinks; error messages show the path as given, never where a symlink points. `scan_directory` skips (and counts) symlinks that lead outside the roots without reading them.
- Named pipes, devices and sockets are never opened (reading them can block forever); `scan_directory` skips and counts them.
- Stale network mounts: a read on a hung NFS/GPFS mount blocks inside the kernel and cannot be interrupted. The call returns a timeout error after `--timeout` seconds and the server stays usable, but the stuck worker thread remains until the mount recovers. Check the mount (`ls` the folder in a terminal) if calls time out. A call that times out because the data is large also keeps computing in the background; to bound memory, at most 2 heavy operations (orientation check, gain conversion, full-frame verification) run at once, and further ones wait or report "server busy".
- Filenames that are not valid UTF-8 (common after Windows/Samba copies) are shown with `\xNN` escapes instead of breaking the result.

## Status and known limits (v0.2)

- **Check one movie first.** The gain row order and MotionCor/RELION conventions come from reading their source code, not from a run on real data. Before processing a whole dataset with a converted gain, run motion correction on one movie and check that the corrected sum shows no detector pattern (seams, stripes).
- Gain tools are tested only on synthetic data (all 8 orientations, both conventions, 4K/8K binning, ~50 damaged or unusual files). Not yet validated on real K3, Falcon 4 or EER datasets; please report results. The MRC, STAR and mdoc readers were also run on 56 real files from public test data (RELION, mrcfile, starfile, mdocfile, EMDB) with no crashes and no file reported as damaged; the four false alarms that run found are fixed.
- EER support is untested on real files.
- `check_import_settings` is tested on synthetic sessions only (every broken case in `tests/test_settings.py`); the real-data plan is in `docs/real-data-tests.md`. EPU XML `TotalDose` units are not stated in the file and are assumed to be e/A2.
- MRC modes 3 (complex int16) and 101 (4-bit packed, SerialEM) are decoded by this tool itself, because `mrcfile` cannot map them; checked on synthetic files only.
- `.dm4` reading uses `ncempy` and is untested on real Gatan gains; compare against IMOD `dm2mrc` before trusting it.
- CryoSPARC statements (EER gain size, `.dm4`) come from CryoSPARC forum reports (2021, 2023), not the official guide.
- `scan_directory` reports when it did not look at everything (deeper folders, MRC header-check cap); read its notes.
- Tested on Linux. macOS and Windows are untested.

## Publishing

See [docs/PUBLISHING.md](docs/PUBLISHING.md) (PyPI, official MCP Registry, Claude plugin directory).

## Development

```bash
pip install -e '.[dev,dm4]'
pytest
```

## License and credits

BSD-3-Clause, see [LICENSE](LICENSE).

The gain-correction logic was first written by the author for [Magellon](https://github.com/sstagg/Magellon) (Florida State University, NSF-funded, Apache License 2.0) and ported here; see [NOTICE](NOTICE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
