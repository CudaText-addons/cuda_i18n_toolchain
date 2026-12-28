# -*- coding: utf-8 -*-
"""
CudaText plugin: i18n Toolchain (internationalization)
Плагин CudaText: Инструментарий i18n (internationalization)

Self-contained gettext toolchain for CudaText plugins and CudaLint
sub-plugins.  Provides four menu commands: create a POT template, update an
existing PO from source, merge a POT into a PO, and compile a PO to MO.

Refactored architecture (see readme.md):

    __init__.py   command handlers + extraction dispatcher   (this file)
    _pot.py       AST extractor, POT writer, .pot structural reader
    _po.py        POT->PO merge (GNU msgmerge or pure-Python), MO compile
    _proc.py      interpreter discovery + external/in-process tool runner
    _i18n.py      plugin self-translation helper
    msgfmt.py     bundled PO->MO compiler (vendored, refactored)

Extraction strategy order (changed in this refactor):

    1. AST extractor   -- deterministic, stdlib-only, correct plurals
    2. pygettext.py    -- optional; external interpreter, then in-process

Rationale: ``pygettext`` does not emit ``msgid_plural`` blocks even when
``ngettext`` is passed via ``-k`` (documented limitation, see PyMOTW).
The AST extractor does, so it runs first.  ``pygettext.py`` is therefore an
*optional* file -- the plugin is fully functional without it.

Translatable calls recognised:

    singular:  _()  gettext()  gettext_noop()  _translate()
    plural:    ngettext()  _ngettext()

``_translate`` / ``_ngettext`` exist because the CudaLint host overwrites the
bare ``_`` name in the shared globals dict, so sub-plugins must use aliases.

Author / Автор: ashed <ashed@ashed.com> CudaText community
License / Лицензия: MIT
"""

import os
import sys

import cudatext as app

# ---------------------------------------------------------------------------
# Import path
# Путь импорта
# ---------------------------------------------------------------------------
#
# ``append`` (not ``insert(0, ...)``) is deliberate: the plugin directory
# must never win over the standard library.  A stale copy of ``gettext.py``
# in the plugin folder used to shadow the stdlib module; append() makes that
# class of bug impossible, and the offending files have been removed.
#
# ``append`` (а не ``insert(0, ...)``) выбрано намеренно: каталог плагина
# не должен перекрывать стандартную библиотеку.

_PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
if _PLUGIN_DIR not in sys.path:
    sys.path.append(_PLUGIN_DIR)

# The sibling modules live next to this file and are only importable after
# the sys.path tweak above.  Pylint's static analysis never executes that
# tweak, so it reports two false positives for each import:
#
#   C0413 (wrong-import-position) -- the imports *must* follow the path
#                                    setup; putting them at the top of the
#                                    module would break runtime import.
#   E0401 (import-error)          -- pylint cannot see siblings on a path
#                                    it never appends; at runtime the import
#                                    resolves correctly via _PLUGIN_DIR.
#
# Both are disabled here rather than in .pylintrc so the suppression is
# local and cannot hide a genuine missing import elsewhere in the codebase.
# pylint: disable=wrong-import-position,import-error
import _i18n
import _po
import _pot
import _proc
# pylint: enable=wrong-import-position,import-error

_ = _i18n.get_translation(__file__)  # I18N

# ---------------------------------------------------------------------------
# Constants
# Константы
# ---------------------------------------------------------------------------

PYGETTEXT = "pygettext.py"

#: Keywords passed to pygettext so that it recognises our aliases.
#: pygettext always knows ``_``, ``gettext`` and ``gettext_noop``; the rest
#: must be added explicitly with ``-k``.
GETTEXT_KEYWORDS = (
    "-k", "_",
    "-k", "gettext",
    "-k", "gettext_noop",
    "-k", "ngettext",
    "-k", "_translate",
    "-k", "_ngettext",
)

# ---------------------------------------------------------------------------
# Extraction strategies
# Стратегии экстракции
# ---------------------------------------------------------------------------

def _extract_ast(source_path, pot_path):
    """Strategy 1: built-in AST extractor (never fails on valid Python)."""
    try:
        count = _pot.extract(source_path, pot_path)
    except (OSError, SyntaxError, ValueError) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    return True, f"AST: {count} entries"

def _extract_pygettext(source_path, pot_path):
    """Strategy 2: bundled pygettext.py (optional file)."""
    argv = [*GETTEXT_KEYWORDS, "-o", pot_path, source_path]
    success, message = _proc.run_tool(PYGETTEXT, argv, pot_path)
    return success, f"pygettext: {message}"

_STRATEGIES = (
    ("AST", _extract_ast),
    ("pygettext", _extract_pygettext),
)

# ---------------------------------------------------------------------------
# Unified extraction dispatcher
# Единый диспетчер экстракции
# ---------------------------------------------------------------------------

