# -*- coding: utf-8 -*-
"""AST extraction and POT handling for the CudaText i18n toolchain.

Two responsibilities:

* ``extract()``  -- parse a Python source file and write a .pot template;
* ``count_entries()`` / ``iter_entries()`` -- read a .pot/.po structurally.

Both are pure standard library so they can be unit-tested outside CudaText.

Why an AST extractor instead of relying on ``pygettext``: ``pygettext``
recognises ``ngettext`` as a keyword but does not emit ``msgid_plural``
blocks, so plural messages either disappear or degrade into two unrelated
singular entries.  Walking the AST gives us the singular/plural pairs
directly.
"""

import ast
import os
import time

#: Calls whose single string argument is a translatable message.
SINGULAR_CALLS = frozenset({"_", "gettext", "gettext_noop", "_translate"})

#: Calls taking (singular, plural, n).
PLURAL_CALLS = frozenset({"ngettext", "_ngettext"})

POT_HEADER = '''\
# SOME DESCRIPTIVE TITLE.
# Copyright (C) YEAR ORGANIZATION
# FIRST AUTHOR <EMAIL@ADDRESS>, YEAR.
#
msgid ""
msgstr ""
"Project-Id-Version: PACKAGE VERSION\\n"
"POT-Creation-Date: {timestamp}\\n"
"PO-Revision-Date: YEAR-MO-DA HO:MI+ZONE\\n"
"Last-Translator: FULL NAME <EMAIL@ADDRESS>\\n"
"Language-Team: LANGUAGE <LL@li.org>\\n"
"Language: \\n"
"MIME-Version: 1.0\\n"
"Content-Type: text/plain; charset=UTF-8\\n"
"Content-Transfer-Encoding: 8bit\\n"
"Plural-Forms: nplurals=INTEGER; plural=EXPRESSION;\\n"
'''

#: Number of ``msgstr[]`` slots written for a plural entry in a template.
#: GNU xgettext also writes exactly two slots, independent of the language.
PLURAL_SLOTS = 2

# ---------------------------------------------------------------------------
# Escaping
# ---------------------------------------------------------------------------

_ESCAPES = (
    ("\\", "\\\\"),
    ('"', '\\"'),
    ("\n", "\\n"),
    ("\r", "\\r"),
    ("\t", "\\t"),
)

def escape(value):
    """Escape a Python string for inclusion in a ``msgid``/``msgstr`` line."""
    for raw, encoded in _ESCAPES:
        value = value.replace(raw, encoded)
    return value

def unescape(text):
    """Decode the body of a quoted .po string literal."""
    text = text.strip()
    if len(text) < 2 or text[0] != '"' or text[-1] != '"':
        return None
    body = text[1:-1]
    out = []
    index = 0
    while index < len(body):
        char = body[index]
        if char != "\\" or index + 1 >= len(body):
            out.append(char)
            index += 1
            continue
        nxt = body[index + 1]
        out.append({"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}
                   .get(nxt, "\\" + nxt))
        index += 2
    return "".join(out)

# ---------------------------------------------------------------------------
# AST collection
# ---------------------------------------------------------------------------

def _callee_name(node):
    """Return the called function's short name, or ``None``."""
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None

def _string_literal(node):
    """Return the constant string value of ``node``, or ``None``."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None

def collect(source, filename="<unknown>"):
    """Collect translatable calls from Python source text.

    :return: ``(singular, plural)`` where

             ``singular`` maps msgid -> ``[lineno, ...]``
             ``plural``   maps msgid -> ``(msgid_plural, [lineno, ...])``
    """
    tree = ast.parse(source, filename=filename)
    singular = {}
    plural = {}

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _callee_name(node)

        if name in SINGULAR_CALLS and len(node.args) == 1:
            value = _string_literal(node.args[0])
            if value is not None:
                singular.setdefault(value, []).append(node.lineno)
            continue

        if name in PLURAL_CALLS and len(node.args) >= 3:
            one = _string_literal(node.args[0])
            many = _string_literal(node.args[1])
            if one is not None and many is not None:
                plural.setdefault(one, (many, []))[1].append(node.lineno)

    return singular, plural

def _merge(singular, plural):
    """Merge both maps into a sorted list of entry tuples."""
    entries = [(msgid, None, lines) for msgid, lines in singular.items()]
    entries += [(msgid, many, lines) for msgid, (many, lines) in plural.items()]
    entries.sort(key=lambda item: item[0])
    return entries

# ---------------------------------------------------------------------------
# POT writing
# ---------------------------------------------------------------------------

def _write_entry(handle, source_name, msgid, msgid_plural, lines):
    for lineno in lines:
        handle.write(f"#: {source_name}:{lineno}\n")
    handle.write(f'msgid "{escape(msgid)}"\n')
    if msgid_plural is None:
        handle.write('msgstr ""\n\n')
        return
    handle.write(f'msgid_plural "{escape(msgid_plural)}"\n')
    for index in range(PLURAL_SLOTS):
        handle.write(f'msgstr[{index}] ""\n')
    handle.write("\n")

def write_pot(path, source_name, singular, plural, timestamp=None):
    """Write a complete .pot file and return the number of entries written."""
    if timestamp is None:
        timestamp = time.strftime("%Y-%m-%d %H:%M%z")
    entries = _merge(singular, plural)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(POT_HEADER.format(timestamp=timestamp))
        handle.write("\n")
        for msgid, msgid_plural, lines in entries:
            _write_entry(handle, source_name, msgid, msgid_plural, lines)
    return len(entries)

def extract(source_path, pot_path):
    """Extract strings from ``source_path`` into ``pot_path``.

    :return: number of entries written
    :raises SyntaxError: if the source file cannot be parsed
    """
    with open(source_path, "r", encoding="utf-8") as handle:
        source = handle.read()
    singular, plural = collect(source, filename=source_path)
    return write_pot(
        pot_path, os.path.basename(source_path), singular, plural)

# ---------------------------------------------------------------------------
# Structural reading of .po / .pot files
# ---------------------------------------------------------------------------

def iter_entries(path):
    """Yield ``(msgid, msgid_plural)`` for every entry in a .po/.pot file.

    The header entry (empty msgid) is yielded as ``("", "")`` so callers can
    skip it.  Multi-line strings written as ``msgid ""`` followed by
    continuation lines are assembled correctly -- the previous line-based
    counter could not see them and reported zero entries for such files.
    """
    try:
        with open(path, "r", encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return

    msgid = ""
    plural = ""
    field = None
    pending = False

    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue

        if line.startswith('"'):
            value = unescape(line) or ""
            if field == "msgid":
                msgid += value
            elif field == "plural":
                plural += value
            continue

        keyword = line.split(None, 1)[0]

        if keyword == "msgctxt":
            msgid, plural, field, pending = "", "", None, True
        elif keyword == "msgid_plural":
            plural = unescape(line[12:]) or ""
            field = "plural"
        elif keyword == "msgid":
            if pending and msgid:
                yield msgid, plural
                msgid, plural = "", ""
            msgid = unescape(line[5:]) or ""
            field = "msgid"
            pending = True
        elif keyword.startswith("msgstr"):
            if pending:
                yield msgid, plural
                msgid, plural, field, pending = "", "", None, False

    if pending:
        yield msgid, plural

def count_entries(path):
    """Count real entries in a .pot/.po file, ignoring the header."""
    return sum(1 for msgid, _plural in iter_entries(path) if msgid)
