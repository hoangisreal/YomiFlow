<a name="readme-top"></a>

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/banner-dark.png">
  <img src="docs/images/banner-light.png" alt="YomiFlow: English light novels to Vietnamese EPUB, with consistent forms of address" width="90%">
</picture>

<br>

[![Windows · macOS · Linux](https://img.shields.io/badge/Windows%20%C2%B7%20macOS%20%C2%B7%20Linux-x64%20%2B%20ARM-5B544A)](docs/INSTALL.md)
[![License AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-22201C)](LICENSE)

[Tiếng Việt](README.md) · **English**

[Download](#download) •
[Get started](#get-started-in-3-steps) •
[Features](#features) •
[CLI](#command-line-cli) •
[FAQ](#faq) •
[Report a bug](https://github.com/hoangisreal/YomiFlow/issues)

</div>

<br>

> [!NOTE]
> The app's interface and most of the docs are in Vietnamese. [`README.md`](README.md) is the main version of this
> page; this one is a translation.

YomiFlow is a desktop app that runs **on your own computer** and translates English or Japanese light-novel EPUBs into
Vietnamese EPUB 3 with the AI model you choose. Before translating, it reads the whole volume to build a **character
notebook with forms of address** (`tôi/cậu`, `tớ/cậu`, `anh/em`, `em/chị`…), so who calls whom what stays right from
the first chapter to the last volume. The output keeps the original book's CSS, illustrations, table of contents and
footnotes (with optional **bilingual export** and **translator's notes**), and opens straight away in KOReader, Moon+
Reader, Foliate or Apple Books.

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/screen-volume-dark.png">
  <img src="docs/images/screen-volume.png" alt="A volume's page: the cover on the left; progress, next step and table of contents on the right" width="92%">
</picture>
</div>

<br>

No account, no YomiFlow server, no usage analytics. The app quotes a price before every paid step and stops at the
budget cap you set. To spend nothing at all, run a model on your own machine with Ollama or LM Studio.

> [!IMPORTANT]
> Only translate books you legally own, for your own reading. Don't distribute translations of copyrighted books.

## Features

<table>
<tr>
<td width="50%" valign="top">

### Keeps the book intact
Edits the original XHTML in place: CSS, images, table of contents and footnotes stay. The model only sees text with
placeholder tags, and a validator blocks any tag error before it is written into the book. Fonts without Vietnamese
diacritics are removed, quotes and punctuation are normalized, and the EPUB structure is checked before export.

</td>
<td width="50%" valign="top">

### Consistent address across a series
Phase 1 reads the whole volume first and builds a notebook of characters, glossary terms and directed forms of
address `A → B` per story point, each backed by a quote from the source to keep the model honest. You approve or
lock each line; later volumes inherit what you approved.

</td>
</tr>
<tr>
<td valign="top">

### Know the price before you pay
Cost and time estimates before each paid step, and a budget cap per volume or per series. Prompts are kept stable so
the provider's cache can be reused. Stop halfway and resume later without losing translated segments.

</td>
<td valign="top">

### Hand edits are never overwritten
A bilingual editor with three layers: Source, Draft, Final. Segments you edit by hand are locked in both the app and
the database, so no re-translation or automatic fix can overwrite them.

</td>
</tr>
<tr>
<td valign="top">

### Automatic checks
Catches pronouns that break the address rules, leftover English, unbalanced quotes, missing tags and drifting
terms. Each issue opens in context, can be dismissed as a false alarm, and a whole group of the same kind can be
re-translated at once.

</td>
<td valign="top">

### Any model you like
DeepSeek, Gemini, OpenAI, Anthropic, OpenRouter and 20+ other API providers; local models (Ollama, LM Studio); or a
subscription plan through its official tool (`codex`, `agy`), with no API charges. Includes blind **Compare two
models** on the first chapter and configurable **reasoning effort** in Settings.

</td>
</tr>
</table>

## Screenshots

<table>
<tr>
<td width="50%"><img src="docs/images/screen-library.png" alt="Library: volumes on shelves, grouped by series"></td>
<td width="50%"><img src="docs/images/screen-notebook.png" alt="Series notebook: characters, glossary and A → B forms of address"></td>
</tr>
<tr>
<td align="center"><b>Library</b>: shelves by series, drag and drop an EPUB to add it</td>
<td align="center"><b>Series notebook</b>: characters, terms, address</td>
</tr>
<tr>
<td><img src="docs/images/screen-parallel.png" alt="Side-by-side reading of the English source and the Vietnamese translation"></td>
<td><img src="docs/images/screen-inbox.png" alt="QA inbox: issues grouped by kind"></td>
</tr>
<tr>
<td align="center"><b>Side by side</b>: read and edit next to the source</td>
<td align="center"><b>QA inbox</b>: issues grouped by kind, fixed in context</td>
</tr>
</table>

<details>
<summary>More: Settings, dark theme</summary>
<br>
<img src="docs/images/screen-settings.png" alt="Settings: AI provider connection and key storage" width="49%">
<img src="docs/images/screen-library-dark.png" alt="Library in the dark theme" width="49%">
</details>

<sub>Screenshots of the real app with a sample library: the titles, characters and sentences shown were written for
these pictures and do not come from any copyrighted book. How to retake them:
[`docs/images/README.md`](docs/images/README.md).</sub>

## Download

Get the installer from the [**Releases**](https://github.com/hoangisreal/YomiFlow/releases/latest) page. No Python
or command line needed.

| Your computer | File to download |
|---|---|
| **Windows** (most PCs) | `…_Windows_x64_Setup.exe`, or `…_Windows_x64_Portable.zip` (no install) |
| **Windows ARM** (Surface Pro X, Snapdragon Copilot+ PCs) | `…_Windows_arm64_Setup.exe` / `…_Portable.zip` |
| **Mac with Apple silicon** (M1 or later) | `…_macOS_arm64.dmg` |
| **Mac with Intel** | `…_macOS_x64.dmg` |
| **Linux** | `…_Linux_x64.AppImage`, or `…_Linux_x64.deb` for Ubuntu/Debian |
| **Linux ARM** (Raspberry Pi 5…) | `…_Linux_arm64.AppImage` / `.deb` |

> [!NOTE]
> The installers are not code-signed yet, so your OS asks once the first time you open the app. Every release has a
> `SHA256SUMS.txt` to check your download against.

<details>
<summary><b>Windows</b>: "Windows protected your PC"</summary>
<br>

Click **More info** → **Run anyway**. The installer installs for your account only and needs no admin rights. The
app needs WebView2, which ships with Windows 10 and 11.
</details>

<details>
<summary><b>macOS</b>: "cannot be opened because Apple cannot check it…"</summary>
<br>

Drag YomiFlow into **Applications** and open it. When macOS complains, click **Done**, go to **System Settings →
Privacy & Security**, scroll to Security, click **Open Anyway**, enter your Mac's password, then click **Open**. No `xattr` or `sudo` needed.
</details>

<details>
<summary><b>Linux</b>: run the AppImage or install the .deb</summary>
<br>

```bash
chmod +x YomiFlow_v*_Linux_x64.AppImage
./YomiFlow_v*_Linux_x64.AppImage
```
If FUSE is missing: `sudo apt install libfuse2t64` (Ubuntu 24.04 and later) or `libfuse2` (older releases). For the
`.deb`: `sudo apt install ./YomiFlow_v*_Linux_x64.deb`.
</details>

Updating, checking SHA-256 sums and a clean uninstall: [`docs/INSTALL.md`](docs/INSTALL.md) (Vietnamese).

## Get started in 3 steps

1. **Open YomiFlow → Cài đặt (Settings)** and choose where keys are stored: the OS keychain, a password-encrypted
   vault, or this session only.
2. **Connect an AI provider.** For newcomers: **DeepSeek**, cheap and good enough for reading copies. Create a key at
   [platform.deepseek.com/api_keys](https://platform.deepseek.com/api_keys), paste it into Settings and click
   *Dùng nhà cung cấp này cho mọi bước* (use this provider for every step).
3. **Drag an EPUB volume into the Library and click Dịch (Translate).** The app quotes a price first; confirm once
   and follow progress scene by scene. When it's done, click **Xuất EPUB** (Export EPUB).

> [!TIP]
> Not sure about quality yet? Click **Dịch thử chương đầu** (try the first chapter): the app reads the names and
> address of the whole volume first, then translates only the first chapter for you to read. When you translate the
> full volume later, that chapter is kept.

**Typical cost:** one light-novel volume (50–100 thousand English tokens) costs about **0.2–0.7 USD** at DeepSeek's
December 2026 prices, half that during DeepSeek's off-peak hours. The figure for your own book appears in the app
before you confirm.

## Supported providers

| Group | Providers | Paid with |
|---|---|---|
| **First-party APIs** | DeepSeek, Gemini, OpenAI, Anthropic, xAI, Mistral, Moonshot, Z.ai, MiniMax, StepFun, Groq, Cerebras | Per-token billing |
| **OpenAI-compatible gateways** | OpenRouter, Together AI, SiliconFlow, Fireworks AI, NVIDIA NIM, Nebius, DeepInfra, Baseten, Tencent, OpenCode Go, B.AI and any endpoint you declare yourself | Per-token billing |
| **On your machine** | Ollama, LM Studio | Free, works offline ([hardware needs](docs/LOCAL-MODELS.md)) |
| **Subscription plans** | ChatGPT through `codex`, Antigravity through `agy` (ACP); direct ChatGPT sign-in (experimental) | The plan's usage limits |

Subscription plans run the official tool you are already signed in to; YomiFlow never reads or copies their tokens.

## How it works

```mermaid
flowchart LR
    A["English EPUB"] --> B["Import and split into scenes<br/>(original DOM kept)"]
    B --> C["Phase 1: read ahead<br/>characters · glossary · address A→B"]
    C --> D{"You review<br/>the notebook"}
    D --> E["Phase 2: translate scene by scene<br/>with checkpoints"]
    E --> F["Automatic QA<br/>and bilingual editing"]
    F --> G["Vietnamese EPUB 3"]
```

The desktop app is a Tauri 2 + React shell talking to a local Python process. Details:
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) and the design decisions in [`docs/adr/`](docs/adr/README.md).

## Reference numbers

Chapter 3, volume 1 of a copyrighted school-life light novel (666 segments). Two judges scored blind on a 0–10
scale across four criteria: Meaning, Address, Style, Technical. Method: [`docs/BENCHMARK.md`](docs/BENCHMARK.md).

| Configuration (`p2-v5`) | Cost | Time | Blind score |
|---|---:|---:|---:|
| `agy:gemini-4-neon-medium` (subscription plan, old CLI path before ACP, no refine) | $0, about 6% of the weekly limit per chapter | ~28 min | **8.75 / 10** |
| `deepseek:deepseek-flash` + `refine session` | $0.08 per chapter, about $0.20 per volume | ~4.5 min | **5.80 / 10** |

## Command line (CLI)

For scripting, driving YomiFlow from another agent, or development. Needs **Python ≥ 3.14** and
[`uv`](https://docs.astral.sh/uv/).

```bash
uv sync
uv run yomiflow providers                          # each step's model and where its key comes from
uv run yomiflow secrets setup                      # choose where keys are kept
uv run yomiflow run book.epub --series "My Series" # import → Phase 1 → translate → export; rerun to resume
```

In a terminal, every paid command asks for confirmation once before it calls a model, showing an estimate (when there
is one) and the spending cap. `--yes` or `--budget 5` skips the question; a script without a terminal must pass one of
them. `--dry-run` runs without spending money, `--json` is for scripts and agents.

<details>
<summary>The pipeline step by step</summary>
<br>

```bash
uv run yomiflow inspect book.epub                      # show chapters/scenes/segments, writes nothing
uv run yomiflow import book.epub --series "My Series"  # add to the library
uv run yomiflow prescan 1                              # Phase 1: build the notebook
uv run yomiflow approve 1                              # mark the notebook as reviewed
uv run yomiflow estimate 1                             # estimate cost and time
uv run yomiflow translate 1 [--chapters 1 2 3]         # Phase 2 (rerun = resume)
uv run yomiflow qa 1                                   # run QA, print the inbox
uv run yomiflow refine 1 [--mode session|editor]       # editor pass that returns only changes, checkpointed
uv run yomiflow fix-pronouns 1                         # re-translate segments with address warnings
uv run yomiflow export 1 -o out.epub                   # export Vietnamese EPUB 3
uv run yomiflow export 1 --bilingual                  # bilingual: English paragraph above each translation
```
</details>

<details>
<summary>Whole series, notebook and backups</summary>
<br>

```bash
uv run yomiflow estimate --series "My Series"          # per-volume and total estimate
uv run yomiflow queue "My Series" --series-budget 3    # translate in order, series-wide cap (USD)
uv run yomiflow reimport 1 [fixed.epub]                # re-import the EPUB, keep translations and hand edits
uv run yomiflow bible 1 -o bible.json                  # export the notebook to JSON
uv run yomiflow bible-import 1 bible.json              # import it back; refused if the notebook changed since export
uv run yomiflow backup                                 # back up the database
```

Global options, placed before the command name: `--model provider:model`, `--all-models provider:model`,
`--budget 5`, `--concurrency 4`, `--thinking off|low|high`, `--data-dir <dir>`, `--dry-run`.
</details>

<details>
<summary>Configuration with <code>config.toml</code></summary>
<br>

Put `config.toml` in the config directory: Linux `~/.config/yomiflow/`, Windows `%LOCALAPPDATA%\YomiFlow\`, macOS
`~/Library/Application Support/YomiFlow/`. Full annotated sample: [`config.example.toml`](config.example.toml).

```toml
[models]
prescan_map = "deepseek:deepseek-flash"
prescan_reduce = "deepseek:deepseek-v4-pro"
translate = "agy:gemini-4-neon-medium"   # or "codex-cli:default", "ollama:<model>"
fallback = "none"

[run]
budget_usd = 5.0   # cost cap per volume
```

API keys never go in this file (the app refuses them). Key lookup order: environment variable → `api_key_cmd`
(`secret-tool`, `pass`, `op read`…) → the app's secret store → `.env`.
</details>

`yomiflow serve` opens a local, token-protected HTTP API at `/api/v1`, for scripts or for developing the UI in a
browser. `yomiflow share` (or Settings → "Send books to your reader") lets KOReader / Moon+ Reader download your
exported books over home Wi-Fi via OPDS, read-only, behind a PIN, until you stop it. Guidance for coding agents: [`AGENTS.md`](AGENTS.md) and [`docs/agents/SKILL.md`](docs/agents/SKILL.md).

## Security and privacy

- **Only the text you ask to translate leaves your machine**, and only to the provider you chose. Local models send
  nothing out. Automatic 24-hour update checks are **off by default** (checking manually or opting in via Settings
  on updater-enabled builds only fetches `latest.json` from GitHub Releases over HTTPS). The app sends no usage
  analytics or automatic crash reports.
- **API keys** live in the OS keychain, a vault encrypted with a master password (Argon2id + AES-256-GCM), or the
  current session only. Keys never appear in config files, command-line arguments or logs; the UI shows only the
  last 4 characters.
- **The local API** listens on `127.0.0.1` only, needs a random token per run, and rejects unknown Host headers and
  cross-origin requests.

Details: [`PRIVACY.md`](PRIVACY.md). Report vulnerabilities privately as described in [`SECURITY.md`](SECURITY.md).

## FAQ

<details>
<summary>Which formats can I import?</summary>
<br>

EPUB and TXT (encoding and chapters detected automatically). MOBI, AZW3, DOCX and FB2 can be imported if
[Calibre](https://calibre-ebook.com) is installed.
</details>

<details>
<summary>What if my computer shuts down mid-translation?</summary>
<br>

The app saves after every scene. Reopen it and continue: finished segments are kept and you don't pay for them
again.
</details>

<details>
<summary>Are local models good enough?</summary>
<br>

They work, but much more slowly than an API, and quality depends on model size: 12–14B is the practical minimum for
light novels. Set the context to at least 32,768 tokens. See [`docs/LOCAL-MODELS.md`](docs/LOCAL-MODELS.md).
</details>

<details>
<summary>If I edit a segment by hand and re-translate the volume, do I lose my edit?</summary>
<br>

No. Hand-edited segments are locked; every re-translation, pronoun fix or automatic edit skips them.
</details>

<details>
<summary>Does uninstalling delete my books and API keys?</summary>
<br>

No. To remove everything, follow "Gỡ cài đặt" (Uninstall) in [`docs/INSTALL.md`](docs/INSTALL.md#gỡ-cài-đặt).
</details>

## Contributing

All contributions are welcome: bug reports, feedback on translation quality (without copyrighted text), fixes and
docs. Setting up, running the app from source and the checks to run before a PR: [`CONTRIBUTING.md`](CONTRIBUTING.md).
Developer docs: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) · [`docs/adr/`](docs/adr/README.md) ·
[`CHANGELOG.md`](CHANGELOG.md).

## Acknowledgements

YomiFlow stands on the shoulders of [Tauri](https://tauri.app), [React](https://react.dev),
[FastAPI](https://fastapi.tiangolo.com), [uv](https://docs.astral.sh/uv/) and many other open-source libraries. The
app's type uses [Literata](https://github.com/googlefonts/literata) and
[Be Vietnam Pro](https://github.com/bettergui/BeVietnamPro) (SIL OFL 1.1).

## License

YomiFlow is released under [AGPL-3.0-or-later](LICENSE). The installers bundle components under their own licenses
(including LGPL libraries); the list is in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md), and the source code of
the LGPL libraries is attached to each release.

<p align="right"><a href="#readme-top">Back to top ↑</a></p>
