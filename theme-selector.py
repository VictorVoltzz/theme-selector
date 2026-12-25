#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Theme Selector - seletor de temas GTK3 para Cinnamon e XFCE.

Dependencias (Debian/Ubuntu/PikaOS):
    sudo apt install python3-gi python3-gi-cairo python3-cairo gir1.2-gtk-3.0
Opcionais: xfconf (XFCE), kvantum, qt6ct, qt5ct, gnome-screenshot/scrot (screenshot no Wayland)

Strings em ingles prontas para gettext (dominio "theme-selector").
"""
import glob
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import hashlib
import tarfile
import tempfile
import time
import urllib.parse
import warnings
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gtk, Gdk, GdkPixbuf, GLib, Gio  # noqa: E402
import cairo  # noqa: E402


APP_NAME = "Theme Selector"
__version__ = "1.0.0"
THUMB_W, THUMB_H = 220, 138

# --------------------------------------------------------------------------
# Caminhos e ambiente
# --------------------------------------------------------------------------
HOME = os.path.expanduser("~")
XDG_DATA_HOME = os.environ.get("XDG_DATA_HOME", HOME + "/.local/share")
XDG_CONFIG_HOME = os.environ.get("XDG_CONFIG_HOME", HOME + "/.config")
XDG_DATA_DIRS = [d for d in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":") if d]

THEME_DIRS = [HOME + "/.themes", XDG_DATA_HOME + "/themes"] + [d + "/themes" for d in XDG_DATA_DIRS]
ICON_DIRS = [HOME + "/.icons", XDG_DATA_HOME + "/icons"] + [d + "/icons" for d in XDG_DATA_DIRS]
USER_THEME_DIR = HOME + "/.themes"
KVANTUM_DIRS = [XDG_CONFIG_HOME + "/Kvantum", "/usr/share/Kvantum", "/usr/local/share/Kvantum"]
SCHEME_DIRS = [XDG_DATA_HOME + "/color-schemes"] + [d + "/color-schemes" for d in XDG_DATA_DIRS]
KDEGLOBALS = XDG_CONFIG_HOME + "/kdeglobals"
CONFIG_FILE = XDG_CONFIG_HOME + "/theme-selector/config.json"
REGISTRY_FILE = XDG_CONFIG_HOME + "/theme-selector/installed.json"
XDG_CACHE_HOME = os.environ.get("XDG_CACHE_HOME", HOME + "/.cache")
CACHE_DIR = XDG_CACHE_HOME + "/theme-selector"
ICON_CACHE = CACHE_DIR + "/icons"
OCS_URL = os.environ.get("THEME_SELECTOR_OCS_URL", "https://api.opendesktop.org/ocs/v1").rstrip("/")


# --------------------------------------------------------------------------
# Traducoes: arquivos .po lidos diretamente (sem compilar). Para adicionar um idioma, copie
# locale/theme-selector.pot para locale/<codigo>.po (ex.: nl.po), traduza e reabra o app.
# Pastas procuradas (as ultimas tem prioridade): ao lado do script, /usr/share, ~/.local/share.
# --------------------------------------------------------------------------
LOCALE_DIRS = [os.path.join(os.path.dirname(os.path.realpath(__file__)), "locale"),
               "/usr/share/theme-selector/locale", "/usr/local/share/theme-selector/locale",
               XDG_DATA_HOME + "/theme-selector/locale"]
_PH = re.compile(r"%(?:\([^)]+\))?[-#0 +]*\d*(?:\.\d+)?[sdifr%]")
RTL_LANGS = ("ar", "he", "fa", "ur")


def _po_unquote(s):
    s = s.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), s)


def parse_po(path):
    """Le um .po. Retorna (cabecalho, {msgid: msgstr}); ignora entradas fuzzy e vazias."""
    meta, entries = {}, {}
    st = {"id": None, "str": None, "cur": None, "fuzzy": False}

    def flush():
        mid, mstr = st["id"], st["str"]
        if mid is not None and mstr is not None:
            if mid == "":
                for line in mstr.split("\n"):
                    k, sep, v = line.partition(":")
                    if sep:
                        meta[k.strip()] = v.strip()
            elif mstr and not st["fuzzy"]:
                entries[mid] = mstr
        st.update(id=None, str=None, cur=None, fuzzy=False)
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.rstrip("\n")
            if line.startswith("#,"):
                st["fuzzy"] = "fuzzy" in line
            elif line.startswith("#"):
                continue
            elif line.startswith("msgid "):
                fz = st["fuzzy"]
                flush()
                st["fuzzy"] = fz
                st["id"], st["cur"] = _po_unquote(line[6:]), "id"
            elif line.startswith("msgstr "):
                st["str"], st["cur"] = _po_unquote(line[7:]), "str"
            elif line.startswith('"') and st["cur"]:
                st[st["cur"]] += _po_unquote(line)
            elif not line.strip():
                flush()
            else:
                st["cur"] = None
    flush()
    return meta, entries


def _same_placeholders(a, b):
    return sorted(_PH.findall(a)) == sorted(_PH.findall(b))


@lru_cache(maxsize=None)
def available_languages():
    """{codigo: nome nativo} dos .po encontrados (mais 'en')."""
    langs = {"en": "English"}
    for d in LOCALE_DIRS:
        for fn in sorted(glob.glob(os.path.join(d, "*.po"))):
            code = os.path.basename(fn)[:-3]
            try:
                meta, _e = parse_po(fn)
            except (OSError, UnicodeDecodeError):
                continue
            langs[code] = meta.get("X-Native-Name") or code
    return langs


def pick_language(pref):
    avail = available_languages()
    if pref and pref != "auto":
        return pref if pref in avail else "en"
    for name in GLib.get_language_names():
        c = name.split(".")[0].split("@")[0]
        if c in ("C", "POSIX"):
            break
        if c in avail:
            return c
        base = c.split("_")[0]
        if base == "en":
            return "en"
        for a in sorted(avail):
            if a.split("_")[0] == base:
                return a
    return "en"


def load_translations(lang):
    tr = {}
    for d in LOCALE_DIRS:
        fn = os.path.join(d, lang + ".po")
        if os.path.exists(fn):
            try:
                _m, entries = parse_po(fn)
            except (OSError, UnicodeDecodeError):
                continue
            # protecao: traducao com marcadores (%s, %(x)d) diferentes do original e ignorada
            tr.update({k: v for k, v in entries.items() if _same_placeholders(k, v)})
    return tr


def _early_language_pref():
    try:
        with open(CONFIG_FILE) as f:
            return json.load(f).get("language") or "auto"
    except (OSError, ValueError):
        return "auto"


CURRENT_LANG = pick_language(_early_language_pref())
_TR = load_translations(CURRENT_LANG)
if CURRENT_LANG.split("_")[0] in RTL_LANGS:
    Gtk.Widget.set_default_direction(Gtk.TextDirection.RTL)


def _(s):
    return _TR.get(s, s)


APP_TITLE = _("Theme Selector")
APP_COMMENT = _("Browse, preview and apply desktop themes")


def source_messages():
    """msgids (ordem de aparicao) das chamadas _("...") deste arquivo."""
    import ast
    with open(os.path.realpath(__file__), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    found = {}
    for n in ast.walk(tree):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_" and n.args
                and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)):
            found.setdefault(n.args[0].value, n.lineno)
    return sorted(found.items(), key=lambda kv: kv[1])


def make_pot():
    def q(t):
        return '"' + t.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'
    out = ['# Theme Selector translation template.', '# Copy this file to <language>.po and fill in the msgstr lines.',
           'msgid ""', 'msgstr ""', '"Project-Id-Version: theme-selector\\n"', '"Language: \\n"',
           '"X-Native-Name: \\n"', '"MIME-Version: 1.0\\n"', '"Content-Type: text/plain; charset=UTF-8\\n"',
           '"Content-Transfer-Encoding: 8bit\\n"', '']
    for msg, line in source_messages():
        out.append("#: theme-selector.py:%d" % line)
        if "%" in msg:
            out.append("#, python-format")
        out += ["msgid " + q(msg), 'msgstr ""', ""]
    sys.stdout.write("\n".join(out))


def check_translations():
    """Mostra, por idioma, o que falta e o que tem marcadores incorretos."""
    msgs = [m for m, _l in source_messages()]
    bad_total = 0
    for code in sorted(available_languages()):
        if code == "en":
            continue
        entries = {}
        for d in LOCALE_DIRS:
            fn = os.path.join(d, code + ".po")
            if os.path.exists(fn):
                entries.update(parse_po(fn)[1])
        missing = [m for m in msgs if m not in entries]
        bad = [m for m in msgs if m in entries and not _same_placeholders(m, entries[m])]
        obsolete = [m for m in entries if m not in msgs]
        bad_total += len(bad)
        print("%-8s %-22s translated %3d/%d  missing %3d  obsolete %3d  bad placeholders %d" % (
            code, available_languages()[code], len(msgs) - len(missing), len(msgs), len(missing), len(obsolete), len(bad)))
        for m in bad:
            print("    BAD:", m)
    return 1 if bad_total else 0

DESKTOP = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
IS_XFCE = "XFCE" in DESKTOP
IS_CINNAMON = "CINNAMON" in DESKTOP
IS_KDE = "KDE" in DESKTOP


def run(cmd, timeout=6):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


def atomic_write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".ts-tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# INI minimalista que preserva linhas (kdeglobals, index.theme, kvconfig...)
# --------------------------------------------------------------------------
class Ini:
    def __init__(self, path=None):
        self.path = path
        self.groups = [[None, []]]
        if path and os.path.exists(path):
            try:
                self.load()
            except OSError:
                pass

    def load(self):
        cur = self.groups[0]
        with open(self.path, encoding="utf-8", errors="replace") as f:
            for line in f.read().splitlines():
                m = re.match(r"^\[(.+)\]\s*$", line)
                if m:
                    cur = [m.group(1), []]
                    self.groups.append(cur)
                else:
                    cur[1].append(line)

    def _g(self, name, create=False):
        for g in self.groups:
            if g[0] == name:
                return g
        if create:
            g = [name, []]
            if self.groups[-1][1] and self.groups[-1][1][-1].strip():
                self.groups[-1][1].append("")
            self.groups.append(g)
            return g
        return None

    def has_group(self, name):
        return self._g(name) is not None

    def group_names(self):
        return [g[0] for g in self.groups if g[0]]

    def items(self, group):
        g = self._g(group)
        out = {}
        if g:
            for line in g[1]:
                k, sep, v = line.partition("=")
                if sep and not line.lstrip().startswith("#"):
                    out[k.strip()] = v.strip()
        return out

    def get(self, group, key, default=None):
        return self.items(group).get(key, default)

    def set(self, group, key, value):
        g = self._g(group, True)
        for i, line in enumerate(g[1]):
            k, sep, _v = line.partition("=")
            if sep and k.strip() == key:
                g[1][i] = "%s=%s" % (key, value)
                return
        idx = len(g[1])
        while idx > 0 and not g[1][idx - 1].strip():
            idx -= 1
        g[1].insert(idx, "%s=%s" % (key, value))

    def save(self, path=None):
        out = []
        for name, lines in self.groups:
            if name is not None:
                out.append("[%s]" % name)
            out.extend(lines)
        atomic_write(path or self.path, "\n".join(out).rstrip("\n") + "\n")


class Config:
    DEFAULTS = {"qt_method": None, "sync_qt_icons": True, "etc_env": False, "preserve_kde": True,
                "zooms": {}, "save_checks": {}, "ocs_categories": {}, "language": "auto"}

    def __init__(self):
        self.data = dict(self.DEFAULTS)
        try:
            with open(CONFIG_FILE) as f:
                self.data.update(json.load(f))
        except (OSError, ValueError):
            pass

    def __getitem__(self, k):
        return self.data.get(k)

    def __setitem__(self, k, v):
        self.data[k] = v
        try:
            atomic_write(CONFIG_FILE, json.dumps(self.data, indent=2))
        except OSError:
            pass


cfg = Config()


# --------------------------------------------------------------------------
# Descoberta de temas
# --------------------------------------------------------------------------
class Item:
    def __init__(self, name, path, comps=(), **extra):
        self.name = name
        self.path = path
        self.comps = set(comps)
        self.extra = extra


def theme_components(path):
    c = []
    if glob.glob(os.path.join(path, "gtk-3.*", "gtk.css")):
        c.append("gtk")
    if os.path.exists(os.path.join(path, "cinnamon", "cinnamon.css")):
        c.append("cinnamon")
    if os.path.exists(os.path.join(path, "xfwm4", "themerc")):
        c.append("xfwm4")
    if os.path.exists(os.path.join(path, "openbox-3", "themerc")):
        c.append("openbox")
    if glob.glob(os.path.join(path, "metacity-1", "metacity-theme-*.xml")):
        c.append("metacity")
    if os.path.isdir(os.path.join(path, "unity")):
        c.append("unity")
    if os.path.exists(os.path.join(path, "gnome-shell", "gnome-shell.css")):
        c.append("gnome-shell")
    return c


def _listdir(p):
    try:
        return sorted(os.listdir(p))
    except OSError:
        return []


class DB:
    def __init__(self):
        self.scan()

    def scan(self):
        self.themes, self.icons, self.cursors, self.kvantum, self.schemes = {}, {}, {}, {}, {}
        for base in THEME_DIRS:
            for n in _listdir(base):
                p = os.path.join(base, n)
                if n in self.themes or not os.path.isdir(p):
                    continue
                comps = theme_components(p)
                saved = False
                idx = os.path.join(p, "index.theme")
                if os.path.exists(idx):
                    saved = Ini(idx).has_group("X-ThemeSelector")
                if comps or saved:
                    self.themes[n] = Item(n, p, comps, saved=saved)
        for base in ICON_DIRS:
            for n in _listdir(base):
                p = os.path.join(base, n)
                if not os.path.isdir(p) or n == "default":
                    continue
                if os.path.isdir(os.path.join(p, "cursors")) and n not in self.cursors:
                    self.cursors[n] = Item(n, p)
                idx = os.path.join(p, "index.theme")
                if n in self.icons or n == "hicolor" or not os.path.exists(idx):
                    continue
                try:
                    with open(idx, encoding="utf-8", errors="replace") as f:
                        txt = f.read(400000)
                except OSError:
                    continue
                if re.search(r"^Directories=", txt, re.M) and not re.search(r"^Hidden=true", txt, re.M | re.I):
                    self.icons[n] = Item(n, p)
        for base in KVANTUM_DIRS:
            for n in _listdir(base):
                f = os.path.join(base, n, n + ".kvconfig")
                if n not in self.kvantum and os.path.exists(f):
                    self.kvantum[n] = Item(n, f)
        for base in SCHEME_DIRS:
            for fn in _listdir(base):
                if fn.endswith(".colors"):
                    n = fn[:-7]
                    if n not in self.schemes:
                        self.schemes[n] = Item(n, os.path.join(base, fn))

    def by_comp(self, comp):
        return [i for i in self.themes.values() if comp in i.comps]

    def globals(self):
        return [i for i in self.themes.values()
                if i.extra.get("saved") or ("gtk" in i.comps and len(i.comps) >= 2)]


db = DB()


def family_key(name, camel=False):
    tok = re.split(r"[-_ .]+", name)[0]
    if camel:
        m = re.match(r"[A-Z][a-z0-9]+|[A-Z]+(?![a-z])|[a-z0-9]+", tok)
        if m:
            tok = m.group(0)
    return tok.lower(), tok


def group_items(items, camel=False):
    """Ordem alfabetica; variantes (>=2 com o mesmo prefixo) viram uma secao."""
    items = sorted(items, key=lambda i: i.name.lower())
    fam = {}
    for it in items:
        k, t = family_key(it.name, camel)
        fam.setdefault(k, []).append((it, t))
    out, run = [], []
    for k in sorted(fam):
        members = fam[k]
        if len(members) >= 2 and len(k) >= 2:
            if run:
                out.append((None, run))
                run = []
            title = min((m[1] for m in members), key=len)
            if title.islower():
                title = title.capitalize()
            out.append((title, [m[0] for m in members]))
        else:
            run.extend(m[0] for m in members)
    if run:
        out.append((None, run))
    return out


# --------------------------------------------------------------------------
# Paletas e miniaturas
# --------------------------------------------------------------------------
def _rgba(s):
    r = Gdk.RGBA()
    return r if s and r.parse(s.strip()) else None


def shade(c, f):
    return Gdk.RGBA(min(1, c.red * f), min(1, c.green * f), min(1, c.blue * f), c.alpha)


def lum(c):
    return 0.299 * c.red + 0.587 * c.green + 0.114 * c.blue


def default_palette(name):
    if "dark" in name.lower():
        d = dict(bg="#353535", fg="#eeeeec", base="#2a2a2a", text="#eeeeec", accent="#3584e4",
                 accent_fg="#ffffff", title="#2b2b2b", title_fg="#eeeeec", border="#1c1c1c", panel="#1e1e1e")
    else:
        d = dict(bg="#f0f0f0", fg="#2e3436", base="#ffffff", text="#2e3436", accent="#3584e4",
                 accent_fg="#ffffff", title="#e4e4e4", title_fg="#2e3436", border="#bdbdbd", panel="#2b2b2b")
    return {k: _rgba(v) for k, v in d.items()}


def split_args(s):
    out, depth, cur = [], 0, ""
    for ch in s:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    out.append(cur.strip())
    return out


def resolve_color(val, defs, depth=0):
    if not val or depth > 8:
        return None
    val = val.strip()
    if val.startswith("@"):
        return resolve_color(defs.get(val[1:]), defs, depth + 1)
    m = re.match(r"^(shade|alpha|lighter|darker|mix)\s*\((.*)\)$", val, re.S)
    if m:
        fn, args = m.group(1), split_args(m.group(2))
        c = resolve_color(args[0], defs, depth + 1)
        if c is None:
            return None
        if fn == "shade" and len(args) > 1:
            try:
                return shade(c, float(args[1]))
            except ValueError:
                return c
        if fn == "lighter":
            return shade(c, 1.3)
        if fn == "darker":
            return shade(c, 0.7)
        return c
    return _rgba(val)


GTK_KEYS = {
    "bg": ["theme_bg_color", "bg_color", "window_bg_color"],
    "fg": ["theme_fg_color", "fg_color", "window_fg_color"],
    "base": ["theme_base_color", "base_color", "view_bg_color"],
    "text": ["theme_text_color", "text_color", "view_fg_color"],
    "accent": ["theme_selected_bg_color", "selected_bg_color", "accent_bg_color", "accent_color"],
    "accent_fg": ["theme_selected_fg_color", "selected_fg_color", "accent_fg_color"],
    "title": ["headerbar_bg_color", "titlebar_bg_color", "theme_titlebar_bg_color", "wm_title"],
    "title_fg": ["headerbar_fg_color", "titlebar_fg_color", "theme_titlebar_fg_color"],
    "border": ["borders", "theme_borders", "border_color"],
}


@lru_cache(maxsize=None)
def gtk_palette(path, name):
    pal = default_palette(name)
    defs = {}
    files = sorted(glob.glob(os.path.join(path, "gtk-3.*", "*.css")),
                   key=lambda f: (os.path.basename(f) != "gtk.css", f))
    for fn in files[:10]:
        try:
            with open(fn, encoding="utf-8", errors="replace") as f:
                txt = f.read(80000)
        except OSError:
            continue
        for m in re.finditer(r"@define-color\s+([\w-]+)\s+([^;]+);", txt):
            defs.setdefault(m.group(1), m.group(2).strip())
    found = set()
    for key, names in GTK_KEYS.items():
        for n in names:
            c = resolve_color(defs.get(n), defs)
            if c:
                pal[key] = c
                found.add(key)
                break
    dark = lum(pal["bg"]) < 0.5
    if "title" not in found:
        pal["title"] = shade(pal["bg"], 0.8 if dark else 0.93)
    if "title_fg" not in found:
        pal["title_fg"] = pal["fg"]
    if "border" not in found:
        pal["border"] = shade(pal["bg"], 0.7 if not dark else 0.6)
    pal["panel"] = shade(pal["bg"], 0.55 if not dark else 0.7)
    return pal


def parse_kv(path):
    d = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.match(r"^\s*([\w.\-]+)\s*[:=]\s*(.*?)\s*$", line)
                if m and not line.lstrip().startswith(("#", "!")):
                    d[m.group(1)] = m.group(2)
    except OSError:
        pass
    return d


def palette_for(item, cat):
    pal = dict(gtk_palette(item.path, item.name))
    try:
        if cat == "xfwm4":
            kv = parse_kv(os.path.join(item.path, "xfwm4", "themerc"))
            for k, key in (("title", "active_color_1"), ("title_fg", "active_text_color"), ("border", "active_border_color")):
                c = _rgba(kv.get(key))
                if c:
                    pal[k] = c
        elif cat == "openbox":
            kv = parse_kv(os.path.join(item.path, "openbox-3", "themerc"))
            for k, key in (("title", "window.active.title.bg.color"), ("title_fg", "window.active.label.text.color"),
                           ("border", "window.active.border.color"), ("accent", "menu.items.active.bg.color")):
                c = _rgba(kv.get(key))
                if c:
                    pal[k] = c
        elif cat == "cinnamon":
            with open(os.path.join(item.path, "cinnamon", "cinnamon.css"), encoding="utf-8", errors="replace") as f:
                txt = f.read(300000)
            m = re.search(r"#panel\s*\{([^}]*)\}", txt)
            if m:
                mm = re.search(r"background-(?:color|gradient-start):\s*([^;]+);", m.group(1))
                c = _rgba(mm.group(1)) if mm else None
                if c:
                    pal["panel"] = c
    except OSError:
        pass
    return pal


def pixbuf_from_surface(surf):
    try:
        return Gdk.pixbuf_get_from_surface(surf, 0, 0, surf.get_width(), surf.get_height())
    except Exception:
        buf = io.BytesIO()
        surf.write_to_png(buf)
        loader = GdkPixbuf.PixbufLoader.new_with_type("png")
        loader.write(buf.getvalue())
        loader.close()
        return loader.get_pixbuf()


def render_mockup(pal, w=THUMB_W, h=THUMB_H, panel=False):
    s = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    cr = cairo.Context(s)

    def col(c, a=None):
        cr.set_source_rgba(c.red, c.green, c.blue, c.alpha if a is None else a)

    def rr(x, y, rw, rh, r):
        r = min(r, rw / 2, rh / 2)
        cr.new_sub_path()
        cr.arc(x + rw - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + rw - r, y + rh - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + rh - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
        cr.close_path()

    u = w / 220.0
    g = cairo.LinearGradient(0, 0, w, h)
    g.add_color_stop_rgb(0, 0.30, 0.38, 0.52)
    g.add_color_stop_rgb(1, 0.13, 0.17, 0.28)
    cr.set_source(g)
    cr.paint()
    ph = h * 0.14 if panel else 0
    if panel:
        col(pal["panel"])
        cr.rectangle(0, h - ph, w, ph)
        cr.fill()
        col(pal["accent"])
        rr(6 * u, h - ph + ph * 0.25, ph * 0.9, ph * 0.5, 3 * u)
        cr.fill()
        col(pal["title_fg"], 0.7)
        for i in range(3):
            cr.arc(w - (10 + i * 10) * u, h - ph / 2, 2.5 * u, 0, 2 * math.pi)
            cr.fill()
    wx, wy = w * 0.08, h * 0.09
    ww, wh = w * 0.84, (h - ph) * 0.80
    col(pal["border"])
    rr(wx - 1, wy - 1, ww + 2, wh + 2, 7 * u)
    cr.fill()
    col(pal["bg"])
    rr(wx, wy, ww, wh, 6 * u)
    cr.fill()
    th = wh * 0.19
    col(pal["title"])
    rr(wx, wy, ww, th + 6 * u, 6 * u)
    cr.fill()
    col(pal["bg"])
    cr.rectangle(wx, wy + th, ww, 8 * u)
    cr.fill()
    col(pal["title"])
    cr.rectangle(wx, wy + th - 6 * u, ww, 6 * u)
    cr.fill()
    col(pal["title_fg"], 0.85)
    rr(wx + ww * 0.36, wy + th / 2 - 1.5 * u, ww * 0.28, 3 * u, 1.5 * u)
    cr.fill()
    for i, c in enumerate(((0.9, 0.35, 0.3), (0.95, 0.75, 0.3), (0.4, 0.75, 0.4))):
        cr.set_source_rgb(*c)
        cr.arc(wx + ww - (10 + i * 11) * u, wy + th / 2, 3.4 * u, 0, 2 * math.pi)
        cr.fill()
    bx, by = wx + 8 * u, wy + th + 8 * u
    bw, bh = ww * 0.55, wh - th - 16 * u
    col(pal["base"])
    rr(bx, by, bw, bh, 3 * u)
    cr.fill()
    col(pal["border"], 0.6)
    cr.set_line_width(1)
    rr(bx, by, bw, bh, 3 * u)
    cr.stroke()
    rh = bh / 4.0
    col(pal["accent"])
    rr(bx + 2 * u, by + 2 * u, bw - 4 * u, rh - 2 * u, 2 * u)
    cr.fill()
    for i in range(4):
        col(pal["accent_fg"] if i == 0 else pal["text"], 0.8 if i == 0 else 0.55)
        rr(bx + 8 * u, by + i * rh + rh / 2 - 1.5 * u, bw * (0.55 - 0.08 * i), 3 * u, 1.5 * u)
        cr.fill()
    rx = bx + bw + 10 * u
    rw = wx + ww - 8 * u - rx
    col(shade(pal["bg"], 1.07 if lum(pal["bg"]) < 0.5 else 1.0))
    rr(rx, by, rw, 16 * u, 3 * u)
    cr.fill()
    col(pal["border"])
    rr(rx, by, rw, 16 * u, 3 * u)
    cr.stroke()
    col(pal["fg"], 0.8)
    rr(rx + rw * 0.25, by + 8 * u - 1.5 * u, rw * 0.5, 3 * u, 1.5 * u)
    cr.fill()
    col(pal["accent"])
    rr(rx, by + 26 * u, 14 * u, 14 * u, 3 * u)
    cr.fill()
    col(pal["fg"], 0.7)
    rr(rx + 20 * u, by + 31 * u, rw - 20 * u, 3 * u, 1.5 * u)
    cr.fill()
    col(pal["accent"], 0.9)
    rr(rx, by + 50 * u, rw * 0.9, 6 * u, 3 * u)
    cr.fill()
    col(pal["accent_fg"])
    cr.arc(rx + rw * 0.9 - 3 * u, by + 53 * u, 2.2 * u, 0, 2 * math.pi)
    cr.fill()
    return pixbuf_from_surface(s)


PREVIEW_NAMES = ["thumbnail.png", "thumbnail.jpg", "preview.png", "preview.jpg", "screenshot.png",
                 "screenshot.jpg", "thumb.png", "thumbnail.jpeg"]
CAT_SUBDIR = {"cinnamon": "cinnamon", "gtk": "gtk-3.0", "metacity": "metacity-1", "openbox": "openbox-3",
              "xfwm4": "xfwm4", "unity": "unity"}


def find_preview_image(path, cat):
    # global: raiz do tema, depois a pasta gtk-3.0; demais abas: pasta do componente, depois a raiz
    subs = ["", "gtk-3.0"] if cat == "global" else ([CAT_SUBDIR[cat]] if cat in CAT_SUBDIR else []) + [""]
    for d in subs:
        for n in PREVIEW_NAMES:
            p = os.path.join(path, d, n)
            if os.path.isfile(p):
                return p
    return None


def theme_thumbnail(item, cat, w=THUMB_W, h=THUMB_H):
    return _thumb(item.path, item.name, cat, w, h)


@lru_cache(maxsize=1024)
def _thumb(path, name, cat, w, h):
    item = Item(name, path)
    p = find_preview_image(item.path, cat)
    if p:
        try:
            return GdkPixbuf.Pixbuf.new_from_file_at_scale(p, w, h, True)
        except GLib.Error:
            pass
    return render_mockup(palette_for(item, cat), w, h, panel=(cat == "cinnamon"))


def kvantum_palette(item):
    pal = default_palette(item.name)
    cols = Ini(item.path).items("GeneralColors")
    for k, key in (("bg", "window.color"), ("fg", "window.text.color"), ("base", "base.color"),
                   ("text", "text.color"), ("accent", "highlight.color"), ("accent_fg", "highlight.text.color")):
        c = _rgba(cols.get(key))
        if c:
            pal[k] = c
    pal["title"] = shade(pal["bg"], 0.85 if lum(pal["bg"]) > 0.5 else 0.75)
    pal["title_fg"] = pal["fg"]
    pal["border"] = shade(pal["bg"], 0.7)
    return pal


def scheme_palette(item):
    pal = default_palette(item.name)
    ini = Ini(item.path)

    def rgb(group, key):
        v = ini.get(group, key)
        try:
            r, g, b = [int(x) for x in v.split(",")[:3]]
            return Gdk.RGBA(r / 255.0, g / 255.0, b / 255.0, 1)
        except (AttributeError, ValueError):
            return None
    for k, g, key in (("bg", "Colors:Window", "BackgroundNormal"), ("fg", "Colors:Window", "ForegroundNormal"),
                      ("base", "Colors:View", "BackgroundNormal"), ("text", "Colors:View", "ForegroundNormal"),
                      ("accent", "Colors:Selection", "BackgroundNormal"), ("accent_fg", "Colors:Selection", "ForegroundNormal"),
                      ("title", "WM", "activeBackground"), ("title_fg", "WM", "activeForeground")):
        c = rgb(g, key)
        if c:
            pal[k] = c
    pal["border"] = shade(pal["bg"], 0.7)
    return pal


# --------------------------------------------------------------------------
# Icones e cursores
# --------------------------------------------------------------------------
ICON_SET_A = [("folder",), ("user-trash",), ("preferences-system", "gnome-settings", "applications-system"),
              ("text-x-generic", "document"), ("web-browser", "internet-web-browser", "applications-internet"),
              ("user-home", "go-home")]
ICON_SET_B = [("image-x-generic",), ("video-x-generic",), ("drive-harddisk",),
              ("utilities-terminal", "terminal"), ("audio-x-generic", "multimedia-audio-player"),
              ("computer", "network-workgroup")]
_icon_mem = {}


def _icon_cache_file(path, tag, size):
    stamp = 0
    for f in ("index.theme", "icon-theme.cache"):
        try:
            stamp = max(stamp, int(os.stat(os.path.join(path, f)).st_mtime))
        except OSError:
            pass
    key = hashlib.sha1(("%s|%s|%d|%d|v1" % (path, tag, size, stamp)).encode()).hexdigest()
    return os.path.join(ICON_CACHE, key + ".png")


def load_icons(theme, sets, size=32, path=None, tag="A"):
    """Carrega os icones de previa. Usa cache em memoria e em disco (faixa PNG por tema/tamanho)."""
    mkey = (theme, path, tag, size)
    if mkey in _icon_mem:
        return _icon_mem[mkey]
    cf = _icon_cache_file(path, tag, size) if path else None
    out = None
    if cf and os.path.exists(cf):
        try:
            strip = GdkPixbuf.Pixbuf.new_from_file(cf)
            if strip.get_width() == size * len(sets) and strip.get_height() == size:
                out = [strip.new_subpixbuf(i * size, 0, size, size) for i in range(len(sets))]
        except GLib.Error:
            out = None
    if out is None:
        it = Gtk.IconTheme.new()
        it.set_custom_theme(theme)
        out = []
        for names in sets:
            pb = None
            for n in names:
                info = it.lookup_icon(n, size, Gtk.IconLookupFlags.FORCE_SIZE)
                if info:
                    try:
                        pb = info.load_icon()
                        break
                    except GLib.Error:
                        pass
            out.append(pb)
        if cf:
            try:
                strip = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, size * len(sets), size)
                strip.fill(0)
                for i, pb in enumerate(out):
                    if pb:
                        pb.copy_area(0, 0, min(pb.get_width(), size), min(pb.get_height(), size), strip, i * size, 0)
                os.makedirs(ICON_CACHE, exist_ok=True)
                strip.savev(cf, "png", [], [])
            except (GLib.Error, OSError):
                pass
    _icon_mem[mkey] = out
    return out


CURSOR_SLOTS = ["left_ptr", "pointer", "text", "wait", "help", "crosshair", "resize", "move"]
CURSOR_ALIASES = {
    "left_ptr": ["left_ptr", "default", "arrow", "top_left_arrow"],
    "pointer": ["hand2", "pointer", "hand1", "hand"],
    "text": ["xterm", "text", "ibeam"],
    "wait": ["watch", "wait", "left_ptr_watch", "progress"],
    "help": ["question_arrow", "help", "whats_this"],
    "crosshair": ["crosshair", "cross", "tcross"],
    "resize": ["sb_h_double_arrow", "h_double_arrow", "ew-resize", "size_hor"],
    "move": ["fleur", "move", "all-scroll", "size_all"],
}


def _cursor_size():
    if IS_XFCE and shutil.which("xfconf-query"):
        v = run(["xfconf-query", "-c", "xsettings", "-p", "/Gtk/CursorThemeSize"])
        if v and v.isdigit() and int(v) > 0:
            return int(v)
    for sid in ("org.cinnamon.desktop.interface", "org.gnome.desktop.interface"):
        s = _gsettings(sid, "cursor-size")
        if s:
            try:
                return int(s.get_int("cursor-size")) or 24
            except Exception:
                pass
    return 24


def find_cursor_file(theme, names, seen=None):
    seen = seen if seen is not None else set()
    if theme in seen:
        return None
    seen.add(theme)
    dirs = [os.path.join(d, theme) for d in ICON_DIRS if os.path.isdir(os.path.join(d, theme))]
    for d in dirs:
        for n in names:
            p = os.path.join(d, "cursors", n)
            if os.path.exists(p):
                return p
    for d in dirs:
        inh = Ini(os.path.join(d, "index.theme")).get("Icon Theme", "Inherits")
        for parent in (inh or "").split(","):
            if parent.strip():
                r = find_cursor_file(parent.strip(), names, seen)
                if r:
                    return r
    return None


@lru_cache(maxsize=512)
def load_cursor(theme, slot, want):
    path = find_cursor_file(theme, CURSOR_ALIASES[slot])
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            head = f.read(16)
            if len(head) < 16 or head[:4] != b"Xcur":
                return None
            ntoc = struct.unpack_from("<I", head, 12)[0]
            if ntoc > 4096:
                return None
            toc = f.read(12 * ntoc)
            entries = []
            for i in range(ntoc):
                t, sub, pos = struct.unpack_from("<III", toc, 12 * i)
                if t == 0xfffd0002:
                    entries.append((sub, pos))
            if not entries:
                return None
            best = min({e[0] for e in entries}, key=lambda sz: abs(sz - want))
            frames = []
            for sub, pos in entries:
                if sub != best:
                    continue
                f.seek(pos)
                hdr = f.read(36)
                if len(hdr) < 36:
                    continue
                _h, _t, _s, _v, w, h, xh, yh, delay = struct.unpack("<9I", hdr)
                if not (0 < w <= 512 and 0 < h <= 512):
                    continue
                px = bytearray(f.read(w * h * 4))
                if len(px) < w * h * 4:
                    continue
                surf = cairo.ImageSurface.create_for_data(px, cairo.FORMAT_ARGB32, w, h, w * 4)
                frames.append((pixbuf_from_surface(surf), min(xh, w - 1), min(yh, h - 1), max(delay, 20)))
            return frames or None
    except (OSError, struct.error):
        return None


class CursorPreviewer:
    """Troca o cursor da janela pelo do tema (inclusive animado) enquanto o mouse esta sobre o card."""

    def __init__(self, win):
        self.win = win
        self.timer = None
        self.frames = None
        self.i = 0
        self.cache = {}

    def show(self, theme, slot):
        self._stop_timer()
        key = (theme, slot)
        if key not in self.cache:
            fr = load_cursor(theme, slot, CUR_SIZE)
            disp = Gdk.Display.get_default()
            self.cache[key] = [(Gdk.Cursor.new_from_pixbuf(disp, pb, xh, yh), d) for pb, xh, yh, d in fr] if fr else None
        self.frames = self.cache[key]
        if not self.frames:
            return
        self.i = 0
        self._apply()
        if len(self.frames) > 1:
            self.timer = GLib.timeout_add(self.frames[0][1], self._tick)

    def _apply(self):
        gw = self.win.get_window()
        if gw and self.frames:
            gw.set_cursor(self.frames[self.i][0])

    def _tick(self):
        if not self.frames:
            return False
        self.i = (self.i + 1) % len(self.frames)
        self._apply()
        self.timer = GLib.timeout_add(self.frames[self.i][1], self._tick)
        return False

    def _stop_timer(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None

    def stop(self):
        self._stop_timer()
        self.frames = None
        gw = self.win.get_window()
        if gw:
            gw.set_cursor(None)


# --------------------------------------------------------------------------
# Leitura/aplicacao das configuracoes do sistema
# --------------------------------------------------------------------------
GSET = {
    "gtk": [("org.cinnamon.desktop.interface", "gtk-theme"), ("org.gnome.desktop.interface", "gtk-theme")],
    "icons": [("org.cinnamon.desktop.interface", "icon-theme"), ("org.gnome.desktop.interface", "icon-theme")],
    "cursor": [("org.cinnamon.desktop.interface", "cursor-theme"), ("org.gnome.desktop.interface", "cursor-theme")],
    "metacity": [("org.cinnamon.desktop.wm.preferences", "theme"), ("org.gnome.desktop.wm.preferences", "theme")],
    "cinnamon": [("org.cinnamon.theme", "name")],
    "gnome-shell": [("org.gnome.shell.extensions.user-theme", "name")],
}
XFCONF = {"gtk": ("xsettings", "/Net/ThemeName"), "icons": ("xsettings", "/Net/IconThemeName"),
          "cursor": ("xsettings", "/Gtk/CursorThemeName"), "xfwm4": ("xfwm4", "/general/theme")}


def _gsettings(schema, key):
    src = Gio.SettingsSchemaSource.get_default()
    if not src:
        return None
    sc = src.lookup(schema, True)
    if not sc or not sc.has_key(key):
        return None
    return Gio.Settings.new(schema)


def _gs_list(kind):
    lst = list(GSET.get(kind, []))
    if not IS_CINNAMON:
        lst.sort(key=lambda t: t[0].startswith("org.cinnamon"))
    return lst


def xfconf_get(kind):
    if not shutil.which("xfconf-query"):
        return None
    ch, prop = XFCONF[kind]
    return run(["xfconf-query", "-c", ch, "-p", prop]) or None


def xfconf_set(kind, name):
    ch, prop = XFCONF[kind]
    return run(["xfconf-query", "-c", ch, "-p", prop, "-n", "-t", "string", "-s", name]) is not None


def openbox_rc():
    rc = os.path.join(XDG_CONFIG_HOME, "openbox", "rc.xml")
    if not os.path.exists(rc) and os.path.exists("/etc/xdg/openbox/rc.xml"):
        os.makedirs(os.path.dirname(rc), exist_ok=True)
        shutil.copy("/etc/xdg/openbox/rc.xml", rc)
    return rc if os.path.exists(rc) else None


def openbox_get():
    rc = openbox_rc() if os.path.exists(os.path.join(XDG_CONFIG_HOME, "openbox", "rc.xml")) else None
    if not rc:
        return None
    with open(rc, encoding="utf-8", errors="replace") as f:
        m = re.search(r"<theme>\s*<name>([^<]*)</name>", f.read(), re.S)
    return m.group(1).strip() if m else None


def openbox_set(name):
    rc = openbox_rc()
    if not rc:
        raise RuntimeError(_("No Openbox rc.xml found"))
    with open(rc, encoding="utf-8") as f:
        txt = f.read()
    new, n = re.subn(r"(<theme>\s*<name>)[^<]*(</name>)", lambda m: m.group(1) + name + m.group(2), txt, count=1, flags=re.S)
    if not n:
        raise RuntimeError(_("Could not find the <theme> block in rc.xml"))
    atomic_write(rc, new)
    if shutil.which("openbox"):
        subprocess.Popen(["openbox", "--reconfigure"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def write_default_cursor(name):
    path = HOME + "/.icons/default/index.theme"
    ini = Ini(path)
    ini.set("Icon Theme", "Name", "Default")
    ini.set("Icon Theme", "Inherits", name)
    ini.save(path)


def sync_qt_icons(name):
    if not cfg["sync_qt_icons"]:
        return
    ini = Ini(KDEGLOBALS)
    ini.set("Icons", "Theme", name)
    ini.save(KDEGLOBALS)
    for tool in ("qt6ct", "qt5ct"):
        f = os.path.join(XDG_CONFIG_HOME, tool, tool + ".conf")
        if os.path.exists(f):
            c = Ini(f)
            c.set("Appearance", "icon_theme", name)
            c.save()


def apply_cursor_size(size):
    """Grava o tamanho do cursor onde o desktop o le. Retorna True se algo foi gravado."""
    done = False
    for sid in ("org.cinnamon.desktop.interface", "org.gnome.desktop.interface"):
        st = _gsettings(sid, "cursor-size")
        if st:
            st.set_int("cursor-size", size)
            done = True
    Gio.Settings.sync()
    if IS_XFCE and shutil.which("xfconf-query"):
        done = run(["xfconf-query", "-c", "xsettings", "-p", "/Gtk/CursorThemeSize", "-n", "-t", "int",
                    "-s", str(size)]) is not None or done
    return done


class Sys:
    @staticmethod
    def get(kind):
        if kind == "openbox":
            return openbox_get()
        if kind == "unity":
            kind = "gtk"
        if kind == "xfwm4":
            return xfconf_get("xfwm4")
        if IS_XFCE and kind in XFCONF:
            v = xfconf_get(kind)
            if v:
                return v
        for sid, key in _gs_list(kind):
            s = _gsettings(sid, key)
            if s:
                v = s.get_string(key)
                if v:
                    return v
        return None

    @staticmethod
    def apply_one(kind, name):
        """Aplica um componente. Retorna lista de mensagens."""
        if kind == "openbox":
            openbox_set(name)
            return [_("Openbox theme: %s") % name]
        if kind == "unity":
            kind = "gtk"
        done = False
        for sid, key in _gs_list(kind):
            s = _gsettings(sid, key)
            if s:
                s.set_string(key, name)
                Gio.Settings.sync()
                done = True
        if kind == "xfwm4" or (IS_XFCE and kind in XFCONF):
            done = xfconf_set(kind, name) or done
        if kind == "cursor":
            write_default_cursor(name)
            done = True
        if kind == "icons":
            sync_qt_icons(name)
        label = {"gtk": "GTK", "cinnamon": "Cinnamon", "xfwm4": "XFWM4", "metacity": "Metacity",
                 "icons": _("Icons"), "cursor": _("Cursors"), "gnome-shell": "GNOME Shell"}.get(kind, kind)
        return ["%s: %s" % (label, name)] if done else []


# --------------------------------------------------------------------------
# QT
# --------------------------------------------------------------------------
QT_METHODS = [
    # chave, rotulo, QT_QPA_PLATFORMTHEME, QT_STYLE_OVERRIDE
    ("kdeglobals", "kdeglobals (default)", "kde", None),
    ("kvantum", "Kvantum", "kde", "kvantum"),
    ("kvantum-dark", "Kvantum-Dark", "kde", "kvantum-dark"),
    ("qt6ct", "QT6ct", "qt6ct", None),
    ("qt5ct", "QT5ct", "qt5ct", None),
    ("union", "Union", "kde", "union"),
]
QT_TIPS = {
    "kdeglobals": _("Qt6 apps follow ~/.config/kdeglobals (colors, icons) through the KDE platform theme plugin. Install: sudo apt install plasma-integration"),
    "kvantum": _("Install: sudo apt install kvantum qt5-style-kvantum qt6-style-kvantum (package names may vary by distro)"),
    "kvantum-dark": _("Install: sudo apt install kvantum qt5-style-kvantum qt6-style-kvantum (package names may vary by distro)"),
    "qt6ct": _("Install: sudo apt install qt6ct. Note: qt6ct only applies to Qt6 apps."),
    "qt5ct": _("Install: sudo apt install qt5ct. Note: qt5ct only applies to Qt5 apps."),
    "union": _("Union is KDE's newer Qt style; it needs a recent KDE Plasma 6 / Qt6 style plugin installed."),
}


def _qt_plugin(sub, pat):
    for v in ("5", "6"):
        for base in ("/usr/lib/*/qt%s/plugins" % v, "/usr/lib/qt%s/plugins" % v, "/usr/lib64/qt%s/plugins" % v):
            if glob.glob("%s/%s/%s" % (base, sub, pat)):
                yield v


def qt_installed(method):
    if method == "kdeglobals":
        v = set(_qt_plugin("platformthemes", "*KDEPlasmaPlatformTheme*"))
    elif method in ("kvantum", "kvantum-dark"):
        v = set(_qt_plugin("styles", "*kvantum*"))
    elif method == "union":
        v = set(_qt_plugin("styles", "*union*"))
    else:
        return (bool(shutil.which(method)), "")
    return (bool(v), "Qt" + "/".join(sorted(v)) if v else "")


def detect_qt_method():
    m = cfg["qt_method"]
    if m:
        return m
    pt, st = os.environ.get("QT_QPA_PLATFORMTHEME", ""), os.environ.get("QT_STYLE_OVERRIDE", "")
    if pt in ("qt6ct", "qt5ct"):
        return pt
    if st in ("kvantum", "kvantum-dark", "union"):
        return st
    return "kdeglobals"


def qt_vars(method):
    for k, _lbl, pt, st in QT_METHODS:
        if k == method:
            d = {"QT_QPA_PLATFORMTHEME": pt}
            if st:
                d["QT_STYLE_OVERRIDE"] = st
            return d
    return {}


MARK_A, MARK_B = "# >>> theme-selector qt", "# <<< theme-selector qt"


def qt_apply_method(method, done_cb=None):
    msgs = []
    env = qt_vars(method)
    lines = "\n".join("%s=%s" % kv for kv in env.items()) + "\n"
    atomic_write(XDG_CONFIG_HOME + "/environment.d/60-theme-selector-qt.conf", lines)
    run(["systemctl", "--user", "set-environment"] + ["%s=%s" % kv for kv in env.items()])
    if "QT_STYLE_OVERRIDE" not in env:
        run(["systemctl", "--user", "unset-environment", "QT_STYLE_OVERRIDE"])
    if shutil.which("dbus-update-activation-environment"):
        full = dict(env)
        full.setdefault("QT_STYLE_OVERRIDE", "")
        run(["dbus-update-activation-environment", "--systemd"] + ["%s=%s" % kv for kv in full.items()])
    msgs.append(_("Qt method: %s") % method)
    plasma_env = XDG_CONFIG_HOME + "/plasma-workspace/env/90-theme-selector-qt.sh"
    has_plasma = shutil.which("plasmashell") or os.path.isdir(XDG_CONFIG_HOME + "/plasma-workspace")
    if has_plasma:
        if cfg["preserve_kde"] and method != "kdeglobals":
            atomic_write(plasma_env, "# Generated by Theme Selector: keep the native style inside Plasma\n"
                                     "export QT_QPA_PLATFORMTHEME=kde\nunset QT_STYLE_OVERRIDE\n")
        elif os.path.exists(plasma_env):
            os.remove(plasma_env)
    if cfg["etc_env"]:
        block = "\n".join([MARK_A] + ["%s=%s" % kv for kv in env.items()] + [MARK_B])
        script = ('f=/etc/environment; touch "$f"; sed -i "/^# >>> theme-selector qt/,/^# <<< theme-selector qt/d" "$f"; '
                  'printf "%s\\n" "$1" >> "$f"')

        def work():
            ok = False
            try:
                ok = subprocess.run(["pkexec", "sh", "-c", script, "sh", block], timeout=120).returncode == 0
            except Exception:
                pass
            if done_cb:
                GLib.idle_add(done_cb, ok)
        threading.Thread(target=work, daemon=True).start()
        msgs.append(_("Waiting for authorization to update /etc/environment..."))
    msgs.append(_("Log out and back in so every app picks up the new variables."))
    return msgs


def apply_kvantum_theme(name):
    f = XDG_CONFIG_HOME + "/Kvantum/kvantum.kvconfig"
    ini = Ini(f)
    ini.set("General", "theme", name)
    ini.save(f)
    return [_("Kvantum theme: %s") % name]


def apply_color_scheme(name):
    item = db.schemes.get(name)
    if not item:
        return [_("Color scheme not found: %s") % name]
    if shutil.which("plasma-apply-colorscheme"):
        if run(["plasma-apply-colorscheme", name]) is not None:
            return [_("Color scheme: %s") % name]
    src, dst = Ini(item.path), Ini(KDEGLOBALS)
    for g in src.group_names():
        if g.startswith("Colors:") or g == "WM":
            for k, v in src.items(g).items():
                dst.set(g, k, v)
    dst.set("General", "ColorScheme", name)
    dst.save(KDEGLOBALS)
    return [_("Color scheme: %s") % name]


def current_qt_extras():
    kv = Ini(XDG_CONFIG_HOME + "/Kvantum/kvantum.kvconfig").get("General", "theme")
    cs = Ini(KDEGLOBALS).get("General", "ColorScheme")
    return kv, cs


# --------------------------------------------------------------------------
# Tema global
# --------------------------------------------------------------------------
def apply_global(item):
    ini = Ini(os.path.join(item.path, "index.theme"))
    meta, ts = "X-GNOME-Metatheme", "X-ThemeSelector"

    def pick(sec, key, comp=None):
        v = ini.get(sec, key)
        if v:
            return v
        return item.name if comp and comp in item.comps else None
    plan = [("gtk", pick(meta, "GtkTheme", "gtk")), ("metacity", pick(meta, "MetacityTheme", "metacity")),
            ("cinnamon", pick(ts, "CinnamonTheme", "cinnamon")), ("xfwm4", pick(ts, "Xfwm4Theme", "xfwm4")),
            ("openbox", pick(ts, "OpenboxTheme", "openbox")), ("gnome-shell", pick(None, "", "gnome-shell")),
            ("icons", ini.get(meta, "IconTheme")), ("cursor", ini.get(meta, "CursorTheme"))]
    msgs = []
    for kind, name in plan:
        if not name:
            continue
        pool = {"icons": db.icons, "cursor": db.cursors}.get(kind, db.themes)
        if name not in pool:
            msgs.append(_("Skipped %(kind)s: '%(name)s' is not installed") % {"kind": kind, "name": name})
            continue
        try:
            msgs += Sys.apply_one(kind, name)
        except Exception as e:
            msgs.append("%s: %s" % (kind, e))
    method = ini.get(ts, "QtMethod")
    if method:
        msgs += qt_apply_method(method)
        if ini.get(ts, "KvantumTheme"):
            msgs += apply_kvantum_theme(ini.get(ts, "KvantumTheme"))
        if ini.get(ts, "ColorScheme"):
            msgs += apply_color_scheme(ini.get(ts, "ColorScheme"))
    return [_("Global theme '%s' applied.") % item.name] + msgs


def current_state():
    """Valores atuais por componente (para o dialogo de salvar)."""
    st = {k: Sys.get(k) for k in ("gtk", "cinnamon", "xfwm4", "metacity", "openbox", "icons", "cursor")}
    st["qt"] = detect_qt_method()
    st["kvantum"], st["scheme"] = current_qt_extras()
    return st


def save_global(name, picks, pixbuf):
    path = os.path.join(USER_THEME_DIR, name)
    idx = os.path.join(path, "index.theme")
    if os.path.exists(path):
        if theme_components(path) or not (os.path.exists(idx) and Ini(idx).has_group("X-ThemeSelector")):
            raise RuntimeError(_("A theme named '%s' already exists and was not created by Theme Selector.") % name)
    os.makedirs(path, exist_ok=True)
    lines = ["[Desktop Entry]", "Type=X-GNOME-Metatheme", "Name=" + name,
             "Comment=Created by Theme Selector", "Encoding=UTF-8", "", "[X-GNOME-Metatheme]"]
    for k, key in (("gtk", "GtkTheme"), ("metacity", "MetacityTheme"), ("icons", "IconTheme"), ("cursor", "CursorTheme")):
        if picks.get(k):
            lines.append("%s=%s" % (key, picks[k]))
    lines += ["", "[X-ThemeSelector]"]
    for k, key in (("cinnamon", "CinnamonTheme"), ("xfwm4", "Xfwm4Theme"), ("openbox", "OpenboxTheme"),
                   ("qt", "QtMethod"), ("kvantum", "KvantumTheme"), ("scheme", "ColorScheme")):
        if picks.get(k):
            lines.append("%s=%s" % (key, picks[k]))
    lines.append("Thumbnail=thumbnail.png")
    atomic_write(idx, "\n".join(lines) + "\n")
    if pixbuf:
        w, h = pixbuf.get_width(), pixbuf.get_height()
        if w > 800:
            pixbuf = pixbuf.scale_simple(800, int(h * 800 / w), GdkPixbuf.InterpType.BILINEAR)
        pixbuf.savev(os.path.join(path, "thumbnail.png"), "png", [], [])


def grab_screen():
    if os.environ.get("XDG_SESSION_TYPE", "").lower() != "wayland":
        try:
            root = Gdk.get_default_root_window()
            pb = Gdk.pixbuf_get_from_window(root, 0, 0, root.get_width(), root.get_height())
            if pb:
                return pb
        except Exception:
            pass
    tmp = "/tmp/theme-selector-shot.png"
    for cmd in (["gnome-screenshot", "-f", tmp], ["xfce4-screenshooter", "-f", "-s", tmp], ["scrot", "-o", tmp],
                ["grim", tmp], ["spectacle", "-b", "-n", "-f", "-o", tmp]):
        if shutil.which(cmd[0]):
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
                subprocess.run(cmd, timeout=15, capture_output=True)
                if os.path.exists(tmp):
                    return GdkPixbuf.Pixbuf.new_from_file(tmp)
            except Exception:
                pass
    return None


# --------------------------------------------------------------------------
# opendesktop.org (OCS): busca, download, instalacao e atualizacoes
# --------------------------------------------------------------------------
USER_AGENT = "theme-selector/1.0"
THEME_KINDS = ("gtk", "cinnamon", "xfwm4", "openbox", "metacity", "unity")
INSTALL_DIRS = {k: USER_THEME_DIR for k in THEME_KINDS}
INSTALL_DIRS.update({"icons": XDG_DATA_HOME + "/icons", "cursor": HOME + "/.icons",
                     "kvantum": XDG_CONFIG_HOME + "/Kvantum", "scheme": XDG_DATA_HOME + "/color-schemes"})
# (regex que deve casar, regex que exclui) aplicados ao nome das categorias do servidor
OCS_PATTERNS = {
    "gtk": (r"gtk\s*[34]|gtk3", None),
    "cinnamon": (r"cinnamon", None),
    "xfwm4": (r"xfwm", None),
    "openbox": (r"openbox", None),
    "metacity": (r"metacity", None),
    "unity": (r"unity", None),
    "icons": (r"full icon themes?|^icon themes?$", None),
    "cursor": (r"^cursors?$|cursor themes?", None),
    "kvantum": (r"kvantum", None),
    "scheme": (r"colou?r[\s-]*schemes?", None),
}
THEME_MARKERS = {"gtk-3.0", "gtk-3.20", "gtk-4.0", "gtk-2.0", "cinnamon", "xfwm4", "openbox-3", "metacity-1",
                 "unity", "gnome-shell"}
MAX_DOWNLOAD = 1536 * 1024 * 1024
MAX_UNPACKED = 3 * 1024 * 1024 * 1024
POOL = ThreadPoolExecutor(max_workers=8)
POOL_DL = ThreadPoolExecutor(max_workers=2)
_reg_lock = threading.Lock()


def bg(fn, cb, *args, pool=None):
    """Roda fn em thread e chama cb(resultado, erro) na thread principal."""
    fut = (pool or POOL).submit(fn, *args)

    def done(f):
        try:
            res, err = f.result(), None
        except Exception as e:  # noqa: BLE001
            res, err = None, e
        GLib.idle_add(lambda: (cb(res, err), False)[1])
    fut.add_done_callback(done)


def S(d, key, default=""):
    v = d.get(key, default)
    if v is None or isinstance(v, (dict, list)):
        return default
    return str(v).strip()


def _int(x, default=0):
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return default


def http_get(url, timeout=20, accept="application/json"):
    if urllib.parse.urlparse(url).scheme not in ("http", "https"):
        raise ValueError("unsupported URL: %s" % url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _xml_to_obj(text):
    root = ET.fromstring(text)

    def conv(el):
        kids = list(el)
        if not kids:
            return (el.text or "").strip()
        return {k.tag: conv(k) for k in kids}
    m = root.find("meta")
    meta = conv(m) if m is not None else {}
    data = root.find("data")
    return {"meta": meta if isinstance(meta, dict) else {},
            "data": [conv(c) for c in data] if data is not None else []}


def ocs_get(path, params=None):
    q = urllib.parse.urlencode(params or {})
    raw = http_get(OCS_URL + path + ("?" + q if q else "")).decode("utf-8", "replace").strip()
    obj = json.loads(raw) if raw[:1] in ("{", "[") else _xml_to_obj(raw)
    meta = obj.get("meta") if isinstance(obj, dict) and isinstance(obj.get("meta"), dict) else \
        (obj if isinstance(obj, dict) else {})
    if str(meta.get("status", "ok")).lower() != "ok" and str(meta.get("statuscode", "100")) != "100":
        raise RuntimeError(meta.get("message") or "OCS error %s" % meta.get("statuscode"))
    return obj, meta


def ocs_items(obj):
    data = obj.get("data") if isinstance(obj, dict) else obj
    if isinstance(data, dict):
        if "id" in data:
            data = [data]
        else:
            vals = []
            for v in data.values():
                if isinstance(v, list):
                    vals += v
                elif isinstance(v, dict):
                    vals.append(v)
            data = vals
    return [d for d in (data or []) if isinstance(d, dict)]


def ocs_categories():
    f = "%s/ocs-categories-%s.json" % (CACHE_DIR, hashlib.sha1(OCS_URL.encode()).hexdigest()[:8])
    try:
        if time.time() - os.path.getmtime(f) < 86400:
            with open(f) as fh:
                return json.load(fh)
    except (OSError, ValueError):
        pass
    obj, _m = ocs_get("/content/categories", {"format": "json"})
    cats = []
    for c in ocs_items(obj):
        cid = _int(S(c, "id"), -1)
        if cid >= 0:
            cats.append({"id": cid, "name": S(c, "display-name") or S(c, "display_name") or S(c, "name")})
    try:
        atomic_write(f, json.dumps(cats))
    except OSError:
        pass
    return cats


def ocs_category_ids(kind):
    """IDs das categorias do servidor para esta aba. Retorna (ids, nomes_disponiveis)."""
    cats = ocs_categories()
    names = sorted({c["name"] for c in cats})
    override = (cfg["ocs_categories"] or {}).get(kind)
    if override:
        return [int(i) for i in override], names
    inc, exc = OCS_PATTERNS[kind]
    ids = [c["id"] for c in cats if re.search(inc, c["name"], re.I) and not (exc and re.search(exc, c["name"], re.I))]
    return ids, names


def ocs_search(ids, query, sort, page, size=20):
    params = {"categories": ",".join(str(i) for i in ids), "sortmode": sort, "page": page,
              "pagesize": size, "format": "json"}
    if query:
        params["search"] = query
    obj, meta = ocs_get("/content/data", params)
    return ocs_items(obj), _int(S(meta, "totalitems"))


def ocs_details(cid):
    obj, _m = ocs_get("/content/data/%s" % cid, {"format": "json"})
    items = ocs_items(obj)
    return items[0] if items else None


def download_files(det):
    out = []
    for n in range(1, 21):
        link = S(det, "downloadlink%d" % n)
        if not link or urllib.parse.urlparse(link).scheme not in ("http", "https"):
            continue
        name = S(det, "downloadname%d" % n) or os.path.basename(urllib.parse.urlparse(link).path) or "download"
        out.append({"n": n, "link": link, "name": name, "size": _int(S(det, "downloadsize%d" % n))})
    return out


def download(url, dest, progress=None):
    if urllib.parse.urlparse(url).scheme not in ("http", "https"):
        raise ValueError("unsupported URL")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as f:
        total, done = _int(r.headers.get("Content-Length")), 0
        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            done += len(chunk)
            if done > MAX_DOWNLOAD:
                raise RuntimeError(_("Download is too large"))
            f.write(chunk)
            if progress:
                progress(done, total)


def _inside(root, path):
    return path == root or path.startswith(root + os.sep)


def _extract_zip(arc, stage):
    with zipfile.ZipFile(arc) as z:
        infos = z.infolist()
        if sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise RuntimeError(_("Archive is too large"))
        root = os.path.realpath(stage)
        for i in infos:
            if not _inside(root, os.path.realpath(os.path.join(stage, i.filename))):
                raise RuntimeError(_("Unsafe path in archive"))
        z.extractall(stage)


def _extract_tar(arc, stage):
    root = os.path.realpath(stage)
    with tarfile.open(arc) as t:
        members, total = [], 0
        for m in t.getmembers():
            if m.isdev() or m.isfifo() or m.islnk():
                continue
            if not _inside(root, os.path.realpath(os.path.join(stage, m.name))):
                raise RuntimeError(_("Unsafe path in archive"))
            if m.issym():
                target = os.path.normpath(os.path.join(stage, os.path.dirname(m.name), m.linkname))
                if not _inside(root, target):
                    continue
            total += max(m.size, 0)
            members.append(m)
        if total > MAX_UNPACKED or len(members) > 300000:
            raise RuntimeError(_("Archive is too large"))
        try:
            t.extractall(stage, members=members, filter="tar")
        except TypeError:
            t.extractall(stage, members=members)


def _sanitize_tree(stage):
    root = os.path.realpath(stage)
    for dp, dn, fn in os.walk(stage):
        for n in dn + fn:
            p = os.path.join(dp, n)
            if os.path.islink(p) and not _inside(root, os.path.realpath(p)):
                os.unlink(p)


def extract_archive(arc, stage):
    with open(arc, "rb") as f:
        magic = f.read(8)
    if zipfile.is_zipfile(arc):
        _extract_zip(arc, stage)
    elif tarfile.is_tarfile(arc):
        _extract_tar(arc, stage)
    elif magic[:4] == b"\x28\xb5\x2f\xfd":
        if not shutil.which("zstd"):
            raise RuntimeError(_("This file needs 'zstd' installed (sudo apt install zstd)"))
        tar = arc + ".tar"
        if subprocess.run(["zstd", "-d", "-q", "-f", "-o", tar, arc], capture_output=True).returncode != 0:
            raise RuntimeError(_("Could not decompress the file"))
        _extract_tar(tar, stage)
    elif magic[:2] == b"7z" or magic[:4] == b"Rar!":
        tool = shutil.which("7z") or shutil.which("7zz") or shutil.which("7za")
        if not tool:
            raise RuntimeError(_("This file needs 7-Zip installed (sudo apt install 7zip)"))
        if subprocess.run([tool, "x", "-y", "-o" + stage, arc], capture_output=True).returncode != 0:
            raise RuntimeError(_("Could not extract the file"))
    else:
        raise RuntimeError(_("Unsupported file format"))
    _sanitize_tree(stage)


def _safe_name(n):
    n = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", n).strip().strip(".")
    return n or "theme"


def _is_root(p, kind):
    try:
        names = os.listdir(p)
    except OSError:
        return False
    if kind in THEME_KINDS:
        return bool(THEME_MARKERS.intersection(names))
    if kind == "icons":
        idx = os.path.join(p, "index.theme")
        if not os.path.isfile(idx):
            return False
        try:
            with open(idx, encoding="utf-8", errors="replace") as f:
                return bool(re.search(r"^Directories=", f.read(400000), re.M))
        except OSError:
            return False
    if kind == "cursor":
        return os.path.isdir(os.path.join(p, "cursors"))
    if kind == "kvantum":
        return any(n.endswith(".kvconfig") for n in names)
    return False


def collect_installables(stage, kind, title):
    if kind == "scheme":
        return [(os.path.join(dp, f), _safe_name(f)) for dp, _d, fn in os.walk(stage) for f in fn if f.endswith(".colors")]
    roots = []

    def walk(d, depth):
        if _is_root(d, kind):
            roots.append(d)
            return
        if depth >= 4:
            return
        for n in sorted(os.listdir(d)):
            p = os.path.join(d, n)
            if os.path.isdir(p) and not os.path.islink(p):
                walk(p, depth + 1)
    walk(stage, 0)
    return [(r, _safe_name(title if os.path.abspath(r) == os.path.abspath(stage) else os.path.basename(r)))
            for r in roots]


def ocs_prepare(kind, title, f, progress):
    """Baixa e extrai em uma pasta temporaria. Nada e instalado ainda."""
    tmp = tempfile.mkdtemp(prefix="theme-selector-")
    try:
        arc = os.path.join(tmp, "download.bin")
        download(f["link"], arc, progress)
        stage = os.path.join(tmp, "stage")
        os.makedirs(stage)
        try:
            extract_archive(arc, stage)
        except RuntimeError as e:
            if kind == "scheme" and f["name"].endswith(".colors") and "Unsupported" in str(e):
                shutil.copy(arc, os.path.join(stage, _safe_name(f["name"])))
            else:
                raise
        os.remove(arc)
        items = collect_installables(stage, kind, title)
        if not items:
            raise RuntimeError(_("No valid theme was found inside the download"))
        return {"tmp": tmp, "items": items, "kind": kind}
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def load_registry():
    try:
        with open(REGISTRY_FILE) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def safe_remove(p):
    rp = os.path.realpath(p)
    if not any(rp.startswith(os.path.realpath(b) + os.sep) for b in INSTALL_DIRS.values()):
        return
    if os.path.islink(p) or os.path.isfile(p):
        os.remove(p)
    elif os.path.isdir(p):
        shutil.rmtree(p)


def ocs_commit(prep, det, f, old, kind):
    """Copia para a pasta certa, remove a versao antiga e registra para checar atualizacoes."""
    try:
        base = INSTALL_DIRS[kind]
        os.makedirs(base, exist_ok=True)
        new_paths = []
        for src, name in prep["items"]:
            dest = os.path.join(base, name)
            if os.path.isdir(dest) and not os.path.islink(dest):
                shutil.rmtree(dest)
            elif os.path.lexists(dest):
                os.remove(dest)
            if os.path.isdir(src):
                shutil.copytree(src, dest, symlinks=True)
            else:
                shutil.copy2(src, dest)
            new_paths.append(dest)
        for p in (old or {}).get("paths", []):
            if p not in new_paths:
                safe_remove(p)
        with _reg_lock:
            reg = load_registry()
            reg[S(det, "id")] = {"id": S(det, "id"), "name": S(det, "name"), "kind": kind,
                                 "version": S(det, "version"), "changed": S(det, "changed"),
                                 "file": f["name"], "paths": new_paths, "installed": time.time()}
            atomic_write(REGISTRY_FILE, json.dumps(reg, indent=2))
        return new_paths
    finally:
        shutil.rmtree(prep["tmp"], ignore_errors=True)


def ocs_check_updates(kind):
    out = []
    for cid, e in load_registry().items():
        if e.get("kind") != kind or not any(os.path.lexists(p) for p in e.get("paths", [])):
            continue
        try:
            det = ocs_details(cid)
        except Exception:  # noqa: BLE001
            continue
        if det and (S(det, "version") != e.get("version") or S(det, "changed") != e.get("changed")):
            out.append((e, det))
    return out


def fetch_preview(url):
    d = CACHE_DIR + "/ocs-previews"
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, hashlib.sha1(url.encode()).hexdigest())
    if not os.path.exists(p):
        data = http_get(url, 15, "image/*")
        if len(data) > 8 * 1024 * 1024:
            raise ValueError("preview too large")
        with open(p, "wb") as fh:
            fh.write(data)
    return p


# --------------------------------------------------------------------------
# Galeria
# --------------------------------------------------------------------------
CSS = b"""
.ts-card { padding: 6px; }
.ts-family { border: 1px solid alpha(currentColor, 0.22); border-radius: 10px; padding: 10px;
             background-color: alpha(currentColor, 0.04); }
