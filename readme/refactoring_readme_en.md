# cuda_i18n_toolchain — refactor notes

Author: ashed <craysy@gmail.com>
Plugin homepage: https://github.com/ashed/cuda_i18n_toolchain/
License: MIT

> This document explains **why** the plugin was restructured. It is not a user
> manual — see `docs/DOCUMENTATION.md` for that. Every change below is
> paired with the problem it fixed, so future maintainers can judge whether
> a given decision still applies.

**Version:** 2.0 · **License:** MIT · **Author:** ashed `<ashed@ashed.com>`

---

# English

## Scope

The refactor touched every file in the plugin. The goal was not to add
features but to remove four classes of latent bug:

1. **stdlib shadowing** — a bundled `gettext.py` silently broke other code;
2. **silent data loss** — plural messages were dropped from templates;
3. **false failures** — valid templates were rejected by a buggy counter;
4. **hard dependencies** — merging required GNU gettext even on Windows.

The plugin still exposes the same four menu commands. Users see no
difference except that things that used to fail now work.

---

## 1. Dead code removed: `gettext.py`, `makelocalealias.py`

**Problem.** `gettext.py` was a copy of the standard library module and was
never imported by the plugin. `makelocalealias.py` was a CPython maintenance
script for generating `locale_alias`, with no runtime role.

**Why it mattered.** The old `_run_module_main()` did:

```python
sys.path.insert(0, PLUGIN_DIR)   # never restored
```

After the first extraction, the plugin directory sat at the front of
`sys.path` for the rest of the CudaText session. Any subsequent `import
gettext` in the editor — including from other plugins — resolved to the
bundled copy, not the stdlib. That copy was frozen at whatever CPython
version it was taken from and could not see later stdlib fixes.

**What changed.** Both files are deleted. `sys.path` is now handled by
`_proc.plugin_path()` (see §2). If plugin code needs `gettext`, it imports
the real one.

---

## 2. `sys.path` is restored, and bundled modules are un-cached

**Problem.** The old in-process runner added the plugin directory to
`sys.path` with `insert(0, ...)` and never removed it. Imported modules
also stayed cached in `sys.modules` forever, so module-level state in
`pygettext` / `msgfmt` leaked between calls.

**Why it mattered.** Two separate bugs:

- **shadowing** — the plugin directory, at position 0, won over the standard
  library for every subsequent import in the CudaText process;
- **state leakage** — `msgfmt.MESSAGES` was a module-level dict, so a second
  compilation in the same session inherited the first one's entries and
  produced `.mo` files with stale messages.

**What changed.** `_proc.plugin_path()` is a context manager. On exit it:

1. removes the plugin directory from `sys.path`;
2. evicts every module that was newly imported from the plugin directory
   from `sys.modules`.

`sys.path.append()` (not `insert(0, ...)`) is used so the standard library
always wins. `msgfmt.py` was rewritten to hold no module-level mutable state
(see §7).

---

## 3. The AST extractor is now the primary strategy

**Problem.** The old order was `pygettext → in-process pygettext → AST`. The
AST extractor, which is the only one that handles plurals correctly, was
reached only if both `pygettext` attempts failed.

**Why it mattered.** `pygettext` recognises `ngettext` as a keyword but
**does not emit `msgid_plural` blocks** — even when `ngettext` and
`_ngettext` are passed via `-k`. A plural call either:

- disappeared from the template entirely, or
- degraded into two unrelated singular `msgid` entries with no relationship.

This is documented behaviour (see PyMOTW) — a `pygettext` limitation, not a
missing command-line flag. Every project that relied on `pygettext` for
plural extraction was silently losing data.

**What changed.** The order is inverted:

```
1. AST extractor   (always available, correct plurals)
2. pygettext.py    (optional fallback, run through run_tool)
```

`pygettext.py` is now an **optional** file. The plugin works fully without
it. It is still tried when present, because it catches some strings the AST
walker deliberately ignores — but it can no longer override a successful AST
run.

---

## 4. POT output is plural-correct

**Problem.** The old POT writer emitted a single `msgstr[0] ""` line for
plural entries and omitted the `Plural-Forms` header entirely.

