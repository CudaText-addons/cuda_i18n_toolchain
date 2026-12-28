# cuda_i18n_toolchain — refactor notes / заметки о рефакторинге

> This document explains **why** the plugin was restructured. It is not a user
> manual — see `docs/DOCUMENTATION.md` for that. Every change below is
> paired with the problem it fixed, so future maintainers can judge whether
> a given decision still applies.
>
> Этот документ объясняет **почему** плагин был переработан. Это не
> пользовательское руководство — см. `docs/DOCUMENTATION.md`. Каждое
> изменение ниже сопровождено описанием проблемы, которую оно решило,
> чтобы будущие сопровождающие могли оценить, актуально ли решение.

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

---

# Русский

## Объём рефакторинга

Рефакторинг затронул каждый файл плагина. Целью было не добавление
функций, а устранение четырёх классов скрытых дефектов:

1. **перекрытие стандартной библиотеки** — встроенный `gettext.py` молча
   ломал чужой код;
2. **тихая потеря данных** — множественные сообщения пропадали из шаблонов;
3. **ложные ошибки** — валидные шаблоны отвергались из-за дефекта счётчика;
4. **жёсткие зависимости** — слияние требовало GNU gettext даже на Windows.

Плагин по-прежнему предоставляет те же четыре команды меню. Пользователь
не замечает разницы, кроме того, что раньше не работало — теперь работает.

---

## 1. Удалён мёртвый код: `gettext.py`, `makelocalealias.py`

**Проблема.** `gettext.py` был копией модуля стандартной библиотеки и
никогда не импортировался плагином. `makelocalealias.py` — служебный
скрипт CPython для генерации `locale_alias`, без роли в рантайме.

**Почему это важно.** Старый `_run_module_main()` делал:

```python
sys.path.insert(0, PLUGIN_DIR)   # никогда не восстанавливалось
```

После первого извлечения каталог плагина оставался в начале `sys.path` до
конца сессии CudaText. Любой последующий `import gettext` в редакторе —
включая импорты из других плагинов — разрешался во встроенную копию, а не
в стандартную библиотеку. Копия была заморожена на версии CPython, с
которой снята, и не видела поздних исправлений.

**Что изменилось.** Оба файла удалены. `sys.path` теперь управляется через
`_proc.plugin_path()` (см. §2). Если коду плагина нужен `gettext`, он
импортирует настоящий.

---

## 2. `sys.path` восстанавливается, встроенные модули вычищаются из кеша

**Проблема.** Старый in-process раннер добавлял каталог плагина в `sys.path`
через `insert(0, ...)` и никогда его не убирал. Импортированные модули
также навсегда оставались в `sys.modules`, поэтому состояние уровня модуля
в `pygettext` / `msgfmt` протекало между вызовами.

**Почему это важно.** Два разных дефекта:

- **перекрытие** — каталог плагина на позиции 0 выигрывал у стандартной
  библиотеки при любом последующем импорте в процессе CudaText;
- **утечка состояния** — `msgfmt.MESSAGES` был словарём уровня модуля,
  поэтому вторая компиляция в той же сессии наследовала записи первой и
  создавала `.mo` со старыми сообщениями.

**Что изменилось.** `_proc.plugin_path()` — контекстный менеджер. При
выходе он:

1. убирает каталог плагина из `sys.path`;
2. удаляет из `sys.modules` все модули, импортированные из каталога
   плагина.

Используется `sys.path.append()` (не `insert(0, ...)`), чтобы стандартная
библиотека всегда выигрывала. `msgfmt.py` переписан так, чтобы не держать
изменяемого состояния уровня модуля (см. §7).

---

## 3. AST-экстрактор стал основной стратегией

**Проблема.** Старый порядок: `pygettext → in-process pygettext → AST`.
AST-экстрактор — единственный, кто корректно обрабатывает плюральные
формы — запускался только если обе попытки `pygettext` провалились.

**Почему это важно.** `pygettext` распознаёт `ngettext` как ключевое слово,
но **не генерирует блоки `msgid_plural`** — даже когда `ngettext` и
`_ngettext` переданы через `-k`. Плюральный вызов либо:

- полностью исчезал из шаблона, либо
- превращался в две несвязанные одиночные записи `msgid`.

Это документированное поведение (см. PyMOTW) — ограничение `pygettext`, а
не отсутствующий флаг командной строки. Любой проект, полагавшийся на
`pygettext` для извлечения плюральных форм, молча терял данные.

**Что изменилось.** Порядок инвертирован:

```
1. AST-экстрактор  (доступен всегда, корректные плюральные формы)
2. pygettext.py    (резервный, запускается через run_tool)
```

`pygettext.py` теперь **опциональный** файл. Плагин полностью работает без
него. Он по-прежнему пробуется при наличии — потому что ловит некоторые
строки, которые AST-обходчик намеренно игнорирует — но больше не может
перекрыть успешный проход AST.

---

## 4. Вывод POT корректен для плюральных форм

**Проблема.** Старый писатель POT генерировал единственную строку
`msgstr[0] ""` для плюральных записей и полностью опускал заголовок
`Plural-Forms`.