.ts-letter { opacity: 0.6; }
"""


class Card(Gtk.FlowBoxChild):
    def __init__(self, item, factory, app, zoom=1.0):
        super().__init__()
        self.item = item
        self.loaded = False
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.get_style_context().add_class("ts-card")
        self.preview, self._loader = factory(item, app, zoom)
        self.preview.set_halign(Gtk.Align.CENTER)
        box.pack_start(self.preview, False, False, 0)
        self.label = Gtk.Label()
        self.label.set_ellipsize(3)
        self.label.set_max_width_chars(26)
        self.label.set_tooltip_text(item.name)
        box.pack_start(self.label, False, False, 0)
        self.set_active(False)
        hov = getattr(self.preview, "ts_hover", None)
        if hov:
            ev = Gtk.EventBox()
            ev.set_visible_window(False)
            ev.add_events(Gdk.EventMask.ENTER_NOTIFY_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK)
            ev.connect("enter-notify-event", lambda w, e: hov[0](e) or False)
            ev.connect("leave-notify-event", lambda w, e: hov[1](e) or False)
            ev.add(box)
            self.add(ev)
        else:
            self.add(box)

    def load(self):
        if self.loaded:
            return
        self.loaded = True
        try:
            self._loader()
        except Exception as e:  # noqa: BLE001
            print("preview error:", self.item.name, e, file=sys.stderr)

    def set_active(self, on):
        n = GLib.markup_escape_text(self.item.name)
        self.label.set_markup("\u2713 <b>%s</b>" % n if on else n)


class Section:
    def __init__(self, container, cards):
        self.container, self.cards = container, cards


class Gallery(Gtk.ScrolledWindow):
    def __init__(self, factory, app, on_activate, on_select):
        super().__init__()
        self.factory, self.app = factory, app
        self.on_activate, self.on_select = on_activate, on_select
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.set_shadow_type(Gtk.ShadowType.IN)
        self.set_vexpand(True)
        self.vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        for side in ("top", "bottom", "start", "end"):
            getattr(self.vbox, "set_margin_" + side)(12)
        self.add(self.vbox)
        self.cards, self.sections, self.flowboxes = {}, [], []
        self.selected, self.active = None, None
        self._token, self._pending, self._busy = 0, [], False
        self.zoom = 1.0
        self.empty = Gtk.Label(label=_("Nothing found."))
        self.empty.set_no_show_all(True)
        self._ticking = False
        self.get_vadjustment().connect("value-changed", lambda a: self._kick())

    def _new_flowbox(self):
        fb = Gtk.FlowBox()
        fb.set_selection_mode(Gtk.SelectionMode.SINGLE)
        fb.set_homogeneous(True)
        fb.set_max_children_per_line(30)
        fb.set_column_spacing(10)
        fb.set_row_spacing(10)
        fb.set_valign(Gtk.Align.START)
        fb.set_activate_on_single_click(False)
        fb.connect("selected-children-changed", self._on_sel)
        fb.connect("child-activated", lambda f, c: self.on_activate(c.item))
        self.flowboxes.append(fb)
        return fb

    def _on_sel(self, fb):
        if self._busy:
            return
        sel = fb.get_selected_children()
        if sel:
            self._busy = True
            for o in self.flowboxes:
                if o is not fb:
                    o.unselect_all()
            self._busy = False
            self.selected = sel[0].item
            self.on_select(self.selected)

    def set_items(self, items, camel=False):
        self._token += 1
        for ch in self.vbox.get_children():
            self.vbox.remove(ch)
        self.cards, self.sections, self.flowboxes = {}, [], []
        self.selected = None
        self.vbox.pack_start(self.empty, False, False, 0)
        if not items:
            self.empty.set_no_show_all(False)
            self.empty.show()
            return
        self.empty.set_no_show_all(True)
        self.empty.hide()
        for title, grp in group_items(items, camel):
            fb = self._new_flowbox()
            cards = []
            for it in grp:
                c = Card(it, self.factory, self.app, self.zoom)
                fb.add(c)
                cards.append(c)
                self.cards[it.name] = c
            if title:
                frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
                frame.get_style_context().add_class("ts-family")
                head = Gtk.Label()
                head.set_xalign(0)
                head.set_markup("<span size='large' weight='bold'>%s</span>   <span alpha='60%%'>%d</span>"
                                % (GLib.markup_escape_text(title), len(grp)))
                frame.pack_start(head, False, False, 0)
                frame.pack_start(fb, False, False, 0)
                container = frame
            else:
                container = fb
            self.vbox.pack_start(container, False, False, 0)
            self.sections.append(Section(container, cards))
        self.vbox.show_all()
        if self.active:
            self.set_active(self.active)
        self._pending = [c for sec in self.sections for c in sec.cards]
        self._ticking = False
        self._kick()

    def _kick(self):
        if not self._ticking and self._pending:
            self._ticking = True
            GLib.idle_add(self._tick, self._token, priority=GLib.PRIORITY_LOW)

    def _visible_unloaded(self):
        adj = self.get_vadjustment()
        top, bot = adj.get_value(), adj.get_value() + adj.get_page_size()
        for c in self._pending:
            if c.loaded or not c.get_visible():
                continue
            res = c.translate_coordinates(self.vbox, 0, 0)
            if res and res[1] + c.get_allocated_height() >= top and res[1] <= bot:
                return c
        return None

    def _tick(self, token):
        """Um card por passada: primeiro os visiveis, depois o resto em segundo plano."""
        if token != self._token:
            return False
        self._pending = [c for c in self._pending if not c.loaded]
        if not self._pending:
            self._ticking = False
            return False
        (self._visible_unloaded() or self._pending[0]).load()
        return True

    def set_active(self, name):
        self.active = name
        for n, c in self.cards.items():
            c.set_active(n == name)

    def filter(self, text):
        t = text.strip().lower()
        shown = 0
        for sec in self.sections:
            n = 0
            for c in sec.cards:
                vis = not t or t in c.item.name.lower()
                c.set_visible(vis)
                n += 1 if vis else 0
            sec.container.set_visible(n > 0)
            shown += n
        if self.cards:
            self.empty.set_no_show_all(shown > 0)
            self.empty.set_visible(shown == 0)

    def scroll_to_active(self):
        c = self.cards.get(self.active)
        if not c:
            return False
        res = c.translate_coordinates(self.vbox, 0, 0)
        if res:
            self.get_vadjustment().set_value(max(0, res[1] - 40))
        return False


# --------------------------------------------------------------------------
# Fabricas de preview dos cards
# --------------------------------------------------------------------------
def theme_factory(cat):
    def make(item, app, zoom=1.0):
        tw, th = int(THUMB_W * zoom), int(THUMB_H * zoom)
        ov = Gtk.Overlay()
        img = Gtk.Image()
        img.set_size_request(tw, th)
        ov.add(img)
        btn = Gtk.Button.new_from_icon_name("zoom-in-symbolic", Gtk.IconSize.BUTTON)
        btn.set_halign(Gtk.Align.END)
        btn.set_valign(Gtk.Align.END)
        btn.set_margin_bottom(4)
        btn.set_margin_end(4)
        btn.set_tooltip_text(_("Zoom"))
        btn.connect("clicked", lambda b: app.show_zoom(item, cat))
        ov.add_overlay(btn)
        return ov, lambda: img.set_from_pixbuf(theme_thumbnail(item, cat, tw, th))
    return make


def swatch_factory(palette_fn):
    def make(item, app, zoom=1.0):
        tw, th = int(THUMB_W * zoom), int(THUMB_H * zoom)
        img = Gtk.Image()
        img.set_size_request(tw, th)
        return img, lambda: img.set_from_pixbuf(render_mockup(palette_fn(item), tw, th))
    return make


def icons_factory(item, app, zoom=1.0):
    isz = max(16, int(32 * zoom))
    row = Gtk.Box(spacing=4)
    imgs = [Gtk.Image() for _i in range(6)]
    for im in imgs:
        im.set_size_request(isz + 4, isz + 4)
        row.pack_start(im, False, False, 0)
    st = {"A": None, "B": None, "timer": None, "alt": False}

    def fill(sets):
        for im, pb in zip(imgs, sets):
            im.set_from_pixbuf(pb)

    def load():
        st["A"] = load_icons(item.name, ICON_SET_A, isz, item.path, "A")
        fill(st["A"])

    def show_alt():
        st["timer"] = None
        if st["B"] is None:
            st["B"] = load_icons(item.name, ICON_SET_B, isz, item.path, "B")
        st["alt"] = True
        fill(st["B"])
        return False

    def enter(e):
        if not st["timer"] and not st["alt"]:
            st["timer"] = GLib.timeout_add(450, show_alt)

    def leave(e):
        if e.detail == Gdk.NotifyType.INFERIOR:
            return
        if st["timer"]:
            GLib.source_remove(st["timer"])
            st["timer"] = None
        if st["alt"] and st["A"]:
            st["alt"] = False
            fill(st["A"])
    row.ts_hover = (enter, leave)
    return row, load


def cursors_factory(item, app, zoom=1.0):
    slot_sz = int(max(48, CUR_SIZE + 8) * zoom)  # fixo: o layout nao muda quando os ponteiros carregam
    grid = Gtk.Grid(column_spacing=4, row_spacing=4)
    imgs = {}

    def slot_enter(slot):
        return lambda w, e: app.cursor_previewer.show(item.name, slot) or False
    for i, slot in enumerate(CURSOR_SLOTS):
        ev = Gtk.EventBox()
        ev.set_visible_window(False)
        ev.add_events(Gdk.EventMask.ENTER_NOTIFY_MASK)
        im = Gtk.Image()
        im.set_size_request(slot_sz, slot_sz)
        ev.add(im)
        ev.connect("enter-notify-event", slot_enter(slot))
        grid.attach(ev, i % 4, i // 4, 1, 1)
        imgs[slot] = im

    def load():
        for slot, im in imgs.items():
            fr = load_cursor(item.name, slot, CUR_SIZE)
            if fr:
                pb = fr[0][0]
                sc = min(zoom, (slot_sz - 4.0) / max(pb.get_width(), pb.get_height()))
                if abs(sc - 1.0) > 0.02:
                    pb = pb.scale_simple(max(8, int(pb.get_width() * sc)), max(8, int(pb.get_height() * sc)),
                                         GdkPixbuf.InterpType.BILINEAR)
                im.set_from_pixbuf(pb)

    def enter(e):
        app.cursor_previewer.show(item.name, "left_ptr")

    def leave(e):
        if e.detail != Gdk.NotifyType.INFERIOR:
            app.cursor_previewer.stop()
    grid.ts_hover = (enter, leave)
    return grid, load


# --------------------------------------------------------------------------
# Paginas
# --------------------------------------------------------------------------
class Page(Gtk.Box):
    def __init__(self, app, key, title, items_fn, factory, current_fn, apply_fn, camel=False, store_kind=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.app, self.key, self.title = app, key, title
        self.items_fn, self.current_fn, self.apply_fn, self.camel = items_fn, current_fn, apply_fn, camel
        self.loaded = False
        self._anchor, self._rtoken = None, 0
        for side in ("top", "bottom", "start", "end"):
            getattr(self, "set_margin_" + side)(10)
        self.topbar = Gtk.Box(spacing=6)
        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text(_("Search themes..."))
        self.search.set_hexpand(True)
        self.search.connect("search-changed", lambda e: self.gallery.filter(e.get_text()))
        self.topbar.pack_start(self.search, True, True, 0)
        self.reload_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.BUTTON)
        self.reload_btn.set_tooltip_text(_("Rescan installed themes"))
        self.reload_btn.connect("clicked", lambda b: app.rescan())
        self.topbar.pack_end(self.reload_btn, False, False, 0)
        self.zoom = float((cfg["zooms"] or {}).get(key, 1.0))
        self._zt = None
        zbox = Gtk.Box(spacing=4)
        zbox.set_tooltip_text(_("Thumbnail size"))
        zbox.pack_start(Gtk.Image.new_from_icon_name("zoom-out-symbolic", Gtk.IconSize.MENU), False, False, 0)
        self.zoom_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.6, 2.0, 0.1)
        self.zoom_scale.set_draw_value(False)
        self.zoom_scale.set_size_request(140, -1)
        self.zoom_scale.set_value(self.zoom)
        self.zoom_scale.connect("value-changed", self.on_zoom)
        zbox.pack_start(self.zoom_scale, False, False, 0)
        zbox.pack_start(Gtk.Image.new_from_icon_name("zoom-in-symbolic", Gtk.IconSize.MENU), False, False, 0)
        self.topbar.pack_end(zbox, False, False, 6)
        self._store_kind = store_kind
        self.store_btn = None
        if store_kind is not None:
            self.store_btn = Gtk.Button(label=_("Get more..."))
            self.store_btn.set_tooltip_text(_("Browse and download themes from opendesktop.org"))
            self.store_btn.connect("clicked", lambda b: app.open_store(self))
            self.topbar.pack_end(self.store_btn, False, False, 0)
        self.pack_start(self.topbar, False, False, 0)
        self.extra = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.pack_start(self.extra, False, False, 0)
        self.gallery = Gallery(factory, app, lambda it: self.apply_item(it), self._selected)
        self.pack_start(self.gallery, True, True, 0)
        bottom = Gtk.Box(spacing=8)
        self.sel_label = Gtk.Label(label="")
        self.sel_label.set_xalign(0)
        bottom.pack_start(self.sel_label, True, True, 0)
        self.apply_btn = Gtk.Button(label=_("Apply"))
        self.apply_btn.get_style_context().add_class("suggested-action")
        self.apply_btn.set_sensitive(False)
        self.apply_btn.connect("clicked", lambda b: self.apply_item(self.gallery.selected))
        bottom.pack_end(self.apply_btn, False, False, 0)
        self.pack_start(bottom, False, False, 0)

    def store_kind(self):
        k = self._store_kind
        return None if k is True else k

    def _selected(self, item):
        self.apply_btn.set_sensitive(True)
        self.sel_label.set_text(_("Selected: %s") % item.name)

    def ensure_loaded(self):
        if not self.loaded:
            self.loaded = True
            self.reload()

    def on_zoom(self, scale):
        self.zoom = round(scale.get_value(), 2)
        if self._zt:
            GLib.source_remove(self._zt)
        self._zt = GLib.timeout_add(200, self._apply_zoom)

    def _apply_zoom(self):
        self._zt = None
        z = dict(cfg["zooms"] or {})
        z[self.key] = self.zoom
        cfg["zooms"] = z
        if self.loaded:
            self.reload(keep_scroll=True)
        return False

    def _scroll_anchor(self):
        """(nome, deslocamento) do primeiro card visivel no topo da area rolavel."""
        g = self.gallery
        top = g.get_vadjustment().get_value()
        for sec in g.sections:
            if not sec.container.get_visible():
                continue
            for c in sec.cards:
                if not c.get_visible():
                    continue
                res = c.translate_coordinates(g.vbox, 0, 0)
                if res and res[1] + c.get_allocated_height() > top:
                    return (c.item.name, res[1] - top)
        return None

    def reload(self, keep_scroll=False):
        prev = self.gallery.selected.name if self.gallery.selected else None
        self._rtoken += 1
        if keep_scroll:
            self._anchor = self._anchor or self._scroll_anchor()  # reaproveita se um restore ainda esta pendente
        else:
            self._anchor = None
        anchor = self._anchor
        self.gallery.zoom = self.zoom
        self.gallery.set_items(self.items_fn(), self.camel)
        if prev and prev in self.gallery.cards:
            card = self.gallery.cards[prev]
            card.get_parent().select_child(card)
        self.refresh_active()
        self.gallery.filter(self.search.get_text())
        if anchor is None:
            GLib.idle_add(self.gallery.scroll_to_active)
        else:
            # zoom / tamanho do cursor: o mesmo card continua no mesmo lugar da janela
            GLib.idle_add(self._restore_scroll, anchor, self._rtoken, 0, None, priority=GLib.PRIORITY_DEFAULT_IDLE)

    def _restore_scroll(self, anchor, token, tries, last):
        if token != self._rtoken:
            return False
        g = self.gallery
        adj = g.get_vadjustment()
        card = g.cards.get(anchor[0])
        res = card.translate_coordinates(g.vbox, 0, 0) if card else None
        if res and card.get_allocated_height() > 1:
            target = max(0, min(res[1] - anchor[1], adj.get_upper() - adj.get_page_size()))
            adj.set_value(target)
            if (last is not None and abs(target - last) < 1) or tries >= 10:
                self._anchor = None
                return False
            last = target
        elif tries >= 10:
            self._anchor = None
            return False
        GLib.timeout_add(40, self._restore_scroll, anchor, token, tries + 1, last)
        return False

    def refresh_active(self):
        if self.loaded:
            self.gallery.set_active(self.current_fn() if self.current_fn else None)

    def apply_item(self, item):
        if not item:
            self.app.status(_("Select an item first."))
            return
        try:
            msgs = self.apply_fn(item)
        except Exception as e:  # noqa: BLE001
            msgs = [_("Error: %s") % e]
        self.app.after_apply(msgs)


class GlobalPage(Page):
    def __init__(self, app):
        super().__init__(app, "global", _("Global"), db.globals, theme_factory("global"), None, apply_global)
        btn = Gtk.Button(label=_("Save current look as global theme..."))
        btn.connect("clicked", lambda b: app.open_save_dialog())
        self.topbar.pack_start(btn, False, False, 0)


class QtPage(Page):
    def __init__(self, app):
        super().__init__(app, "qt", _("QT"), self.qt_items, swatch_factory(lambda i: self.pal(i)), self.qt_current,
                         self.qt_apply_item, store_kind=True)
        self.method = detect_qt_method()
        row = Gtk.Box(spacing=8)
        row.pack_start(Gtk.Label(label=_("Qt theme is defined by:")), False, False, 0)
        self.combo = Gtk.ComboBoxText()
        for k, lbl, _p, _s in QT_METHODS:
            self.combo.append(k, lbl)
        self.combo.set_active_id(self.method)
        self.combo.connect("changed", self.on_method)
        row.pack_start(self.combo, False, False, 0)
        self.btn_ct = Gtk.Button()
        self.btn_ct.set_no_show_all(True)
        self.btn_ct.connect("clicked", self.open_ct)
        row.pack_start(self.btn_ct, False, False, 0)
        self.btn_kv = Gtk.Button(label=_("Open Kvantum Manager"))
        self.btn_kv.set_no_show_all(True)
        self.btn_kv.connect("clicked", lambda b: subprocess.Popen(["kvantummanager"]))
        row.pack_start(self.btn_kv, False, False, 0)
        self.extra.pack_start(row, False, False, 0)
        self.bar = Gtk.InfoBar()
        self.bar_label = Gtk.Label()
        self.bar_label.set_line_wrap(True)
        self.bar_label.set_xalign(0)
        self.bar.get_content_area().add(self.bar_label)
        self.extra.pack_start(self.bar, False, False, 0)
        for key, text in (("preserve_kde", _("Keep the native style inside KDE Plasma sessions")),
                          ("etc_env", _("Also write to /etc/environment (asks for your password; most compatible)")),
                          ("sync_qt_icons", _("Sync the icon theme chosen in the Icons tab with kdeglobals / qt5ct / qt6ct"))):
            cb = Gtk.CheckButton(label=text)
            cb.set_active(bool(cfg[key]))
            cb.connect("toggled", lambda b, k=key: cfg.__setitem__(k, b.get_active()))
            self.extra.pack_start(cb, False, False, 0)

    def pal(self, item):
        return kvantum_palette(item) if item.name in db.kvantum and item.path.endswith(".kvconfig") else scheme_palette(item)

    def qt_items(self):
        if self.method in ("kvantum", "kvantum-dark"):
            return list(db.kvantum.values())
        if self.method in ("kdeglobals", "union"):
            return list(db.schemes.values())
        return []

    def qt_current(self):
        kv, cs = current_qt_extras()
        return kv if self.method in ("kvantum", "kvantum-dark") else cs

    def store_kind(self):
        if self.method in ("kvantum", "kvantum-dark"):
            return "kvantum"
        if self.method in ("kdeglobals", "union"):
            return "scheme"
        return None

    def update_bar(self):
        self.store_btn.set_visible(bool(self.store_kind()))
        ok, which = qt_installed(self.method)
        tip = QT_TIPS[self.method]
        if ok:
            self.bar.set_message_type(Gtk.MessageType.INFO)
            self.bar_label.set_text(_("Installed%s.") % (" (%s)" % which if which else ""))
        else:
            self.bar.set_message_type(Gtk.MessageType.WARNING)
            self.bar_label.set_text(_("Not found. ") + tip)
        self.bar.show_all()
        if self.method in ("qt6ct", "qt5ct"):
            self.btn_ct.set_label(_("Open QT%sct Settings") % self.method[2])
            self.btn_ct.show()
        else:
            self.btn_ct.hide()
        if self.method in ("kvantum", "kvantum-dark") and shutil.which("kvantummanager"):
            self.btn_kv.show()
        else:
            self.btn_kv.hide()

    def on_method(self, combo):
        self.method = combo.get_active_id()
        self.update_bar()
        if self.loaded:
            self.reload()
        self.apply_btn.set_sensitive(True)
        self.sel_label.set_text(_("Method: %s (press Apply)") % self.method)

    def open_ct(self, b):
        env = dict(os.environ, QT_QPA_PLATFORMTHEME=self.method)
        try:
            subprocess.Popen([self.method], env=env)
        except OSError as e:
            self.app.status(_("Error: %s") % e)

    def ensure_loaded(self):
        super().ensure_loaded()
        self.update_bar()

    def apply_item(self, item):
        cfg["qt_method"] = self.method
        msgs = []
        try:
            msgs += qt_apply_method(self.method, lambda ok: self.app.status(
                _("/etc/environment updated.") if ok else _("/etc/environment was not changed.")))
            if item:
                if self.method in ("kvantum", "kvantum-dark"):
                    msgs += apply_kvantum_theme(item.name)
                elif self.method in ("kdeglobals", "union"):
                    msgs += apply_color_scheme(item.name)
        except Exception as e:  # noqa: BLE001
            msgs.append(_("Error: %s") % e)
        self.app.after_apply(msgs)

    def qt_apply_item(self, item):
        self.apply_item(item)
        return []


class CursorsPage(Page):
    """Galeria de cursores + controle do tamanho (slider e caixa numerica ligados)."""

    def __init__(self, app):
        super().__init__(app, "cursor", _("Cursors"), lambda: list(db.cursors.values()), cursors_factory,
                         lambda: Sys.get("cursor"), lambda it: Sys.apply_one("cursor", it.name), store_kind="cursor")
        self._st = None
        row = Gtk.Box(spacing=8)
        row.pack_start(Gtk.Label(label=_("Cursor size:")), False, False, 0)
        self.adj = Gtk.Adjustment(value=min(128, max(16, CUR_SIZE)), lower=16, upper=128,
                                  step_increment=1, page_increment=8)
        self.size_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=self.adj)
        self.size_scale.set_draw_value(False)
        self.size_scale.set_size_request(280, -1)
        for mark in (16, 24, 32, 48, 64, 96, 128):
            self.size_scale.add_mark(mark, Gtk.PositionType.BOTTOM, None)
        self.size_spin = Gtk.SpinButton(adjustment=self.adj, climb_rate=1, digits=0)
        self.size_spin.set_width_chars(4)
        self.size_spin.set_numeric(True)
        row.pack_start(self.size_scale, False, False, 0)
        row.pack_start(self.size_spin, False, False, 0)
        self.extra.pack_start(row, False, False, 0)
        self.adj.connect("value-changed", self.on_size)

    def on_size(self, adj):
        if self._st:
            GLib.source_remove(self._st)
        self._st = GLib.timeout_add(350, self._apply_size)

    def _apply_size(self):
        global CUR_SIZE
        self._st = None
        size = int(round(self.adj.get_value()))
        try:
            msgs = ["%s %d" % (_("Cursor size:"), size)] if apply_cursor_size(size) else [_("Nothing to apply.")]
        except Exception as e:  # noqa: BLE001
            msgs = [_("Error: %s") % e]
        CUR_SIZE = size
        self.app.cursor_previewer.stop()
        self.app.cursor_previewer.cache.clear()
        if self.loaded:
            self.reload(keep_scroll=True)
        self.app.after_apply(msgs)
        return False


class SaveDialog(Gtk.Dialog):
    def __init__(self, app):
        super().__init__(title=_("Save current look as global theme"), transient_for=app, modal=True)
        self.app = app
        self.pixbuf = None
        self.add_button(_("Cancel"), Gtk.ResponseType.CANCEL)
        ok = self.add_button(_("Save"), Gtk.ResponseType.OK)
        ok.get_style_context().add_class("suggested-action")
        self.set_default_size(520, 560)
        box = self.get_content_area()
        box.set_spacing(8)
        for side in ("top", "bottom", "start", "end"):
            getattr(box, "set_margin_" + side)(12)
        self.name = Gtk.Entry()
        self.name.set_placeholder_text(_("Theme name"))
        box.pack_start(Gtk.Label(label=_("Name"), xalign=0), False, False, 0)
        box.pack_start(self.name, False, False, 0)
        box.pack_start(Gtk.Label(label=_("What should this theme contain?"), xalign=0), False, False, 0)
        self.state = current_state()
        self.checks = {}
        rows = [("gtk", "GTK"), ("cinnamon", "Cinnamon"), ("xfwm4", "XFWM4"), ("metacity", "Metacity"),
                ("openbox", "OpenBox"), ("icons", _("Icons")), ("cursor", _("Cursors"))]
        grid = Gtk.Grid(column_spacing=12, row_spacing=2)
        n = 0
        for key, lbl in rows:
            val = self.state.get(key)
            if not val:
                continue
            cb = Gtk.CheckButton(label="%s: %s" % (lbl, val))
            cb.set_active(self.remembered(key, key in ("gtk", "cinnamon", "metacity", "icons", "cursor", "xfwm4")))
            cb.connect("toggled", self.remember, key)
            self.checks[key] = cb
            grid.attach(cb, n % 2, n // 2, 1, 1)
            n += 1
        cb = Gtk.CheckButton(label="QT: %s" % self.state["qt"])
        cb.set_active(self.remembered("qt", False))
        cb.connect("toggled", self.remember, "qt")
        self.checks["qt"] = cb
        grid.attach(cb, n % 2, n // 2, 1, 1)
        box.pack_start(grid, False, False, 0)
        box.pack_start(Gtk.Label(label=_("Preview image"), xalign=0), False, False, 0)
        self.img = Gtk.Image()
        self.img.set_size_request(400, 250)
        ev = Gtk.EventBox()
        ev.add(self.img)
        fr = Gtk.Frame()
        fr.add(ev)
        ev.drag_dest_set(Gtk.DestDefaults.ALL, [], Gdk.DragAction.COPY)
        ev.drag_dest_add_uri_targets()
        ev.connect("drag-data-received", self.on_drop)
        box.pack_start(fr, True, True, 0)
        self.hint = Gtk.Label(label=_("Drop an image here, choose a file or take a screenshot. Without one, a mockup is generated."))
        self.hint.set_line_wrap(True)
        box.pack_start(self.hint, False, False, 0)
        row = Gtk.Box(spacing=6)
        b1 = Gtk.Button(label=_("Take screenshot"))
        b1.connect("clicked", self.on_shot)
        b2 = Gtk.Button(label=_("Choose image..."))
        b2.connect("clicked", self.on_choose)
        row.pack_start(b1, False, False, 0)
        row.pack_start(b2, False, False, 0)
        box.pack_start(row, False, False, 0)
        self.show_pb(self.auto_pixbuf())
        self.show_all()

    @staticmethod
    def remembered(key, default):
        return bool((cfg["save_checks"] or {}).get(key, default))

    @staticmethod
    def remember(cb, key):
        d = dict(cfg["save_checks"] or {})
        d[key] = cb.get_active()
        cfg["save_checks"] = d

    def auto_pixbuf(self):
        gtk_name = self.state.get("gtk") or ""
        item = db.themes.get(gtk_name) or Item(gtk_name or "x", "/nonexistent")
        return render_mockup(palette_for(item, "gtk"), 640, 400, panel=bool(self.state.get("cinnamon")))

    def show_pb(self, pb):
        self.shown = pb
        w, h = pb.get_width(), pb.get_height()
        s = min(400.0 / w, 250.0 / h)
        self.img.set_from_pixbuf(pb.scale_simple(max(1, int(w * s)), max(1, int(h * s)), GdkPixbuf.InterpType.BILINEAR))

    def set_file(self, path):
        try:
            self.pixbuf = GdkPixbuf.Pixbuf.new_from_file(path)
            self.show_pb(self.pixbuf)
        except GLib.Error as e:
            self.hint.set_text(_("Could not load image: %s") % e.message)

    def on_drop(self, w, ctx, x, y, data, info, time):
        uris = data.get_uris()
        if uris:
            self.set_file(urllib.parse.unquote(urllib.parse.urlparse(uris[0]).path))

    def on_choose(self, b):
        dlg = Gtk.FileChooserDialog(title=_("Choose image"), transient_for=self, action=Gtk.FileChooserAction.OPEN)
        dlg.add_buttons(_("Cancel"), Gtk.ResponseType.CANCEL, _("Open"), Gtk.ResponseType.OK)
        flt = Gtk.FileFilter()
        flt.set_name(_("Images"))
        flt.add_pixbuf_formats()
        dlg.add_filter(flt)
        if dlg.run() == Gtk.ResponseType.OK:
            self.set_file(dlg.get_filename())
        dlg.destroy()

    def on_shot(self, b):
        self.hide()
        self.app.hide()
        GLib.timeout_add(900, self._shot)

    def _shot(self):
        pb = grab_screen()
        self.app.show()
        self.show()
        if pb:
            self.pixbuf = pb
            self.show_pb(pb)
        else:
            self.hint.set_text(_("Could not capture the screen (install gnome-screenshot, scrot or grim)."))
        return False

    def result(self):
        name = re.sub(r"[^\w .\-]", "", self.name.get_text()).strip()
        picks = {k: self.state.get(k) for k, cb in self.checks.items() if cb.get_active() and k != "qt"}
        if self.checks["qt"].get_active():
            picks["qt"] = self.state["qt"]
            picks["kvantum"], picks["scheme"] = self.state["kvantum"], self.state["scheme"]
        return name, picks, self.pixbuf or self.shown


SORTS = [("new", _("Newest")), ("alpha", _("Alphabetical")), ("high", _("Highest rated")), ("down", _("Most downloads"))]


def _fmt_kb(kb):
    return "%.1f MB" % (kb / 1024.0) if kb >= 1024 else "%d KB" % kb


class StoreRow(Gtk.ListBoxRow):
    def __init__(self, win, entry):
        super().__init__()
        self.win, self.entry = win, entry
        self.cid = S(entry, "id")
        box = Gtk.Box(spacing=12)
        for side in ("top", "bottom", "start", "end"):
            getattr(box, "set_margin_" + side)(8)
        self.img = Gtk.Image()
        self.img.set_size_request(170, 106)
        box.pack_start(self.img, False, False, 0)
        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        title = Gtk.Label()
        title.set_xalign(0)
        title.set_markup("<b>%s</b>   <span alpha='65%%'>%s</span>" % (
            GLib.markup_escape_text(S(entry, "name")),
            GLib.markup_escape_text(_("by %s") % S(entry, "personid")) if S(entry, "personid") else ""))
        title.set_ellipsize(3)
        info.pack_start(title, False, False, 0)
        summ = Gtk.Label(label=S(entry, "summary") or S(entry, "description")[:200])
        summ.set_xalign(0)
        summ.set_yalign(0)
        summ.set_line_wrap(True)
        summ.set_lines(3)
        summ.set_ellipsize(3)
        info.pack_start(summ, True, True, 0)
        bits = []
        if S(entry, "version"):
            bits.append("v" + S(entry, "version"))
        bits.append(_("%s downloads") % S(entry, "downloads", "0"))
        if S(entry, "score"):
            bits.append(_("score %s") % S(entry, "score"))
        if S(entry, "changed"):
            bits.append(_("updated %s") % S(entry, "changed")[:10])
        meta = Gtk.Label(label="  \u00b7  ".join(bits))
        meta.set_xalign(0)
        meta.get_style_context().add_class("dim-label")
        info.pack_start(meta, False, False, 0)
        box.pack_start(info, True, True, 0)
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        right.set_valign(Gtk.Align.CENTER)
        self.btn = Gtk.Button()
        self.btn.connect("clicked", lambda b: win.install(self))
        right.pack_start(self.btn, False, False, 0)
        self.progress = Gtk.ProgressBar()
        self.progress.set_no_show_all(True)
        right.pack_start(self.progress, False, False, 0)
        page = S(entry, "detailpage")
        if page.startswith(("http://", "https://")):
            link = Gtk.LinkButton.new_with_label(page, _("Open page"))
            right.pack_start(link, False, False, 0)
        box.pack_end(right, False, False, 0)
        self.add(box)
        self.refresh()
        url = S(entry, "smallpreviewpic1") or S(entry, "previewpic1")
        if url:
            bg(fetch_preview, self._preview, url)

    def _preview(self, path, err):
        if err or not path:
            return
        try:
            self.img.set_from_pixbuf(GdkPixbuf.Pixbuf.new_from_file_at_scale(path, 170, 106, True))
        except GLib.Error:
            pass

    def refresh(self):
        if self.cid in self.win.update_ids:
            self.btn.set_label(_("Update"))
        elif self.cid in load_registry():
            self.btn.set_label(_("Reinstall"))
        else:
            self.btn.set_label(_("Install"))

    def busy(self, on):
        self.btn.set_sensitive(not on)
        if on:
            self.progress.set_fraction(0)
            self.progress.show()
        else:
            self.progress.hide()

    def set_progress(self, frac):
        if frac is None:
            self.progress.pulse()
        else:
            self.progress.set_fraction(min(1.0, frac))


class StoreWindow(Gtk.Window):
    def __init__(self, app, kind, title):
        super().__init__(title=_("Get more: %s") % title, transient_for=app)
        self.app, self.kind = app, kind
        self.set_default_size(900, 700)
        self.rows, self.update_ids, self.updates = {}, set(), []
        self.cat_ids, self.page, self.total, self._req = [], 0, 0, 0
        self._upd_queue, self._upd_done = [], 0
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(vbox)
        self.nb = Gtk.Notebook()
        vbox.pack_start(self.nb, True, True, 0)
        self.info = Gtk.Label()
        self.info.set_xalign(0)
        self.info.set_line_wrap(True)
        for side in ("top", "bottom", "start", "end"):
            getattr(self.info, "set_margin_" + side)(6)
        vbox.pack_start(self.info, False, False, 0)
        self._build_browse()
        self._build_updates()
        self.show_all()
        self.set_info(_("Contacting %s ...") % OCS_URL.split("/")[2])
        bg(ocs_category_ids, self._cats_ready, kind)
        self.check_updates()

    # ---------------- Browse ----------------
    def _build_browse(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for side in ("top", "bottom", "start", "end"):
            getattr(page, "set_margin_" + side)(10)
        top = Gtk.Box(spacing=6)
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text(_("Search on opendesktop.org..."))
        self.search_entry.connect("activate", lambda e: self.search())
        self.search_entry.connect("search-changed", lambda e: self.search())
        top.pack_start(self.search_entry, True, True, 0)
        self.sort = Gtk.ComboBoxText()
        for k, lbl in SORTS:
            self.sort.append(k, lbl)
        self.sort.set_active_id("down")
        self.sort.connect("changed", lambda c: self.search())
        top.pack_start(self.sort, False, False, 0)
        page.pack_start(top, False, False, 0)
        sw = Gtk.ScrolledWindow()
        sw.set_shadow_type(Gtk.ShadowType.IN)
        sw.set_vexpand(True)
        self.list = Gtk.ListBox()
        self.list.set_selection_mode(Gtk.SelectionMode.NONE)
        sw.add(self.list)
        page.pack_start(sw, True, True, 0)
        self.more = Gtk.Button(label=_("Load more"))
        self.more.set_no_show_all(True)
        self.more.connect("clicked", lambda b: self.search(reset=False))
        page.pack_start(self.more, False, False, 0)
        self.nb.append_page(page, Gtk.Label(label=_("Browse")))

    def set_info(self, text):
        self.info.set_text(text)

    def _cats_ready(self, res, err):
        if err:
            self.set_info(_("Could not reach the server: %s") % err)
            return
        ids, names = res
        if not ids:
            self.set_info(_("No matching category was found on the server for this tab. Available: %s. "
                            "You can set the IDs by hand in ~/.config/theme-selector/config.json (ocs_categories).")
                          % ", ".join(names[:30]))
            return
        self.cat_ids = ids
        self.search()

    def search(self, reset=True):
        if not self.cat_ids:
            return
        if reset:
            self.page = 0
            for r in self.list.get_children():
                self.list.remove(r)
            self.rows = {}
        else:
            self.page += 1
        self._req += 1
        req = self._req
        self.more.hide()
        self.set_info(_("Searching..."))
        bg(ocs_search, lambda res, err: self._results(req, res, err), self.cat_ids,
           self.search_entry.get_text().strip(), self.sort.get_active_id() or "new", self.page)

    def _results(self, req, res, err):
        if req != self._req:
            return
        if err:
            self.set_info(_("Search failed: %s") % err)
            return
        items, total = res
        self.total = total
        for e in items:
            row = StoreRow(self, e)
            self.rows[row.cid] = row
            self.list.add(row)
        self.list.show_all()
        shown = len(self.list.get_children())
        self.set_info(_("Showing %(a)d of %(b)d") % {"a": shown, "b": max(total, shown)} if shown else _("Nothing found."))
        self.more.set_visible(shown < total and bool(items))

    # ---------------- Instalar ----------------
    def _fail(self, row, err):
        if row:
            row.busy(False)
        self.set_info(_("Error: %s") % err)

    def _choose(self, files, name):
        dlg = Gtk.Dialog(title=_("Choose a file to install"), transient_for=self, modal=True)
        dlg.add_buttons(_("Cancel"), Gtk.ResponseType.CANCEL, _("Install"), Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        box.set_spacing(6)
        box.pack_start(Gtk.Label(label=_("'%s' has several downloads:") % name), False, False, 6)
        radios, first = [], None
        for f in files:
            rb = Gtk.RadioButton.new_with_label_from_widget(first, "%s  (%s)" % (f["name"], _fmt_kb(f["size"])))
            first = first or rb
            radios.append(rb)
            box.pack_start(rb, False, False, 0)
        dlg.show_all()
        ok = dlg.run() == Gtk.ResponseType.OK
        pick = next((files[i] for i, rb in enumerate(radios) if rb.get_active()), None) if ok else None
        dlg.destroy()
        return pick

    def install(self, row):
        row.busy(True)
        bg(ocs_details, lambda det, err: self._got_details(row, det, err), row.cid)

    def _got_details(self, row, det, err):
        if err or not det:
            return self._fail(row, err or _("Item not found"))
        files = download_files(det)
        if not files:
            return self._fail(row, _("This item has no downloadable file."))
        f = files[0]
        if len(files) > 1:
            f = self._choose(files, S(det, "name"))
            if f is None:
                row.busy(False)
                return
        old = load_registry().get(S(det, "id"))
        self.set_info(_("Downloading %s ...") % S(det, "name"))

        def prog(done, total):
            GLib.idle_add(lambda: (row.set_progress(done / float(total) if total else None), False)[1])
        bg(ocs_prepare, lambda prep, err2: self._prepared(row, det, f, old, prep, err2),
           self.kind, S(det, "name"), f, prog, pool=POOL_DL)

    def _clashes(self, prep, old):
        base, owned = INSTALL_DIRS[self.kind], set((old or {}).get("paths", []))
        return [n for _s, n in prep["items"]
                if os.path.lexists(os.path.join(base, n)) and os.path.join(base, n) not in owned]

    def _prepared(self, row, det, f, old, prep, err):
        if err:
            return self._fail(row, err)
        clash = self._clashes(prep, old)
        if clash:
            dlg = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                    buttons=Gtk.ButtonsType.YES_NO,
                                    text=_("Replace existing items?"))
            dlg.format_secondary_text(_("These already exist in %(dir)s and were not installed by Theme Selector:\n%(names)s")
                                      % {"dir": INSTALL_DIRS[self.kind], "names": ", ".join(clash)})
            yes = dlg.run() == Gtk.ResponseType.YES
            dlg.destroy()
            if not yes:
                shutil.rmtree(prep["tmp"], ignore_errors=True)
                row.busy(False)
                self.set_info(_("Installation cancelled."))
                return
        self.set_info(_("Installing %s ...") % S(det, "name"))
        bg(ocs_commit, lambda paths, err2: self._committed(row, det, paths, err2), prep, det, f, old, self.kind)

    def _committed(self, row, det, paths, err):
        if err:
            return self._fail(row, err)
        row.busy(False)
        self.update_ids.discard(S(det, "id"))
        self.updates = [(e, d) for e, d in self.updates if S(d, "id") != S(det, "id")]
        row.refresh()
        self._fill_updates()
        self.set_info(_("Installed %(name)s in %(dir)s") % {"name": S(det, "name"), "dir": INSTALL_DIRS[self.kind]})
        self.app.rescan()
        self.app.status(_("Installed: %s") % S(det, "name"))

    # ---------------- Atualizacoes ----------------
    def _build_updates(self):
        self.upd_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for side in ("top", "bottom", "start", "end"):
            getattr(self.upd_page, "set_margin_" + side)(10)
        sw = Gtk.ScrolledWindow()
        sw.set_shadow_type(Gtk.ShadowType.IN)
        sw.set_vexpand(True)
        self.upd_list = Gtk.ListBox()
        self.upd_list.set_selection_mode(Gtk.SelectionMode.NONE)
        sw.add(self.upd_list)
        self.upd_page.pack_start(sw, True, True, 0)
        bar = Gtk.Box(spacing=6)
        b_all = Gtk.Button(label=_("Update all"))
        b_all.connect("clicked", lambda b: self.run_updates(all_items=True))
        b_sel = Gtk.Button(label=_("Update selected"))
        b_sel.connect("clicked", lambda b: self.run_updates(all_items=False))
        b_chk = Gtk.Button(label=_("Check again"))
        b_chk.connect("clicked", lambda b: self.check_updates())
        bar.pack_end(b_all, False, False, 0)
        bar.pack_end(b_sel, False, False, 0)
        bar.pack_start(b_chk, False, False, 0)
        self.upd_page.pack_start(bar, False, False, 0)
        self.upd_label = Gtk.Label(label=_("Updates"))
        self.upd_checks = []

    def check_updates(self):
        bg(ocs_check_updates, self._updates_ready, self.kind)

    def _updates_ready(self, res, err):
        if err:
            return
        self.updates = res
        self.update_ids = {S(d, "id") for _e, d in res}
        for r in self.rows.values():
            r.refresh()
        self._fill_updates()

    def _fill_updates(self):
        for r in self.upd_list.get_children():
            self.upd_list.remove(r)
        self.upd_checks = []
        for e, det in self.updates:
            row = Gtk.ListBoxRow()
            box = Gtk.Box(spacing=10)
            for side in ("top", "bottom", "start", "end"):
                getattr(box, "set_margin_" + side)(8)
            cb = Gtk.CheckButton()
            cb.set_active(True)
            lbl = Gtk.Label()
            lbl.set_xalign(0)
            lbl.set_markup("<b>%s</b>   %s \u2192 %s" % (
                GLib.markup_escape_text(S(det, "name")),
                GLib.markup_escape_text(e.get("version") or "?"), GLib.markup_escape_text(S(det, "version") or "?")))
            box.pack_start(cb, False, False, 0)
            box.pack_start(lbl, True, True, 0)
            row.add(box)
            self.upd_list.add(row)
            self.upd_checks.append((cb, e, det))
        self.upd_list.show_all()
        has_tab = self.nb.page_num(self.upd_page) >= 0
        if self.updates:
            self.upd_label.set_text(_("Updates (%d)") % len(self.updates))
            if not has_tab:
                self.nb.append_page(self.upd_page, self.upd_label)
                self.upd_page.show_all()
                self.upd_label.show()
        elif has_tab:
            self.nb.remove_page(self.nb.page_num(self.upd_page))

    def run_updates(self, all_items):
        self._upd_queue = [(e, d) for cb, e, d in self.upd_checks if all_items or cb.get_active()]
        self._upd_total, self._upd_ok = len(self._upd_queue), 0
        self._next_update()

    def _next_update(self):
        if not self._upd_queue:
            if self._upd_total:
                self.set_info(_("Updated %(a)d of %(b)d items.") % {"a": self._upd_ok, "b": self._upd_total})
                self._upd_total = 0
                self.app.rescan()
                self.check_updates()
            return
        e, det = self._upd_queue.pop(0)
        files = download_files(det)
        if not files:
            self._next_update()
            return
        f = next((x for x in files if x["name"] == e.get("file")), files[0])
        self.set_info(_("Updating %s ...") % S(det, "name"))
        bg(ocs_prepare, lambda prep, err: self._upd_prepared(e, det, f, prep, err),
           self.kind, S(det, "name"), f, None, pool=POOL_DL)

    def _upd_prepared(self, e, det, f, prep, err):
        if err:
            self.set_info(_("Error updating %(n)s: %(e)s") % {"n": S(det, "name"), "e": err})
            self._next_update()
            return
        if self._clashes(prep, e):
            shutil.rmtree(prep["tmp"], ignore_errors=True)
            self.set_info(_("Skipped %s: the new version conflicts with an existing item.") % S(det, "name"))
            self._next_update()
            return
        bg(ocs_commit, lambda paths, err2: self._upd_committed(det, err2), prep, det, f, e, self.kind)

    def _upd_committed(self, det, err):
        if not err:
            self._upd_ok += 1
        else:
            self.set_info(_("Error: %s") % err)
        self._next_update()



class ThemeSelector(Gtk.Window):
    def __init__(self):
        super().__init__(title=APP_TITLE)
        self.set_default_size(1040, 700)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            self.set_wmclass("theme-selector", "theme-selector")  # casa com StartupWMClass do .desktop
        self.set_icon_name(window_icon())
        prov = Gtk.CssProvider()
        prov.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.cursor_previewer = CursorPreviewer(self)
        self._stores = {}
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(vbox)
        self.nb = Gtk.Notebook()
        self.nb.set_scrollable(True)
        vbox.pack_start(self.nb, True, True, 0)
        self.statusbar = Gtk.Label(label=_("Double-click a theme (or press Apply) to use it."))
        self.statusbar.set_xalign(0)
        self.statusbar.set_line_wrap(True)
        for side in ("top", "bottom", "start", "end"):
            getattr(self.statusbar, "set_margin_" + side)(6)
        vbox.pack_start(self.statusbar, False, False, 0)
        picker = self._language_picker()
        picker.show_all()
        self.nb.set_action_widget(picker, Gtk.PackType.END)

        def tp(kind, cat, title):
            return Page(self, kind, title, lambda: db.by_comp(kind), theme_factory(cat),
                        lambda: Sys.get(kind), lambda it: Sys.apply_one(kind, it.name), store_kind=kind)
        self.pages = [
            GlobalPage(self),
            tp("gtk", "gtk", "GTK"),
            tp("cinnamon", "cinnamon", "Cinnamon"),
            tp("xfwm4", "xfwm4", "XFWM4"),
            Page(self, "icons", _("Icons"), lambda: list(db.icons.values()), icons_factory,
                 lambda: Sys.get("icons"), lambda it: Sys.apply_one("icons", it.name), store_kind="icons"),
            CursorsPage(self),
            QtPage(self),
            tp("openbox", "openbox", "OpenBox"),
            tp("metacity", "metacity", "Metacity"),
            tp("unity", "unity", "Unity"),
        ]
        for p in self.pages:
            self.nb.append_page(p, Gtk.Label(label=p.title))
        self.nb.connect("switch-page", self.on_switch)
        self.connect("key-press-event", self.on_key)
        self.connect("destroy", Gtk.main_quit)
        self.add_events(Gdk.EventMask.LEAVE_NOTIFY_MASK)
        self.connect("leave-notify-event", lambda w, e: self.cursor_previewer.stop())

    def _language_picker(self):
        combo = Gtk.ComboBoxText()
        combo.set_tooltip_text(_("Language:"))
        combo.append("auto", _("System language (automatic)"))
        for code, name in sorted(available_languages().items(), key=lambda kv: kv[1].lower()):
            combo.append(code, name)
        pref = cfg["language"] or "auto"
        combo.set_active_id(pref if pref in available_languages() else "auto")
        combo.connect("changed", self.on_language)
        combo.set_margin_end(8)
        combo.set_margin_top(3)
        combo.set_margin_bottom(3)
        return combo

    def on_language(self, combo):
        cfg["language"] = combo.get_active_id()
        dlg = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.YES_NO, text=_("Restart now to apply the new language?"))
        yes = dlg.run() == Gtk.ResponseType.YES
        dlg.destroy()
        if yes:
            os.execv(sys.executable, [sys.executable] + sys.argv)

    def on_switch(self, nb, page, idx):
        self.cursor_previewer.stop()
        page.ensure_loaded()

    def on_key(self, w, e):
        if e.state & Gdk.ModifierType.CONTROL_MASK and e.keyval in (Gdk.KEY_f, Gdk.KEY_F):
            self.pages[self.nb.get_current_page()].search.grab_focus()
            return True
        if e.keyval == Gdk.KEY_F5:
            self.rescan()
            return True
        return False

    def open_store(self, page):
        kind = page.store_kind()
        if not kind:
            return
        w = self._stores.get(kind)
        if w:
            w.present()
            return
        w = StoreWindow(self, kind, page.title)
        self._stores[kind] = w
        w.connect("destroy", lambda x: self._stores.pop(kind, None))

    def status(self, text):
        self.statusbar.set_text(text)

    def after_apply(self, msgs):
        self.status("  \u2022  ".join(m for m in msgs if m) or _("Nothing to apply."))
        for p in self.pages:
            p.refresh_active()

    def rescan(self):
        db.scan()
        gtk_palette.cache_clear()
        _thumb.cache_clear()
        for p in self.pages:
            if p.loaded:
                p.reload()
        self.status(_("Themes rescanned."))

    def show_zoom(self, item, cat):
        try:
            geo = Gdk.Display.get_default().get_primary_monitor().get_geometry()
            mw, mh = int(geo.width * 0.8), int(geo.height * 0.8)
        except Exception:
            mw, mh = 1000, 640
        pb = None
        path = find_preview_image(item.path, cat)
        if path:
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file(path)
                s = min(1.0, mw / float(pb.get_width()), mh / float(pb.get_height()))
                if s < 1.0:
                    pb = pb.scale_simple(int(pb.get_width() * s), int(pb.get_height() * s), GdkPixbuf.InterpType.BILINEAR)
            except GLib.Error:
                pb = None
        if pb is None:
            pb = render_mockup(palette_for(item, cat), min(960, mw), min(600, mh), panel=(cat == "cinnamon"))
        win = Gtk.Window(title=item.name, transient_for=self, modal=True)
        ev = Gtk.EventBox()
        ev.add(Gtk.Image.new_from_pixbuf(pb))
        ev.connect("button-press-event", lambda w, e: win.destroy())
        win.connect("key-press-event", lambda w, e: win.destroy() if e.keyval == Gdk.KEY_Escape else None)
        win.add(ev)
        win.set_position(Gtk.WindowPosition.CENTER_ON_PARENT)
        win.show_all()

    def open_save_dialog(self):
        dlg = SaveDialog(self)

        def on_resp(d, resp):
            if resp != Gtk.ResponseType.OK:
                d.destroy()
                return
            name, picks, pb = d.result()
            if not name:
                d.hint.set_text(_("Please type a name for the theme."))
                return
            try:
                save_global(name, picks, pb)
            except Exception as e:  # noqa: BLE001
                d.hint.set_text(_("Error: %s") % e)
                return
            d.destroy()
            db.scan()
            self.pages[0].reload()
            self.status(_("Saved global theme '%s' in ~/.themes") % name)
        dlg.connect("response", on_resp)


CUR_SIZE = 24


APP_ICON = "cs-themes"
APP_ICON_FALLBACKS = ("cs-themes", "theme-selector", "preferences-desktop-theme", "preferences-desktop-appearance", "preferences-desktop-wallpaper",
                      "preferences-desktop", "preferences-system")


def window_icon():
    """Primeiro icone de configuracao de tema que o tema de icones atual realmente tem."""
    theme = Gtk.IconTheme.get_default()
    return next((n for n in APP_ICON_FALLBACKS if theme.has_icon(n)), APP_ICON)


def desktop_entry(exec_line, try_exec=None):
    """Texto do .desktop. Name[xx]/Comment[xx] saem dos .po instalados: o menu mostra o nome no idioma do
    sistema e usa 'Theme Selector' (ingles) quando nao ha traducao."""
    en_name, en_comment = "Theme Selector", "Browse, preview and apply desktop themes"
    names, comments = [], []
    for code in sorted(available_languages()):
        if code == "en":
            continue
        tr = load_translations(code)
        if tr.get(en_name):
            names.append("Name[%s]=%s" % (code, tr[en_name]))
        if tr.get(en_comment):
            comments.append("Comment[%s]=%s" % (code, tr[en_comment]))
    lines = ["[Desktop Entry]", "Type=Application", "Name=" + en_name] + names
    lines += ["Comment=" + en_comment] + comments
    lines += ["Exec=" + exec_line] + (["TryExec=" + try_exec] if try_exec else [])
    lines += ["Icon=" + APP_ICON, "Terminal=false", "Categories=Settings;DesktopSettings;GTK;",
              "Keywords=theme;icons;cursor;gtk;cinnamon;xfce;qt;", "StartupNotify=true",
              "StartupWMClass=theme-selector"]
    return "\n".join(lines) + "\n"


def install_desktop(remove=False):
    """Cria/remove o atalho do menu (~/.local/share/applications/theme-selector.desktop).
    THEME_SELECTOR_EXEC (definida pelo install.sh) aponta para o launcher; sem ela, usa python3 + este arquivo."""
    path = XDG_DATA_HOME + "/applications/theme-selector.desktop"
    if remove:
        if os.path.exists(path):
            os.remove(path)
            print("Removed", path)
    else:
        exe = os.environ.get("THEME_SELECTOR_EXEC")
        text = desktop_entry('"%s"' % exe, exe) if exe else \
            desktop_entry('python3 "%s"' % os.path.realpath(__file__))
        atomic_write(path, text)
        os.chmod(path, 0o755)
        print("Installed", path)
    if shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", os.path.dirname(path)], capture_output=True)


def main():
    global CUR_SIZE
    if "--make-pot" in sys.argv:
        make_pot()
        return
    if "--check-translations" in sys.argv:
        sys.exit(check_translations())
    if "--version" in sys.argv:
        print("Theme Selector", __version__)
        return
    if "--install-desktop" in sys.argv or "--uninstall-desktop" in sys.argv:
        install_desktop(remove="--uninstall-desktop" in sys.argv)
        return
    # identidade do app: o painel casa a janela com o .desktop e o icone por estes nomes
    GLib.set_prgname("theme-selector")
    GLib.set_application_name(APP_TITLE)
    Gtk.Window.set_default_icon_name(window_icon())
    CUR_SIZE = _cursor_size()
    win = ThemeSelector()
    win.show_all()
    GLib.idle_add(lambda: win.pages[0].ensure_loaded() or False)
    Gtk.main()


if __name__ == "__main__":
    main()
