# -*- coding: utf-8 -*-
"""PO merging and MO compilation for the CudaText i18n toolchain.

Merging has two implementations:

* ``_merge_with_msgmerge()`` -- the system GNU ``msgmerge``, when installed;
  it produces the highest-quality result (fuzzy flags, obsolete markers,
  location comments);
* ``_merge_pure()`` -- a conservative pure-Python fallback used when
  ``msgmerge`` is unavailable.  It preserves existing entries verbatim,
  appends new template entries untranslated, and keeps orphans.  It does
  *not* mark fuzzy entries and it drops ``#~`` obsolete blocks.

Previously the merge step hard-required GNU gettext, which broke the
"update PO from source" command on a bare Windows install.
"""

import os
import shutil
import subprocess

# ``_proc`` and ``_pot`` are siblings of this module.  At runtime the
# plugin directory is on sys.path (added by __init__.py before this
# module is imported), so the imports resolve correctly.  Pylint's static
# analysis never executes that path setup and reports import-error as a
# false positive.  The suppression is local so a genuine missing import
# elsewhere still surfaces.
# pylint: disable=import-error
import _proc
import _pot
# pylint: enable=import-error

MSGFMT = "msgfmt.py"

# ---------------------------------------------------------------------------
# Merge -- GNU msgmerge
# ---------------------------------------------------------------------------

def _merge_with_msgmerge(po_path, pot_path):
    """Merge with the system ``msgmerge``; return ``(success, message)``."""
    executable = shutil.which("msgmerge")
    if not executable:
        return False, "msgmerge not found"

    try:
        result = subprocess.run(
            [executable, po_path, pot_path, "-o", po_path],
            capture_output=True, text=True, shell=False, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{type(exc).__name__}: {exc}"

    output = (result.stdout + result.stderr).strip()
    return result.returncode == 0, output or f"exit code {result.returncode}"

# ---------------------------------------------------------------------------
# Merge -- pure-Python fallback
# ---------------------------------------------------------------------------

def _read_blocks(path):
    """Read a .po/.pot file and return its blank-separated line blocks."""
    with open(path, "r", encoding="utf-8") as handle:
        return _split_blocks(handle.read())

def _split_blocks(text):
    """Split .po text into blocks of raw lines (entries are blank-separated)."""
    blocks = []
    current = []
    for line in text.splitlines():
        if line.strip():
            current.append(line)
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    return blocks

def _block_key(block):
    """Return ``(msgid, msgid_plural)`` of a raw .po block."""
    msgid = ""
    plural = ""
    field = None
    for raw in block:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith('"'):
            value = _pot.unescape(line) or ""
            if field == "msgid":
                msgid += value
            elif field == "plural":
                plural += value
            continue
        keyword = line.split(None, 1)[0]
        if keyword == "msgctxt":
            field = None
        elif keyword == "msgid_plural":
            plural = _pot.unescape(line[12:]) or ""
            field = "plural"
        elif keyword == "msgid":
            msgid = _pot.unescape(line[5:]) or ""
            field = "msgid"
        elif keyword.startswith("msgstr"):
            field = None
    return msgid, plural

def _compute_merged(po_entries, pot_entries):
    """Merge template entries into existing translation blocks.

    :return: ``(merged_lines, added, kept)`` where ``merged_lines`` contains
             a leading blank line before every entry block.
    """
    known = {}
    for block in po_entries:
        if block[0].lstrip().startswith("#~"):
            continue
        known.setdefault(_block_key(block)[0], block)

    merged = []
    added = kept = 0
    for block in pot_entries:
        msgid, _plural = _block_key(block)
        existing = known.pop(msgid, None)
        merged.append("")
        if existing is None:
            merged.extend(block)
            added += 1
        else:
            merged.extend(existing)
            kept += 1

    for block in known.values():
        merged.append("")
        merged.extend(block)

    return merged, added, kept

def _write_lines(path, lines):
    """Write ``lines`` to ``path`` with LF endings; return ``(success, message)``."""
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as exc:
        return False, f"{type(exc).__name__}: {exc}"
    return True, "written"

def _merge_pure(po_path, pot_path):
    """Conservative in-process merge; return ``(success, message)``."""
    try:
        po_blocks = _read_blocks(po_path)
        pot_blocks = _read_blocks(pot_path)
    except OSError as exc:
        return False, f"{type(exc).__name__}: {exc}"

    if not po_blocks or not pot_blocks:
        return False, "empty .po or .pot file"

    header = po_blocks[0]
    merged, added, kept = _compute_merged(po_blocks[1:], pot_blocks[1:])

    success, message = _write_lines(po_path, [*header, *merged])
    if not success:
        return False, message
    return True, f"kept {kept}, added {added}"

# ---------------------------------------------------------------------------
# Public merge entry point
# ---------------------------------------------------------------------------

def merge_po(po_path, pot_path):
    """Merge ``pot_path`` into ``po_path`` in place.

    :return: ``(success: bool, message: str, method: str)``
    """
    success, message = _merge_with_msgmerge(po_path, pot_path)
    if success:
        return True, message, "msgmerge"

    success_pure, message_pure = _merge_pure(po_path, pot_path)
    if success_pure:
        return True, f"{message_pure} (pure-Python fallback)", "pure"
    return False, f"msgmerge: {message}\npure: {message_pure}", "none"

# ---------------------------------------------------------------------------
# MO compilation
# ---------------------------------------------------------------------------

def compile_mo(po_path, mo_path):
    """Compile ``po_path`` into ``mo_path``.

    :return: ``(success: bool, message: str, method: str)``
    """
    success, message = _proc.run_tool(
        MSGFMT, ["-o", mo_path, po_path], mo_path)
    if success and os.path.isfile(mo_path):
        return True, message, "msgfmt.py"
    return False, message, "none"