**Почему это важно.** `.po` файл, созданный из такого шаблона, не мог быть
разобран `msgfmt`: для плюральной записи корректный `.po` требует один слот
`msgstr[]` на каждую плюральную форму, объявленную в `Plural-Forms`. Файл
только с `msgstr[0]` и без заголовка отвергался, либо создавал `.mo`, в
котором вызовы `ngettext()` каждый раз уходили в fallback-ветку.

**Что изменилось.** Писатель теперь генерирует:

- `msgid` + `msgid_plural`;
- два слота `msgstr[]` (соглашение GNU `xgettext` для
  языко-нейтрального шаблона — переводчик заполняет больше слотов в
  зависимости от `Plural-Forms` своего языка);
- заглушку `Plural-Forms: nplurals=INTEGER; plural=EXPRESSION;` в
  заголовке.

---

## 5. Подсчёт записей — структурный

**Проблема.** `_count_entries()` сканировал файл построчно в поисках
`msgid ` и явно пропускал `msgid ""`.

**Почему это важно.** Многострочная запись выглядит так:

```po
msgid ""
"first part "
"second part"
```

Счётчик видел `msgid ""` в первой строке, пропускал её, затем пропускал
строки-продолжения (они начинаются с `"`, а не с `msgid`). Результат —
**ноль записей** для полностью валидного шаблона, из-за чего
`extract_pot()` отвергал вывод Стратегии 1 (AST или pygettext) и переходил
к следующей стратегии. Следствие: каждое многострочное сообщение вызывало
лишний прогон, а барьер «0 entries» становился источником ложных ошибок.

**Что изменилось.** `_pot.iter_entries()` — небольшой автомат по файлу.
Он:

- собирает значения `msgid` / `msgid_plural` из строк-продолжений;
- понимает `msgctxt`;
- является единственной реализацией, используемой и `count_entries()`, и
  чисто-питоновским слиянием (см. §6).

Многострочные записи теперь считаются правильно, поэтому Стратегия 1
успевает с первого прохода.

---

## 6. У `msgmerge` есть резервная реализация на чистом Python

**Проблема.** Шаг слияния вызывал `subprocess.run(["msgmerge", ...])` без
резерва. На системах без GNU gettext (типичный случай — чистая установка
Windows) команды «Update PO from source» и «Merge PO file» падали.

**Почему это важно.** Весь смысл встроенных `msgfmt.py` и AST-экстрактора
— в том, что плагин работает без GNU gettext. Шаг слияния был единственным
местом, нарушавшим это обещание — а это самый частый сценарий в работе
переводчика.

**Что изменилось.** `_po.merge_po()` пробует две реализации:

1. `_merge_with_msgmerge()` — GNU `msgmerge`, когда `shutil.which()` его
   находит. Наивысшее качество: fuzzy-флаги, маркеры устаревших записей,
   комментарии с локациями.
2. `_merge_pure()` — консервативный fallback на чистом Python. Он:
   - сохраняет существующие записи **дословно** (комментарии, форматирование);
   - добавляет новые записи из шаблона без перевода;
   - сохраняет записи, которых больше нет в шаблоне.

Fallback **не помечает** fuzzy-записи и теряет устаревшие блоки `#~`. Если
`msgmerge` доступен — он всегда предпочитается; fallback существует для
случая, когда его нет.

---

## 7. `msgfmt.py`: без состояния уровня модуля, диспетчеризация вместо if/elif

**Проблема.** Вендоренный `msgfmt.py` имел:

- аккумулятор уровня модуля `MESSAGES = {}`;
- длинную цепочку `if / elif line.startswith(...)` внутри `make()`.

**Почему это важно.**

- **Состояние**: `MESSAGES` накапливался между вызовами и не сбрасывался,
  поэтому вторая компиляция в том же интерпретаторе записывала `.mo`,
  содержащий записи из обоих PO-файлов.
- **Ветвистость**: цепочка `if / elif` в `make()` превышала pylint-лимит
  `max-branches` и требовала локального `disable`. Подавление скрывало
  реальную сложность — каждое новое ключевое слово продвигало функцию
  дальше за порог без видимого сигнала.

**Что изменилось.** `msgfmt.py` переписан:

- `parse_po()` возвращает свежий словарь; аккумулятора уровня модуля нет.
  Два прогона в одном интерпретаторе не могут заразить друг друга.
- Кортеж `_KEYWORDS` + словарь `_HANDLERS` диспетчеризуют четыре
  ключевых слова `.po` (`msgctxt`, `msgid_plural`, `msgid`, `msgstr`).
  Локального `# pylint: disable=too-many-branches` больше нет; парсер —
  это автомат, а не цепочка.
- `write_mo()` — публичная функция, поэтому `_po.compile_mo()` может
  вызвать её in-process, не проходя через `main()`.

---

## 8. Один раннер инструментов вместо двух

**Проблема.** Логика «сначала внешний, потом in-process» была продублирована:
в `_try_external_python` / `_try_inprocess_pygettext` и в
`_compile_mo_impl`. Две реализации со временем разошлись.

