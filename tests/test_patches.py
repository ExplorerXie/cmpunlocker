import os
import pathlib
import shutil
import subprocess
import tempfile
import urllib.request

import pytest

import repo

URL = "https://github.com/NVIDIA/open-gpu-kernel-modules/archive/refs/tags/%s.tar.gz"
CACHE = pathlib.Path(os.environ.get("CMPUNLOCKER_BUILD_DIR", repo.ROOT / "driver" / ".build"))
PATCHES = repo.ROOT / "driver" / "patches"
ORDER = repo.patch_order()
VERSIONS = repo.versions()
assert VERSIONS, "driver/VERSION lists no versions"


def tarball(version):
    path = CACHE / ("open-gpu-kernel-modules-%s.tar.gz" % version)
    if not path.is_file():
        CACHE.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".partial")
        with urllib.request.urlopen(URL % version, timeout=60) as resp, open(partial, "wb") as out:
            shutil.copyfileobj(resp, out)
        partial.replace(path)
    return path


def test_patch_order_covers_patch_dir():
    assert sorted(ORDER) == sorted(p.name for p in PATCHES.glob("*.patch"))


@pytest.mark.parametrize("version", VERSIONS)
def test_patches_apply(version):
    assert shutil.which("patch"), "GNU patch is not installed"
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["tar", "-xzf", str(tarball(version)), "-C", tmp], check=True)
        src = pathlib.Path(tmp, "open-gpu-kernel-modules-" + version)
        assert src.is_dir(), os.listdir(tmp)
        for name in ORDER:
            r = subprocess.run(["patch", "-p1", "-i", str(PATCHES / name)], cwd=src,
                               stdin=subprocess.DEVNULL, capture_output=True, text=True)
            assert r.returncode == 0, "%s on %s:\n%s%s" % (name, version, r.stdout, r.stderr)


@pytest.mark.parametrize("version", VERSIONS)
def test_per_version_patches_apply_after_base(version):
    """Per-version patches (patches/<VERSION>/*.patch) must apply on top of the stack.

    These are applied LAST by build.sh, after every patch in PATCH_ORDER, because
    earlier patches shift the files they touch (kernel_gsp.c moves by hundreds of
    lines). Testing them in isolation would not catch that ordering requirement.
    """
    per_version = sorted((PATCHES / version).glob("*.patch")) if (PATCHES / version).is_dir() else []
    if not per_version:
        pytest.skip("no per-version patches for %s" % version)
    assert shutil.which("patch"), "GNU patch is not installed"
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["tar", "-xzf", str(tarball(version)), "-C", tmp], check=True)
        src = pathlib.Path(tmp, "open-gpu-kernel-modules-" + version)
        assert src.is_dir(), os.listdir(tmp)
        for name in ORDER:
            r = subprocess.run(["patch", "-p1", "-i", str(PATCHES / name)], cwd=src,
                               stdin=subprocess.DEVNULL, capture_output=True, text=True)
            assert r.returncode == 0, "%s on %s:\n%s%s" % (name, version, r.stdout, r.stderr)
        for patch_path in per_version:
            r = subprocess.run(["patch", "-p1", "-i", str(patch_path)], cwd=src,
                               stdin=subprocess.DEVNULL, capture_output=True, text=True)
            assert r.returncode == 0, \
                "%s on %s (after full PATCH_ORDER):\n%s%s" % (
                    patch_path.name, version, r.stdout, r.stderr)
        # The VBIOS override is only useful if the loader it hooks actually landed.
        gsp = src / "src" / "nvidia" / "src" / "kernel" / "gpu" / "gsp" / "kernel_gsp.c"
        body = gsp.read_text(errors="surrogateescape")
        assert "kgspVbiosOverrideFindLegacy" in body, "override parser missing from kernel_gsp.c"
        assert "vbiosOverrideArgs" in body, "override args never passed to GSP"
