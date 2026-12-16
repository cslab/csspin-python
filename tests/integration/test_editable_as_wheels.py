# -*- mode: python; coding: utf-8 -*-
#
# Copyright (C) 2026 CONTACT Software GmbH
# All rights reserved.
# https://www.contact-software.com/

"""Integration test for 'python.editable_as_wheels'"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

SPINFILE = f"""\
plugin_packages:
    - {REPO_ROOT}
plugins:
    - csspin_python.python
python:
    version: '3.11.9'
    use: python
    requirements:
        - -e .
"""

SETUP_PY = """\
from setuptools import setup

setup(name="dummy-editable", version="1.0", py_modules=["dummy_editable"])
"""


@pytest.fixture(name="project")
def fixture_project(tmp_path):
    """A minimal setup.py-based project, that is no yet provisioned."""
    (tmp_path / "setup.py").write_text(SETUP_PY, encoding="utf-8")
    (tmp_path / "dummy_editable.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "spinfile.yaml").write_text(SPINFILE, encoding="utf-8")
    return tmp_path


def _spin(project, *args):
    """Run spin within the project, keeping all spin data inside of it."""
    return subprocess.check_output(
        [
            "spin",
            "-q",
            "-p",
            f"spin.data={project / '.data'}",
            "-C",
            str(project),
            *args,
        ],
        encoding="utf-8",
    ).strip()


def _direct_url(project):
    """The content of the 'direct_url.json' pip recorded for the project."""
    script = (
        "import importlib.metadata as m;"
        "print(m.distribution('dummy-editable').read_text('direct_url.json'))"
    )
    # Isolated mode, as the project directory in the cwd would otherwise be
    # found first and with it the 'egg-info' of the sources
    return json.loads(_spin(project, "run", "python", "-I", "-c", script))


@pytest.mark.integration()
@pytest.mark.skipif(not shutil.which("python"), reason="python not installed.")
def test_editable_replaced_by_wheel(project):
    """
    An editable install gets replaced by the previously built wheel, when
    switching 'python.editable_as_wheels' on.
    """
    _spin(project, "provision")
    assert _direct_url(project)["dir_info"]["editable"] is True

    _spin(project, "python:wheel")
    assert list((project / "dist").glob("dummy_editable-1.0-*.whl"))

    _spin(project, "-p", "python.editable_as_wheels=true", "provision")
    direct_url = _direct_url(project)
    assert direct_url["url"].endswith(".whl")
    assert "dir_info" not in direct_url or not direct_url["dir_info"].get("editable")


@pytest.mark.integration()
@pytest.mark.skipif(not shutil.which("python"), reason="python not installed.")
def test_missing_wheel_fails_provisioning(project):
    """Without a built wheel, provisioning fails instead of installing editable."""
    with pytest.raises(subprocess.CalledProcessError) as excinfo:
        subprocess.check_output(
            [
                "spin",
                "-p",
                f"spin.data={project / '.data'}",
                "-p",
                "python.editable_as_wheels=true",
                "-C",
                str(project),
                "provision",
            ],
            encoding="utf-8",
            stderr=subprocess.STDOUT,
        )
    assert "spin python:wheel" in excinfo.value.output
