# -*- mode: python; coding: utf-8 -*-
#
# Copyright (C) 2020 CONTACT Software GmbH
# https://www.contact-software.com/
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# pylint: disable=too-few-public-methods,missing-class-docstring,too-many-lines

"""``python``
==========

This plugin provisions the requested version of the Python
programming languages.

On Linux and macOS, Python is installed by compiling from source
(implying, that Python's build requirements must be installed). On
Windows, pre-built binaries are downloaded using `nuget`.

If a user has `pyenv <https://github.com/pyenv/pyenv>`_ installed it
can be activated by setting ``python.user_pyenv`` in
:file:`global.yaml`.

To skip provisioning of Python and use an already installed version,
:py:data:`python.use` can be set to the name or the full path of an
interpreter:

.. code-block:: console

   spin -p python.use=/usr/local/bin/python ...

Note: `spin` will install or update certain packages of that
interpreter, thus write access is required.

Tasks
-----

.. click:: csspin_python:python
   :prog: spin python

.. click:: csspin_python:python:wheel
   :prog: spin python:wheel

.. click:: csspin_python:env
   :prog: spin env

Properties
----------

* :py:data:`python.version` -- must be set to choose the
  required Python version
* :py:data:`python.interpreter` -- path to the Python interpreter

Note: don't use these properties when using `virtualenv`, they will
point to the base installation.

"""

import abc
import configparser
import contextlib
import hashlib
import inspect
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from functools import cache
from subprocess import CalledProcessError, check_output
from textwrap import dedent, indent
from typing import Generator, Iterable, Optional, Type, Union
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import url2pathname

try:
    from typing import Self  # type: ignore[attr-defined]
except ImportError:
    from typing import TypeVar

    Self = TypeVar("Self")  # type: ignore[misc]

from click.exceptions import Abort
from csspin import (
    CONFIG,
    EXPORTS,
    Command,
    Memoizer,
    Path,
    Verbosity,
    argument,
    backtick,
    cd,
    config,
    die,
    download,
    echo,
    error,
    exists,
    get_requires,
    info,
    interpolate1,
    memoizer,
    mkdir,
    namespaces,
    normpath,
    readtext,
    rmtree,
    setenv,
    sh,
    task,
    warn,
    writetext,
)
from csspin.tree import ConfigTree

# csspin's plugin development guide, for warnings pointing to its sections
_PLUGIN_GUIDE_URL = "https://csspin.readthedocs.io/en/stable/howtoplugins.html"

_EDITABLE_REQUIREMENT = re.compile(
    r"^(?:--editable[ =]\s*|-e\s*)(?P<path>[^\s\[]+)(?P<extras>\[[^\]]*\])?$"
)
_URL_LIKE = re.compile(r"^[\w.+-]+://")
_WHEEL_REQUIREMENT = re.compile(r"^[^\s@\[]+(?:\[[^\]]*\])?@(?P<uri>file://\S+\.whl)$")

defaults = config(
    build_wheels=["{spin.project_root}"],
    pyenv=config(
        url="https://github.com/pyenv/pyenv.git",
        path="{spin.data}/pyenv",
        cache="{spin.data}/pyenv_cache",
        python_build="{python.pyenv.path}/plugins/python-build/bin/python-build",
    ),
    user_pyenv=False,
    nuget=config(
        url="https://dist.nuget.org/win-x86-commandline/latest/nuget.exe",
        exe="{spin.data}/nuget.exe",
        source="https://api.nuget.org/v3/index.json",
    ),
    version=None,
    use=None,
    inst_dir=(
        "{spin.data}/python/{python.version}"
        if sys.platform != "win32"
        else "{spin.data}/python/python.{python.version}/tools"
    ),
    interpreter=(
        "{python.inst_dir}/bin/python{platform.exe}"
        if sys.platform != "win32"
        else "{python.inst_dir}/python{platform.exe}"
    ),
    venv="{spin.spin_dir}/venv",
    memo="{python.venv}/spininfo.memo",
    bindir="{python.venv}/bin" if sys.platform != "win32" else "{python.venv}",
    scriptdir=(
        "{python.venv}/bin" if sys.platform != "win32" else "{python.venv}/Scripts"
    ),
    python="{python.scriptdir}/python{platform.exe}",
    provisioner=None,
    provisioner_memo="{spin.spin_dir}/python_provisioner.memo",
    aws_auth=config(
        enabled=False,
        memo="{spin.spin_dir}/aws_auth.memo",
        key_duration=3600 * 10,  # 10 hours
    ),
    index_url="https://pypi.org/simple",
    editable_as_wheels=False,
    skip_js_build=None,
    requires=config(python=["build", "wheel"]),
)


@task()
def python(args: Iterable[object]) -> None:
    """Run the Python interpreter used for this projects."""
    sh("python", *args)


@task("python:wheel", when="package")
def wheel(
    cfg: ConfigTree,
    paths: argument(type=str, nargs=-1, required=False),  # type: ignore[valid-type]
) -> None:
    """Build a wheel of the current project and any additional wheels."""
    setenv(PIP_INDEX_URL=cfg.python.index_url)
    if cfg.python.extra_index_urls:
        setenv(PIP_EXTRA_INDEX_URL=" ".join(cfg.python.extra_index_urls))
    search_paths = paths or cfg.python.build_wheels
    for build_path in {Path(path).absolute() for path in search_paths}:
        try:
            echo("Building PEP 517-like wheel")
            cmd = [
                "python",
                "-m",
                "build",
                "-w",
                build_path,
                "-o",
                "{spin.project_root}/dist",
            ]
            if cfg.verbosity <= Verbosity.NORMAL:
                cmd.append("--config-setting=quiet=true")
            sh(*cmd)
        except Abort:
            echo("Building does not seem to work, use legacy setup.py style")
            with cd(build_path):
                cmd = [
                    "python",
                    "setup.py",
                ]
                if cfg.verbosity <= Verbosity.NORMAL:
                    cmd.append("-q")
                cmd += [
                    "build",
                    "-b",
                    "{spin.project_root}/build",
                    "bdist_wheel",
                    "-d",
                    "{spin.project_root}/dist",
                ]
                sh(*cmd)


