# Real-data test plan for check_import_settings

CI only uses synthetic sessions. This plan checks the tool against public datasets whose correct settings are
published. These tests download nothing themselves and never run in default CI: they run only when
`CRYOEM_REALDATA` points to a folder you prepared (see `tests/test_realdata.py`).

```bash
export CRYOEM_REALDATA=/data/cryoem-realdata     # holds the subfolders below
pytest tests/test_realdata.py -v
```

A dataset folder that is missing is skipped. Copy only a few movies of each dataset (2-5 are enough); the
checker reads one movie in depth.

## 1. RELION 4.0 tutorial: `relion_tutorial/` (TIFF movies + MRC gain, 200 kV)

- Source: RELION 4.0 SPA tutorial, Introduction page
  (https://relion.readthedocs.io/en/release-4.0/SPA_tutorial/Introduction.html):
  `wget ftp://ftp.mrc-lmb.cam.ac.uk/pub/scheres/relion30_tutorial_data.tar`. A subset of EMPIAR-10204
  (beta-galactosidase), 24 TIFF movies and `gain.mrc` in `Movies/`.
- Documented settings (Preprocessing page,
  https://relion.readthedocs.io/en/release-4.0/SPA_tutorial/Preprocessing.html): pixel size 0.885 A, 200 kV,
  Cs 1.4 mm, amplitude contrast 0.1, dose per frame 1.277 e/A2, gain rotation 0, gain flip 0, binning 1.
- Put 2-5 movies and `gain.mrc` in `$CRYOEM_REALDATA/relion_tutorial/`.
- Expect: no errors with the documented settings; `required_motioncor_relion_flags` = rot 0, flip 0 (this is the
  first real check of the TIFF row-order rule); an error when pixel size 1.77 (2x) or gain flip 1 is planned.

## 2. CryoSPARC T20S tutorial subset: `t20s/` (EMPIAR-10025, TIFF + MRC gain, 300 kV)

- Source: the 20-movie subset used by the CryoSPARC tutorial and cryosparc-tools example
  (https://tools.cryosparc.com/examples/custom-workflow.html; also the EMBO 2019 practical
  https://www.cryst.bbk.ac.uk/embo2019/pracs/embo2019-csparc-final.pdf), gain `norm-amibox05-0.mrc`.
- Documented settings: pixel size 0.6575 A, 300 kV, Cs 2.7 mm, total dose 53 e/A2.
- Expect: no pixel-size or dose errors with these values; record what the orientation check reports for the gain
  (the example does not set CryoSPARC gain flips; compare with a MotionCor3 run on one movie before trusting it).

## 3. EER, 4K physical: `empiar_10500/` (Falcon 4 EER + 8K MRC gain)

- Source: EMPIAR-10500 (https://empiar.pdbj.org/entry/10500/): Falcon 4 EER, 4096 x 4096, pixel 0.727 A,
  40 e/A2; the entry says to use `gainImage_8k_defMasked.mrc` without any transformation, as a divisive gain.
- Expect: `eer_gain_8k` warning (MotionCor3 needs `-EerSampling 2` or a binned gain); orientation `rot0`,
  divisive; no `relion_eer_gain_convention` error (RELION divides by an MRC gain).

## 4. EER with documented fractionation: `empiar_11067/` (optional, very large dataset)

- Source: EMPIAR-11067 (https://www.ebi.ac.uk/empiar/EMPIAR-11067/): EER, 1251 frames, 0.02016 e/A2 per frame,
  merged 25 EER frames per fraction (about 1.008 e/A2), physical pixel 0.727 A, gain needs no flip or rotation.
  The full entry is about 4 TB: download 2-3 movies and the gain only.
- Expect: with `eer_frames_per_fraction=25` no `eer_fraction_dose` warning, 50 fractions, 1 leftover frame.

## 5. Tomography (mdoc): `empiar_11830/` (optional)

- Source: EMPIAR-11830 (Chlamydomonas), described in the tomography guide
  https://tomoguide.github.io/02-dataset-software-resources/: Falcon 4i EER with mdoc files and a `.gain`,
  pixel 1.91 A (nominal 1.96), 300 kV, about 3.5 e/A2 per tilt.
- Expect: mdoc pixel size and dose per exposure read; a `pixel_size_mismatch` warning when the nominal 1.96 A is
  planned against a 1.91 A mdoc value would be correct behaviour only if the mdoc holds 1.91; record which one it
  holds.

## 6. Your own FSU sessions

Run the tool on 3-5 past sessions whose processing settings you know were right (K3 TIFF, Falcon EER, one
tomography session). Each should give no errors with the settings that were used. Every error on a known-good
session is a bug in the checker: open an issue with the finding's `id` and `evidence`.