def extract_pot(source_path, pot_path):
    """Extract translatable strings into ``pot_path``.

    Each strategy must both report success *and* produce a file containing
    at least one real entry; an empty or header-only template is rejected so
    that the next strategy gets a chance.

    :return: ``(success: bool, message: str, method: str)``
    """
    errors = []
    for name, strategy in _STRATEGIES:
        success, message = strategy(source_path, pot_path)
        if success and os.path.isfile(pot_path):
            count = _pot.count_entries(pot_path)
            if count:
                return True, f"{message} ({count} entries)", name
            errors.append(f"{name}: produced 0 entries")
        else:
            errors.append(message)
    return False, "\n".join(errors), "none"

# ---------------------------------------------------------------------------
# UI helpers
# Вспомогательные функции интерфейса
# ---------------------------------------------------------------------------

def _report_ok(text):
    """Non-blocking success feedback: status bar, falling back to a dialog."""
    try:
        app.msg_status(text.replace("\n", " "))
    except Exception:  # pylint: disable=broad-except
        app.msg_box(text, app.MB_OK + app.MB_ICONINFO)

def _report_error(text):
    """Blocking error feedback."""
    app.msg_box(text, app.MB_OK + app.MB_ICONERROR)

def _pick_file(save, initial, folder, caption, mask):
    """Wrap ``app.dlg_file`` so every handler uses the same argument order."""
    return app.dlg_file(save, initial, folder, _("%s files") % caption + "|" + mask)

# ---------------------------------------------------------------------------
# Command class
# Класс Command
# ---------------------------------------------------------------------------

class Command:
    """Menu handlers referenced by install.inf.

    Methods referenced by install.inf.
    Методы, на которые ссылается install.inf.
    """

    # -- Create POT --------------------------------------------------------

    def cmd_create_pot(self):
        """Extract translatable strings from the current editor file.

        Извлекает переводимые строки из текущего файла.
        """
        # ed.get_filename() is deprecated; use ed.path property instead
        filename = app.ed.path if hasattr(app.ed, 'path') else app.ed.get_filename()
        if not filename:
            _report_error(_("Please save the file first."))
            return

        default_pot = os.path.splitext(filename)[0] + ".pot"
        out_path = _pick_file(
            False, default_pot, os.path.dirname(filename),
            _("POT"), "*.pot")
        if not out_path:
            return

        success, message, method = extract_pot(filename, out_path)
        if success:
            _report_ok(_("POT file created: %s (%s)") % (out_path, method))
        else:
            _report_error(_("Extraction failed:\n%s") % message)

    # -- Merge PO ---------------------------------------------------------

    def cmd_merge_po(self):
        """Merge a .pot template into an existing .po file.

        Объединяет шаблон .pot с существующим .po файлом.
        """
        pot_path = _pick_file(True, "", "", _("POT"), "*.pot")
        if not pot_path:
            return

        po_path = _pick_file(
            True, "", os.path.dirname(pot_path), _("PO"), "*.po")
        if not po_path:
            return

        success, message, method = _po.merge_po(po_path, pot_path)
        if success:
            _report_ok(_("PO file updated: %s (%s)") % (po_path, method))
        else:
            _report_error(_("Merge failed:\n%s") % message)

    # -- Update PO (extract + merge) --------------------------------------

    def cmd_update_po(self):
        """Extract strings from a source file and merge them into a .po.

        Экстрагирует строки из исходного файла и объединяет их с .po.
        """
        src_path = _pick_file(True, "", "", _("Source"), "*.py")
        if not src_path:
            return

        src_dir = os.path.dirname(src_path)
        src_base = os.path.splitext(os.path.basename(src_path))[0]

        po_path = _pick_file(True, "", src_dir, _("PO"), "*.po")
        if not po_path:
            return

        default_pot = os.path.join(src_dir, src_base + ".pot")
        pot_path = _pick_file(False, default_pot, src_dir, _("POT"), "*.pot")
        if not pot_path:
            return

        success, message, method = extract_pot(src_path, pot_path)
        if not success:
            _report_error(_("Extraction failed:\n%s") % message)
            return

        success, merge_message, merge_method = _po.merge_po(po_path, pot_path)
        if not success:
            _report_error(_("Merge failed:\n%s") % merge_message)
            return

        _report_ok(
            _("PO file updated: %s (extract=%s, merge=%s)")
            % (po_path, method, merge_method))

    # -- Compile MO -------------------------------------------------------

    def cmd_compile_mo(self):
        """Compile a .po file into a .mo file.

        Компилирует .po файл в .mo файл.
        """
        po_path = _pick_file(True, "", "", _("PO"), "*.po")
        if not po_path:
            return

        default_mo = os.path.splitext(po_path)[0] + ".mo"
        mo_path = _pick_file(
            False, default_mo, os.path.dirname(po_path), _("MO"), "*.mo")
        if not mo_path:
            return

        success, message, method = _po.compile_mo(po_path, mo_path)
        if success:
            _report_ok(_("MO file compiled: %s (%s)") % (mo_path, method))
        else:
            _report_error(_("msgfmt failed:\n%s") % message)