@task()
def env() -> None:
    """
    Generate command to activate the virtual environment

    NOTE: spin itself should not be run from within the activated virtual
          environment!

    .. deprecated::
       Activating the virtual environment by hand yields a different environment
       than ``spin run``, because spin runs no hooks on activation. Use ``spin
       run <command>`` instead. This task will be removed in a future release.
    """
    warn(
        "Activating the virtual environment by hand, including `spin env`, is"
        " deprecated and will be removed in a future release."
        " Use `spin run <command>` instead."
    )
    if sys.platform == "win32":
        # Don't care about cmd
        print(normpath("{python.scriptdir}", "activate.ps1"))
    else:
        print(f". {normpath('{python.scriptdir}', 'activate')}")


def pyenv_install(cfg: ConfigTree) -> None:
    """Install and setup the virtual environment using pyenv"""
    with namespaces(cfg.python):
        if cfg.python.user_pyenv:
            info("Using your existing pyenv installation ...")
            sh("pyenv", "install", "--skip-existing", {cfg.python.version})
            cfg.python.interpreter = backtick("pyenv which python --nosystem").strip()
        else:
            info("Installing Python {version} to {inst_dir}")
            # For Linux/macOS using the 'python-build' plugin from
            # pyenv is by far the most robust way to install a
            # version of Python.
            if not exists("{pyenv.path}"):
                sh("git", "clone", cfg.python.pyenv.url, cfg.python.pyenv.path)
            else:
                with cd(cfg.python.pyenv.path):
                    sh("git", "pull")
            # we should set
            setenv(PYTHON_BUILD_CACHE_PATH=mkdir(cfg.python.pyenv.cache))
            if cfg.python.pyenv.mirror:
                setenv(PYTHON_BUILD_MIRROR_URL=cfg.python.pyenv.mirror)
            setenv(PYTHON_CFLAGS="-DOPENSSL_NO_COMP")
            try:
                sh(
                    cfg.python.pyenv.python_build,
                    cfg.python.version,
                    cfg.python.inst_dir,
                )
            except Abort:
                error("Failed to build the Python interpreter - removing it")
                rmtree(cfg.python.inst_dir)
                raise


def nuget_install(cfg: ConfigTree) -> None:
    """Install the virtual environment using nuget"""
    if not exists(cfg.python.nuget.exe):
        download(cfg.python.nuget.url, cfg.python.nuget.exe)
    setenv(NUGET_HTTP_CACHE_PATH=cfg.spin.data / "nugetcache")
    sh(
        cfg.python.nuget.exe,
        "install",
        "-verbosity",
        "quiet",
        "-o",
        cfg.spin.data / "python",
        "python",
        "-version",
        cfg.python.version,
        "-source",
        cfg.python.nuget.source,
    )
    sh(cfg.python.interpreter, "-m", "ensurepip", "--upgrade")
    sh(
        cfg.python.interpreter,
        "-mpip",
        None if cfg.verbosity > Verbosity.NORMAL else "-q",
        "install",
        f"--index-url={cfg.python.index_url}",
        *[f"--extra-index-url={url}" for url in cfg.python.extra_index_urls],
        "-U",
        "pip",
        "wheel",
        "packaging",
    )


def _check_venv(  # pylint: disable=too-many-return-statements
    cfg: ConfigTree,
) -> bool:
    """
    Checks whether the venv is actually a venv compatible with our configuration
    and not just some dir.

    Uses absolute interpreter paths and runs *outside* the subprocess environment
    on purpose: it must work while inspecting an existing venv to decide whether a
    ``python.version`` change requires rebuilding it -- i.e. before the new
    interpreter is provisioned.
    """
    try:
        python_version = (
            check_output([cfg.python.python, "--version"])
            .decode()
            .strip()
            .replace("Python ", "")
        )
    except CalledProcessError:
        return False
    if not cfg.python.version and not cfg.python.use:
        return False
    if cfg.python.use:
        try:
            use_python_version = (
                check_output([cfg.python.use, "--version"])
                .decode()
                .strip()
                .replace("Python ", "")
            )
        except CalledProcessError:
            return False
        if use_python_version == python_version:
            return True
        else:
            warn(
                "The cfg.python.use version does not match the cfg.python.python "
                "version set in the venv. If you want to update the python version "
                "used in the venv, you have to manually remove it."
            )
            return True
    if python_version.startswith(cfg.python.version):
        return True
    return False


def provision(cfg: ConfigTree) -> None:
    """Provision the python plugin"""

    info("Checking venv '{python.venv}'")

    fresh_venv = False

    if exists("{python.venv}"):
        if not _check_venv(cfg):
            _cleanup_memoed_provisioners(cfg)
            rmtree(cfg.python.provisioner_memo)
            rmtree(cfg.python.aws_auth.memo)
            rmtree(cfg.python.venv)
            fresh_venv = True
    else:
        fresh_venv = True

    with memoizer(cfg.python.provisioner_memo) as memo:
        if cfg.python.provisioner is None:
            cfg.python.provisioner = SimpleProvisioner(cfg)
        if not memo.check(cfg.python.provisioner):
            memo.add(cfg.python.provisioner)
    if not shutil.which(cfg.python.interpreter):
        cfg.python.provisioner.provision_python(cfg)

    venv_provision(cfg, fresh_venv)

    cfg.python.site_packages = get_site_packages(interpreter=cfg.python.python)


