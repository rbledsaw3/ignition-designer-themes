# Palette roles derived from one lib.Themes entry.
# Every theming layer reads its colors from Build(); none reads Themes directly.

from java.awt import Color

FALLBACK_THEME = 'dracula'
# WCAG contrast fg_muted keeps against a raised panel face
MUTED_CONTRAST = 3.0

_CACHE = {}


def _hex(value):
	return Color.decode(value)


def _mix(a, b, t):
	"""Color a moved toward b by fraction t."""
	return Color(
		int(round(a.getRed() + (b.getRed() - a.getRed()) * t)),
		int(round(a.getGreen() + (b.getGreen() - a.getGreen()) * t)),
		int(round(a.getBlue() + (b.getBlue() - a.getBlue()) * t)))


def Luma(c):
	"""Rec. 709 luma of a Color, 0-255."""
	return 0.2126 * c.getRed() + 0.7152 * c.getGreen() + 0.0722 * c.getBlue()


def _readable(fg, bg):
	"""fg, pushed toward white or black until it is at least 100 luma away from bg."""
	target = Color.BLACK if Luma(bg) >= 128 else Color.WHITE
	t = 0.0
	out = fg
	while abs(Luma(out) - Luma(bg)) < 100 and t < 1.0:
		t += 0.1
		out = _mix(fg, target, t)
	return out


def _lum(c):
	"""WCAG relative luminance of a Color, 0-1."""
	def lin(v):
		v /= 255.0
		return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
	return 0.2126 * lin(c.getRed()) + 0.7152 * lin(c.getGreen()) + 0.0722 * lin(c.getBlue())


def Contrast(a, b):
	"""WCAG contrast ratio of two Colors, 1-21."""
	x, y = sorted((_lum(a), _lum(b)))
	return (y + 0.05) / (x + 0.05)


def _toward(c, fg, ground, ratio):
	"""c moved toward fg in tenths until it reaches ratio against ground (fg itself when it never does)."""
	out = c
	for i in range(1, 11):
		if Contrast(out, ground) >= ratio:
			break
		out = _mix(c, fg, i / 10.0)
	return out


def ThemeKey(theme_key):
	"""theme_key if Themes defines it, else FALLBACK_THEME."""
	if theme_key in lib.Themes.AVAILABLE_THEMES:
		return theme_key
	return FALLBACK_THEME


def IsDark(theme_key):
	return Luma(_hex(lib.Themes.AVAILABLE_THEMES[ThemeKey(theme_key)]['ui']['bg'])) < 128


def _dist(a, b):
	return abs(a.getRed() - b.getRed()) + abs(a.getGreen() - b.getGreen()) + abs(a.getBlue() - b.getBlue())


def Build(theme_key):
	"""Role -> java.awt.Color dict for theme_key (unknown keys fall back), plus 'key', 'is_dark' and 'syntax'.
	Surface steps follow the grey steps of the native look and feel. Returns a fresh dict each call."""
	key = ThemeKey(theme_key)
	if key not in _CACHE:
		data = lib.Themes.AVAILABLE_THEMES[key]
		ui = data['ui']
		syn = data['syntax']
		bg = _hex(ui['bg'])
		fg = _hex(syn['base'])
		dark = Luma(bg) < 128
		# "up" lifts a surface away from bg (lighter on a dark theme, darker on a light one); "down" sinks it.
		lift, sink = (Color.WHITE, Color.BLACK) if dark else (Color.BLACK, Color.WHITE)
		up = lambda t: _mix(bg, lift, t)
		selection = _hex(ui['selection'])
		if _dist(selection, bg) < 24:
			selection = up(0.18)
		muted = _hex(ui['gutter_num'])
		if _dist(muted, bg) < 60:
			muted = _mix(fg, bg, 0.45)
		# secondary text (unselected tabs, keys, hints) is painted on raised panel faces, where a theme's gutter-number
		# colour is often too faint to read
		muted = _toward(muted, fg, up(0.13), MUTED_CONTRAST)
		caret = _hex(ui['caret'])
		accent = caret if _dist(caret, fg) > 90 else _hex(syn.get('class') or syn['keyword'])
		_CACHE[key] = {
			'key': key,
			'is_dark': dark,
			# surfaces, deepest to most raised
			'input': _mix(bg, sink, 0.12),
			'bg': bg,
			'surface': up(0.05),
			'menu': up(0.09),
			'raised': up(0.13),
			'titlebar': up(0.17),
			'hover': up(0.22),
			'inverse': up(0.22),
			'pressed': up(0.25),
			'border': up(0.28),
			'border_strong': up(0.40),
			'scroll_track': up(0.05),
			'scroll_thumb': up(0.34),
			# text
			'fg': fg,
			'fg_muted': muted,
			'fg_disabled': _mix(fg, bg, 0.55),
			'accent': accent,
			'focus': accent,
			'accent_fill': _mix(selection, accent, 0.4),
			'link': _hex(syn['function']),
			# selection and editor chrome
			'selection_bg': selection,
			'selection_fg': _readable(fg, selection),
			'caret': caret,
			'line_highlight': _hex(ui['line_highlight']),
			'gutter_bg': _hex(ui['gutter_bg']),
			'gutter_fg': _hex(ui['gutter_num']),
			'tooltip_bg': up(0.22),
			'tooltip_fg': fg,
			'syntax': dict((k, _hex(v)) for k, v in syn.items()),
		}
	pal = dict(_CACHE[key])
	pal['syntax'] = dict(pal['syntax'])
	return pal
