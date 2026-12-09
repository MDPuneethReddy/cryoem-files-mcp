# Third-party notices

## Magellon

- Project: Magellon, an extensible platform for cryo-EM data visualization, management and processing
  (https://github.com/sstagg/Magellon). Florida State University; NSF-funded.
- License: Apache License 2.0. The license was read from the repository's root `LICENSE` file at commit
  `586c8b4c82f342b50a4a7da55cc0396734a11ccc`; a copy is in [LICENSES/Apache-2.0.txt](LICENSES/Apache-2.0.txt).
  The repository has no root `NOTICE` file. (Some SDK/plugin manifests inside Magellon say MIT; the root `LICENSE`
  covers the repository.)
- What was used: gain-correction logic that the author of cryoem-files-mcp wrote for Magellon, ported to
  `src/cryoem_files_mcp/gain.py`.
- Changes: rewritten as standalone functions for this package; orientation scoring of all 8 rotate/flip variants
  with significance-based confidence, MotionCor/RELION/CryoSPARC advice, and integrity checks were added. The
  file carries a notice saying so (Apache-2.0 section 4(b)).
- Reference: Magellon is described in "Magellon - an extensible platform for cryo-EM data visualization,
  management and processing", IUCrJ 12:637-646 (2025).

## Test data references (not distributed)

`src/cryoem_files_mcp/settings.py` reads EPU XML using field paths seen in a real EPU file from Magellon's test
data (`CoreService/tests/Example1.xml`). That file is not copied into this repository; the tests use a minimal
XML written by hand.