def configure(cfg: ConfigTree) -> None:
    """Configure the python plugin"""
    if not cfg.python.version and not cfg.python.use:
        die(
            "Please choose a version in spinfile.yaml by setting python.version"
            " or pass a local interpreter via python.use."
        )

    if cfg.python.use:
        if cfg.python.version:
            warn("python.version will be ignored, using '{python.use}' instead.")
        cfg.python.interpreter = cfg.python.use

    elif cfg.python.user_pyenv:
        setenv(PYENV_VERSION="{python.version}")
        try:
            cfg.python.interpreter = backtick(
                "pyenv which python --nosystem",
                check=False,
                silent=not cfg.verbosity > Verbosity.NORMAL,
            ).strip()
        except Exception:  # pylint: disable=broad-exception-caught # nosec
            warn(
                "The desired interpreter is not available within the"
                " user's pyenv installation."
            )

    if exists(cfg.python.python):
        cfg.python.site_packages = get_site_packages(interpreter=cfg.python.python)
        # Built JS should still be available in this case
        # Skip only if users hasn't explicitly set it to False
        if cfg.python.skip_js_build is None:
            cfg.python.skip_js_build = True

    if cfg.python.aws_auth.enabled:
        _check_aws_token_validity(cfg)


def init(cfg: ConfigTree) -> None:
    """Initialize the python plugin and activate the virtual environment.

    Runs before spin executes tasks, and during 'spin provision' as soon as the
    virtual environment has been created (see venv_provision).
    """
    if not cfg.python.use:
        logging.debug("Checking for %s", cfg.python.interpreter)
        if not exists(cfg.python.interpreter):
            die(
                f"Python {cfg.python.version} has not been provisioned for this"
                " project. You might want to run spin with the 'provision'"
                " task."
            )
    activate(cfg)


def activate(cfg: ConfigTree) -> None:
    """Activate the virtual environment for the processes spin starts, like its
    'activate' script does in a shell.

    This only sets environment variables. It must never change spin's own
    sys.path or sys.prefix (e.g. by executing 'activate_this.py'): plugin code
    must not import from the project's virtual environment, which may use
    another Python version (see "Outer and inner interpreter" in csspin's plugin
    development guide).
    """
    venv = str(cfg.python.venv)
    if os.environ.get("VIRTUAL_ENV") == venv:
        return
    if not exists(cfg.python.scriptdir):
        die(
            f"{cfg.python.venv} does not exist. You may want to provision"
            " it using 'spin provision'"
        )
    if sys.platform == "win32":
        echo(f"{cfg.python.scriptdir}\\activate.ps1")
    else:
        echo(f". {cfg.python.scriptdir}/activate")
    os.environ["PATH"] = os.pathsep.join(
        (str(cfg.python.scriptdir), os.environ.get("PATH", ""))
    )
    os.environ["VIRTUAL_ENV"] = venv
    os.environ.pop("PYTHONHOME", None)


def venv_init(cfg: ConfigTree) -> None:
    """Activate the virtual environment"""
    activate_this = cfg.python.scriptdir / "activate_this.py"
    if not exists(activate_this):
        die(
            f"{cfg.python.venv} does not exist. You may want to provision"
            " it using 'spin provision'"
        )
    if sys.platform == "win32":
        echo(f"{cfg.python.scriptdir}\\activate.ps1")
    else:
        echo(f". {cfg.python.scriptdir}/activate")
    with open(activate_this, encoding="utf-8") as file:
        exec(  # pylint: disable=exec-used # nosec
            file.read(), {"__file__": activate_this}
        )


def _caller_location() -> str:
    """Return 'file:line' of the innermost caller outside this module and
    contextlib, i.e. the plugin code using one of our functions."""
    skip = {os.path.normcase(__file__), os.path.normcase(contextlib.__file__)}
    frame = inspect.currentframe()
    try:
        while frame is not None:
            filename = frame.f_code.co_filename
            if os.path.normcase(filename) not in skip:
                return f"{filename}:{frame.f_lineno}"
            frame = frame.f_back
        return "<unknown>"
    finally:
        del frame


@contextmanager
def python_env(cfg: ConfigTree) -> Generator:
    """
    Context manager activating the virtual environment *in spin's process*,
    including its sys.path, and deactivating it once done.

    .. deprecated::
       Plugin code must not import from the project's virtual environment,
       which may use another Python version than spin (see "Outer and inner
       interpreter" in csspin's plugin development guide). The virtual
       environment is activated for the processes spin starts by
       :py:func:`activate` already. Make modules a plugin imports dependencies
       of its plugin package, or run the tools from the virtual environment as
       subprocesses. This function will be removed in a future release.

    Saving and restoring ``os.environ``, ``sys.path`` and the ``sys`` prefix
    attributes makes nesting safe.
    """
    warn(
        f"{_caller_location()} uses csspin_python.python.python_env(), which is"
        " deprecated and will be removed: plugin code must not import from the"
        " project's virtual environment."
        f" See {_PLUGIN_GUIDE_URL}#outer-and-inner-interpreter."
    )
    if not exists(cfg.python.scriptdir / "activate_this.py"):
        # The virtual environment has not been provisioned (yet); run the command
        # in spin's in-process environment instead of activating.
        yield
    else:

        def interpolate_environ_value(value: str) -> str:
            if not value:
                return ""
            value = str(value)
            keys = re.findall(r"{(?P<key>\w+?)}", value)
            for key in keys:
                if key in os.environ:
                    value = value.replace(f"{{{key}}}", os.environ[key])
            return value

        missing = object()
        old_env = os.environ.copy()
        old_sys_path = sys.path.copy()
        old_sys_prefix = sys.prefix
        old_real_prefix = getattr(sys, "real_prefix", missing)
        try:
            for name, value in EXPORTS:
                os.environ[name] = interpolate_environ_value(value)

            venv_init(cfg)
            yield
        finally:
            echo(f"deactivate {cfg.python.venv}")
            os.environ.clear()
            os.environ.update(old_env)
            sys.path = old_sys_path
            sys.prefix = old_sys_prefix
            # activate_this.py sets sys.real_prefix on activation; restore it (or
            # remove it) so the attribute does not leak past this context.
            if old_real_prefix is missing:
                if hasattr(sys, "real_prefix"):
                    delattr(sys, "real_prefix")
            else:
                setattr(sys, "real_prefix", old_real_prefix)


# Printed to stderr by the patched activation scripts. Contains no single
# quote, so each script can wrap it in single quotes.
_ACTIVATION_WARNING = (
    "Activating the virtual environment by hand is deprecated and will be"
    " removed in a future release. Use `spin run <command>` to run commands in"
    " the full spin environment."
)


