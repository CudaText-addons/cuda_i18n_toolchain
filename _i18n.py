# -*- coding: utf-8 -*-
"""Self-translation helper for the i18n Toolchain plugin.

Lookup order for a plugin's ``.mo`` catalogue (first hit wins):

    1. ``<app data>/langpy/<lang>/LC_MESSAGES/<plugin>.mo``
    2. ``<plugin dir>/lang/<lang>/LC_MESSAGES/<plugin>.mo``

The first location lets a translator drop a catalogue into the editor's data
folder without touching the plugin, so plugin updates cannot wipe the
translation.  The second keeps the catalogue next to the plugin for portable
installations.

The active language comes from ``app.app_proc(app.PROC_GET_LANG)`` rather
than from ``LANGUAGE``/``LANG``, because CudaText lets the user pick a UI
language that need not match the process locale.

If ``cudax_lib`` is available its implementation is preferred, so the plugin
follows host upgrades automatically; otherwise the local implementation
below is used, and an identity function is returned if nothing can be found.
"""

_IDENTITY = str

def _load_cudax(plug_file):
    """Try the host helper first; return ``None`` when it is unavailable."""
    try:
        from cudax_lib import get_translation  # pylint: disable=import-outside-toplevel
    except Exception:  # pylint: disable=broad-except
        return None
    try:
        translator = get_translation(plug_file)
    except Exception:  # pylint: disable=broad-except
        return None
    return translator if callable(translator) else None

def _load_local(plug_file):
    """Fallback implementation; return ``None`` when no catalogue exists."""
    import gettext  # stdlib -- safe now that the plugin ships no gettext.py
    import os

    try:
        import cudatext as app
        language = app.app_proc(app.PROC_GET_LANG, "")
        data_dir = app.app_path(app.APP_DIR_DATA)
    except Exception:  # pylint: disable=broad-except
        return None

    plug_dir = os.path.dirname(os.path.abspath(plug_file))
    domain = os.path.basename(plug_dir)
    search_dirs = [
        os.path.join(data_dir, "langpy"),
        os.path.join(plug_dir, "lang"),
    ]

    for locale_dir in search_dirs:
        candidate = os.path.join(
            locale_dir, language, "LC_MESSAGES", domain + ".mo")
        if not os.path.isfile(candidate):
            continue
        try:
            translator = gettext.translation(
                domain, locale_dir, languages=[language])
        except (OSError, ValueError):
            continue
        return translator.gettext

    return None

def get_translation(plug_file):
    """Return a translation callable for ``plug_file``.

    Never raises: an identity function is returned as the last resort, so a
    broken or missing catalogue can never break the plugin.
    """
    for loader in (_load_cudax, _load_local):
        translator = loader(plug_file)
        if translator is not None:
            return translator
    return _IDENTITY
