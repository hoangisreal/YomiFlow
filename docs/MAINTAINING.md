# Maintaining YomiFlow

For whoever triages reports, merges, releases and repairs. How the code works is in [`DEVELOPING.md`](DEVELOPING.md);
version rules and test builds are in [`CONTRIBUTING.md`](../CONTRIBUTING.md).

## 1. What comes first
The invariants in the root `AGENTS.md` and the promise in `CONTRIBUTING.md` hold here too. Reports about lost edits,
unwanted spending, an exposed key, book text in public or a library that does not open go before everything else. If a
published version causes it, start with section 6.

## 2. Reports
### Triage
1. **Security?** It belongs in a private advisory ([`SECURITY.md`](../SECURITY.md)): answer within 14 days, no details
   in public. Only the latest release gets fixes.
2. **Book text, names of characters or a key in a public issue?** Edit it out first, then delete the old revision
   from the "edited" menu of that post, where everyone can still read it, or delete the whole comment. A title has no
   such menu and its old text stays in the timeline: delete the issue. Then answer. A key that was public must be
   revoked by its owner: none of this undoes it.
3. Ask for what is missing: version, system, connection and model, steps, and the saved report. The app writes it from
   the details of a run in Monitor as `YomiFlow-report-<job>.txt`. It holds numbers, codes and places in the code, no
   book text. Never ask for `yomiflow.db`, whole logs or a book.
4. Reproduce it on the sample book or a generated one. "Finding a fault" in `DEVELOPING.md` says where to look.

### Whose fault is it?
| Report | Usually |
|---|---|
| 401, 402, 403, no credit | the account: key, balance, permission for the model. The message quotes the provider, except for a 401, which could echo the key |
| 404 | the model's name or the address: the provider may have renamed it (`infra/llm/profiles.py`) |
| 400, 422 | a parameter, the length or the provider's content filter. If other scenes pass, it is this text, not the profile |
| `codex`, `agy` or `claude` stopped working after its own update | the vendor's program changed: `infra/llm/codex_server.py`, `infra/llm/acp.py`, `infra/llm/claude_code.py` |
| poor or broken answers from a small local model | the context size, see [`LOCAL-MODELS.md`](LOCAL-MODELS.md) |
| MOBI, AZW3 or DOCX import | Calibre: ask for its version |
| a book is refused or damaged | ours, or DRM (never supported). Rebuild the structure of the file in a test, never attach the book |
| wrong pronouns | often the notebook, not the code: first look at the pair of characters |

A provider that broke for real: set its line in [`SUPPORT.md`](SUPPORT.md) back to "Thử nghiệm".

## 3. Pull requests
A rule on GitHub protects `main` (not in the repository; look under Settings, Rules): no force push, no deletion, and
seven green checks: `audit`, `calibre`, `frontend`, `rust` and `pytest` on Linux, Windows and macOS. A job renamed in
`.github/workflows/tests.yml` must be renamed in that rule too, or every pull request waits for ever.

CI cannot see these; look yourself:
- a changed prompt or segmentation without its version bump, or a bump that makes users pay for nothing new;
- a new way to write a translation that goes round `write_machine_translation`;
- a paid path without lock, budget or question, or missing from the estimate;
- a provider's answer quoted without `vendor_message`;
- an edited old migration;
- a new dependency: its licence, and its size in the installers;
- text or names from a real book in a test, a screenshot or a benchmark.

Changes to `infra/store/`, `infra/secrets/`, `infra/llm/`, `interfaces/web/` and migrations deserve a second reader.

## 4. Release
1. **Prepare and merge** the release pull request by "Version numbers" in `CONTRIBUTING.md`. Before merging, run
   `uv run python scripts/set_version.py --check --tag vX.Y.Z`: the tag build starts with the same check.
2. **Test build** of the merged commit: run the `desktop` workflow by hand and try an installer on a library you may
   lose. By default it builds Linux x64, Windows x64 and macOS ARM; the other three are first built by the tag unless
   you list them.
3. **Tag** that same commit `vX.Y.Z` and push the tag. The workflow builds on six systems, runs the full tests and makes
   a **draft** release. A failed job can be re-run alone while the files of the others exist: three days.
4. **Check the draft.** For x64 and ARM each: `.AppImage`, `.deb`, `_Setup.exe`, `_Portable.zip`, `.dmg`,
   `.app.tar.gz`; plus the LGPL sources, `SHA256SUMS.txt` and `latest.json`. Open `latest.json`: it needs the new version
   and all six systems, `windows`, `darwin` and `linux`, each with `x86_64` and `aarch64`. The workflow checks the
   signatures it finds, **not that all are there**. Rewrite the generated notes for readers.
5. **Publish**, then update from the previous version on one machine. Until this step nothing has reached users.

The app looks for updates when the user asks, or on start at most once a day if the user switched that on. It installs
only after a click.

### Updater signing
| Name | Kind | Purpose |
|---|---|---|
| `TAURI_SIGNING_PRIVATE_KEY`, `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` | secrets | sign the update files |
| `UPDATER_PUBKEY` | variable | built into the app, which accepts only updates signed with its key |
| `UPDATER_ENDPOINT` | variable | where the app looks for `latest.json` |
| `RELEASE_REPO` | variable, optional | the repository the download links point to. The draft is still made in this one: copy all its files there **before** publishing |

**Keep the private key and its password outside GitHub as well.** GitHub does not show a secret again, and an installed
app trusts only the key it was built with: when the key is lost, every user has to install by hand once.

**There is no way yet to change the key.** The workflow checks signatures against the same public key it builds into the
new app, so an old key and a new one cannot meet in one release. A change needs a tested plan first, also for users who
skip versions.

The installers themselves are not signed for Windows or macOS, so the systems warn on first start.