class ActivateScriptPatcher(abc.ABC):
    """Base class of the activation script patchers.

    Deprecated: spin does not apply the patched variables itself. The patched
    scripts print a deprecation warning when a user activates them.
    """

    activatescript: Union[str, Path]
    setpattern: str
    resetpattern: str
    old_env_pattern: str
    patchmarker: str
    replacements: list[tuple[str, str]]
    script: str
    # Script code that prints ``_ACTIVATION_WARNING``.
    warning: str = ""

    @staticmethod
    @abc.abstractmethod
    def interpolate_environ_value(value: str) -> str:
        """
        Translate value so the script can handle uninterpolated "{ENVVAR}" literals in value

        Example:
        # Assume the following subset of os.environ
        os.environ = {
            "PATH": "/bin:/usr/bin",
            "COMPILER_PATHS": "/compiler/A/bin:/compiler/B/bin",
        }

        # Now, setenv has been called with
        # setenv(PATH="{python.scriptdir}:{COMPILER_PATHS}:{PATH}") thus the
        # value of ``PATH`` in ``EXPORTS`` equals "/venv/bin:{COMPILER_PATHS}:{PATH}" as
        # ``COMPILER_PATHS`` and ``PATH`` haven't been interpolated yet.
        interpolate_environ_value(value) => /venv/bin:/compiler/A/bin:/compiler/B/bin:/bin:/usr/bin
        """
        return value


def patch_activate(schema: Type[ActivateScriptPatcher]) -> None:
    """Patch the activate script

    Deprecated: see :class:`ActivateScriptPatcher`.
    """
    if exists(schema.activatescript):
        setters = []
        resetters = set()
        old_value_setters = set()
        # list.copy() reads EXPORTS without triggering a warning, should EXPORTS
        # warn on reads. Provision must stay silent about this.
        for name, value in list.copy(EXPORTS):
            value = schema.interpolate_environ_value(value)
            setters.append(schema.setpattern.format(name=name, value=value))
            resetters.add(schema.resetpattern.format(name=name))
            old_value_setters.add(schema.old_env_pattern.format(name=name))
        resetters_string = "\n".join(resetters)
        setters_string = "\n".join(setters)
        old_value_setters_string = "\n".join(old_value_setters)
        original = readtext(schema.activatescript)
        if schema.patchmarker not in original:
            shutil.copyfile(
                interpolate1(f"{schema.activatescript}"),
                interpolate1(f"{schema.activatescript}.bak"),
            )
        info(f"Patching {schema.activatescript}")
        # Removing the byte order marker (BOM) ensures the absence of those in
        # the final scripts. BOMs in executables are not fully supported in
        # Powershell.
        original = (
            readtext(f"{schema.activatescript}.bak").encode("utf-8").decode("utf-8-sig")
        )
        for repl in schema.replacements:
            original = original.replace(repl[0], repl[1])
        newscript = schema.script.format(
            patchmarker=schema.patchmarker,
            original=original,
            resetters=resetters_string,
            old_value_setters=old_value_setters_string,
            setters=setters_string,
            warning=schema.warning,
        )
        writetext(f"{schema.activatescript}", newscript)


class BashActivate(ActivateScriptPatcher):
    """Deprecated: see :class:`ActivateScriptPatcher`."""

    patchmarker = "\n## Patched by csspin_python.python\n"
    activatescript = Path("{python.scriptdir}") / "activate"
    warning = f"echo '{_ACTIVATION_WARNING}' >&2"
    replacements = [
        ("deactivate", "origdeactivate"),
    ]
    old_env_pattern = dedent("""
        if [ -z ${{{name}+x}} ]; then
            export _OLD_SPIN_UNSET{name}=""
        else
            export _OLD_SPIN_VALUE{name}="${name}"
        fi
        """)
    setpattern = dedent("""
        {name}="{value}"
        export {name}
        """)
    resetpattern = indent(
        dedent("""
            if ! [ -z "${{_OLD_SPIN_VALUE{name}+_}}" ] ; then
                {name}="$_OLD_SPIN_VALUE{name}"
                export {name}
                unset _OLD_SPIN_VALUE{name}
            fi
            if ! [ -z "${{_OLD_SPIN_UNSET{name}+_}}" ] ; then
                unset {name}
                unset _OLD_SPIN_UNSET{name}
            fi
            """),
        prefix="    ",
    )
    script = dedent("""
        {patchmarker}
        {original}
        deactivate () {{
            {resetters}
            if [ ! "${{1-}}" = "nondestructive" ] ; then
                # Self destruct!
                unset -f deactivate
                origdeactivate
            fi
        }}

        deactivate nondestructive
        {old_value_setters}
        {setters}
        {warning}

        # The hash command must be called to get it to forget past
        # commands. Without forgetting past commands the $PATH changes
        # we made may not be respected
        hash -r 2>/dev/null
        """)

    @staticmethod
    def interpolate_environ_value(value: str) -> str:
        if not value:
            return ""
        keys = re.findall(r"{(?P<key>\w+?)}", value)
        for key in keys:
            if key in os.environ:
                value = value.replace(f"{{{key}}}", f"${key}")
        return value


class PowershellActivate(ActivateScriptPatcher):
    """Deprecated: see :class:`ActivateScriptPatcher`."""

    patchmarker = "\n## Patched by csspin_python.python\n"
    activatescript = Path("{python.scriptdir}") / "activate.ps1"
    # Single quotes keep the backticks literal. Write-Warning is not used: it
    # can end up in the stdout of a captured pwsh process.
    warning = f"[Console]::Error.WriteLine('{_ACTIVATION_WARNING}')"
    replacements = [
        ("deactivate", "origdeactivate"),
    ]
    old_env_pattern = (
        "New-Variable -Scope global -Name _OLD_SPIN_{name} -Value $env:{name}"
    )
    setpattern = dedent("""
        $env:{name} = "{value}"
        """)
    resetpattern = indent(
        dedent("""
                if (Test-Path variable:_OLD_SPIN_{name}) {{
                    $env:{name} = $variable:_OLD_SPIN_{name}
                    Remove-Variable "_OLD_SPIN_{name}" -Scope global
                }}
            """),
        prefix="    ",
    )
    script = dedent("""
        {patchmarker}
        {original}
        function global:deactivate([switch] $NonDestructive) {{
            {resetters}
            if (!$NonDestructive) {{
                Remove-Item function:deactivate
                origdeactivate
            }}
        }}

        deactivate -nondestructive
        {old_value_setters}
        {setters}
        {warning}
        """)

    @staticmethod
    def interpolate_environ_value(value: str) -> str:
        if not value:
            return ""
        keys = re.findall(r"{(?P<key>\w+?)}", value)
        for key in keys:
            if key in os.environ:
                value = value.replace(f"{{{key}}}", f"$env:{key}")
        return value