**Why it mattered.** A `.po` file produced from such a template could not be
parsed by `msgfmt`: for a plural entry, a well-formed `.po` requires one
`msgstr[]` slot per plural form declared in `Plural-Forms`. A file with only
`msgstr[0]` and no header was rejected or produced a `.mo` whose `ngettext()`
lookups fell through to the fallback branch on every call.

**What changed.** The writer now emits:

- `msgid` + `msgid_plural`;
- two `msgstr[]` slots (the GNU `xgettext` convention for a language-neutral
  template — translators fill more slots based on their language's
  `Plural-Forms`);
- a `Plural-Forms: nplurals=INTEGER; plural=EXPRESSION;` placeholder in the
  header.

---

## 5. Entry counting is structural

**Problem.** `_count_entries()` scanned line-by-line for `msgid ` and
explicitly skipped `msgid ""`.

**Why it mattered.** A multi-line entry is written as:

```po
msgid ""
"first part "
"second part"
```

The counter saw `msgid ""` on the first line, skipped it, then skipped the
continuation lines (they start with `"`, not `msgid`). The result was **zero
entries** for a perfectly valid template — so `extract_pot()` rejected the
output of Strategy 1 (AST or pygettext) and fell through to the next
strategy. Effect: every multi-line message forced an unnecessary re-run, and
the "0 entries" barrier became a source of false failures.

**What changed.** `_pot.iter_entries()` is a small state machine over the
file. It:

- assembles `msgid` / `msgid_plural` values from continuation lines;
- understands `msgctxt`;
- is the single implementation used by both `count_entries()` and the
  pure-Python merge (see §6).

Multi-line entries now count correctly, so Strategy 1 succeeds on the first
pass.

---

## 6. `msgmerge` has a pure-Python fallback

**Problem.** The merge step called `subprocess.run(["msgmerge", ...])` with
no fallback. On systems without GNU gettext (a bare Windows install is the
common case), "Update PO from source" and "Merge PO file" failed outright.

**Why it mattered.** The whole point of bundling `msgfmt.py` and the AST
extractor is that the plugin works without GNU gettext. The merge step was
the one place that violated this promise — the most-used workflow in a
translator's day required an external tool.

**What changed.** `_po.merge_po()` tries two implementations:

1. `_merge_with_msgmerge()` — GNU `msgmerge`, when `shutil.which()` finds it.
   Highest quality: fuzzy flags, obsolete markers, location comments.
2. `_merge_pure()` — conservative pure-Python fallback. It:
   - keeps existing entries **verbatim** (comments, formatting);
   - appends new template entries untranslated;
   - keeps entries that are no longer in the template.

The fallback does **not** mark fuzzy entries and it drops obsolete `#~`
blocks. When `msgmerge` is available it is always preferred — the fallback
exists for the case where it is not.

---

## 7. `msgfmt.py`: no module-level state, dispatch table instead of if/elif

**Problem.** The vendored `msgfmt.py` had:

- a module-level `MESSAGES = {}` accumulator;
- a long `if / elif line.startswith(...)` chain inside `make()`.

**Why it mattered.**

- **State**: `MESSAGES` was populated across calls and never reset, so a
  second compile in the same interpreter wrote a `.mo` containing entries
  from both PO files.
- **Branchiness**: the `if / elif` chain in `make()` exceeded pylint's
  `max-branches` and required a scoped disable. The disable hid real
  complexity — each new keyword would push the function further past the
  threshold with no visible signal.

**What changed.** `msgfmt.py` was rewritten:

- `parse_po()` returns a fresh dict; no module-level accumulator. Two runs
  in one interpreter cannot contaminate each other.
- `_KEYWORDS` tuple + `_HANDLERS` dict dispatch the four `.po` keywords
  (`msgctxt`, `msgid_plural`, `msgid`, `msgstr`). The scoped
  `# pylint: disable=too-many-branches` is gone; the parser is a state
  machine, not a chain.
- `write_mo()` is a public function, so `_po.compile_mo()` can call it
  in-process without going through `main()`.

---

## 8. One tool runner instead of two

**Problem.** The external-then-in-process dance was duplicated: once in
`_try_external_python` / `_try_inprocess_pygettext`, once in
`_compile_mo_impl`. The two implementations drifted apart over time.

