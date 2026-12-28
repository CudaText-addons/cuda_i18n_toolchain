# -*- coding: utf-8 -*-
"""External/in-process tool execution for the CudaText i18n toolchain.

Single code path for every bundled script (``pygettext.py``, ``msgfmt.py``):

    1. run it with an external Python interpreter, if one can be found;
    2. otherwise import it and call ``main()`` in this process.

Running in-process is required because ``sys.executable`` inside CudaText
points at the CudaText binary, not at a Python interpreter, so
``subprocess.run([sys.executable, ...])`` would feed the script to the
editor instead of to Python.

This module also owns the ``sys.path`` hygiene that the previous
implementation got wrong: importing a bundled module used to leave the
plugin directory permanently ahead of the standard library on ``sys.path``,
and the imported module stayed cached in ``sys.modules``.

Pure standard library; safe to import outside CudaText.
"""

import contextlib
import importlib
import io
import os
import shutil
import subprocess
import sys

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------------------
# sys.path / sys.modules hygiene
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def plugin_path():
    """Expose the plugin directory to ``import`` for the duration of a block.

    On exit, ``sys.path`` is restored **and** every module that was newly
    imported from the plugin directory is dropped from ``sys.modules``.
    Dropping the module matters for two reasons:

    * it removes the chance of a bundled file shadowing a stdlib module for
      the rest of the session;
    * it resets module-level state in the bundled tools, so a second call
      does not inherit the first call's accumulator.
    """
    added = PLUGIN_DIR not in sys.path
    if added:
        sys.path.append(PLUGIN_DIR)

    known = set(sys.modules)
    try:
        yield
    finally:
        for name in set(sys.modules) - known:
            module = sys.modules.get(name)
            filename = getattr(module, "__file__", None) or ""
            if not filename:
                continue
            if os.path.dirname(os.path.abspath(filename)) == PLUGIN_DIR:
                sys.modules.pop(name, None)
        if added:
            try:
                sys.path.remove(PLUGIN_DIR)
            except ValueError:
                pass

# ---------------------------------------------------------------------------
# Interpreter discovery
# ---------------------------------------------------------------------------

def find_python():
    """Return a path to a working Python interpreter, or ``None``."""
    for name in ("python3", "python", "py"):
        path = shutil.which(name)
        if not path:
            continue
        try:
            result = subprocess.run(
                [path, "--version"],
                capture_output=True, text=True, shell=False, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if "Python" in (result.stdout + result.stderr):
            return path
    return None

# ---------------------------------------------------------------------------
# In-process runner
# ---------------------------------------------------------------------------

def _run_in_process(module_name, argv):
    """Import ``module_name`` and call ``main()`` with a temporary argv.

    :return: ``(success: bool, output: str)``
    """
    with plugin_path():
        sys.modules.pop(module_name, None)
        try:
            module = importlib.import_module(module_name)
        except ImportError as exc:
            return False, f"cannot import {module_name}: {exc}"

        saved_argv = sys.argv
        stdout, stderr = io.StringIO(), io.StringIO()
        try:
            sys.argv = [f"{module_name}.py", *argv]
            with contextlib.redirect_stdout(stdout), \
                    contextlib.redirect_stderr(stderr):
                module.main()
            return True, stdout.getvalue() + stderr.getvalue()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 0
            return code == 0, stdout.getvalue() + stderr.getvalue()
        except Exception as exc:  # pylint: disable=broad-except
            return False, f"{type(exc).__name__}: {exc}"
        finally:
            sys.argv = saved_argv

# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def _output_ok(path):
    """True when the tool produced the expected artefact (or none was asked)."""
    return path is None or os.path.isfile(path)

def _run_external(python, script, argv, output_path):
    """Run the script with an external interpreter.

    :return: ``(success: bool, message: str)``
    """
    try:
        result = subprocess.run(
            [python, script, *argv],
            capture_output=True, text=True, shell=False, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{type(exc).__name__}: {exc}"

    output = (result.stdout + result.stderr).strip()
    if result.returncode == 0 and _output_ok(output_path):
        return True, output or "ok"
    return False, output or f"exit code {result.returncode}"

def run_tool(script_name, argv, output_path=None):
    """Run a bundled tool script, externally first and in-process second.

    :param script_name: file name inside the plugin directory
    :param argv:        command-line arguments for the script
    :param output_path: file the script is expected to create, if any
    :return:            ``(success: bool, message: str)``
    """
    script = os.path.join(PLUGIN_DIR, script_name)
    if not os.path.isfile(script):
        return False, f"{script_name} not found (optional)"

    # Derived once, used by both branches below.
    module_name = os.path.splitext(script_name)[0]

    python = find_python()
    external_error = "no Python interpreter found"
    if python:
        success, message = _run_external(python, script, argv, output_path)
        if success:
            return True, message
        external_error = message

    success, output = _run_in_process(module_name, argv)
    if success and _output_ok(output_path):
        return True, output.strip() or "ok"
    return False, (
        f"external: {external_error}\n"
        f"in-process: {output.strip() or 'failed'}"
    )