## 5. Regular work
| When | What |
|---|---|
| monthly | merge the grouped GitHub Actions update from Dependabot. Python, npm and Cargo are updated by hand |
| when `audit` turns red | a published advisory, often in a dependency nobody touched. Update it; if it does not apply, record that as a reviewed exception in the audit step, since a comment does not turn the check green |
| each quarter, or on a report | prices (`PRICES` in `infra/llm/pricing.py`, some with a date), model names in `infra/llm/profiles.py`. Enter only what the provider's own page says |
| before a release | `uv run python scripts/support_status.py`: which "Chính thức" lines need a new real run |
| after changing prompts, models or efforts | compare estimates with recorded calls; the ratios are in `usecases/estimate.py` and `usecases/planning.py` |
| a new Python version | `engines/translate/regex_safety.py` uses a private module of `re`; then the PyInstaller bundle on all systems |
| a new Rust version | `desktop/src-tauri/rust-toolchain.toml` and both workflows together |
| a new bundled dependency | run `uv run python desktop/scripts/third_party_licenses.py`; it names what has no licence text. Add it under `desktop/licenses/`, and the notice in `THIRD_PARTY_NOTICES.md` |

Update dependencies in small groups. `uv lock --upgrade-package NAME` for Python, `pnpm --dir desktop/app update NAME`
for the UI, `cargo update -p NAME` in `desktop/src-tauri/`. For `lxml`, `pydantic`, a provider's SDK, PyInstaller or
Tauri, also make a test build: the unit tests do not see the frozen app.

## 6. Incidents
### A release harms data or spends money
1. Stop new offers: on GitHub, mark the last good signed release as the latest and open the address in
   `UPDATER_ENDPOINT` to see that it serves that version. Do not delete the bad release or move its tag.
2. Say in the release notes and in a pinned issue who is affected and what to do *now*. Include: do not install an update
   that is already offered. An app that is open can install it without looking again.
3. Fix it with a test that failed before, and release the next patch.
4. An installed app never goes back by itself: people on the bad version need the patch or the steps below.

### A library does not open
| Message | What to do |
|---|---|
| `db_too_new` | a newer version wrote it: install that version again. This is also what happens after a downgrade |
| a migration failed | that one was rolled back, earlier ones of the same upgrade stay. The copy from before is `yomiflow.db.pre-migration-vX-to-vY.bak`; X and Y are schema numbers, not versions of the app. A copy left by an earlier attempt is used again, so look at its date |
| disk full | free space, start again; finished scenes are in the database |

Restoring a copy, with the app and every command closed:
1. Check the copy: `sqlite3 "file:COPY?mode=ro" "PRAGMA quick_check; PRAGMA user_version"` must say `ok` and the schema
   you expect.
2. Move `yomiflow.db`, `yomiflow.db-wal` and `yomiflow.db-shm` together into another folder. Do not delete them: work
   done after the copy exists only there.
3. Copy the `.bak` to `yomiflow.db`, then move the `.bak` itself to the folder of step 2. If it stays, the next upgrade
   between the same schemas uses it again and makes no copy of the work done since.
4. Open it with the **older** version of the app, the one that used schema X, or with a fixed newer one. The version that
   made the copy would start the same upgrade again.
5. Before the next paid run, compare with the provider's bill. The copy does not know what was spent since: the cap
   counts too little, and finished work may be paid for again.

`yomiflow backup` copies the database, not the books, and opening the library for it can already migrate it. A reset
that removes hand edits or a notebook leaves a copy in `backups/`. `yomiflow restore` is something else: it brings back a
removed volume.

### An update fails
Ask for both versions, the system, the kind of installation and the code of the error.

| Code | What to do |
|---|---|
| `signature` | stop distribution; compare the file, its `.sig` and `UPDATER_PUBKEY`. Never advise going round it |
| `not_found` | the address, or a file that `latest.json` names and the release lacks |
| `permission`, `disk_space`, `offline` | on the user's side; a manual installation is the way round `permission` |
| `unsupported` | portable Windows and `.deb` are updated by hand, by design |

### A run is stuck
A job whose process died closes by itself within seconds of the app being open. One that is alive but silent usually
waits for a slow model (by default up to 10 minutes per request in the cloud, 15 on a local server or a plan, plus
retries) or for the off-peak hours; Monitor shows which. For `volume_busy`, find the window or command that holds the
book, stop it there and let it finish saving. For `job_not_saved`, free disk space: the app tries again for ten minutes.
Do not delete lock files.

### A key was exposed
Revoke it at the provider first. If our code leaked it, it is a security fix: find the way out (logs, `vendor_message`,
report text), add a test, release. If it was committed, revoking is what counts; history cannot be cleaned reliably.

The updater's private key is a different case, because it cannot be revoked: installed apps go on trusting it. Stop
releasing, secure the GitHub account and the release files, check every release made since, and ask users to install the
next version by hand.

### Book text or private data was committed
Not pushed: rewrite the local commits. Pushed: remove it in a new commit and decide with the owner about the history;
`main` refuses a force push on purpose. Then add the pattern to the scan in `scripts/public_snapshot.py`, or the word to
the private list.

## 7. Taking over the project
Someone who takes over needs, besides the repository:
- admin rights on GitHub (rule for `main`, Actions secrets and variables, private vulnerability reports, releases);
- the updater's private key and password;
- the private word list `data/deny-words.txt`, which is not in a clone; without it the scan refuses to run. The hook is
  not installed by a clone either: copy `scripts/pre-push` to `.git/hooks/`, unless there already is one;
- machines, or volunteers, for Windows and macOS: CI starts the app there, but does not try installing or updating.

Accounts of AI providers are personal and are not handed over. Tests never need one.