class BatchActivate(ActivateScriptPatcher):
    """Deprecated: see :class:`ActivateScriptPatcher`."""

    patchmarker = "\nREM Patched by csspin_python.python\n"
    activatescript = Path("{python.scriptdir}") / "activate.bat"
    # cmd treats unescaped angle brackets as redirections.
    warning = ">&2 echo " + _ACTIVATION_WARNING.replace("<", "^<").replace(">", "^>")
    replacements = []
    old_env_pattern = dedent("""
        if defined _OLD_SPIN_VALUE_{name} goto ENDIFSPIN{name}1
        if defined _OLD_SPIN_UNSET_{name} goto ENDIFSPIN{name}2
        if defined {name} goto ENDIFSPIN{name}3
        goto ENDIFSPIN{name}4
        :ENDIFSPIN{name}1
            set "{name}=%_OLD_SPIN_VALUE_{name}%"
            set "_OLD_SPIN_VALUE_{name}=%{name}%"
            goto ENDIFSPIN{name}5
        :ENDIFSPIN{name}2
            set "{name}="
            set "_OLD_SPIN_UNSET_{name}= "
            goto ENDIFSPIN{name}5
        :ENDIFSPIN{name}3
            set "_OLD_SPIN_VALUE_{name}=%{name}%"
            goto ENDIFSPIN{name}5
        :ENDIFSPIN{name}4
            set "_OLD_SPIN_UNSET_{name}= "
            goto ENDIFSPIN{name}5
        :ENDIFSPIN{name}5
        """)
    setpattern = 'set "{name}={value}"'
    resetpattern = ""
    script = dedent("""
        @echo off
        {patchmarker}
        {original}
        {old_value_setters}
        {setters}
        {warning}
        """)

    @staticmethod
    def interpolate_environ_value(value: str) -> str:
        if not value:
            return ""
        keys = re.findall(r"{(?P<key>\w+?)}", value)
        for key in keys:
            if key in os.environ:
                value = value.replace(f"{{{key}}}", f"%{key}%")
        return value


class BatchDeactivate(ActivateScriptPatcher):
    """Deprecated: see :class:`ActivateScriptPatcher`."""

    patchmarker = "\nREM Patched by csspin_python.python\n"
    activatescript = Path("{python.scriptdir}") / "deactivate.bat"
    replacements = []
    old_env_pattern = ""
    setpattern = ""
    resetpattern = dedent("""
        if defined _OLD_SPIN_VALUE_{name} goto ENDIFVSPIN{name}1
        if defined _OLD_SPIN_UNSET_{name} goto ENDIFVSPIN{name}2
        :ENDIFVSPIN{name}1
            set "{name}=%_OLD_SPIN_VALUE_{name}%"
            set _OLD_SPIN_VALUE_{name}=
            goto ENDIFVSPIN{name}0
        :ENDIFVSPIN{name}2
            set {name}=
            set _OLD_SPIN_UNSET_{name}=
            goto ENDIFVSPIN{name}0
        :ENDIFVSPIN{name}0
        """)
    script = dedent("""
        @echo off
        {patchmarker}
        {original}
        {resetters}
        """)


class PythonActivate(ActivateScriptPatcher):
    """Deprecated: see :class:`ActivateScriptPatcher`."""

    patchmarker = "# Patched by csspin_python.python\n"
    activatescript = Path("{python.scriptdir}") / "activate_this.py"
    # The original script imports ``sys``.
    warning = f"print({_ACTIVATION_WARNING!r}, file=sys.stderr)"
    replacements = []
    old_env_pattern = ""
    setpattern = 'os.environ["{name}"] = fr"{value}"'
    resetpattern = ""
    script = dedent("""
        {patchmarker}
        {original}
        {setters}
        {warning}
        """)

    @staticmethod
    def interpolate_environ_value(value: str) -> str:
        if not value:
            return ""
        keys = re.findall(r"{(?P<key>\w+?)}", value)
        for key in keys:
            if key in os.environ:
                value = value.replace(f"{{{key}}}", f"{{os.environ['{key}']}}")
        return value


@cache
def get_project_metadata(  # type: ignore[return] # pylint: disable=inconsistent-return-statements # noqa: E501
    project_path: str, index_url: str, extra_index_urls: tuple[str, ...] = ()
) -> dict:
    """
    Retrieve project metadata of ``project_path`` via ``python -m build
    --metadata``.

    Cached since ``build --metadata`` is noisy and the output is identical for
    every caller within the same process.
    """
    setenv(PIP_INDEX_URL=index_url)
    if extra_index_urls:
        setenv(PIP_EXTRA_INDEX_URL=" ".join(extra_index_urls))
    kwargs = {}
    if CONFIG.verbosity < Verbosity.INFO:
        kwargs["stderr"] = subprocess.DEVNULL
    raw_metadata = backtick(
        "python", "-m", "build", "--metadata", project_path, **kwargs
    )
    if extra_index_urls:
        setenv(PIP_EXTRA_INDEX_URL=None)
    setenv(PIP_INDEX_URL=None)

    if raw_metadata:
        return json.loads(raw_metadata)  # type: ignore[no-any-return]

    die(f"Could not retrieve project metadata of '{project_path}'.")


