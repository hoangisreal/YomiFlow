# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow SemVer (how: "Version numbers" in `CONTRIBUTING.md`).

## [Unreleased]

## [0.7.0] — 2026-12-31

### Added
- Search either language across a volume, resume reading at the last paragraph, or preview a single-line retranslation with instructions before saving it as a hand edit.
- Review suspicious address pairs with examples. Edit series style examples and preview merging characters or splitting aliases before accepting or undoing the change.
- Confirm uncertain source languages on import. Checkpointed jobs wait for connectivity or quota and can be stopped while waiting.
- Type captions at export or preview a translation of the selected illustration with agy Helium Low. Download exported EPUBs through the PIN-protected browser page on the OPDS server.
- The run monitor has "Switch model…" while a step translates: from the next scene on another model goes on, without stopping the run or changing the models in Settings.
- A series with English and Japanese volumes shares its terms: reading a volume ahead links 生徒会 to the "Student Council" the notebook already has and keeps its Vietnamese. Translation and checks know both names (#249).
- The notebook page adds, edits and deletes people, forms of address, terms and the style note, also before a volume is read ahead. A deletion can be undone, unsaved text is asked about before it goes, and an edit made from an outdated page is refused without losing what was typed.
- Changing the notebook checks the lines already translated again, free of charge.
- A notebook can be shared: its "Files" tab saves it as a file without quotes from the book (your notes are in it), and opens one from somebody else entry by entry. What yours lacks is ticked, what differs is kept unless you tick it, and all of it can be undone. On the command line: `bible 1 --share -o file.json` and `bible-import 1 file.json --merge`.
- The notebook page has a tab "Ask the AI": say in your own words what the notebook should say, and a model proposes the entries. Nothing is saved before you choose it, a deletion is never ticked for you, and it can be undone. It is paid and asks first; your request and the notebook are sent, no quotes from the book. On the command line: `bible-suggest 1 "…"` proposes, and `bible-suggest 1 --apply --proposal ID` saves that answer without paying again.

### Changed
- The notebook page has a tab each for people, forms of address, terms, style and files, with a search box and a filter for what waits for a review.
- The issue inbox quotes the line each finding is about, with the same buttons in the same order as the volume's page. Letting the AI handle the findings says how many it takes on, whatever the filter shows, and what that costs.
- The first API key can be saved at once: it goes to the keyring of your system, and only a computer without one asks where to keep it. The models of each step, the review and the test call are under one heading below the providers.
- Volumes show their number before the title in "Recent" and on the shelf, comparing models starts on models that have a key, and find and replace says how many lines it changes and how many it skips.
- One name for one thing: "Batch fixes", "Translation" and "AI review" are called that everywhere, and the links at the foot of a volume's page, the same as in the sidebar, are gone.
- The page of a volume not translated yet is shorter: one sentence on what will happen, the price and the time in one place, and no export before there is something to export.
- With no AI connected, the app asks for a key in one line and no longer lists the preset models or recommends one.
- **Breaking:** once 0.7.0 has saved a notebook, do not edit it with 0.6.2 again, for example after going back: the older version drops the second names of terms and the codes of deleted people when it saves. If you may want to go back, run `yomiflow backup` before you upgrade.
- **Breaking:** `yomiflow review` ends with exit code 1 when the model could not score some chapters or, reading the whole volume, some lines; the report is still printed, and the same command asks for those again. It said 0, as if the volume had been reviewed (#205).
- **Breaking:** `--chapters` with a chapter the volume does not have is refused; leave that number out. The others were translated and the wrong number was dropped without a word. The option given twice (`--chapters 1 --chapters 2`) takes both; the last one won.
- **Performance:** the AI review asks about several scenes at once, as translating does: with four calls at once a whole review takes less than half of the time.
- **Performance:** a book with one large stylesheet for many chapters is imported about ten times and exported about three times faster, and the price of a series and the start of the app take less work.
- **Breaking:** a script that runs a model with a price in `config.toml` behind a gateway on this computer needs `--budget` or `--yes`, as for any paid model.

### Fixed
- A teenager who calls himself "Onii-san" when talking to a little girl is no longer taken for the younger of the two. The notebook then had him say "em/chị" to her although the model had read the pair right.
- Reading a later volume ahead no longer renames people and terms that translated volumes use, reviewed or not, nor turns a brother into his sister of the same surname. Over a series of five volumes 16 of 63 people were renamed and 9 terms reworded.
- Reading a Japanese volume ahead no longer notes 僕 or 私 ("I") as another name of the narrator, who then counted as present in every scene with that word. One noted earlier goes the next time a volume of the series is read ahead, unless you edited that person: what you typed stays.
- A phrase kept as it is in the source stays one when it goes through a term set. It came back as an ordinary term.
- Two forms of address that come to start at the same place when volumes change their numbers no longer stay both in the notebook, where neither could be edited. What you settled stays before a guess of the model.
- A pair of a volume that was given another number, once settled, no longer keeps the run waiting for a review.
- A key saved after another key store was chosen on the command line no longer goes to the old one: the app asks to open the new one.
- "Next issue" goes on to the next chapter after the last flagged line of one, instead of going round in the same chapter, and no longer skips a line when one is mended.
- A run stopped before its checks no longer shows the check as done, nor "No issues left" in the inbox, which offers to run them.
- On Linux, select boxes have the colours of the app instead of a grey of their own, and hints inside empty fields are easier to read.
- The first step of a volume no longer shows a moving bar before anything runs.
- The menu of a book or a series no longer closes by itself when it is opened while the page is still scrolling.
- The notebook page no longer shows an empty screen when the window scrolls past its end, as after choosing a translation file with the keyboard.
- Antigravity (agy): a request that Google's content filter stops is said to be refused, and a scene goes to a spare model. It was reported as invalid JSON and asked again, and what agy said about it could end up in the last line of a scene.
- A step that ends early (Stop, Ctrl-C, an empty budget, a closed app) no longer pays again for what was already answered. The AI review goes on where it was, each chapter keeps its score, a long chapter keeps the parts read ahead, and learning from a reference and the model comparison keep their answers.
- Importing a book again keeps the proofreading, scores and dismissed findings of the text that did not change.
- Editing or dismissing one pronoun warning no longer makes the next run ask about all the others again.
- Lines that wait for a new translation are left out of reviews and fixes, which mended a text about to be replaced.
- The AI review no longer refuses the correction of a terse line because it is a letter or two shorter, and bug reports name its reason when it refuses one.
- Several calls at once no longer end a run on its budget while there is still room: a call waits for what the others only reserved. The limit itself is as strict as before.
- Two queues of one series, in the app and on the command line, no longer spend its budget twice: the second is refused while the first runs.
- A subscription no longer uses up a budget in dollars when its model has the name of a priced one.
- A model behind a gateway on this computer that has a price in `config.toml` is no longer shown as "$0 · runs on this machine": its calls were counted, but the estimate left them out.
- What a failed try did cost is counted, also when a gateway reports the failure inside a normal answer.
- Stop ends the wait before a retry. With a provider that asked for a minute, the job stayed on "stopping" for up to five. A model that fails after Stop no longer hands its lines to the next one.
- Closing the app sends no further call, waits a little longer for the last answers, and puts down an estimated cost for a call that is still unanswered then. Its cost was missing from the budget.
- A line that comes back in a later scene no longer takes the translation, speaker and note of the first one when a run answers it from what was stored.
- A book that shares only a repeated sentence with a volume is no longer taken for a new edition of it when you import it again.
- A refused scene goes to a spare model once, also when it is listed twice.
- Text files in UTF-32 (big-endian) open.
- Waits asked for by Anthropic are kept, being offline is said in seconds, and Gemini follows the timeout of its profile.
- Fixing lines and "translate again" move on to the next model you listed when an account runs dry, as translating did.
- Every upgrade of the library makes a backup of the data as it is now. It was skipped when an older copy for the same two versions existed (#186).
- Importing one file from two windows can no longer leave a volume whose book is gone, and the hand edits a series remembers are stored together with the new volume.
- A window left open no longer writes over what another one saved since: an edit, a find and replace, a review suggestion, a reset with hand edits and "translate the whole series" now go by what was on the screen, and ask again when it has changed.
- Closing the window, or Cmd+Q on macOS, asks first when an edited line is not saved. The app closed at once and the words were lost.
- Words typed into a name or a term of the notebook while it is being saved are kept.
- The app asks before leaving a quick fix that is not saved, and nothing typed for one volume stays on screen in another.
- A line you unlocked stays unlocked when its volume is moved to another series and back, then imported again.
- Reading a volume ahead again keeps the forms of address a person wrote into the notebook, also when they are not marked as reviewed.
- Taking the narrator off a chapter offers that chapter again: nobody names the "I" of a story, so no line of it was found.
- An app that closes just as reading ahead ends no longer leaves the new notebook approved without anyone having seen it.
- Learning from a reference no longer takes a form of address on the word of the model alone: the quoted words must be in the translation.
- Reading ahead refuses the free models of OpenRouter, as every other step does.
- A check that runs while you edit a line no longer puts a warning about the old text on it.
- A dismissed finding about the whole volume stays dismissed after an edit.
- People and address pairs of the notebook are no longer mixed up when one's short code is another's name, and all names in kanji no longer share one.
- Books with an empty table of contents, no title or metadata, an unreadable side page or a damaged font were imported and translated, then failed at every export. They are exported now.
- Importing a volume again from a book that holds only pictures is refused. It replaced the volume, and none of its translation came along.
- Removing a font without Vietnamese letters no longer removes a picture that the book's style sheet names as that font by mistake.
- Page numbers in a page list are no longer replaced by chapter titles.
- Two uploaded font families whose names have no Latin letters are kept apart.
- A full disk and a locked file are said for what they are.
- "Thuỷ" and "Thủy" count as the same word when a confirmed term is looked for.
- Answers of Mistral's reasoning models, and of servers that leave out token counts, are read.
- Names and terms with an apostrophe ("Demon Lord's Castle") are found in books that print it curled: they were left out of the checks, the line counts and the notes given to the translator.
- "Translate again" for a term or person in Japanese script finds its lines; it found none.

### Security
- Linux app: another program on the same computer can no longer cut the app off from the desktop's message bus, which it sends notifications over, or use up its memory (RUSTSEC-2026-0724, RUSTSEC-2026-0740, RUSTSEC-2026-0741).

## [0.6.2] — 2026-12-27

### Added
- The list of a whole AI review can be taken at once: "Apply all" writes the suggested lines, all of them or one kind of error, and they are kept like edits of your own. A line whose errors do not agree on one suggestion is left for you. The last "Apply all" can be undone, for the lines you have not touched since.
- A false alarm can be dismissed from that list, and stays dismissed when the volume is reviewed again.
- Each entry shows the original line, and highlights the words the suggestion changes.

### Fixed
- The list of the AI review no longer scrolls inside a small box of its own.

## [0.6.1] — 2026-12-26

### Fixed
- A scene the model answers with nothing no longer stops the whole run with an internal error. In a chapter long enough to be translated in several parts, the part after such a scene could not start; now the scene is reported as untranslated and the run goes on.
- The bilingual export no longer says that the original is English: it keeps the original of Japanese books too.

## [0.6.0] — 2026-12-26

### Added
- Reasoning effort can be set for each step, in Settings or in `config.toml` (`[effort]`): reading ahead, merging the notebook, translating, editing, the AI review, and every spare model on its own. There are four levels, the same for every provider: `off`, `low`, `medium` (new) and `high`. A level the model does not have becomes the nearest lower one it has. Without levels, every step runs as before. The one setting for the whole run is gone from Settings; its level shows at the steps that followed it.
- Settings has a row for the model of the AI review, which could be set in `config.toml` only, and warns when it is also the translate model. "Test" tries a model at the effort picked beside it, with room to think.
- The model comparison takes a reasoning effort for each version, so one model can be compared with itself at two efforts. Using the winner sets both.
- A combined way of editing (Settings → AI review & editor defaults, or `yomiflow refine --mode both`): the translate model proofreads the whole volume, then the review model edits only the scenes that still have a finding. It costs a little more than proofreading alone and is off unless chosen.
- The AI review can read the whole volume (Settings → AI review, or `yomiflow review --read whole`). It lists every line it finds wrong with the words that are wrong, the kind of error, how serious it is and a suggested line, and links to the line. It says how much of the volume was read, gives no score, and changes nothing by itself. A stopped run goes on where it was. The default is still a scored sample.
- Each line a whole read finds wrong has an Apply button beside its suggestion, and shows the line as it is now. An applied line is kept like an edit of your own; a line that changed since the review is left alone.

### Changed
- Settings suggest a medium effort when the AI review reads the whole volume at a lower one: it finds far more there.
- Estimates of cost and time count the reasoning of each step at its level: before a run, for a series, in the model comparison and on the command line. That part is a rough guess, as models differ widely in how much they reason, and the question before a run says so. The spending cap holds as before.
- `off` means `low` on every model that cannot stop reasoning. On OpenAI's API, the o-series, the first GPT-5 and GPT-6 used the vendor's own default instead, which can be higher, and GPT-5.1 and later 5.x are now told not to reason.

### Fixed
- Covers on the bookshelf and the volume page are smooth in the Linux app. Large ones were shrunk by skipping pixels, so lines and lettering came out jagged. Covers kept from before are made again.
- The editing pass no longer sends a scene whose every line was edited by hand: nothing in it could change, and the call was paid for.
- The spending cap of a volume now holds through the whole AI review of automatic mode. What its pass that translates lines again had spent was not counted by the checks after it, so together they could go past the cap.
- The estimates of the command line count the chapters that reading ahead failed on and a run reads again, as the app did.
- When a subscription does part of the work, the question of the command line says what the rest costs and which model uses the subscription, not only that there is no estimate.
- The comparison no longer shows an ordinary trial as free when a subscription does part of it.
- `translate` and `refine` refuse `--chapters` without a number. It meant the whole volume, so a script with an empty list paid for every chapter.

## [0.5.0] — 2026-12-26

### Added
- A sample to look around with: the empty bookshelf offers a short English story that comes with YomiFlow. It needs no AI, is not translated, and is put on the shelf only once. The empty shelf also says which ways of translating there are (an API key, a model on this computer, a subscription) and where the text goes in each; nothing has to be set up to look around.

### Changed
- The export says more about its result: lines whose translation does not fit the formatting of the book, warnings about the written file, and "Not checked" when epubcheck could not run (it used to read as "Warnings or errors"). `yomiflow export` and `yomiflow run` print the same warnings.
- The privacy page says in full what leaves your computer and when: the text of the step you run, lines handed to a spare model, excerpts of a translation you learn from, and the question which models a provider has (no book text). Nothing new is sent. A new page, `docs/SUPPORT.md`, says which installers, providers and formats have been run for real and which are still experimental.

### Fixed
- The EPUB check no longer says "Passed" when epubcheck stopped with an error and gave no message.
- A run is called local ("runs on this machine") only when no other model can get its lines. If a model elsewhere may take over the lines your translate model refuses or fails on, the estimate and the question before a run name it, in the app and on the command line, and say that it is not in the estimate. A script that runs `translate`, `run` or `queue` on a local model needs `--budget` or `--yes` when such a paid model is set.
- A model on a subscription plan is no longer shown as "price unknown". The estimate, the question before a run, the monitor and the model comparison name it, quote only what the other models cost, and say that the spending cap cannot count or stop its quota. An AI review model of unknown price is named in a step-by-step run too, when the settings turn AI review on.
- The price of a whole series adds the exact estimate of each volume. Many small volumes, each rounded to the cent first, could show as "$0.00–$0.00". A cost too small to show is now "<$0.001", not zero, and a spending cap of 0 is shown as a cap of 0, not as "no cap".
- Two series whose names differ only in signs a file name cannot carry ("A:B" and "A?B") no longer export into one file, where the second book replaced the first. The later series gets a short mark in its file names. An export no longer replaces a file in the export folder that YomiFlow did not write, also when the book was exported to another folder called `out` before, by this version or an older one: it gets a number instead. Names that differ only in upper and lower case count as one file, as they do on Windows and macOS.
- Automatic mode for a whole series no longer skips a finished volume whose EPUB was deleted or written over by another volume: it writes the book again, without calling a model. After the library folder was moved, finished books can be downloaded again.
- An export that comes out damaged is not saved any more: the EPUB is checked before it replaces the one exported before, which stays as it was.
- A line edited while the book was being exported no longer counts as exported: automatic mode writes the book again.
- Automatic mode no longer reports a clean finish when the exported book keeps lines in the original or YomiFlow's own check of the written file found something: the result names both and points to the Export section, where the findings of epubcheck are too.
- When a whole series is translated and reviewed and only EPUB files are left to write, automatic mode needs no connected model and no budget, and says that nothing is charged. If a line changes before the run is over, no model is called for it: you are asked again, with the cost.
- Translating some lines again (one kind of finding, the missing lines, the characters changed in the notebook, a single step) now also says when another model may get the lines your translate model refuses or fails on. Before, only the questions about a whole volume or series named it.
- A model of Ollama's cloud (`cloud` in its name) is no longer called local or free: it runs on Ollama's servers. The estimate says that its price is unknown, and a script that uses one needs `--budget` or `--yes`.
- `yomiflow translate --start-over reread` in a script asks for `--budget` or `--yes` when the models that read ahead cost money, also with a translate model on this computer. The model comparison counts the cost of reading failed chapters again.
- The question before a run says that a spare model gets the part of the chapter around the lines too, and that a spending cap cannot stop a model whose price is unknown. The privacy page says what a spare model gets. `yomiflow retranslate-scene` names the spare models too.
- A script that runs `yomiflow probe --model` is asked for `--yes` when the model it tries costs money, whatever the settings use, and so is one that uses a priced model on a server elsewhere that takes no key.

## [0.4.0] — 2026-12-25

### Added
- Arrange the bookshelf by dragging: drop a cover between two volumes to renumber it, on another shelf to move it there, on a lone book to make a series of the two, or among the lone books to take it out of its series. Drag a series' name to order the shelves. The new numbers show while you drag, other volumes are renumbered only after you agree, and Undo takes the last change back. Translations and hand edits stay with the book, and the notebook follows the new numbers.
- A "⋯" menu (or right click) on books and series: edit title, series and volume number, move, rename, merge, take out of the series, remove. Select several books with Ctrl or Shift and do it to all of them.
- The bookshelf can be sorted (opened lately, your own order, name, newest import, translated share), shown as a list, and its shelves folded.
- Check books before they are imported: files you add show in a table with their cover, title, series and volume number to correct, one series can be set for all of them, and a file that is on the shelf already or a number in use is pointed out. Series are recognised however the book spells them.
- Drop files on a series to import them straight into it; only a book in doubt is asked about. Add a whole folder by dropping it, or with "Choose folder" (not in the Linux app, whose file dialog cannot choose one). Imports go on while you use other pages, and a card in the sidebar shows how far they are.
- Reset: take a whole series, single volumes, chosen chapters or a series' notebook back to how they were after the import, from the "⋯" menus, the selection bar or the volume page. Nothing is translated and no model is called. Lines edited by hand stay unless you tick them too and confirm; before those or a notebook go, the data is backed up and the app says where. Exported files, the reference translation and the amount spent stay.

### Changed
- The bookshelf scrolls smoothly with many books: covers are scaled down to the size they are shown at and loaded as they come near, and a running translation redraws only its own book. In the Linux app covers are scaled beside the page, and books passing under a resting pointer no longer play their hover effect.
- Long chapters in the Linux app: reading and the side-by-side view scroll smoothly, side by side opens more than twice as fast, and typing in it no longer lags.
- Picking up a book no longer makes the Linux app stall for up to a quarter of a second, nor does its label when it first shows.
- With many series, the covers show about a second sooner when the app opens: the cost of translating a series is worked out when you ask for it, no longer for every shelf at the start.
- The app remembers the small covers it made, so from the second start on scrolling along the shelves for the first time is smoother as well.

### Fixed
- The Linux app takes files and folders dropped from a file manager again. Recent WebKitGTK versions no longer tell the app about them, and dropping one replaced the app with a list of files.

## [0.3.3] — 2026-12-25

### Added
- When the translation deliberately uses other terms of address than the notebook for a pair nearly every time ("tôi/cậu" where it says "tao/mày"), the notebook page offers those words: take them or keep the pair with one click. Taking them needs no new translation. A pair that came with an earlier volume changes from this volume on.

### Changed
- A finding that says the notebook may be wrong now links to the notebook.

## [0.3.2] — 2026-12-24

### Added
- Start over: under "More actions", translate a whole volume again with the current model, keeping the notebook or reading the book ahead again. Hand edits stay, the old text can be read until its replacement is there, and a stopped run goes on later. On the command line: `yomiflow translate <id> --start-over keep`.
- Compare two to six models on the sample chapter instead of two. Mark the best version passage by passage while reading, then see a table of picks, failed lines, time and cost, and make the winner your Translate model with one button. A model that runs out of quota drops out without losing what the others wrote.
- The monitor shows usage per step with the cache share, every AI call with its tokens, time, cost and error, and each line that failed with every refused try. Finished jobs are listed from the start with their date, not only the latest of each volume.
- Save a report of a run to attach to a bug report, or open the log folder, right from the monitor. The report holds only numbers, error codes, model names and places in the app's code, so nothing of the book or of your folders is in it.
- Automatic translation now ends with the EPUB: one click takes a book from the shelf to the finished file.
- Claude through your own Claude Code and Claude plan, as an experiment. It is off until you read the warning about Anthropic's terms and turn it on under Settings, Connections; an Anthropic API key remains the safe way.
- For English books, the checks find lines that lost a spoken line or the narration beside it, and remarks the AI wrote instead of a translation. Such a line is asked again while translating.
- When a model forgets to say who speaks in a scene, it is asked for that alone, so the address check can look at the scene.

### Removed
- Sign in with ChatGPT inside the app, which was experimental and never worked with a real account for certain. Use your plan through Codex CLI instead. Steps set to it say so, and the session it saved on this machine is deleted.

### Changed
- A volume and a series now open in automatic mode: one click takes them to the EPUB. "Pipeline" is called "Step by step". The trial chapter and the comparison are offered in both. A finished book has a button to its EPUB on the first card.
- The address check no longer takes someone the line talks about ("cô" for a teacher, "chị phó chủ tịch") or turns to by name halfway for the listener. On three real chapters 14 false warnings became 6, while it still finds as many of 1,900 words made wrong on purpose.
- The editing pass keeps one conversation per chapter instead of sending the whole chapter again for every scene. With agy it now reads most of the chapter from the cache, where it read none before.
- Fewer false warnings about address terms: the check now reads the original beside the translation, so "mình" for "yourself" or "bạn" for "friend" is no longer flagged. A line the AI marked as a deliberate change is listed only when it really uses other terms; when it uses a third form, it is a warning.
- A few lines that fail no longer stop a run. Up to 5 lines, or 2% of a long book, stay in the original, the run goes on to the end, and each of them is listed with the reason and a button to try them again. Before, one such line kept a whole volume from being edited, checked and queued.
- A line that keeps failing is asked again on its own, with only its neighbours, then by the next models of the route and the review model. Lines whose formatting tags have only one possible place are put right without asking a model at all.
- A failed run now says which step and which model failed, the HTTP status, what to do about it and what the provider itself said, with keys masked. Before, an exhausted OpenRouter key limit read only "HTTP 403: no permission".
- Every job writes its start and its end to the log file. An unexpected error shows a short reference to look up there, instead of "cannot reach the core".
- Every model call is stored with its attempts and error, and with its chapter and scene when it belongs to one. Replies the app could not use are kept in the local database (newest 200 per volume), never in the log file, because they contain the book's text.
- Codex and agy stay open during a run and each chapter is one conversation, so a new scene sends only itself. In tests agy read 78–90% of every later scene from its cache instead of nothing, and Codex needed about a seventh of the uncached tokens. Codex also no longer carries tools and skills a book never uses.
- More prompt-cache hits with API keys: OpenRouter, xAI, Mistral and Fireworks keep a chapter on the server that has it cached, and Claude and Qwen on OpenRouter are now cached at all.
- The Anthropic provider uses Anthropic's own API, which has a prompt cache, and sends each Claude model only the settings it accepts.

### Fixed
- Two middle-aged or old characters of equal standing no longer talk like classmates (tớ/cậu) in new notebooks: whoever the narration calls ông or bà is addressed that way.
- Codex with thinking off now runs at its lowest level. Before, it silently used the model's default, medium.
- Reading ahead no longer splits a chapter when the model used up its limit on reasoning: it asks once more with a higher limit and keeps that limit for the rest of the book.
- A provider added in Settings while the list of providers was still loading now shows up without reloading the page.
- The list of providers loads faster on Windows: local servers (Ollama, LM Studio) are now looked for at the same time, not one after another.
- The desktop app now writes its run log to `logs/desktop.log` in the data folder, with API keys masked. Before, a backend error left no trace once the app closed.
- A subscription agent (such as agy) that ends a turn with a notice instead of an answer, for example when the quota is used up, is now an error with its own words. Before, the notice counted as a translation with every line missing, once per scene.
- A scene answered without a single translated line goes to the next model of the route. After three such scenes in a row the app tries one neutral test line: if the model cannot translate that either, the run moves to the next model for good, or stops and quotes what the model said.

## [0.3.1] — 2026-12-24

### Added
- A switch in Settings turns the per-volume spending cap off and back on. While it is off, start and series confirmations no longer promise a stop at a cap, and the optional series budget still applies.
- A realtime run monitor on the volume page and a new Monitor screen: phase rail, current activity, elapsed/ETA, spend against the cap (or that the cap is off), tokens, calls and cache, the current and per-stage models, route switches, retries and every active job or series queue, with a recent-jobs history.
- Job progress is kept in a persistent log (newest 1,000 lines per job), so the monitor's history is still there after a refresh or reopening the app.

### Fixed
- OpenRouter now follows YomiFlow's reasoning level: `off` disables reasoning when the model allows it and uses the lowest supported effort when reasoning is mandatory (e.g. Gemini 3.8 Flash), falling back to `low` when model metadata is not cached. Previously the provider ignored the setting, so models defaulted to medium/high reasoning and the first read-ahead call could sit at 0% until the 600 s timeout. `GET /models` reasoning metadata is cached with prices in `price-cache.json`.
- OpenAI-compatible gateways that advertise per-model pricing in `GET /models` (e.g. OpenRouter) now populate `price-cache.json` automatically, and `EstimatePanel` refreshes unpriced providers on load without any manual price entry.
- Exact billed USD returned in `usage.cost` is now recorded in `llm_call.cost_usd` and settled against the budget cap even for brand-new models not yet listed in `PRICES`.
- Unknown models routed through gateways fall back to the built-in list price floor (stripped `vendor/` suffix, never applying DeepSeek's off-peak discount).
- Models without an upfront price now ask once calmly, hide the contradictory "Stops past $X" cap line, and show "Cost tracked by provider" while running at $0 recorded spend (`ADR-0008`).

## [0.3.0] — 2026-12-24

### Added
- A second, automatic run mode in the app: it approves the notebook, runs the AI review and one bounded retranslation pass over the QA findings that remain, and can finish a whole series the same way; the existing pipeline mode stays the default and keeps its stops (`ADR-0025`).

## [0.2.1] — 2026-12-22

### Fixed
- On Windows, opening the library right after the app or a command was killed could fail with "disk I/O error"; it waits for Windows to let go of the files now.

## [0.2.0] — 2026-12-22

### Changed
- At a terminal, a command that spends money asks once before its first paid call and shows the estimate when it has one (`ADR-0012`). `--yes`, `--budget`, `--json`, `--dry-run`, free local models and runs without a terminal behave as before.
- Text separated only by `<br/>`, or wrapped in one `<center>`/`<font>`, is cut into lines at import, and text in `<address>`, `<pre>` or directly in `<figure>` is translated (pipeline 11). Volumes imported earlier keep their translation and export as before; export says when a re-import would help.
- A trial chapter is a chapter of the story, not the contents page or a foreword, and only that chapter is checked afterwards. It no longer needs the review model's key.
- An API key is tried as soon as it is saved, also for a provider no step uses yet.
- `bible-retranslate` takes names as well as ids and exits with 2 for a name that is not in the notebook; `list` and `status` mark a dry run instead of calling it translated.
- A release is drafted only after the whole test suite passes on that commit.
- An AI review leaves chapters the model did not score out of the average and says how many there are.
- The agent docs name one rule file per area, each with a map from file to symbols.

### Fixed
- The AI review could write speaker codes and note text into the translation, and from there into the exported book. Codes already stored by 0.1.3 are left out of the export and reported by the checks.
- Export failed when a font without Vietnamese letters was dropped and the CSS held an invalid declaration.
- The table of contents glued the two halves of a heading with a line break and lost the second of two headings; hand-edited lines were changed on export; export styling lost to the book's own classes and justified centred pages.
- Chapters without `xmlns`, or named in another letter case, were skipped in silence; TXT chapters such as "Volume 1 Chapter 3" or "Chapter 1.5" were not recognised.
- Ctrl-C kept sending paid calls; a stopped retranslation of changed characters started again from the first scene; a full disk did not stop the other chapters; one server error ended a run signed in with ChatGPT.
- A series queue translated with a notebook that missed chapters; an empty notebook reply was stored as finished.
- With two windows open, Stop did nothing in the second one and a live job could be shown as interrupted; a job could stay "running" after a full disk; a cut-off backup made before an upgrade counted as a good one.
- A wrong model address showed a Python error; the example in `docs/LOCAL-MODELS.md` still sent the read-ahead to a paid model.
- The app: the last job's failure shows on a finished volume, the offer to retranslate after a notebook change survives leaving the page, saving no longer scrolls back to the linked line, and a file dropped outside the library cannot replace the app.
- The editor: Back with an unsaved line really asks before leaving; words typed while a line is being saved and half-typed translator's notes are kept; a broken formatting tag is named in the app's language; `&` no longer shows as `&amp;`.
- The app said "running" for up to 15 s after a job had ended (Linux), "Starting…" near the end of a run, nothing at all after Stop, and "Nothing left to look at" while the findings were loading or had never been checked.
- With the app in English, the findings were still in Vietnamese. After a wrong API key was replaced, the old key's error stayed on the page.
- Replies refused by a content filter were left out of the budget; a connection dropped while Anthropic answered failed the scene without a retry.
- Replacing `&` printed `vàamp;` in the book; some slow replacement patterns could hang a run, and a rule that is skipped now says why.
- Stopping the editing pass reported it as finished; a translator's note written during a retranslation was lost.
- Long pages imported in half a minute instead of a second; a page listed twice broke the import; re-importing an edited book swapped the translations of repeated lines.
- A reference translation that lacks a scene was paired wrongly from there on; learning from one called a Japanese source English.
- The export panel named the wrong file; very long series names could not be exported; the bilingual book printed inline pictures twice and was listed outside its series on the shared shelf.
- One device on the network could take every connection of the shared shelf.
- False alarms about repeated words that the source repeats too, words that start with an apostrophe, and jobs such as "ông bác sĩ".
- The finished page counted edited lines as translated again and put the AI review's cost under Translate.

## [0.1.3] — 2026-12-21

### Added
- Custom EPUB export typography and bundled Vietnamese reading fonts (`ADR-0022`, `yomiflow style`, Settings export styling options).
- Autonomous AI review pipeline (`ADR-0023`, `yomiflow review` with editor/resolve/audit passes and round caps).
- Token optimization phases 0–4 and CLI flags (`--dynamic-bible`, `--compact-tags`, tighter compact reduce).
- React component tests (`@testing-library/react` + `happy-dom`) for `ConfirmProvider`, `JobsProvider`, and `SearchSelect`.
- CI guardrails: `rustfmt`, `cargo clippy`, OpenAPI `schema.d.ts` drift check, dependency vulnerability audits (`pip-audit`, `pnpm audit --prod`, `rustsec/audit-check`), and agent-doc drift contract test.

### Changed
- **24-hour background update check is now opt-in** (disabled by default on first launch) and update-check network traffic (`latest.json` from GitHub Releases over HTTPS) is documented in `PRIVACY.md`, `README.md`, `README.en.md`, and `docs/INSTALL.md`.
- Migrated the desktop UI off `window.__TAURI__` to `@tauri-apps/api` (`2.13.0`) and disabled `withGlobalTauri` in `tauri.conf.json`.
- Enabled explicit `"strict": true` in `tsconfig.app.json` and `tsconfig.node.json`.
- Synced `AGENTS.md`, `docs/ARCHITECTURE.md`, `docs/agents/SKILL.md`, and `.claude/rules/` with current modules, migrations, prompt versions, and `review`.

### Fixed
- Created SQLite backup files with private permissions (`0o600` via `O_CREAT | O_EXCL | O_WRONLY` + chmod fallback) instead of default umask `0o644`.
- Hardened `_epubcheck()` on Windows against `.bat`/`.cmd` argument parsing (BatBadBut via `resolve_argv`) and scrubbed custom providers' `api_key_env`.
- Aborted parallel translation workers and repair loops immediately on `BudgetExceededError` and `MissingAPIKeyError` (previously not setting `_abort`, and swallowed under `LLMError` in repair).
- Pre-compiled post-translation replacement rules once per batch, bounded pattern/replacement lengths (500/1000), and rejected nested-quantifier ReDoS regexes via static AST validation.
- Enabled FastAPI lifespan in the desktop sidecar and closed `jobs.lock` cleanly on shutdown.
- Reset rejected `sidecar()` cached promises so transient startup failures can retry.
- Hardened SSE streaming (`streamEvents`): stops retrying on HTTP `401`/`403`, adds exponential backoff with jitter capped at 30s, honors `AbortSignal` during retry sleep, cancels/releases the reader in `finally`, and catches malformed JSON payloads in `JobsProvider`.
- Waited for client EOF in the Rust `health_check` test to prevent macOS RST flakes.

## [0.1.2] — 2026-12-21

### Added
- Improved desktop auto-update experience: live download progress bar (% and MB downloaded/total) and
  verifying/installing status, release date and collapsible release notes before installing, immediate display of
  the installed version on Settings → Data & Updates, direct tag links (`/releases/tag/vX.Y.Z`) for portable and
  `.deb` builds, and a quiet 24-hour background update check (toggleable in Settings, never downloads or installs
  automatically) with a sidebar indicator and "Skip this version".
- Running-job warning and confirmation before installing an update so active translations pause cleanly with
  saved progress before restarting.

### Fixed
- Localized, actionable update error messages (offline, signature mismatch, disk space, permission, HTTP 404/5xx)
  instead of raw Rust errors, including fixing `HTTP 504 Gateway Timeout` classification and ignoring status-like
  digits inside URLs.
- Cached the checked update object in the desktop shell so installing no longer performs a duplicate network
  `.check()` call, and guarded against concurrent install requests.

## [0.1.1] — 2026-12-20

### Added
- Translate from the Japanese original (ADR-0018): a volume's source language (English or Japanese) is read from
  the book at import, or set with `--source-lang` (import, run, reimport, inspect) or in the app's import sheet,
  and shown on the volume page. Japanese books are split on 「」『』 and 。！？, show furigana to the model without
  leaking it into the export, get Japanese-aware read-ahead (pronoun and honorific hints such as 俺, 僕, -senpai),
  prompts (Hepburn names, honorifics kept as -san/-senpai), QA (Japanese left in a line) and length checks, and
  export as horizontal left-to-right Vietnamese. English books are unchanged.
- Learn from an existing translation (ADR-0017): add a Vietnamese EPUB/TXT of a volume from your own disk; YomiFlow
  pairs its paragraphs with the English and, as a paid step you confirm, proposes character names, terms and forms
  of address with quotes as evidence (never over your own choices; the notebook then needs approving again). Up to
  five passages can serve as style examples in the translation prompt (`p2-v7`; unchanged when none are set). The
  file stays on your computer; excerpts go to the model provider only when learning or as examples. CLI: `yomiflow
  reference <vid> add|learn|examples|remove`.
- Translator's notes as EPUB footnotes, off by default (notebook page, or `yomiflow translator-notes <id> on`):
  the AI may add a few short Vietnamese notes per chapter (foods, honorifics, puns), at most 5 kept per chapter;
  they export as EPUB 3 footnotes (a superscript link and a pop-up note at the end of the chapter). Notes can be
  edited or deleted in the editor; a hand-edited line keeps its note; QA flags notes over 40 words and repeated
  ones. With the option off the prompt, the caches and the exported book are exactly what they were.
- Compare two models on the first chapter, judged blind: the volume page's "Compare two models" translates the
  sample chapter with both (about twice one trial, quoted before anything is paid), shows the versions side by side
  as A and B in a random order, and names the models and what each cost only after you pick the better one or
  "about the same". The volume's own translation is not touched; the pick is remembered per series (ADR-0020).
- Bilingual EPUB export (`yomiflow export --bilingual`, `bilingual` on `POST /api/v1/volumes/{vid}/export`, a
  "Bilingual (English + Vietnamese)" checkbox next to Export EPUB): each translated body paragraph follows its
  English original, which is smaller and grey (legible on e-ink). Titles, captions, list items, the TOC and the
  metadata stay Vietnamese; untranslated lines appear once. Saved as `… (vi) (song ngữ).epub`, beside the plain
  export.
- Send books to a phone or e-reader over Wi-Fi: Settings → "Send books to your reader (OPDS)" (or
  `yomiflow share`) shares the exported books read-only as an OPDS catalog that KOReader, Moon+ Reader and
  FBReader can browse, behind a user name and a fresh PIN. Off by default, never on by itself after a restart,
  and separate from the local API, which stays on `127.0.0.1` (ADR-0016). Port: `[run] opds_port` (8789).
- Suggestions from your own hand edits (Tools page, `yomiflow rules <id> suggest`, `/api/v1/.../rule-suggestions`):
  a correction you made by hand in several lines of a series (e.g. “tiền bối” → “senpai”) is offered as a
  whole-word replacement rule, which also says how many unedited lines it would change, or as a notebook entry
  when one English term clearly matches; dismissed suggestions stay dismissed. Free and offline: no model call.
- "Translate whole series" on each series shelf: the app reads ahead and translates the volumes in order (like
  `yomiflow queue`), with a cost estimate and an optional series budget before it starts, and stops at the first
  volume whose notebook is not approved yet, with a notification and a link to that notebook. While it runs, the
  series' volumes take no other job (ADR-0021).

- Reasoning effort setting in Settings (`[run] thinking`: `off` / `low` / `high`, default `off`, mapped to lowest
  available level on agents such as `agy` instead of silently defaulting to `high`).
- Desktop UI/UX polish: 4 accessible tabs in Settings with recommended secret store pre-selected, compact
  standalone bookshelf grid with status filter chips, grid-based 2-column Volume layout above 768px with live
  bilingual filename preview and collapsible `epubcheck` output, per-chapter QA warning badges with Next issue
  jump and chapter pager in Editor, readable character names in Inbox, auto-suggested second model in Compare,
  neutral disabled primary buttons, furigana toggle & `<tN>` editing hint in Japanese side-by-side mode, and
  cleaner Bible relation dropdowns.

### Fixed
- Real-trial bugfixes: isolate Calibre subprocesses from active virtualenvs, strip Aozora ruby marks from
  Japanese chapter titles across Editor/Volume/QuickSearch, use Japanese length ratio and numeric-only anchors
  for Japanese reference alignment, append `(song ngữ)` to exported bilingual EPUB `<dc:title>` unless set
  explicitly, and align CLI `--thinking` choices with `off`/`low`/`high`.
- Error messages are no longer half English: the CLI says them in Vietnamese (`lỗi:`, `cảnh báo:`, argparse's own
  usage errors too), and the app shows keyring, vault, API key, EPUB, model list and connection errors through
  stable codes in Vietnamese or English, without Python class names.
- The review inbox no longer says "no issues left" when nothing is translated yet: it says there is nothing to
  check and links to the volume; a partly translated volume says how many lines were checked.
- Offline, a run says "can't connect to the model" within seconds instead of sitting ~40 s on "starting": the
  progress line shows the retry at once, a connection that never opens gives up after 3 short tries (10 s connect
  timeout, Gemini and ChatGPT sign-in included), and the job ends with its own "check your network" message. A slow or busy server that does answer,
  or a network blip after the run got going, keeps the full retries.

## [0.1.0] — 2026-12-17

First public release.

### Added
- Desktop app (Tauri 2 + React) over a local Python sidecar: library with drag-and-drop import, volume stepper
  with cost estimate before any paid step, bilingual editor with Review Desk layers (source / draft / final, with
  restore), issue inbox, character & address bible review, settings for AI connections and key storage.
- Import EPUB and TXT (encoding detection, chapter detection); MOBI/AZW3/DOCX/FB2 through a local Calibre.
- Two-phase translation: Phase 1 builds a series bible (characters, glossary, directed address edges `A → B`);
  Phase 2 translates scene by scene with prefix caching, checkpoints and a guarded refine pass.
- QA for pronoun slips, leftover English, quotes, placeholders, glossary drift; hand edits are locked against any
  machine write.
- Connections: official APIs (DeepSeek, Gemini, OpenAI-compatible), local models (Ollama, LM Studio), and
  subscription agents run through their own CLIs (`codex`, `agy` over ACP).
- Secret storage in the OS keyring, a password vault (Argon2id + AES-256-GCM) or session-only.
- CLI with `--json` output and stable exit codes for scripting and other agents. `yomiflow serve` starts the
  local `/api/v1` alone, with a bearer token printed at startup (`--origin` allows a browser dev server).
- Volume page findings: Ignore a false alarm, review a line in context (source, neighbours, quick edit), or
  "Always keep" a name/title/English word — it goes into the notebook (`POST /api/v1/volumes/{vid}/keep`) and QA
  stops flagging it. Leftover-English checks skip names, honorifics and romaji titles.
- Style checks (leftover English, address, quotes, glossary…) can be switched off per series from the volume
  page ("Choose checks"; `GET/PUT /api/v1/volumes/{vid}/qa-rules`, migration 0007); integrity checks stay on.
- A running job's progress line (scene n of m, reading chapters, off-peak wait) follows the app language.
- The issue inbox names each kind of problem and can retranslate every line of one kind at once (the server
  picks the lines; hand edits are kept).
- The sidebar folds to an icon rail for reading (button or Ctrl/⌘+B, remembered; running jobs become small
  progress tiles), with a smooth slide that respects reduced motion. Inside a volume it lists that volume's
  pages (overview, translation, notebook, issue inbox with its count, tools); recently opened volumes follow.
  It folds by itself on the Translation page (Settings → Appearance can turn that off).
- Quick search (Ctrl/⌘+K or the sidebar): jump to any volume, a page or chapter of the open volume, the shelf or
  Settings; matching ignores case and Vietnamese diacritics.
- "Try the first chapter": a trial job (`sample`) reads the volume ahead for names and address, translates only
  the first chapter that reads like prose, and checks it; the full run later keeps that chapter.
- The app refuses to export segments whose re-translation failed (`stale`) until you confirm.
- First run without an AI key: the volume page and library point to Settings instead of asking about cost;
  jobs whose model cannot run are refused up front (`GET /api/v1/readiness`, `ready`/`not_ready` in the plan).
- The desktop window opens at once while the backend starts; if it fails, the page shows why (last stderr lines).
- `yomiflow run` resumes when rerun; `run`, `refine`, `fix-pronouns`, `retranslate-lines` exit non-zero when
  segments or Phase 1 chapters failed; a missing input file is a one-line error (exit 7).
- Robustness: over-long chapters are read in parts by Phase 1 (no silent cut at 120k characters); a network
  outage fails one scene instead of the chapter; editing a call name re-queues affected scenes; QA no longer
  flags Vietnamese "to/in/me" as English; OpenAI out-of-credit errors stop at once and reasoning models get
  `max_completion_tokens`.
- CLI: a rejected value (blank search, malformed bible, bad option value) prints one `error:` line and
  exits 2 instead of a traceback with exit 1 (`-v` still shows the traceback, same exit code); a `--config`
  file that does not exist is refused; `yomiflow --model X probe` probes X; `bible-import` runs the same
  checks as the app (duplicate ids, edges to unknown characters).
- Robustness: a damaged EPUB is reported as such (exit 7 / HTTP 422) instead of crashing; control
  characters pasted into a hand edit no longer break export; moving the data folder keeps covers and
  export working; QA stays fast with large imported term sets; a timed-out or interrupted `codex` run
  takes its whole process tree down; Sign in with ChatGPT (experimental) reports network failures as
  retryable.
- Desktop: unsaved edits ask before you leave the editor; a refused save in the reading view stays open
  with its reason; the volume page and shelf update while a job runs; importing several files keeps
  going past a bad one and leaves only the failures to retry; every job kind has a label; installers
  carry LICENSE, THIRD_PARTY_NOTICES and the font licences.
- Job results are structured (`outcome` code + `outcome_data` on every job row, migration 0006): the app
  shows them in its own language instead of the sidecar's Vietnamese summary, and a job cut short by a
  closed app says so (`interrupted`).
- Installers carry `THIRD_PARTY_LICENSES.txt` with the licence of every bundled Python package, CPython,
  JavaScript package and Rust crate. The version is set in one step (`desktop/scripts/set_version.py`),
  and a test fails if the eight files that carry it disagree.
- Small fixes: a job that ran out of retries reports at once instead of waiting once more;
  `translate --chapters` with no such chapter is a usage error (exit 2) like `refine`; exported EPUBs
  follow the umask (were always owner-only); the app uses English singulars ("1 line") and sets
  `<html lang>` to the chosen language; update errors are no longer wrapped twice.
- Data safety: the app and the CLI opening the database together right after an upgrade no longer
  fail (one migrates and backs up, the other waits); an older YomiFlow refuses a database written
  by a newer one instead of running on it; two sessions sharing the password vault keep each
  other's keys instead of the last write dropping the other's.
- Sign in with ChatGPT (experimental): a stray local request to the sign-in callback no longer ends
  the sign-in, and tokens never appear in a `repr`.
- Contributor and coding-agent guide: `AGENTS.md` with path-scoped rules in `.claude/rules/`, an architecture
  overview (`docs/ARCHITECTURE.md`) and architecture decision records (`docs/adr/`) cited from the code.

### Known limitations
- Installers are not code-signed: macOS Gatekeeper and Windows SmartScreen warn on first launch (see README).
