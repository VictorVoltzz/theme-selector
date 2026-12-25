# Theme Selector

<p align="center"><img src="icon.png" width="128" alt="Theme Selector icon"></p>

A GTK3 theme selector for Cinnamon and XFCE: global themes, GTK, Cinnamon, XFWM4, icons, cursors, Qt,
Openbox, Metacity and Unity, with search, thumbnails, live previews and downloads from opendesktop.org.

## Install (no root needed)

    git clone https://github.com/VictorVoltzz/theme-selector.git
    cd theme-selector
    ./install.sh

Requires: `sudo apt install python3-gi python3-gi-cairo python3-cairo gir1.2-gtk-3.0`

| What            | Where                                                         |
|-----------------|---------------------------------------------------------------|
| Program         | `~/.local/share/theme-selector/app/`                          |
| Command         | `~/.local/bin/theme-selector`                                 |
| Menu shortcut   | `~/.local/share/applications/theme-selector.desktop`          |
| Icons           | `~/.local/share/icons/hicolor/*/apps/theme-selector.png`      |
| Settings        | `~/.config/theme-selector/`                                   |

The menu shortcut is named in your system language ("Seletor de Temas", "Themenauswahl", ...) and falls back
to the English name "Theme Selector".

## Uninstall

    ./uninstall.sh                  # program, command and shortcut
    ./uninstall.sh --purge          # + settings, cache, update-tracking list
    ./uninstall.sh --remove-qt-env  # + Qt environment files created by the app
    ./uninstall.sh -y               # no confirmation

Themes, icons and cursors you installed, and your own translations, are never removed.

## Languages

English (default) plus Portuguese (Brazil), Spanish, French, German, Italian, Russian, Chinese (Simplified),
Japanese, Arabic and Hindi. Pick one in the top-right corner of the window, or leave it on "System language".

To add a language: copy `locale/theme-selector.pot` to `<code>.po`, translate it and drop it in
`~/.local/share/theme-selector/locale/` (see `locale/README.md`). Reinstalling regenerates the menu entry names.

## Command line

    theme-selector                      open the app
    theme-selector --version
    theme-selector --check-translations
    theme-selector --make-pot > locale/theme-selector.pot
    theme-selector --install-desktop / --uninstall-desktop   (menu shortcut only; install.sh does this for you)
