#!/usr/bin/env bash
# Theme Selector - per-user installer (no root needed).
#
#   Program files : ~/.local/share/theme-selector/app/
#   Launcher      : ~/.local/bin/theme-selector
#   Icons         : ~/.local/share/icons/hicolor/*/apps/theme-selector.png
#   Menu shortcut : ~/.local/share/applications/theme-selector.desktop
#                   (named in the system language, English "Theme Selector" as fallback)
set -eu

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
APP_DIR="$DATA_HOME/theme-selector/app"
BIN_DIR="$HOME/.local/bin"
LAUNCHER="$BIN_DIR/theme-selector"

case "${LC_ALL:-${LC_MESSAGES:-${LANG:-en}}}" in pt*) L=pt ;; *) L=en ;; esac
say() { if [ "$L" = pt ]; then printf '%s\n' "$2"; else printf '%s\n' "$1"; fi; }

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  say "Usage: ./install.sh        Installs Theme Selector for the current user (no root needed)." \
      "Uso: ./install.sh        Instala o Theme Selector para o usuário atual (não precisa de root)."
  exit 0
fi

if [ "$(id -u)" -eq 0 ]; then
  say "Please run this as a normal user, not as root (it installs into your home folder)." \
      "Execute como usuário normal, não como root (a instalação é feita na sua pasta de usuário)."
  exit 1
fi

# --- dependencies -----------------------------------------------------------
if ! command -v python3 >/dev/null 2>&1; then
  say "python3 was not found. Install it first." "python3 não encontrado. Instale-o primeiro."
  exit 1
fi
if ! python3 -c "import gi, cairo; gi.require_version('Gtk','3.0'); gi.require_version('Gdk','3.0'); from gi.repository import Gtk, Gdk" >/dev/null 2>&1; then
  say "Missing dependencies. On Debian/Ubuntu/PikaOS/Mint install them with:" \
      "Dependências ausentes. No Debian/Ubuntu/PikaOS/Mint instale com:"
  echo "  sudo apt install python3-gi python3-gi-cairo python3-cairo gir1.2-gtk-3.0"
  exit 1
fi

# --- copy files ---------------------------------------------------------------
say "Installing Theme Selector..." "Instalando o Theme Selector..."
mkdir -p "$APP_DIR" "$BIN_DIR"
rm -rf "$APP_DIR/locale"
cp "$SRC_DIR/theme-selector.py" "$APP_DIR/theme-selector.py"
cp -r "$SRC_DIR/locale" "$APP_DIR/locale"
chmod 755 "$APP_DIR/theme-selector.py"

# --- icons (hicolor) ----------------------------------------------------------
for size in 16 32 48 64 128 256; do
  icon_src="$SRC_DIR/icons/hicolor/${size}x${size}/apps/theme-selector.png"
  if [ -f "$icon_src" ]; then
    mkdir -p "$DATA_HOME/icons/hicolor/${size}x${size}/apps"
    cp "$icon_src" "$DATA_HOME/icons/hicolor/${size}x${size}/apps/theme-selector.png"
  fi
done
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t "$DATA_HOME/icons/hicolor" >/dev/null 2>&1 || true
fi

cat > "$LAUNCHER" <<LAUNCH
#!/bin/sh
exec python3 "$APP_DIR/theme-selector.py" "\$@"
LAUNCH
chmod 755 "$LAUNCHER"

# --- menu shortcut (Name[xx] entries are generated from the installed .po files) ---
if ! THEME_SELECTOR_EXEC="$LAUNCHER" python3 "$APP_DIR/theme-selector.py" --install-desktop >/dev/null 2>&1; then
  say "Warning: could not create the menu shortcut. You can still run: $LAUNCHER" \
      "Aviso: não foi possível criar o atalho do menu. Você ainda pode executar: $LAUNCHER"
fi

say "Done!" "Pronto!"
say "  Program : $APP_DIR" "  Programa : $APP_DIR"
say "  Command : $LAUNCHER" "  Comando  : $LAUNCHER"
say "  Shortcut: $DATA_HOME/applications/theme-selector.desktop (look for it in the applications menu)" \
    "  Atalho   : $DATA_HOME/applications/theme-selector.desktop (procure no menu de aplicativos)"

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) say "Note: $BIN_DIR is not in your PATH yet. Log out and in again, or use the menu shortcut." \
         "Obs.: $BIN_DIR ainda não está no seu PATH. Saia e entre na sessão de novo, ou use o atalho do menu." ;;
esac
