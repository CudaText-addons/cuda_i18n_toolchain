# -*- coding: utf-8 -*-
"""Unit tests for the pure-Python parts of the i18n toolchain.

Run from the plugin directory::

    python -m unittest discover -s tests -v

No CudaText installation is required: only ``_pot`` and ``msgfmt`` are
exercised, and both are pure standard library.
"""

import os
import sys
import tempfile
import unittest

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_DIR not in sys.path:
    sys.path.insert(0, PLUGIN_DIR)

import _pot      # noqa: E402
import msgfmt    # noqa: E402

SAMPLE_SOURCE = '''\
_translate("Hello, world.")
_translate("rslint: Running: {}").format(cmd)
_ngettext("file", "files", n)
_("plain singular")
gettext_noop("deferred")
'''

class AstCollectionTest(unittest.TestCase):
    """The AST extractor must see every alias and keep plurals intact."""

    def test_collects_aliases(self):
        singular, plural = _pot.collect(SAMPLE_SOURCE)
        self.assertIn("Hello, world.", singular)
        self.assertIn("plain singular", singular)
        self.assertIn("deferred", singular)
        self.assertIn("file", plural)
        self.assertEqual(plural["file"][0], "files")

    def test_line_numbers(self):
        singular, _plural = _pot.collect(SAMPLE_SOURCE)
        self.assertEqual(singular["Hello, world."], [1])

    def test_repeated_call_is_merged(self):
        singular, _plural = _pot.collect('_("x")\n_("x")\n')
        self.assertEqual(singular["x"], [1, 2])

    def test_ignores_dynamic_arguments(self):
        singular, _plural = _pot.collect("_(name)\n")
        self.assertEqual(singular, {})

    def test_descends_into_fstrings(self):
        singular, _plural = _pot.collect('f"{_(\'inner\')}"\n')
        self.assertIn("inner", singular)

class PotWritingTest(unittest.TestCase):
    """POT output must be well-formed and plural-correct."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _write(self):
        source = os.path.join(self.tmp.name, "sample.py")
        target = os.path.join(self.tmp.name, "sample.pot")
        with open(source, "w", encoding="utf-8") as handle:
            handle.write(SAMPLE_SOURCE)
        count = _pot.extract(source, target)
        with open(target, "r", encoding="utf-8") as handle:
            return count, target, handle.read()

    def test_entry_count(self):
        count, _path, _text = self._write()
        self.assertEqual(count, 5)

    def test_plural_block(self):
        _count, _path, text = self._write()
        self.assertIn('msgid_plural "files"', text)
        self.assertIn('msgstr[0] ""', text)
        self.assertIn('msgstr[1] ""', text)

    def test_header_has_plural_forms(self):
        _count, _path, text = self._write()
        self.assertIn("Plural-Forms:", text)

    def test_escaping(self):
        _count, path, _text = self._write()
        source = os.path.join(self.tmp.name, "escape.py")
        target = os.path.join(self.tmp.name, "escape.pot")
        with open(source, "w", encoding="utf-8") as handle:
            handle.write('_("line\\nbreak \\"quoted\\"")\n')
        _pot.extract(source, target)
        entries = list(_pot.iter_entries(target))
        self.assertEqual(entries[-1][0], 'line\nbreak "quoted"')

class PotReadingTest(unittest.TestCase):
    """Structural reading must survive multi-line strings."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _write(self, text):
        path = os.path.join(self.tmp.name, "catalog.pot")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def test_counts_simple_entries(self):
        path = self._write(
            'msgid ""\nmsgstr ""\n"Header: 1\\n"\n\n'
            'msgid "one"\nmsgstr ""\n\n'
            'msgid "two"\nmsgstr ""\n'
        )
        self.assertEqual(_pot.count_entries(path), 2)

    def test_counts_multiline_entries(self):
        path = self._write(
            'msgid ""\nmsgstr ""\n\n'
            'msgid ""\n"first part "\n"second part"\nmsgstr ""\n\n'
            'msgid "plain"\nmsgstr ""\n'
        )
        self.assertEqual(_pot.count_entries(path), 2)
        self.assertIn(
            "first part second part",
            [msgid for msgid, _plural in _pot.iter_entries(path)])

    def test_reads_plural_pair(self):
        path = self._write(
            'msgid ""\nmsgstr ""\n\n'
            'msgid "file"\nmsgid_plural "files"\n'
            'msgstr[0] ""\nmsgstr[1] ""\n'
        )
        self.assertEqual(list(_pot.iter_entries(path))[-1], ("file", "files"))

    def test_missing_file_is_zero(self):
        self.assertEqual(_pot.count_entries(os.path.join(self.tmp.name, "no")), 0)

class MsgfmtTest(unittest.TestCase):
    """The bundled compiler must round-trip through stdlib gettext."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_round_trip(self):
        import gettext

        po_path = os.path.join(self.tmp.name, "domain.po")
        mo_path = os.path.join(self.tmp.name, "domain.mo")
        with open(po_path, "w", encoding="utf-8") as handle:
            handle.write(
                'msgid ""\n'
                'msgstr ""\n'
                '"Content-Type: text/plain; charset=UTF-8\\n"\n'
                '"Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n'
                '\n'
                'msgid "Hello"\n'
                'msgstr "Privet"\n'
                '\n'
                'msgid "file"\n'
                'msgid_plural "files"\n'
                'msgstr[0] "fayl"\n'
                'msgstr[1] "faylov"\n'
            )

        count = msgfmt.write_mo(po_path, mo_path)
        self.assertEqual(count, 2)

        with open(mo_path, "rb") as handle:
            catalog = gettext.GNUTranslations(handle)
        self.assertEqual(catalog.gettext("Hello"), "Privet")
        self.assertEqual(catalog.ngettext("file", "files", 5), "faylov")

    def test_fuzzy_entry_is_skipped(self):
        po_path = os.path.join(self.tmp.name, "fuzzy.po")
        mo_path = os.path.join(self.tmp.name, "fuzzy.mo")
        with open(po_path, "w", encoding="utf-8") as handle:
            handle.write(
                '#, fuzzy\nmsgid "a"\nmsgstr "b"\n\n'
                'msgid "c"\nmsgstr "d"\n'
            )
        self.assertEqual(msgfmt.write_mo(po_path, mo_path), 1)

    def test_multiline_msgid(self):
        po_path = os.path.join(self.tmp.name, "multi.po")
        mo_path = os.path.join(self.tmp.name, "multi.mo")
        with open(po_path, "w", encoding="utf-8") as handle:
            handle.write(
                'msgid ""\n"part one "\n"part two"\nmsgstr "joined"\n'
            )
        import gettext
        msgfmt.write_mo(po_path, mo_path)
        with open(mo_path, "rb") as handle:
            catalog = gettext.GNUTranslations(handle)
        self.assertEqual(catalog.gettext("part one part two"), "joined")

if __name__ == "__main__":
    unittest.main(verbosity=2)
