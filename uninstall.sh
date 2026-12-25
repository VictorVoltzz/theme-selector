#!/usr/bin/env bash
# Theme Selector - uninstaller.
#
#   ./uninstall.sh                  removes the program, launcher and menu shortcut
#   ./uninstall.sh --purge          also removes settings, cache and the update-tracking list
#   ./uninstall.sh --remove-qt-env  also removes the Qt environment files created by the app
#   ./uninstall.sh -y               do not ask for confirmation
#
# Never touched: themes/icons/cursors you installed, and your own translations in
# ~/.local/share/theme-selector/locale/
set -eu

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
CACHE_HOME="${XDG_CACHE_HOME:-$HOME/.cache}"
APP_ROOT="$DATA_HOME/theme-selector"
APP_DIR="$APP_ROOT/app"
LAUNCHER="$HOME/.local/bin/theme-selector"
DESKTOP="$DATA_HOME/applications/theme-selector.desktop"
QT_ENV_FILES="$CONFIG_HOME/environment.d/60-theme-selector-qt.conf $CONFIG_HOME/plasma-workspace/env/90-theme-selector-qt.sh"

case "${LC_ALL:-${LC_MESSAGES:-${LANG:-en}}}" in pt*) L=pt ;; *) L=en ;; esac
say() { if [ "$L" = pt ]; then printf '%s\n' "$2"; else printf '%s\n' "$1"; fi; }

YES=0; PURGE=0; QT=0
for a in "$@"; do
  case "$a" in
    -y|--yes) YES=1 ;;
    --purge) PURGE=1 ;;
    --remove-qt-env) QT=1 ;;
    -h|--help) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $a" >&2; exit 1 ;;
  esac
done

if [ "$YES" -eq 0 ] && [ -t 0 ]; then
  say "Remove Theme Selector from your user account? [y/N] " "Remover o Theme Selector da sua conta de usuário? [s/N] "
  read -r ans
  case "$ans" in y|Y|s|S|yes|sim) ;; *) say "Cancelled." "Cancelado."; exit 0 ;; esac
fi

rm -f "$DESKTOP" "$LAUNCHER"
for size in 16 32 48 64 128 256; do
  rm -f "$DATA_HOME/icons/hicolor/${size}x${size}/apps/theme-selector.png"
done
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t "$DATA_HOME/icons/hicolor" >/dev/null 2>&1 || true
fi
rm -rf "$APP_DIR"
rmdir "$APP_ROOT" 2>/dev/null || true       # only if empty (keeps your own translations)
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$DATA_HOME/applications" >/dev/null 2>&1 || true
fi
say "Removed the program, the launcher and the menu shortcut." "Programa, comando e atalho do menu removidos."

if [ "$PURGE" -eq 1 ]; then
  rm -rf "$CONFIG_HOME/theme-selector" "$CACHE_HOME/theme-selector"
  say "Removed settings and cache." "Configurações e cache removidos."
fi

if [ "$QT" -eq 1 ]; then
  for f in $QT_ENV_FILES; do rm -f "$f"; done
  say "Removed the Qt environment files." "Arquivos de ambiente do Qt removidos."
else
  for f in $QT_ENV_FILES; do
    if [ -e "$f" ]; then
      say "Kept (Qt theme setting created by the app): $f   [use --remove-qt-env to delete]" \
          "Mantido (configuração de tema Qt criada pelo app): $f   [use --remove-qt-env para apagar]"
    fi
  done
fi

if grep -q "theme-selector qt" /etc/environment 2>/dev/null; then
  say "The app also wrote a block to /etc/environment. To remove it (needs root):" \
      "O app também gravou um bloco em /etc/environment. Para removê-lo (precisa de root):"
  echo "  sudo sed -i '/^# >>> theme-selector qt/,/^# <<< theme-selector qt/d' /etc/environment"
fi
