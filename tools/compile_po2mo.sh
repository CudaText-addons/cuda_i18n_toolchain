#!/bin/sh
# Compile every .po file under lang/ into a sibling .mo file.
#
# Скомпилировать все .po файлы в lang/ в .mo рядом с ними.
#
# Uses the bundled msgfmt.py so no GNU gettext installation is required.
# Использует встроенный msgfmt.py, установка GNU gettext не нужна.

set -eu

cd "$(dirname "$0")"

PYTHON=${PYTHON:-python3}

for po in lang/*/*.po; do
    [ -e "$po" ] || continue
    mo=${po%.po}.mo
    echo "compiling $po -> $mo"
    "$PYTHON" msgfmt.py -o "$mo" "$po"
done