def get_site_packages(interpreter: Path) -> Path:
    """Return the path to the virtual environments site-packages."""
    return Path(
        check_output(
            [
                interpolate1(interpreter),
                "-c",
                'import sysconfig; print(sysconfig.get_path("purelib"))',
            ],
        )
        .decode()
        .strip(),
    )


def finalize_provision(cfg: ConfigTree) -> None:
    """Patching the activate scripts and preparing the site-packages"""
    cfg.python.provisioner.install(cfg)

    for schema in (
        BashActivate,
        BatchActivate,
        BatchDeactivate,
        PowershellActivate,
        PythonActivate,
    ):
        patch_activate(schema)

    setenv_path = str(cfg.python.site_packages / "_set_env.pth")
    info(f"Create {setenv_path}")
    pthline = interpolate1(
        "import os; "
        "bindir=r'{python.bindir}'; "
        "os.environ['PATH'] = "
        "os.environ['PATH'] if bindir in os.environ['PATH'] "
        "else os.pathsep.join((bindir, os.environ['PATH']))\n"
    )
    writetext(setenv_path, pthline)


class ProvisionerProtocol:
    """An implementation of this protocol is used to provision
    requirements to a virtual environment.

    Separate plugins, can implement this interface and overwrite
    cfg.python.provisioner.

    .. note::
    The provisioner will be memoized, so make sure it works with ``pickle.dumps``.
    """

    _requirements: set[str] = set()

    def provision_python(self: Self, cfg: ConfigTree) -> None:
        """Provision the project's python interpreter"""
        if sys.platform == "win32":
            nuget_install(cfg)
        else:
            # Everything else (Linux and macOS) uses pyenv
            pyenv_install(cfg)

    # noinspection PyMethodMayBeStatic
    def provision_venv(self: Self, cfg: ConfigTree) -> None:
        """Provision the virtual environment of the project"""
        cmd = [
            sys.executable,
            "-mvirtualenv",
            None if cfg.verbosity > Verbosity.NORMAL else "-q",
        ]
        virtualenv = Command(*cmd)
        # do not download seeds, since we update pip later anyway
        # add the plugin packages to the PYTHONPATH so that virtualenv will be
        # found; csspin versions without spin.plugin_site_packages install
        # them into the plugins directory itself
        plugin_site_packages = cfg.spin.get("plugin_site_packages") or (
            cfg.spin.spin_dir / "plugins"
        )
        virtualenv(
            "-p",
            cfg.python.interpreter,
            cfg.python.venv,
            env={"PYTHONPATH": plugin_site_packages},
        )

    def prerequisites(self: Self, cfg: ConfigTree) -> None:
        """Provide requirements for the provisioning strategy."""

    def add(
        self: Self, cfg: ConfigTree, req: str  # pylint: disable=unused-argument
    ) -> None:
        """
        Add a single requirement `req`, that will be installed into the
        environment.
        """
        self._requirements.add(req)

    def install(self: Self, cfg: ConfigTree) -> None:
        """Install the requirements"""

    def cleanup(self: Self, cfg: ConfigTree) -> None:
        """Cleanup the provisioned environment"""
        rmtree(cfg.python.venv)


class SimpleProvisioner(ProvisionerProtocol):
    """
    The simplest Python provisioner, using pip.

    This provisioner will never uninstall requirements that are no longer
    required.
    """

    def __init__(self: Self, cfg: ConfigTree) -> None:
        self._m = Memoizer(interpolate1("{python.memo}"))
        self._install_command = Command(
            "pip",
            None if cfg.verbosity > Verbosity.NORMAL else "-q",
            "--disable-pip-version-check",
            "install",
            *[f"--constraint={constraint}" for constraint in cfg.python.constraints],
        )

    def prerequisites(self: Self, cfg: ConfigTree) -> None:
        # We'll need pip
        sh(
            "python",
            "-mpip",
            None if cfg.verbosity > Verbosity.NORMAL else "-q",
            "--disable-pip-version-check",
            "install",
            "--index-url",
            cfg.python.index_url,
            "-U",
            "pip",
        )

    def install(self: Self, cfg: ConfigTree) -> None:
        @contextmanager
        def skip_js_build(cfg: ConfigTree) -> Generator[None, None, None]:
            if cfg.python.skip_js_build:
                try:
                    setenv(SETUPTOOLS_CE_BUILD_JS_SKIP=1)
                    yield
                    setenv(SETUPTOOLS_CE_BUILD_JS_SKIP=None)
                finally:
                    # Make sure the variable will not be written into the
                    # activation scripts
                    global EXPORTS  # pylint: disable=global-statement
                    EXPORTS = [
                        (k, v) for k, v in EXPORTS if k != "SETUPTOOLS_CE_BUILD_JS_SKIP"
                    ]
            else:
                yield

        with skip_js_build(cfg):
            if self._m.items():
                self._install_command("--upgrade", *self._split(self._requirements))
            else:
                self._install_command(*self._split(self._requirements))
        self._m.clear()
        for req in self._requirements:
            self._m.add(_req_for_memo(req, cfg.spin.project_root))

    @staticmethod
    def _split(requirements: Iterable[str]) -> list[str]:
        """Used to pass whitespace-less args to :func:`csspin.sh()`."""
        requirement_list = []
        for requirement in requirements:
            requirement_list.extend(requirement.split())
        return requirement_list


def _file_hash(filename: Union[Path, str]) -> str:
    """
    Calculate a sha256 hash of a file's content and return its hexdigest.
    """
    with open(filename, mode="br") as fd:
        return hashlib.sha256(fd.read()).hexdigest()  # nosec: hashlib


def _split_requirement_option(req: str, project_root: Path) -> Union[Path, None]:
    """
    Takes an element of ``python.requirements`` and checks if it
    is an argument for pip that contains a filename. If so,
    the filename will be returned, ``None`` otherwise.

    The following options are respected:
        - ``-r``/``--requirement``
        - ``-c``/``--constraint``

    If a file for an option cannot be found, the plugin will
    :func:`csspin.die()`.
    """
    if (
        req.startswith(option := "-r")
        or req.startswith(option := "--requirement")
        or req.startswith(option := "-c")
        or req.startswith(option := "--constraint")
    ):
        # The pattern has to enforce the " "/"=" for the long-options
        match_many = "+" if option.startswith("--") else "*"
        pattern = rf"{option}[ =]{match_many}(?P<filename>.*)"
        match = re.match(pattern, req)
        if not match:
            die(f"{req} could not be validated.")
        else:
            file = project_root / match.group("filename")
            if not file.exists():
                die(f"{file} does not exist.")
            return file
    return None


