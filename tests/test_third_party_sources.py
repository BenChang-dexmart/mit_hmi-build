import hashlib
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "packaging" / "third-party-sources"
LGPL_ARCHIVES = {"python-can": "python_can-{}.tar.gz", "libusb": "libusb-{}.tar.bz2"}


def _sums(path: Path) -> dict[str, str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return {name: digest for digest, name in (line.split(maxsplit=1) for line in lines if line.strip())}


def _pins() -> dict[str, str]:
    text = (ROOT / "requirements-windows.txt").read_text(encoding="utf-8")
    return dict(re.findall(r"^([A-Za-z0-9_.-]+)==([^\s\\]+)", text, re.MULTILINE))


def test_each_lgpl_pin_of_the_windows_exe_has_its_source_archive():
    pins = _pins()
    for package, pattern in LGPL_ARCHIVES.items():
        assert (SOURCES / pattern.format(pins[package])).is_file(), (
            f"{package}=={pins[package]} has no source archive"
        )


def test_the_manifest_lists_every_archive_with_its_hash():
    sums = _sums(SOURCES / "SHA256SUMS.txt")
    archives = sorted(p.name for p in SOURCES.iterdir() if p.name not in ("SHA256SUMS.txt", "README.txt"))
    assert sorted(sums) == archives
    for name, digest in sums.items():
        assert hashlib.sha256((SOURCES / name).read_bytes()).hexdigest() == digest, name


def test_the_readme_names_every_archive_and_its_hash():
    readme = (SOURCES / "README.txt").read_text(encoding="utf-8")
    for name, digest in _sums(SOURCES / "SHA256SUMS.txt").items():
        assert name in readme and digest in readme, name


def _assemble_tree(tmp_path: Path) -> Path:
    tree = tmp_path / "repo"
    for rel in ("scripts", "packaging", "src/dexmart/data/driverlist", "src/dexmart/data/eds"):
        shutil.copytree(ROOT / rel, tree / rel)
    shutil.copy(ROOT / "src/dexmart/__init__.py", tree / "src/dexmart/__init__.py")
    (tree / "docs/manual").mkdir(parents=True)
    (tree / "docs/manual/DexmartHMI-Manual.pdf").write_bytes(b"%PDF-1.4\n")
    for exe in ("win.exe", "linux.bin"):
        (tmp_path / exe).write_bytes(b"\0")
    return tree


def _assemble(tmp_path: Path, tree: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "bash",
            str(tree / "scripts/assemble_app.sh"),
            str(tmp_path / "win.exe"),
            str(tmp_path / "linux.bin"),
        ],
        capture_output=True,
        text=True,
    )


def test_the_release_folder_carries_the_sources_with_their_hashes(tmp_path):
    tree = _assemble_tree(tmp_path)
    result = _assemble(tmp_path, tree)
    assert result.returncode == 0, result.stderr
    app = tree / "app"
    for name, digest in _sums(SOURCES / "SHA256SUMS.txt").items():
        assert (app / "third-party-sources" / name).read_bytes() == (SOURCES / name).read_bytes()
        assert _sums(app / "SHA256SUMS.txt")[f"third-party-sources/{name}"] == digest
    assert (app / "third-party-sources/README.txt").is_file()
    assert "third-party-sources/" in (app / "README.txt").read_text(encoding="utf-8")


def test_a_changed_archive_stops_before_the_old_release_folder_is_touched(tmp_path):
    tree = _assemble_tree(tmp_path)
    (tree / "app").mkdir()
    (tree / "app" / "SHA256SUMS.txt").write_text("previous build\n", encoding="utf-8")
    archive = tree / "packaging/third-party-sources" / LGPL_ARCHIVES["libusb"].format(_pins()["libusb"])
    archive.write_bytes(archive.read_bytes() + b"\0")
    result = _assemble(tmp_path, tree)
    assert result.returncode != 0
    assert (tree / "app" / "SHA256SUMS.txt").read_text(encoding="utf-8") == "previous build\n"
