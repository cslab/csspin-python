.. -*- coding: utf-8 -*-
   Copyright (C) 2024 CONTACT Software GmbH
   https://www.contact-software.com/

   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at

       http://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.

.. _csspin_python.python:

====================
csspin_python.python
====================

The ``python`` plugin is the core plugin of the ``csspin-python``
plugin-package. It is not only used for creating a virtual environment which
serves as location for all spin-related tooling and plugin-dependencies, it also
enables the dynamic installation and access of/to tools.

Please note that the ``python`` plugin is required and used by all
plugins within the ``csspin-python`` plugin-package.

How to setup the ``python`` plugin?
###################################

For using the ``python`` plugin, a project's ``spinfile.yaml`` must
at least contain the following configuration.

.. code-block:: yaml
    :caption: Minimal configuration of ``spinfile.yaml`` to leverage ``python``

    plugin_packages:
        - csspin-python
    plugins:
        - csspin_python.python
    python:
        version: "3.11.9"

The provisioning of the required virtual environment as well as the plugins
dependencies can be done via the well-known ``spin provision``-task.

Update the environment
######################

The environment the csspin_python.python plugin creates can be updated easily by running
``spin provision`` anew.

In case the version of ``python.version`` changed since the last ``provision``
call, the current environment will be removed and a new one will be created,
using the new Python version. All ``python.requirements`` will be installed into
the new environment afterwards.

In the other case when the ``python.version`` has not changed since the las
``provision`` call, the ``csspin_python.python`` plugin will update the Python
packages installed in the environment.

.. Note::

    Please keep in mind that the SimpleProvisioner will only ever install
    packages but never uninstall them.

.. Note::

    ``spin provision`` runs the JS build triggered by ``setuptools_ce`` for
    every requirement it builds, also when updating an existing subprocess
    environment. To suppress it, for example to speed up re-provisioning
    editable requirements whose JS bundles are already built, set
    ``python.skip_js_build`` to ``True``. This applies to every provision,
    including the first one: editable requirements then only have the JS
    bundles of an earlier build, and requirements installed from a VCS
    repository, a URL or a local path without ``-e`` lack them. pip or uv may
    cache such wheels for later environments.

Installing python packages
##########################

Using a static index URL
~~~~~~~~~~~~~~~~~~~~~~~~

The default index for installing Python packages is https://pypi.org/simple. To
be able to install packages from another index, for example the dev-index for
the development of CE16 components, the plugin's configuration can be adjusted
by extending the project's ``spinfile.yaml`` like this:

.. code-block:: yaml
    :caption: Using a custom index URL, e.g. for installing cs-packages

    ...
    python:
        version: "3.11.9"
        index_url: <URL to retrieve the CE packages from>

        # Additional requirements can be used to install further Python-packages
        # into the virtual environment created by the python plugin.
        requirements:
            - cs.admin
            - cs.platform[postgres]

Installing wheels instead of editable installs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Editable installs (``-e .``) in ``python.requirements`` are convenient during
development. In a CI/CD context however it is more correct to test the actual
deliverable, i.e. the built wheel. With ``python.editable_as_wheels`` every
editable install in ``python.requirements`` is replaced by the wheel of the same
project, which has to be present in the project's ``dist`` directory:

.. code-block:: yaml
    :caption: Installing the project from its wheel

    python:
        version: "3.11.9"
        editable_as_wheels: true
        requirements:
            - -e .

.. code-block:: console
    :caption: Typical CI flow with separate build and test jobs

    # build job, publishes 'dist/' as artifact
    spin provision
    spin python:wheel

    # test job, with 'dist/' restored
    spin -p python.editable_as_wheels=true provision

The wheel has to be installable for the system, otherwise provisioning fails.
Extras (``-e .[test]``) are kept.

.. Note::

    Editable installs pointing to VCS URLs, ``-e`` lines inside requirement
    files (``-r``) and requirements of plugins are not affected by this
    property.

Using AWS Codeartifact Repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

csspin-python provides an extra named ``aws_auth`` that installs the
command-line tool `csaccess`_ to authenticate with the AWS
Codeartifact Python package index for CONTACT Software GmbH.

To install csspin-python using this extra make sure it is enabled in the project's
``spinfile.yaml``:

.. code-block:: yaml
    :caption: ``spinfile.yaml`` enabling csspin-python[aws_auth]

    ...
    plugin_packages:
        - csspin-python[aws_auth]

    python:
        aws_auth:
            enabled: True
    ...

Further details about csaccess workflows and authentication methods are provided in
the csaccess package description on pypi: https://pypi.org/project/csaccess/.

Provisioning the project will result in a modified ``python.index_url`` that
allows to install packages from the CodeArtifact registry.

.. code-block:: console
    :caption: Running ``spin provision`` with enabled aws_auth

    spin provision
    spin: mkdir /home/developer/src/my_project/.spin
    spin: mkdir /home/developer/src/my_project/.spin/plugins
    ...
    spin: python -mpip -q --disable-pip-version-check install --index-url https://aws:*******@contact-373369985286.d.codeartifact.eu-central-1.amazonaws.com/pypi/16.0/simple/ -U pip
    ...

Additional CodeArtifact repositories (within the same domain as the one
configured via ``python.aws_auth.index``) can be authenticated and exposed as
extra package indexes via ``python.aws_auth.extra_indexes``:

.. code-block:: yaml
    :caption: ``spinfile.yaml`` authenticating against an additional CodeArtifact index

    python:
        aws_auth:
            enabled: True
            index: 16.0/simple
            extra_indexes:
                - stb/simple

How to use an existing Python interpreter, instead of provisioning another one?
###############################################################################

Sometimes downloading and installing a Python interpreter can be annoying, in
case there is already an existing interpreter that should be used in the context
of csspin. For this case, the configuration tree property ``python.use`` can be
set via command-line, the environment or within ``spinfile.yaml`` to enforce the
usage of the passed interpreter.

.. code-block:: console
    :caption: Using an existing Python interpreter

    spin -p python.use=python provision
    ...
    spin -p python.use=/usr/bin/python <task>

How to inject a custom pip configuration within the scope of the environment?
#############################################################################

Adding a site-specific ``pip.conf`` / ``pip.ini`` into the Python virtual
environment can be achieved by leveraging the ``python.pipconf`` property as
follows:

.. code-block:: yaml
    :caption: Using a site-specific configuration for pip

    ...
    python:
        pipconf: |
            [global]
            find-links = {HOME}/.custom_wheel_cache

How to build a wheel?
#####################

Building a wheel for the current package can be done by using the following
command:

.. code-block:: console

    spin python:wheel .

If ``python.build_wheels`` is not specified within the ``spinfile.yaml``, the
same could be achieved with ``spin python:wheel`` (without the path argument).

``python.build_wheel`` allows building multiple wheels with a single ``spin
python:wheel`` command:

.. code-block:: yaml

    # spinfile.yaml
    ...
    python:
        ...
        build_wheels:
            - '{spin.project_root}' # for building the current package
            - cs.componenttest
            - path/to/another/package

Supported Python versions
#########################

.. NOTE:: The version limitations mentioned here are only valid if the \
          ``SimpleProvisioner`` of the ``csspin_python.python`` plugin is used.
          Other provisioners might have different limitations.

Some Python versions might not be available for provision on all platforms. If a
certain version is not available on the current platform, the provisioning will
fail with an appropriate error message.

To check which Python versions are supported for provision by the
``csspin_python.python`` plugin, please refer to
https://www.nuget.org/packages/python for Windows or run ``pyenv install
--list`` on Linux.

If a desired version is missing, the use of a pre-provisioned interpreter via
``python.use`` is recommended.

Python source mirror
####################

Set ``python.pyenv.mirror`` to download Python sources from a mirror instead of
pyenv's default location. The plugin sets the value as the environment variable
``PYTHON_BUILD_MIRROR_URL``. The mirror has to serve each file as
``<mirror>/<sha256>``, where ``<sha256>`` is the SHA-256 checksum of the file.
See the `pyenv documentation
<https://github.com/pyenv/pyenv/tree/master/plugins/python-build#package-download-mirrors>`__
for details.

The mirror must hold the files for the Python version in use. It has no effect
on Windows, when ``python.use`` is set, or when ``python.user_pyenv`` is set.
The ``uv_provisioner`` plugin has its own ``uv_provisioner.python_mirror``
setting.

``python`` schema reference
###########################

.. include:: python_schemaref.rst