def _req_for_memo(
    req: str, project_root: Union[Path, str]
) -> str:  # pylint: disable=inconsistent-return-statements
    """
    Return a memoizable representation of a python requirement. In case a
    requirement is on of the following options, the function returns requirement
    with a hash of the files' content appended. Otherwise the requirement itself
    will be returned.
    """
    if file := _split_requirement_option(req, project_root):
        return f"{req}{_file_hash(file)}"
    elif wheel_file := _wheel_file_of_requirement(req):
        return f"{req}{_file_hash(wheel_file)}"
    else:
        return req


def _wheel_file_of_requirement(req: str) -> Optional[Path]:
    """
    Return the wheel file a requirement generated by
    :func:`_replace_editable_with_wheel` points to, ``None`` for any other
    requirement.

    The memo has to know about the file's content, since a rebuilt wheel keeps
    its filename but must still trigger an upgrade.
    """
    if wheel_req := _WHEEL_REQUIREMENT.match(req):
        return Path(url2pathname(urlsplit(wheel_req.group("uri")).path))
    return None


def _local_path_of_editable(target: str) -> Optional[str]:
    """
    Return the local path an editable's target points to, ``None`` if it is
    not local (e.g. VCS URLs or ``file://`` URLs with a remote host).
    """
    if not _URL_LIKE.match(target):
        # pip drops fragments like '#egg=name' for local paths, so do we
        return target.split("#")[0]
    url = urlsplit(target)
    if url.scheme == "file" and url.netloc in ("", "localhost"):
        return url2pathname(url.path)
    return None


def _replace_editable_with_wheel(req: str, cfg: ConfigTree) -> str:
    """
    Replaces an editable requirement of a python package with a requirement
    for a built wheel for the same package in `spin.project_root/dist`.

    Any other requirement, including editables that are not local (e.g. VCS
    URLs), is returned unchanged.
    """
    editable = _EDITABLE_REQUIREMENT.match(req.strip())
    if not editable:
        return req
    local_path = _local_path_of_editable(editable.group("path"))
    if local_path is None:
        return req
    project_root = cfg.spin.project_root
    project_dir = (project_root / local_path).realpath()
    # pip builds the metadata in its own throw-away environment, so neither
    # the build backend nor 'build' has to be installed into the venv
    project_report = json.loads(
        backtick(
            "python",
            "-m",
            "pip",
            "install",
            "--dry-run",
            "--ignore-installed",
            "--no-deps",
            "--quiet",
            "--report",
            "-",
            project_dir,
        )
    )
    name = project_report["install"][0]["metadata"]["name"]
    # The metadata's version is not used, as the wheel might have been built
    # from a checkout with a different (e.g. SCM derived) one. Letting pip pick
    # the wheel from 'dist' leaves the tag matching to it.
    # 'check=False', since pip's own error does not tell what to do about it
    raw_report = backtick(
        "python",
        "-m",
        "pip",
        "install",
        "--dry-run",
        "--ignore-installed",
        "--no-deps",
        "--no-index",
        "--quiet",
        "--report",
        "-",
        "--find-links",
        project_root / "dist",
        name,
        check=False,
    )
    if not raw_report:
        die(
            f"'python.editable_as_wheels' is enabled, but there is no wheel of "
            f"'{name}' in '{project_root / 'dist'}' that fits to the Python "
            f"{cfg.python.version} of the virtual environment (see pip's "
            "output above). Build it with 'spin python:wheel' using the same "
            "interpreter and platform before provisioning, or disable "
            "'python.editable_as_wheels'."
        )
    wheel_url = json.loads(raw_report)["install"][0]["download_info"]["url"]
    extras = editable.group("extras") or ""
    # The wheel is referenced by file, since searching 'dist' via
    # '--find-links' at install time would need '--no-index' to be reliable,
    # which would prevent resolving the wheel's dependencies. No blanks around
    # '@', since the provisioner splits requirements at whitespace.
    return f"{name}{extras}@{wheel_url}"


def venv_provision(  # pylint: disable=too-many-branches,missing-function-docstring
    cfg: ConfigTree, fresh_venv: bool = False
) -> None:

    if fresh_venv:
        info("Provisioning venv '{python.venv}'")
        cfg.python.provisioner.provision_venv(cfg)

    init(cfg)

    _configure_pipconf(cfg)

    # Establish the prerequisites
    if fresh_venv:
        cfg.python.provisioner.prerequisites(cfg)

    # Plugins can define a 'venv_hook' function, to give them a
    # chance to do something with the virtual environment just
    # being provisioned (e.g. preparing the venv by adding .pth
    # files or by adding packages with other installers like
    # easy_install).
    for plugin in cfg.spin.topo_plugins:
        plugin_module = cfg.loaded[plugin]
        hook = getattr(plugin_module, "venv_hook", None)
        if hook is not None:
            logging.debug(f"{plugin_module.__name__}.venv_hook()")
            hook(cfg)

    # Add packages required by the project ('requirements')
    for req in cfg.python.get("requirements", []):
        req = interpolate1(req)
        if cfg.python.editable_as_wheels:
            req = _replace_editable_with_wheel(req, cfg)
        cfg.python.provisioner.add(cfg, req)

    # Install packages required by plugins used
    # ('<plugin>.requires.python')
    for plugin in cfg.spin.topo_plugins:
        plugin_module = cfg.loaded[plugin]
        for req in get_requires(plugin_module.defaults, "python"):
            cfg.python.provisioner.add(cfg, interpolate1(req))


