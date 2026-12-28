#! bin/bash
xgettext \
    --language=Python \
    --keyword=_ \
    --from-code=UTF-8 \
    --package-name=cuda_i18n_toolchain \
    --package-version=1.0 \
    --output=cuda_i18n_toolchain.pot \
    cuda_i18n_toolchain.py
