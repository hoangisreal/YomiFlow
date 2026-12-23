# Third-party notices

The installers also carry `THIRD_PARTY_LICENSES.txt`, generated at build time by
`desktop/scripts/third_party_licenses.py`: the licence of every Python package, the CPython runtime,
the JavaScript and the Rust crates they bundle, the C libraries compiled into them (OpenSSL, SQLite,
libffi, Expat, XZ, bzip2, zstd, zlib, mpdecimal, libedit, ncurses, libuuid, libxml2, libxslt,
libiconv), the PyInstaller bootloader and, in the Linux AppImage, GTK and WebKitGTK (LGPL). Texts a
package does not ship itself are kept in `desktop/licenses/`. The source of the LGPL libraries (GTK, WebKitGTK and
their libraries in the AppImage; lxml's libiconv) is attached to each release as
`YomiFlow_v<version>_Linux_x64_LGPL-sources.tar` (`desktop/scripts/lgpl_sources.py`). This file covers what the
source tree itself contains.

## Literata (variable, normal) and Be Vietnam Pro 400/500/600 — `desktop/app/src/assets/fonts/`
Bundled as woff2 subsets (latin, latin-ext, vietnamese) so the desktop app needs no network for fonts.
Taken unmodified from the Fontsource npm packages `@fontsource-variable/literata` 5.3.1 and
`@fontsource/be-vietnam-pro` 5.3.1 (not added as dependencies). Sources: https://github.com/googlefonts/literata ·
https://github.com/bettergui/BeVietnamPro

Copyright 2017 The Literata Project Authors · Copyright 2021 The Be Vietnam Pro Project Authors.
Licensed under the SIL Open Font License, Version 1.1; the full license text sits next to the fonts
(`OFL-Literata.txt`, `OFL-BeVietnamPro.txt`).

## Liberation Serif and Open Sans (Regular/Italic/Bold/BoldItalic TTF) — `src/yomiflow/content/epub/bundled_fonts/`
Bundled unmodified as EPUB 3.0 Core Media Type TrueType fonts with full Vietnamese glyph coverage
for optional embedding during EPUB export (ADR-0022).

- Liberation Serif: Digitized data copyright (c) 2010 Google Corporation with Reserved Font Arimo,
  Tinos and Cousine; copyright (c) 2012 Red Hat, Inc. with Reserved Font Name Liberation.
- Open Sans: Copyright 2020 The Open Sans Project Authors (https://github.com/googlefonts/opensans).

Licensed under the SIL Open Font License, Version 1.1; full license texts sit next to the fonts
(`OFL-LiberationSerif.txt`, `OFL-OpenSans.txt`).

## LobeHub Icons 1.107.0 — `desktop/app/src/assets/providers/`
Monochrome provider logos from the npm package `@lobehub/icons-static-svg` 1.107.0
(https://github.com/lobehub/lobe-icons), with their inline `style`, `width`, `height` and `<title>`
removed so they pass the app's Content Security Policy and follow its theme. The logos are trademarks
of their respective owners, shown only to identify each provider; no affiliation or endorsement is
implied. Anthropic and Google logos are not included (their brand guidelines require permission).

MIT License — Copyright (c) 2023 LobeHub

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
associated documentation files (the "Software"), to deal in the Software without restriction,
including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense,
and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so,
subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
