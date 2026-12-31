# Third-party runtime notices

Moosh MCP itself is licensed under MIT (see LICENSE). Its macOS Apple Silicon installer includes a separately licensed portable CPython runtime and Python dependencies; their licenses do not change.

- CPython 3.13.18, supplied by Astral's python-build-standalone release 20261215. Build archive and SHA-256 are recorded in runtime-info.json. The CPython license is included in python/lib/python3.13/LICENSE.txt.
- Original python-build-standalone project license and upstream dependency notices for that release are included without modification in python/LICENSES/python-build-standalone/. The notice set may contain components not used by this particular runtime.
- Python packages are installed from the exact versions in requirements.lock.txt. The original wheel distribution metadata and notices remain in python/lib/python3.13/site-packages/*dist-info/, and pip's own vendored notices remain in its package directory. Refer to those files for individual licenses.

Sources: https://github.com/astral-sh/python-build-standalone/tree/20261215 and https://www.python.org/ . The installer is not affiliated with Astral, Maxon, or Anthropic/OpenAI.
