# Translating Theme Selector

Translations are plain `.po` files that the app reads directly. There is nothing to compile.

## Add a language

1. Copy the template: `cp theme-selector.pot nl.po` (use the language code, e.g. `nl`, `pt_BR`, `zh_TW`).
2. In the header, fill `Language:` and `X-Native-Name:` (the name shown in the language picker, in that language).
3. Fill in each `msgstr`. Keep the placeholders exactly as in the original (`%s`, `%d`, `%(name)s`) and keep `\n`.
   A translation whose placeholders differ from the original is ignored, so it can never crash the app.
4. Put the file in one of these folders (later ones win):
   - `locale/` next to `theme-selector.py`
   - `/usr/share/theme-selector/locale/`
   - `~/.local/share/theme-selector/locale/`  (per user, no root needed)
5. Reopen the app. It appears in the language picker at the bottom right.

Entries left empty or marked `#, fuzzy` fall back to English.

## Useful commands

    python3 theme-selector.py --make-pot > locale/theme-selector.pot   # regenerate the template after code changes
    python3 theme-selector.py --check-translations                     # report missing / obsolete / broken entries

## How the language is chosen

1. The choice saved in the app (bottom right picker), unless it is "System language".
2. The system language (`LANGUAGE`, `LC_ALL`, `LC_MESSAGES`, `LANG`); `pt_PT` falls back to `pt_BR`, and so on.
3. English.

Right-to-left languages (`ar`, `he`, `fa`, `ur`) mirror the interface automatically.
