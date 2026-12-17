# README images

Every image here is generated, so it can be redone after a UI change:

| File | What |
|---|---|
| `banner-light.png`, `banner-dark.png` | the banner at the top of `README.md` / `README.en.md` (the app's fonts and colours) |
| `screen-*.png` | the real app at 1280×800, Vietnamese UI, over a demo library of invented books |

The books, names and Vietnamese lines in the screenshots are written for
`desktop/scripts/readme_demo_server.py`; no copyrighted text is involved, and the "translation" comes
from a lookup table behind the offline echo provider (no key, no cost).

## Regenerate

On GitHub: run the **readme-shots** workflow (Actions → readme-shots → Run workflow), download the
`readme-images` artifact and copy its PNGs here.

Locally (any OS, after `uv sync` and `pnpm --dir desktop/app install`):

```bash
pnpm --dir desktop/app exec playwright install chromium
README_SHOTS="$PWD/docs/images" pnpm --dir desktop/app exec playwright test readme-shots
```

On Windows PowerShell: `$env:README_SHOTS = "$PWD\docs\images"` before the second command.

Keep each file under about 500 KB; `oxipng -o 4 --strip safe docs/images/*.png` shrinks them
without changing a pixel.
