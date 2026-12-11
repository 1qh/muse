"""Bootstrap reads song names and sound picks without depending on JSON whitespace."""

import json
import pathlib
import re
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
BOOTSTRAP = ROOT / "tools/bootstrap-hqh.sh"
SONG_COUNT = 13


def require_json_value_checks(folder: pathlib.Path) -> None:
    """Refuse shell comparisons that treat JSON configuration as encoded bytes."""
    pattern = re.compile(r"\bcmp\b[^\n]*\.json\b")
    hits = [
        f"{path}:{number}"
        for path in folder.rglob("*.sh")
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if not line.lstrip().startswith("#") and pattern.search(line)
    ]
    assert not hits, "\n".join(hits)


def test_json_value_guard_rejects_a_new_byte_comparison(tmp_path: pathlib.Path) -> None:
    """A newly added JSON byte comparison fails the tree guard, then passes after restoration by copy."""
    require_json_value_checks(ROOT / "tools")
    member = tmp_path / "new.sh"
    original = BOOTSTRAP.read_bytes()
    member.write_bytes(original)
    require_json_value_checks(tmp_path)
    member.write_bytes(original + b"\ncmp expected.json actual.json\n")
    with pytest.raises(AssertionError, match=r"new\.sh"):
        require_json_value_checks(tmp_path)
    member.write_bytes(original)
    require_json_value_checks(tmp_path)


def sound_check(root: pathlib.Path, runtime: pathlib.Path) -> subprocess.CompletedProcess[str]:
    """Run the bootstrap's actual sound-pick check against local files.

    Returns:
        The shell's captured result.

    """
    source = BOOTSTRAP.read_text(encoding="utf-8")
    start = source.index("python3 - ")
    end = source.index("\nPY\n", start) + len("\nPY\n")
    command = "root=$1\nruntime=$2\n" + source[start:end]
    return subprocess.run(
        ["/bin/sh", "-eu", "-c", command, "sound-check", str(root), str(runtime)],
        capture_output=True,
        check=False,
        text=True,
        timeout=10,
    )


def test_sound_picks_ignore_whitespace_and_refuse_changed_values(tmp_path: pathlib.Path) -> None:
    """Equivalent JSON passes; a changed instrument fails through the real shell and Python engine."""
    tools, runtime = tmp_path / "tools", tmp_path / "runtime"
    tools.mkdir()
    runtime.mkdir()
    picks = json.loads((ROOT / "tools/hqh-sounds.json").read_text(encoding="utf-8"))
    expected, actual = tools / "hqh-sounds.json", runtime / "picks.json"
    expected.write_text(json.dumps(picks, indent=2), encoding="utf-8")
    actual.write_text(json.dumps(picks, separators=(",", ":")), encoding="utf-8")
    assert expected.read_bytes() != actual.read_bytes()
    positive = sound_check(tmp_path, runtime)
    assert positive.returncode == 0, positive.stderr
    original = actual.read_bytes()
    picks["chords"]["resourceMeta"]["attributes"]["presetProgram"] = "0"
    actual.write_text(json.dumps(picks), encoding="utf-8")
    refused = sound_check(tmp_path, runtime)
    assert refused.returncode != 0
    assert "runtime sound picks differ" in refused.stderr
    actual.write_bytes(original)
    restored = sound_check(tmp_path, runtime)
    assert restored.returncode == 0, restored.stderr


def test_song_names_follow_the_thirteen_source_pdfs(tmp_path: pathlib.Path) -> None:
    """Every source contributes its full name, with only the final key suffix removed."""
    source = tmp_path / "source"
    folder = source / "HoQuangHieu"
    folder.mkdir(parents=True)
    names = [f"Song-{index}" for index in range(SONG_COUNT)]
    for name in names:
        (folder / f"{name}-F#m.pdf").write_bytes(b"source")
    script = BOOTSTRAP.read_text(encoding="utf-8")
    start = script.index("set -- ")
    end = script.index("\ndone\n", start) + len("\ndone\n")
    command = "source=$1\n" + script[start:end] + 'printf "%s\\n" "$@"\n'
    argv = ["/bin/sh", "-eu", "-c", command, "song-names", str(source)]
    positive = subprocess.run(argv, capture_output=True, check=False, text=True, timeout=10)
    assert positive.returncode == 0, positive.stderr
    assert sorted(positive.stdout.splitlines()) == sorted(names)
    (folder / "Extra-C.pdf").write_bytes(b"source")
    refused = subprocess.run(argv, capture_output=True, check=False, text=True, timeout=10)
    assert refused.returncode != 0
    assert "expected 13 HQH sources, found 14" in refused.stderr
    empty = tmp_path / "empty"
    (empty / "HoQuangHieu").mkdir(parents=True)
    empty_argv = ["/bin/sh", "-eu", "-c", command, "song-names", str(empty)]
    absent = subprocess.run(empty_argv, capture_output=True, check=False, text=True, timeout=10)
    assert absent.returncode != 0
    assert "no HQH source PDFs" in absent.stderr
