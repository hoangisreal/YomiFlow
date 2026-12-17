# Licence texts for what ships none

`desktop/scripts/third_party_licenses.py` builds `THIRD_PARTY_LICENSES.txt` for the installers and
fails when a bundled component has no licence text. Texts it cannot find in the package come from here:

- `crates/<crate>.txt`: the upstream licence of a crate whose package omits it (copied from the same
  repository's other crate: `alloc-stdlib` from `alloc-no-stdlib`, `libappindicator-sys` from
  `libappindicator`).
- `spdx/<ID>.txt`: the standard text of an SPDX licence, used for any package that declares that
  licence but ships no file (copyright line taken from the package's declared authors). Add a file here
  when the script names a licence it has no text for.
- `native/*.txt`: C libraries compiled into what the installers carry (CPython from
  python-build-standalone, lxml, cryptography's OpenSSL, the PyInstaller bootloader) and the GTK /
  WebKitGTK notice for the Linux AppImage; the script's `NATIVE` table says which installer carries
  which.

Texts are verbatim from the upstream projects (copyright lines removed only from the SPDX templates).
