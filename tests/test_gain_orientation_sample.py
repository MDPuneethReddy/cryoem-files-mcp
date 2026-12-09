"""The emskills sample fixture (examples/gain-orientation) checked with the real tool.

The fixture is rebuilt with examples/gain-orientation/generate.py into a temporary folder, then
check_gain_orientation is called both directly and through the MCP server. This is the same data the
emskills registry entry (gain-orientation-check) ships, so the numbers printed here are the ones its
README and SKILL.md quote.
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import anyio

from cryoem_files_mcp import server
from cryoem_files_mcp.gain import check_orientation

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "gain-orientation"
GENERATOR = EXAMPLE / "generate.py"
VERIFY = EXAMPLE / "verify.py"  # the same file as the emskills entry's verify.py


def _build_fixture(folder: Path) -> dict:
    spec = importlib.util.spec_from_file_location("gain_orientation_generate", GENERATOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.__file__ = str(folder / "generate.py")  # generate.py writes next to its own __file__
    mod.main()
    for name in ("input.json", "movie.tif", "gain.mrc", "decoy_gain.mrc"):
        assert (folder / name).is_file(), name
    return json.loads((folder / "input.json").read_text())["ground_truth"]


def _show(label: str, r: dict) -> None:
    # A GitHub Actions notice annotation, so the real values are readable on the run page (plain text elsewhere)
    print(f"\n::notice title={label}::" + json.dumps(_summary(r)))


def _summary(r: dict) -> dict:
    keys = ("confidence", "best", "gain_convention", "z_best", "z_runner_up", "z_gap", "runner_up",
            "pixels_compared", "frames_summed")
    return {k: r.get(k) for k in keys}


def test_sample_fixture_with_real_tool(tmp_path, capsys):
    truth = _build_fixture(tmp_path)

    r = check_orientation(tmp_path / "gain.mrc", tmp_path / "movie.tif")
    d = check_orientation(tmp_path / "decoy_gain.mrc", tmp_path / "movie.tif")
    with capsys.disabled():  # show the real values in the CI log
        _show("sample fixture gain.mrc", r)
        _show("sample fixture decoy_gain.mrc", d)

    assert r["confidence"] == truth["confidence"] == "high"
    assert r["best"] == truth["best"] == "rot90+flip_y"
    assert (r["rot90_ccw"], r["flip_y"]) == (truth["rot90_ccw"], truth["flip_y"]) == (1, True)
    assert r["gain_convention"] == truth["gain_convention"] == "multiply (raw x gain)"
    assert r["frames_summed"] == 8
    assert d["confidence"] == truth["decoy_confidence"] == "no_match"
    assert "best" not in d


def test_sample_fixture_through_mcp_server(tmp_path, capsys):
    # conftest sets the allowed root to tmp_path, so relative names resolve inside it
    _build_fixture(tmp_path)

    async def go():
        res = await server.mcp.call_tool("check_gain_orientation", {"gain": "gain.mrc", "movie": "movie.tif"})
        dec = await server.mcp.call_tool("check_gain_orientation", {"gain": "decoy_gain.mrc", "movie": "movie.tif"})
        return json.loads(res.content[0].text), json.loads(dec.content[0].text)

    r, d = anyio.run(go)
    with capsys.disabled():
        _show("via MCP gain.mrc", r)
        _show("via MCP decoy_gain.mrc", d)

    assert (r["confidence"], r["best"], r["gain_convention"]) == ("high", "rot90+flip_y", "multiply (raw x gain)")
    assert "convert_gain(rotate=1, flip='y'" in r["next_step"]["motioncor"]
    assert d["confidence"] == "no_match"


def test_emskills_verify_script(tmp_path, capsys):
    """verify.py (shipped byte-identical in the emskills gain-orientation-check entry) passes on the fixture."""
    _build_fixture(tmp_path)
    p = subprocess.run([sys.executable, str(VERIFY), "--fixture", str(tmp_path), "--seed", "0"],
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stdout + p.stderr
    out = json.loads(p.stdout)
    assert out["ok"] and all(out["diagnostics"]["checks_vs_fixture"].values())
    assert out["result"]["best"] == "rot90+flip_y" and out["diagnostics"]["decoy"]["confidence"] == "no_match"
    shown = {k: out["result"].get(k) for k in ("confidence", "best", "gain_convention", "z_best", "z_runner_up")}
    shown["decoy_z"] = out["diagnostics"]["decoy"]["z_best"]
    with capsys.disabled():
        print(f"\n::notice title=emskills verify.py::{out['tool']}: " + json.dumps(shown))