**Почему это важно.** Исправление, применённое к пути pygettext (например,
восстановление `sys.path`), не применялось к пути msgfmt, и наоборот. Два
пути для одной операции — это два места, где можно допустить ошибку.

**Что изменилось.** Оба идут через `_proc.run_tool(script_name, argv,
output_path)`. Он:

1. проверяет, что скрипт существует;
2. пробует внешний интерпретатор Python (`find_python()`);
3. откатывается к `_run_in_process()`;
4. объединяет оба сообщения об ошибке, если не работает ни один.

`find_python()` и гигиена `sys.path` (§2) живут ровно в одном месте.

---

## 9. Без двойного запуска `pygettext`

**Проблема.** `extract_pot()` вызывал pygettext-стратегию дважды: как
`_try_external_python` и как `_try_inprocess_pygettext` — отдельными
элементами кортежа `_STRATEGIES`.

**Почему это важно.** На системе с внешним Python in-process попытка после
внешней — чистая нагрузка. На системе без него внешняя попытка — чистая
нагрузка. Плюс в более ранней версии два пути использовали разные списки
ключевых слов — они уже разошлись.

**Что изменилось.** `run_tool()` выполняет ровно одну внешнюю попытку и одну
in-process попытку, и сообщает обе ошибки вместе. Список стратегий теперь:

```
("AST",       _extract_ast),
("pygettext", _extract_pygettext),
```

а `_extract_pygettext` делегирует в `run_tool` — сам он не разделяет
внешний/in-process.

---

## 10. `get_translation` соответствует реализации хоста

**Проблема.** Старый код:

```python
try:
    from cudax_lib import get_translation
    _ = get_translation(__file__)
except ImportError:
    def _(s): return s
```

Три проблемы:

- `cudax_lib` может вовсе не экспортировать `get_translation` — тогда
  `try/except` молча откатывается к функции-тождеству, и плагин никогда не
  переводит сам себя, даже при наличии `.mo`;
- даже когда `cudax_lib` доступен, реализация хоста (согласно
  Alexey-T/CudaText#2901) ищет в **двух** каталогах —
  `APP_DIR_DATA/langpy`, затем `plug_dir/lang` — а fallback плагина не
  искал ни в одном;
- fallback не читал активный язык из `app.app_proc(app.PROC_GET_LANG)`,
  поэтому не мог следовать настройке языка интерфейса CudaText.

**Что изменилось.** `_i18n.get_translation()`:

1. предпочитает `cudax_lib.get_translation()`, когда хост его предоставляет;
2. иначе выполняет документированный поиск по двум каталогам
   (`langpy` → `lang`);
3. читает активный язык через `PROC_GET_LANG`;
4. возвращает функцию-тождество только как последнее средство.

Раскладка каталогов `lang/<lang>/LC_MESSAGES/<domain>.mo` не изменилась;
добавлен путь `langpy/` и корректный источник языка.

---

## 11. Обратная связь при успехе неблокирующая

**Проблема.** Каждая успешная операция открывала модальный диалог.

**Почему это важно.** Сценарий «Update PO from source» — самое частое
повторяемое действие в сессии перевода. Заставлять пользователя закрывать
модальное окно после каждого извлечения превращает двухсекундную операцию
в трёхсекундную — двадцать лишних кликов в рабочий день.

**Что изменилось.** `_report_ok()` использует `app.msg_status()` — строку
состояния, которая исчезает сама. Если `msg_status` недоступен (старые
версии CudaText), происходит откат к `msg_box()`. Ошибки по-прежнему идут
через `msg_box()`, потому что проваленное слияние должно быть подтверждено.

---

## Исправленные дефекты

Три дефекта, о которых сообщалось в предыдущей версии, теперь покрыты
перечисленными изменениями:

| # | Дефект | Где исправлено |
| --- | --- | --- |
| 1 | `_translate` / `_ngettext` отсутствовали во флагах `-k` | `GETTEXT_KEYWORDS` в `__init__.py` |
| 2 | `name == ("ngettext","_ngettext")` сравнивал `str` с `tuple` | `_collect_messages` использует `in (...)` |
| 3 | `pygettext` завершался с кодом 0 и 0 записями, блокируя AST-fallback | `_count_entries` заменён на структурный `_pot.count_entries()` |

---

## Известные ограничения

- **`pygettext` не умеет плюральные формы.** Именно поэтому он больше не
  основная стратегия. Если полагаетесь на `pygettext` для расширенного
  охвата — проверяйте его вывод на плюральных вызовах.
- **Слияние на чистом Python не помечает fuzzy-записи.** Установите GNU
  gettext, если зависит от обработки `#, fuzzy`.
- **`install.inf` по-прежнему объявляет `api=1.0.200`.** Повышайте только
  после проверки текущего уровня API хоста.
- **`pygettext.py` не поставляется.** Скопируйте его из
  `CPython/Tools/i18n/pygettext.py`, если нужен резервный экстрактор.
  Плагин сообщает о нём как `not found (optional)` и работает дальше.