def cleanup(cfg: ConfigTree) -> None:
    """Remove directories and files generated by the python plugin."""
    _cleanup_memoed_provisioners(cfg)
    rmtree(cfg.python.provisioner_memo)
    rmtree(cfg.python.aws_auth.memo)
    for path in cfg.python.build_wheels:
        current_path = Path(interpolate1(path))
        rmtree(current_path / "build")
        rmtree(current_path / "dist")
        for filename in os.listdir(current_path):
            if filename.endswith(".egg-info") or filename.endswith(".dist-info"):
                rmtree(current_path / filename)


def _cleanup_memoed_provisioners(cfg: ConfigTree) -> None:
    with memoizer(cfg.python.provisioner_memo) as memo:
        for provisioner in memo.items():
            try:
                provisioner.cleanup(cfg)
            except Exception as err:  # pylint: disable=broad-exception-caught
                warn(
                    "Cleaning up the python environment of provisioner class "
                    f"'{provisioner.__class__.__name__}' failed: {err}"
                )
        memo.clear()


def _get_pipconf(cfg: ConfigTree) -> Path:
    """Retrieve the pipconf configuration file path."""
    if sys.platform == "win32":
        pipconf = interpolate1(Path(cfg.python.venv)) / "pip.ini"
    else:
        pipconf = interpolate1(Path(cfg.python.venv)) / "pip.conf"

    return pipconf


def _configure_pipconf(cfg: ConfigTree, update: bool = False) -> None:
    """Configure the pip configuration file"""
    config_parser = configparser.ConfigParser()
    config_parser.read_string(cfg.python.pipconf)
    if not config_parser.has_section("global"):
        config_parser.add_section("global")
    if update or not (
        "index_url" in config_parser["global"] or "index-url" in config_parser["global"]
    ):
        config_parser["global"]["index_url"] = interpolate1(cfg.python.index_url)

    # Extra index urls are only configured via 'python.extra_index_urls', not
    # 'python.pipconf', so drop whatever the pipconf template declares rather
    # than merging it in.
    for key in ("extra_index_url", "extra-index-url"):
        config_parser["global"].pop(key, None)

    if cfg.python.extra_index_urls:
        config_parser["global"]["extra_index_url"] = "\n".join(
            interpolate1(url) for url in cfg.python.extra_index_urls
        )
    with open(_get_pipconf(cfg), mode="w", encoding="utf-8") as fd:
        config_parser.write(fd)


def _obfuscate_index_url(index_url: str) -> None:
    """Add the credentials of an index URL to the secrets."""

    from csspin import secrets

    if password := urlsplit(index_url).password:
        secrets.add(password)


def _merge_extra_index_urls(existing: Iterable[str], new: list[str]) -> list[str]:
    """
    Merge `new` extra index URLs into `existing`, preserving order and dropping
    duplicates. Used so that a user-configured ``python.extra_index_urls``
    survives aws_auth resolving its own CodeArtifact-backed extra indexes.
    """
    merged = list(existing)
    for url in new:
        if url not in merged:
            merged.append(url)
    return merged


def _resolve_extra_index_urls(cfg: ConfigTree, index_base_url: str) -> list[str]:
    """
    Resolve ``python.aws_auth.extra_indexes`` into full, authenticated
    CodeArtifact index URLs, obfuscating each token along the way.
    """

    extra_index_urls = []
    for extra_index in cfg.python.aws_auth.extra_indexes:
        extra_index_url = urljoin(index_base_url + "/", interpolate1(extra_index))
        # Kinda redundant since index_url carries the same secret and is already
        # obfuscated. So this noop here just exists to make the obfucation
        # explicit.
        _obfuscate_index_url(extra_index_url)
        extra_index_urls.append(extra_index_url)
    return extra_index_urls


def _apply_resolved_index_urls(cfg: ConfigTree, index_base_url: str) -> None:
    """
    Set ``python.index_url`` and merge-resolve ``python.extra_index_urls`` from
    `index_base_url`, the CodeArtifact domain/repository base shared by the
    primary index and any ``aws_auth.extra_indexes``. Shared by both the
    fresh-token and cached-token paths of ``_check_aws_token_validity``.
    """

    index_url = urljoin(index_base_url + "/", interpolate1(cfg.python.aws_auth.index))
    cfg.python.index_url = index_url
    _obfuscate_index_url(index_url)
    cfg.python.extra_index_urls = _merge_extra_index_urls(
        cfg.python.extra_index_urls,
        _resolve_extra_index_urls(cfg, index_base_url),
    )


def _check_aws_token_validity(cfg: ConfigTree) -> None:
    """
    If csspin-python[aws_auth] is installed, we can use csaccess to get the
    CodeArtifact authentication token.
    """

    try:
        from csaccess import get_ca_pypi_url_programmatic
    except ImportError:
        die(
            "The 'aws_auth' feature requires the 'aws_auth' extra being"
            " installed (e.g. via csspin-python[aws_auth] in spinfile.yaml)."
        )

    import time

    current_time = int(time.time())
    timestamp_key = "aws_auth_timestamp"

    with memoizer(cfg.python.aws_auth.memo) as memo:
        if memo.items() and (item := memo.items()[0]):
            if not isinstance(item, tuple):
                memo.clear()
            else:
                _, last_time, index_base_url = item
                if current_time - last_time < int(
                    interpolate1(cfg.python.aws_auth.key_duration)
                ):
                    info("Using cached CodeArtifact token.")
                    _apply_resolved_index_urls(cfg, index_base_url)
                    return
                memo.clear()

        info("Updating Codeartifact token.")

        opts = {}

        if cfg.python.aws_auth.client_id:
            opts["client_id"] = interpolate1(cfg.python.aws_auth.client_id)
        if cfg.python.aws_auth.role_arn:
            opts["aws_role_arn"] = interpolate1(cfg.python.aws_auth.role_arn)

        try:
            index_base_url = get_ca_pypi_url_programmatic(**opts)
        except HTTPError as e:
            die(f"Failed to establish CodeArtifact connection: {e}")

        _apply_resolved_index_urls(cfg, index_base_url)

        if exists(cfg.python.venv):
            _configure_pipconf(cfg, update=True)
        memo.add((timestamp_key, current_time, index_base_url))
