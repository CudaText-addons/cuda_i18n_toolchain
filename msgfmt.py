#! /usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate a binary .mo message catalogue from a textual .po file.

Derived from CPython ``Tools/i18n/msgfmt.py`` by Martin v. Löwis, which in
turn is a simplified equivalent of GNU ``msgfmt``.

Refactored for the CudaText i18n Toolchain:

* no module-level mutable state -- ``parse_po()`` returns a fresh catalogue,
  so two runs in one interpreter cannot contaminate each other;
* the long ``if/elif line.startswith(...)`` chain is replaced by a keyword
  dispatch table, which removes the ``too-many-branches`` suppressions;
* encoding detection and fuzzy handling are isolated in small methods;
* ``write_mo()`` is a public API for in-process use.

Usage: msgfmt.py [OPTIONS] filename.po

Options:
    -o file, --output-file=file   output file (default: filename.mo)
    -h, --help                    print this message and exit
    -V, --version                 print version information and exit
"""

import argparse
import array
import ast
import os
import struct
import sys
from email.parser import HeaderParser

__version__ = "2.0"

MAGIC = 0x950412DE
CONTEXT_SEPARATOR = b"\x04"
PLURAL_SEPARATOR = b"\x00"

#: Order matters: ``msgid_plural`` must be tested before ``msgid``.
_KEYWORDS = ("msgctxt", "msgid_plural", "msgid", "msgstr")

def _keyword_of(line):
    """Return the .po keyword that ``line`` starts with, or ``None``."""
    for keyword in _KEYWORDS:
        if line.startswith(keyword):
            return keyword
    return None

class PoParser:
    """Turn .po lines into a ``msgid -> msgstr`` byte-string catalogue."""

    def __init__(self, filename):
        self.filename = filename
        self.encoding = "latin-1"
        self.catalog = {}
        self._section = None
        self._fuzzy = False
        self._plural = False
        self._msgctxt = None
        self._msgid = b""
        self._msgstr = b""

    # -- entry lifecycle ---------------------------------------------------

    def _close_entry(self):
        """Store the pending entry (if translatable) and reset the state."""
        if self._section == "str" and self._msgstr and not self._fuzzy:
            if self._msgctxt is None:
                key = self._msgid
            else:
                key = CONTEXT_SEPARATOR.join((self._msgctxt, self._msgid))
            self.catalog[key] = self._msgstr
        self._section = None
        self._fuzzy = False
        self._plural = False
        self._msgctxt = None
        self._msgid = b""
        self._msgstr = b""

    def _detect_charset(self):
        """Pick up the charset declared in the header entry."""
        header = HeaderParser().parsestr(
            self._msgstr.decode(self.encoding, "replace"))
        charset = header.get_content_charset()
        if charset:
            self.encoding = charset

    # -- keyword handlers --------------------------------------------------

    def _on_msgctxt(self, lineno, line):
        self._close_entry()
        self._section = "ctxt"
        self._msgctxt = b""

    def _on_msgid(self, lineno, line):
        if self._section == "str":
            if not self._msgid and self._msgstr:
                self._detect_charset()
            self._close_entry()
        self._section = "id"
        self._msgid = b""

    def _on_msgid_plural(self, lineno, line):
        if self._section != "id":
            raise ValueError(
                f"msgid_plural without msgid on {self.filename}:{lineno}")
        self._msgid += PLURAL_SEPARATOR
        self._plural = True

    def _on_msgstr(self, lineno, line):
        if line.startswith("msgstr["):
            if not self._plural:
                raise ValueError(
                    f"plural without msgid_plural on {self.filename}:{lineno}")
            if self._msgstr:
                self._msgstr += PLURAL_SEPARATOR
        elif self._plural:
            raise ValueError(
                f"indexed msgstr required for plural on "
                f"{self.filename}:{lineno}")
        self._section = "str"

    # -- line dispatch -----------------------------------------------------

    _HANDLERS = {
        "msgctxt": _on_msgctxt,
        "msgid_plural": _on_msgid_plural,
        "msgid": _on_msgid,
        "msgstr": _on_msgstr,
    }

    def feed(self, lineno, line):
        """Feed one decoded line."""
        if line.startswith("#"):
            if self._section == "str":
                self._close_entry()
            if line.startswith("#,") and "fuzzy" in line:
                self._fuzzy = True
            return

        text = line.strip()
        if not text:
            return

        keyword = _keyword_of(text)
        if keyword is not None:
            self._HANDLERS[keyword](self, lineno, text)
            return

        if not text.startswith('"'):
            raise ValueError(
                f"syntax error on {self.filename}:{lineno}: {text}")
        self._on_string(text)

    def _on_string(self, text):
        data = ast.literal_eval(text).encode(self.encoding)
        if self._section == "ctxt":
            self._msgctxt = (self._msgctxt or b"") + data
        elif self._section == "id":
            self._msgid += data
        elif self._section == "str":
            self._msgstr += data
        else:
            raise ValueError(
                f"string outside of a section in {self.filename}")

    # -- driver ------------------------------------------------------------

    def parse(self, raw_lines):
        """Parse raw (undecoded) lines and return the catalogue."""
        for lineno, raw in enumerate(raw_lines, 1):
            self.feed(lineno, raw.decode(self.encoding))
        self._close_entry()
        return self.catalog

# ---------------------------------------------------------------------------
# Binary generation
# ---------------------------------------------------------------------------

def generate(catalog):
    """Return the binary .mo representation of ``catalog`` as bytes."""
    keys = sorted(catalog)
    offsets = []
    ids = strs = b""

    for msgid in keys:
        msgstr = catalog[msgid]
        offsets.append(
            (len(ids), len(msgid), len(strs), len(msgstr)))
        ids += msgid + b"\x00"
        strs += msgstr + b"\x00"

    key_start = 7 * 4 + 16 * len(keys)
    value_start = key_start + len(ids)

    key_offsets = []
    value_offsets = []
    for id_offset, id_length, str_offset, str_length in offsets:
        key_offsets += [id_length, id_offset + key_start]
        value_offsets += [str_length, str_offset + value_start]

    table = key_offsets + value_offsets

    header = struct.pack(
        "Iiiiiii",
        MAGIC,
        0,                          # version
        len(keys),                  # number of entries
        7 * 4,                      # start of the key index
        7 * 4 + len(keys) * 8,      # start of the value index
        0, 0,                       # hash table size and offset
    )
    return header + array.array("i", table).tobytes() + ids + strs

# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def parse_po(po_path):
    """Parse ``po_path`` and return the ``msgid -> msgstr`` catalogue."""
    with open(po_path, "rb") as handle:
        lines = handle.readlines()
    return PoParser(po_path).parse(lines)

def write_mo(po_path, mo_path):
    """Compile ``po_path`` into ``mo_path`` and return the entry count."""
    catalog = parse_po(po_path)
    with open(mo_path, "wb") as handle:
        handle.write(generate(catalog))
    return len(catalog)

# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def main():
    """Command-line entry point."""
    parser = argparse.ArgumentParser(
        prog="msgfmt.py",
        description="Generate a binary .mo catalogue from a .po file.")
    parser.add_argument("files", nargs="+", metavar="filename.po")
    parser.add_argument("-o", "--output-file", default=None,
                        help="write output to this file")
    parser.add_argument("-V", "--version", action="version",
                        version=f"msgfmt.py {__version__}")
    args = parser.parse_args()

    for filename in args.files:
        source = filename if filename.endswith(".po") else filename + ".po"
        target = args.output_file
        if target is None:
            target = os.path.splitext(source)[0] + ".mo"
        try:
            count = write_mo(source, target)
        except (OSError, ValueError, SyntaxError) as exc:
            print(f"{exc}", file=sys.stderr)
            sys.exit(1)
        print(f"{target}: {count} entries")

if __name__ == "__main__":
    main()
