# ADR-0013: Tauri 2 + React desktop app, one-button pipeline, "Paper & Ink" UI

**Status:** accepted (2026-12-08; release and UI decisions 2026-12-11/12)

## Decision
- **Stack:** the Python 3.14 core stays; a Tauri 2 shell runs it as a frozen sidecar (PyInstaller onedir — onefile
  re-extracts on every start and the shell's PID is not the server) behind a React/TypeScript UI, vi/en from the
  start. License AGPL-3.0-or-later. Cross-platform: portable file locks, `platformdirs` data folders.
- **One-button pipeline** (`pipeline.py`, job `pipeline`): read-ahead → translate → fix pronouns → refine (session) →
  check. Each step is an existing use case with its own lock and `volume_budget`, so the spending cap holds for the
  whole run and finished steps cost nothing again. Estimate = Phase 1 + Phase 2 × 1.65, shown as a ×0.85–×1.3 range.
  "Review characters first" stops after read-ahead; otherwise the bible is auto-approved queue-style (edges stay
  `proposed`). Progress messages are `n/5 Step: detail` so the UI builds its step list without new columns.
- **UX:** add a book → one cost question → runs in the background → done; reading the translation is the main
  editing surface (proof view + side-by-side). Costs are a range plus a cap; errors are grouped with reasons; no
  "% accurate" claims; hand edits are protected but still checked.
- **"Paper & Ink" visual system:** paper/ink tokens with a dark "night ink" mode, embedded Literata + Be Vietnam Pro
  (OFL), real covers from the EPUB, shelves per series, a volume page with the cover + 5 steps + "Next step".
  `GET /api/v1/volumes` returns `VolumeCard` (SQL counts, `has_cover`) so the shelf makes one call. Hand-drawn SVG
  icons, no icon package.
- **UI constraints:** the CSP has `style-src 'self'`, so no inline `style` — data-driven values use predefined
  classes (`cover-tone-N`, `stagger-N`) or SVG presentation attributes; images need `img-src 'self' blob:`. Every
  string goes through `i18n.ts` (`locales/vi.ts`, `locales/en.ts`). Animations ≤ 450 ms, disabled under
  `prefers-reduced-motion`, and use `fill-mode: backwards` (`both` keeps a composited layer that renders blank in
  screenshots under load). WCAG AA: contrast ≥ 4.5:1, targets ≥ 44 px, visible focus, colour never the only signal.
  Accessible names used by the e2e tests change only together with the tests.
- **System notifications** when a job finishes, fails or needs review while the window is unfocused
  (`tauri-plugin-notification`).
- **Release:** unsigned at first — `SHA256SUMS.txt` plus install notes for SmartScreen "Run anyway" and macOS
  "Open Anyway" (never `xattr`/`sudo` instructions); code signing via SignPath Foundation once the project qualifies.
  Matrix: Windows/macOS/Linux × x64/arm64, files named `YomiFlow_v<ver>_<OS>_<arch>.<ext>`; Windows ships both an
  NSIS per-user installer and a portable zip; Linux AppImage + deb. Updates via `tauri-plugin-updater` reading
  `latest.json` on GitHub Releases, minisign-signed with a key kept in GitHub Secrets; without the secret CI still
  builds but emits no update files. The app asks before downloading or installing. Only the Windows installer,
  the macOS app and the AppImage install updates; the portable zip and the .deb report a new version and link the
  releases page (`latest.json` has no `-deb` entry). The release job verifies every `.sig` against the
  `UPDATER_PUBKEY` variable before it creates the draft. `THIRD_PARTY_LICENSES.txt` must hold a text for every
  bundled component (Python, JS, Rust, the C libraries compiled into them, the PyInstaller bootloader, GTK and
  WebKitGTK in the AppImage); missing texts live in `desktop/licenses/`, and the generator fails without one.