**Why it mattered.** A fix applied to the pygettext path (e.g. restoring
`sys.path`) was not applied to the msgfmt path, and vice versa. Two paths
for the same operation is two places to introduce a bug.

**What changed.** Both go through `_proc.run_tool(script_name, argv,
output_path)`. It:

1. checks the script exists;
2. tries an external Python interpreter (`find_python()`);
3. falls back to `_run_in_process()`;
4. combines both error messages if neither works.

`find_python()` and the `sys.path` hygiene (§2) live in exactly one place.

---

## 9. No double `pygettext` execution

**Problem.** `extract_pot()` invoked the pygettext strategy twice in a row:
once as `_try_external_python`, once as `_try_inprocess_pygettext` — as
separate strategies in the `_STRATEGIES` tuple.

**Why it mattered.** On a system with an external Python, the in-process
attempt after the external one was pure overhead. On a system without one,
the external attempt was pure overhead. And the two paths used different
keyword lists in an earlier version — they had already drifted.

**What changed.** `run_tool()` performs exactly one external attempt and one
in-process attempt, and reports both failures together. The strategy list is
now:

```
("AST",       _extract_ast),
("pygettext", _extract_pygettext),
```

and `_extract_pygettext` delegates to `run_tool` — it does not attempt the
external/in-process split itself.

---

## 10. `get_translation` matches the host implementation

**Problem.** The old code did:

```python
try:
    from cudax_lib import get_translation
    _ = get_translation(__file__)
except ImportError:
    def _(s): return s
```

Three issues:

- `cudax_lib` may not export `get_translation` at all — the `try/except` then
  silently falls through to an identity function, so the plugin never
  translates itself even when a `.mo` is present;
- even when `cudax_lib` is present, the host's implementation (per
  Alexey-T/CudaText#2901) searches **two** directories —
  `APP_DIR_DATA/langpy` then `plug_dir/lang` — while the plugin's fallback
  searched none;
- the fallback did not read the active language from
  `app.app_proc(app.PROC_GET_LANG)`, so it could not follow CudaText's UI
  language setting.

**What changed.** `_i18n.get_translation()`:

1. prefers `cudax_lib.get_translation()` when the host provides it;
2. otherwise runs the documented dual-directory search
   (`langpy` → `lang`);
3. reads the active language via `PROC_GET_LANG`;
4. returns an identity function only as the last resort.

The catalogue layout in `lang/<lang>/LC_MESSAGES/<domain>.mo` is unchanged;
what was added is the `langpy/` search path and the correct language
source.

---

## 11. Success feedback is non-blocking

**Problem.** Every successful operation opened a modal dialog.

**Why it mattered.** The "Update PO from source" workflow is the most
frequently repeated action in a translation session. Forcing the user to
dismiss a modal after every extraction turns a two-second operation into a
three-second one — twenty extra clicks per working day.

**What changed.** `_report_ok()` uses `app.msg_status()` — a status-bar line
that disappears on its own. If `msg_status` is not available (older
CudaText), it falls back to `msg_box()`. Errors still use `msg_box()`,
because a failed merge must be acknowledged.

---

## Bugs fixed

Three bugs reported against the previous version, all now covered by the
changes above:

| # | Bug | Fixed in |
| --- | --- | --- |
| 1 | `_translate` / `_ngettext` missing from `-k` flags | `GETTEXT_KEYWORDS` in `__init__.py` |
| 2 | `name == ("ngettext","_ngettext")` compared `str` to `tuple` | `_collect_messages` uses `in (...)` |
| 3 | `pygettext` exited 0 with 0 entries, blocking the AST fallback | `_count_entries` replaced by structural `_pot.count_entries()` |

---

## Known limitations

- **`pygettext` cannot emit plurals.** That is why it is no longer the
  primary strategy. If you rely on `pygettext` for extra coverage, verify
  its output for plural calls.
- **The pure-Python merge does not mark fuzzy entries.** Install GNU gettext
  if you depend on `#, fuzzy` handling.
- **`install.inf` still declares `api=1.0.200`.** Raise it only after
  checking the host's current API level.
- **`pygettext.py` is not bundled.** Copy it from
  `CPython/Tools/i18n/pygettext.py` if you want the fallback extractor. The
  plugin reports it as `not found (optional)` and moves on cleanly.
