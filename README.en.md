<a name="readme-top"></a>

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/banner-dark.png">
  <img src="docs/images/banner-light.png" alt="YomiFlow: English and Japanese light novels to Vietnamese EPUB, with forms of address from a notebook" width="90%">
</picture>

<br>

[![Latest release](https://img.shields.io/github/v/release/hoangisreal/YomiFlow?label=latest&color=2E5E4E)](https://github.com/hoangisreal/YomiFlow/releases/latest)
[![Windows · macOS · Linux](https://img.shields.io/badge/Windows%20%C2%B7%20macOS%20%C2%B7%20Linux-x64%20%2B%20ARM-5B544A)](docs/INSTALL.md)
[![License AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-22201C)](LICENSE)

[Tiếng Việt](README.md) · **English**

[Features](#features) •
[Download](#download) •
[Get started](#get-started) •
[AI and cost](#choosing-an-ai-and-what-it-costs) •
[FAQ](#faq) •
[Documentation](#documentation)

</div>

<br>

YomiFlow is a desktop app that translates **English and Japanese** light novels into **Vietnamese EPUBs** with the AI
model you choose. Before translating, it reads the whole volume to build a notebook of characters and forms of address
(`tôi/cậu`, `tớ/cậu`, `anh/em`, `em/chị`…), then translates by that notebook; later volumes of the series go on using it.
The exported book keeps the original's illustrations, table of contents, footnotes and styling.

The app runs on your computer, with an interface in Vietnamese or English. It needs no YomiFlow account and collects no
usage data.

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/screen-volume-dark.png">
  <img src="docs/images/screen-volume.png" alt="A volume's page: the cover on the left; finished steps, the EPUB button and a line worth checking on the right" width="92%">
</picture>
</div>

<br>

> [!IMPORTANT]
> Only translate books you legally own, for your own reading. Don't distribute translations of copyrighted books.

> [!NOTE]
> The app starts in Vietnamese. To switch: **Cài đặt** → **Giao diện** → **Ngôn ngữ giao diện** → **English**. The button
> names below are the English ones. This page is a translation of [`README.md`](README.md).

## Features

- **One notebook for the whole series.** Characters, terms and the forms of address of each pair `A → B`, which may change
  as the story goes on. You can edit and lock every line.
- **Automatic or step by step.** One click takes the book all the way to an EPUB, or you check the notebook before anything
  is translated. Works on one volume or a whole series. Stop and resume without paying again for finished lines.
- **Keeps the book's layout.** The app translates a copy of the book instead of rebuilding it from text. If the font of
  the main text lacks Vietnamese letters, it is removed so your e-reader uses another one. Vertical Japanese books become
  horizontal.
- **Checks the result.** The app looks for address that departs from the notebook, leftover source text, unbalanced quotes
  and terms that do not match. The AI review scores a sample, or reads the whole volume and lists the lines it thinks are
  wrong, each with a suggestion you can **Apply**.
- **Your edits are locked.** Translating again and automatic fixes skip the lines you edited.
- **Separate models** for reading ahead, translating and reviewing, each with its reasoning effort. Not sure which? Compare
  2–6 models on the same chapter: you pick the better version first, then the app tells you which model wrote which.
- **Export your way:** plain or bilingual, with translator's notes, another font, or over Wi-Fi to your e-reader (OPDS).
- **Bookshelf:** drag to order volumes and join series, import a whole folder, reset a volume to newly imported.

<table>
<tr>
<td width="50%"><img src="docs/images/screen-library.png" alt="Bookshelf: volumes on shelves, by series"></td>
<td width="50%"><img src="docs/images/screen-notebook.png" alt="Series notebook: characters and forms of address A → B"></td>
</tr>
<tr>
<td align="center"><b>Bookshelf</b></td>
<td align="center"><b>Series notebook</b></td>
</tr>
<tr>
<td><img src="docs/images/screen-parallel.png" alt="The English source and the Vietnamese translation side by side"></td>
<td><img src="docs/images/screen-inbox.png" alt="Issue inbox: findings grouped by kind"></td>
</tr>
<tr>
<td align="center"><b>Read and edit side by side</b></td>
<td align="center"><b>Issue inbox</b></td>
</tr>
</table>

<sub>Screenshots of the real app; the stories, characters and sentences in them were written for these pictures.</sub>

### Limits to know about

- It is still machine translation: address and meaning can be wrong, and quality depends on the model. Try one chapter
  first.
- A line the model cannot translate stays in the original language (or keeps its earlier translation if you are translating
  again), and the app tells you.
- PDF, KFX and books with copy protection (DRM) are not accepted. Vietnamese is the only target language.

## Download

Get the app from the [**Releases**](https://github.com/hoangisreal/YomiFlow/releases/latest) page. No Python or command
line needed.

| Your computer | File to download |
|---|---|
| **Windows** (most PCs) | `…_Windows_x64_Setup.exe`, or `…_Windows_x64_Portable.zip` (no install) |
| **Windows ARM** (Snapdragon Copilot+ PCs, Surface Pro X) | `…_Windows_arm64_Setup.exe` / `…_Portable.zip` |
| **Mac with Apple silicon** (M1 or later) | `…_macOS_arm64.dmg` |
| **Mac with Intel** | `…_macOS_x64.dmg` |
| **Linux** | `…_Linux_x64.AppImage`, or `…_Linux_x64.deb` for Ubuntu/Debian |
| **Linux ARM** (Raspberry Pi 5…) | `…_Linux_arm64.AppImage` / `.deb` |

The installers are not code-signed yet, so Windows and macOS warn you the first time. How to open the app on each system,
check the download, update and uninstall: [`docs/INSTALL.md`](docs/INSTALL.md) (Vietnamese).

> [!NOTE]
> All six builds are made and started automatically, but none has a recorded installation on a real computer yet. What
> has been run for real and what is still experimental: [`docs/SUPPORT.md`](docs/SUPPORT.md) (Vietnamese, with an English
> summary).

## Get started

Want a look first? Click **Look at a sample**: a short English story that comes with the app, not translated, with no key
or account needed.

1. **Connect an AI.** In **Settings**, click **Add key** beside the provider you use, paste the key and click **Save key**.
   DeepSeek is set up from the start ([get a key](https://platform.deepseek.com/api_keys)); for another one, also click
   **Use this provider for every step**, or choose models under **The model of each step, and more**. Keys go to the
   keyring of your system; click **Change store** to keep them somewhere else.
2. **Add a book.** Drag the file onto the **Bookshelf**, check the series and volume number in the table that opens, then
   click **Import 1 book**.
3. **Try it** (optional). Open the volume and click **Try the first chapter**. The app sends the text of the whole volume to
   the AI to build the notebook, then translates one chapter only. With a paid API you pay for both; both are used again
   when you translate the full volume. If the app stops so you can check the forms of address, click **Approve notebook** in
   the notebook, then **Reviewed it? Continue the trial chapter** on the volume's page.
4. **Translate the volume** in one of two ways (after a trial, the start button is called **Continue translating**):
   - **Automatic** → **Translate automatically:** the app shows an estimated cost if it knows the price, you confirm once
     and wait.
   - **Step by step:** tick **Review characters before translating** and click **Translate this volume**. The app stops after
     reading ahead. Correct the notebook, click **Approve notebook**, then click the translate button on the volume's page
     again.
5. **Get the book.** Click **Export or download the EPUB**. If you have not exported yet, or have changed the translation or the layout
   since the last export, click **Export EPUB**. Then click **Download export**.

## Choosing an AI and what it costs

| Way | Choices | Paid with |
|---|---|---|
| **API key** | DeepSeek, Gemini, OpenAI, Anthropic, xAI, Mistral, Moonshot, Z.ai, MiniMax… | Money per token |
| **Gateway** | OpenRouter, Together AI, SiliconFlow, Fireworks AI… or an OpenAI-compatible address you add | Money per token |
| **Subscription** | ChatGPT through `codex`, Antigravity through `agy`; Claude through `claude` (off by default, read the warning first) | The plan's usage limits |
| **Model on your computer** | Ollama, LM Studio ([what you need](docs/LOCAL-MODELS.md), Vietnamese) | Nothing |

With a subscription, YomiFlow runs the vendor's own tool you are signed in to; it never reads or copies its token.

**What does a volume cost?** With DeepSeek and the default settings, the app estimates about **0.3–0.8 USD** for a volume of
50–100 thousand tokens in automatic mode at off-peak hours. In DeepSeek's peak hours (01:00–04:00 and 06:00–10:00 UTC,
Monday to Friday) it is twice that. The app shows the estimate for your own book before it runs.

**The spending cap** is 5 USD per volume by default and counts what that volume has already cost. The app stops before a
request it expects to go over the cap. The cap cannot stop a model of unknown price or a subscription's quota, and the
estimate leaves out what spare models may cost; the app says so beforehand. Your provider's bill is the final figure.

### Measured on a real book

One English light novel, 70.6 thousand tokens, automatic mode, version 0.6.0. Two AI judges scored the raw translation of
one chapter blind, before the app's own review step:

| Model | Score (out of 10) | Cost recorded | Raw translation complete after |
|---|---:|---:|---:|
| GPT-6.1 Terra through Codex CLI (ChatGPT plan) | **8.6** | ~56 credits, unfinished¹ | ~21 minutes |
| Gemini Helium through `agy` (Antigravity plan) | 8.5 | ~5% of the weekly limit² | ~17 minutes |
| Qwen4 Max through OpenRouter (API key) | 6.8 | 4.17 USD | ~30 minutes |

<sub>¹ Converted from tokens, not reported by Codex. The plan ran out of credits during the review step, so the total for the
volume is unknown. Codex ran four requests at once; the app's default is two, which may be slower.<br>
² The Gemini group's limit on the plan used for the test; another plan will give another figure.</sub>

This is one book only. How it was measured, and scores for nine more models on short stories, DeepSeek included:
[`docs/BENCHMARK.md`](docs/BENCHMARK.md) (Vietnamese).

## Privacy

- When you run a step that uses AI, the app sends book text to the providers set in Settings. Lines the translate model gets
  wrong may go to the review model; scenes it refuses may go to Gemini if there is a Gemini key (you can turn this off in
  Settings). A spare model you add may receive the rest of the volume when the main model runs out of quota.
- To keep book text on your computer, choose a model that runs on it for **every step**, remove all spare models and leave
  sending books over Wi-Fi off. Ollama models with `cloud` in their name run on Ollama's servers.
- API keys are kept in the operating system's keychain, in a separate password-protected store, or for the current session
  only. They are never in the config file or the logs.
- The automatic check for new versions is off by default.

In full: [`PRIVACY.md`](PRIVACY.md) (Vietnamese). To report a vulnerability: [`SECURITY.md`](SECURITY.md).

## FAQ

<details>
<summary>Which formats can I import?</summary>
<br>

EPUB and TXT. With [Calibre](https://calibre-ebook.com) on the computer, also MOBI, AZW3, FB2, DOCX, ODT and RTF.
</details>

<details>
<summary>What if my computer shuts down in the middle of a translation?</summary>
<br>

The app saves after every scene. Open it and run again: finished lines are kept, only the few scenes in progress are
translated again.
</details>

<details>
<summary>Do I lose my own edits when I translate a volume again?</summary>
<br>

No, unless you click **Unlock** on a line, or **Reset** the volume and choose to delete your edits too (the app makes a
backup first).
</details>

<details>
<summary>Does uninstalling delete my books and API keys?</summary>
<br>

No. To remove everything, follow [Gỡ cài đặt](docs/INSTALL.md#gỡ-cài-đặt) (Uninstall).
</details>

## Documentation

| To | Read |
|---|---|
| install, update or remove the app | [`docs/INSTALL.md`](docs/INSTALL.md) (Vietnamese) |
| run a model on your computer | [`docs/LOCAL-MODELS.md`](docs/LOCAL-MODELS.md) (Vietnamese) |
| know what has been run for real | [`docs/SUPPORT.md`](docs/SUPPORT.md) (Vietnamese, with an English summary) |
| see measurements and how they were made | [`docs/BENCHMARK.md`](docs/BENCHMARK.md) (Vietnamese) |
| use the command line or write scripts | [`docs/CLI.md`](docs/CLI.md), [`docs/agents/SKILL.md`](docs/agents/SKILL.md) |
| understand how the app works | [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`docs/adr/`](docs/adr/README.md) |
| see what changed in each version | [`CHANGELOG.md`](CHANGELOG.md) |
| contribute | [`CONTRIBUTING.md`](CONTRIBUTING.md) |

Found a bug or a poor translation? [Open an issue](https://github.com/hoangisreal/YomiFlow/issues/new/choose), without text
from copyrighted books.

## License

YomiFlow is released under [AGPL-3.0-or-later](LICENSE). The installers bundle components under their own licenses, listed
in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md); the source code of the LGPL libraries is attached to each release.

Thanks to [Tauri](https://tauri.app), [React](https://react.dev), [FastAPI](https://fastapi.tiangolo.com),
[uv](https://docs.astral.sh/uv/), the fonts [Literata](https://github.com/googlefonts/literata) and
[Be Vietnam Pro](https://github.com/bettergui/BeVietnamPro), and many other open-source projects.

<p align="right"><a href="#readme-top">Back to top ↑</a></p>
