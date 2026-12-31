# ADR-0013: Tauri 2 + React desktop app, one-button pipeline, "Paper & Ink" UI

**Status:** accepted (2026-12-08; release and UI 2026-12-12)

## Decision
- **Reader (2026-12-31):** both views search the volume locally. A link to a particular line
  takes priority over the last chapter, paragraph and offset, kept per volume and source hash on
  this device. Only an explicit, confirmed request starts a single-line translation preview.
  Accepting a preview fills the edit buffer; Save uses the normal checked hand-edit path.
- **Stack:** a Tauri 2 shell runs the Python core as a frozen sidecar behind a React UI in Vietnamese and English.
  PyInstaller onedir, not onefile: that one unpacks at every start and hides the server's PID.
- **One button** (`pipeline.py`): read ahead → translate → fix pronouns → refine → check. Each step is an existing use
  case with its own lock and `volume_budget`, so the cap holds for the whole run and finished steps cost nothing
  again. The estimate is Phase 1 + Phase 2 plus a share of Phase 2 for each later step (the `*_RATIO` constants of
  `planning.py`; × 1.65 in all at first, × 1.8 since `rev-v5`, more in automatic mode) and the reasoning of each step
  at its level (`REASONING` in `estimate.py`), shown as ×0.85–×1.3. Models differ many times over in how much they reason,
  so the question says that this part is rough; the cap is what holds. "Review
  characters first" stops after reading ahead; otherwise the bible is approved with its edges still `proposed`.
- **UX:** add a book, answer one cost question, let it run. Costs are a range plus a cap, errors are grouped with a
  reason, and nothing claims "% accurate".
- **Spending cap switch:** Settings can turn the per-volume cap off (`budget_usd` null in `app-settings.json`) and
  back on; while it is off, start and series confirmations do not promise a cap stop. A positive amount re-enables
  it, so the cap stays a limit and not a per-run flag; the optional series budget still applies.
- **Second mode:** ADR-0025 adds an automatic one-click mode beside this pipeline. The volume page opens on it unless the
  reader last ran the volume step by step; the gates of this pipeline stay.
- **Look:** paper and ink tokens with a dark mode, embedded Literata and Be Vietnam Pro, covers from the EPUB, icons
  drawn as SVG with no icon package.
- **Covers** are scaled down in the WebView and kept there (IndexedDB, by the book file's SHA-256 and the width), not
  in the data folder: only a cache, bounded, and without it each cover is made anew. A WebView that
  makes no WebP (macOS) keeps none (#129).
- **UI limits:** the CSP is `style-src 'self'`, so no inline `style`: data picks predefined classes or SVG attributes.
  Every string goes through `i18n.ts`. Animations are ≤ 450 ms, off under `prefers-reduced-motion`, and use
  `fill-mode: backwards` (`both` renders blank in screenshots). WCAG AA: contrast 4.5:1, targets of 44 px, visible
  focus, never colour alone.
- **Release:** Windows, macOS and Linux on x64 and arm64, unsigned at first, with `SHA256SUMS.txt` and install notes
  that never ask for `sudo` or `xattr`. Code signing comes through SignPath once the project qualifies.
- **Updates** come from `latest.json` on GitHub Releases, signed with minisign; the release job verifies every `.sig`.
  The app asks first. The Windows installer, macOS app and AppImage update themselves; the portable zip and `.deb`
  link to the releases page.
- `THIRD_PARTY_LICENSES.txt` holds a text for every bundled component, or its generator fails; missing texts are in
  `desktop/licenses/`.
