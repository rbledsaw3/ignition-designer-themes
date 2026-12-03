# LAF-level theming of the 8.1.28 Designer (IgnitionLookAndFeel = Synthetica 3.4.2 + JIDE 3.7.14).
# Apply(pal) recolours, in place, the three stores the look-and-feel paints from: the parsed synth.xml style tables
# (sun.swing.plaf.synth.DefaultSynthStyle colour arrays and data maps), every colour-valued UIDefaults entry, and the
# PNGs in both ImagePainter caches (Synthetica's and JIDE's copy). It then clears Synthetica's painted-image cache and
# re-resolves every displayable window so installDefaults copies the new colours onto components. Revert() puts the
# identical original objects back, so a repaint is pixel-identical to native. All state lives in Kit.State() under
# laf.* keys, so a reload of these modules can still revert.
#
# Order with the other layers: Apply first, Revert LAST; ApplyTree/RevertTree per window and per detached piece.
# Every Swing mutation runs on the EDT (invokeAndWait off it); no exception escapes a public entry point.
#
# What the three stores cannot reach, by design of Synth: a component whose colour is its own (not a UIResource) keeps
# it through every refresh (SynthStyle.getColor prefers c.getBackground() unless it is a UIResource). RSyntaxTextArea
# and its Gutter (RTextAreaBase.init sets a plain Color.WHITE; the Gutter copies it), JIDE/Vision canvases and anything
# a layer set through Kit.Set are therefore the Components/Editors/Canvas layers' work, not Laf's. Also: the first
# Apply in a live Designer is the first-ever updateComponentTreeUI of its windows, which settles layout that was only
# pending (a JIDE table header grows 17 -> 25 px once Synthetica's header renderer is in); that is layout, not theme
# state, so Revert does not undo it, and a second Apply/Revert cycle changes no layout.

import jarray
from java.awt import Color, Container, Window
from java.awt.image import BufferedImage
from java.lang import Class, InterruptedException, Object, Runnable, System, Throwable
from java.util import ArrayList, Arrays, Collections, HashMap, IdentityHashMap
from javax.imageio import ImageIO
from javax.imageio.stream import MemoryCacheImageInputStream
from javax.swing import Icon, ImageIcon, JComponent, RootPaneContainer, SwingUtilities, UIManager
from javax.swing.plaf import ColorUIResource, UIResource
from javax.swing.plaf.synth import SynthLookAndFeel

LAYER = 'laf'
MISSING = 'designerThemes.MISSING'  # a UIDefaults key or image path that had no entry before Apply
K_APPLIED = 'laf.applied'
K_THEME = 'laf.theme'
K_BACK = 'laf.colorBack'  # IdentityHashMap: our Color/Icon -> the original it replaced
K_UI = 'laf.uiOrig'  # HashMap: UIDefaults key -> original value or MISSING
K_IMG_ORIG = 'laf.imgOrig'  # HashMap: '<cache>|<path>' -> original Image or MISSING
K_IMG_NEW = 'laf.imgNew'  # HashMap: '<cache>|<path>' -> the Image we put there
K_IMAGES = 'laf.images.'  # + theme key: HashMap path -> recoloured Image (so a re-Apply skips the pixel loop)
K_ICONS = 'laf.icons.'  # + theme key: IdentityHashMap original Icon -> recoloured Icon
K_RECENT = 'laf.recent'  # ArrayList of theme keys whose image/icon caches are kept, most recent first
CACHE_KEEP = 2  # the active theme and the one before it: a switch back is a cache hit; older ~3 MB caches are dropped

# Light-theme colour -> palette role, by slot kind (synth.xml uses 15 colours).
BG_ROLES = {'FFFFFF': 'input', 'FAFAFB': 'surface', 'EDF0F4': 'raised', 'DADDE0': 'menu', 'C0C5CA': 'border',
	'CCCCCC': 'border', 'D5EEFF': 'selection_bg', '47A9E6': 'selection_bg', '57AAF1': 'selection_bg'}
FG_ROLES = {'2E2E2E': 'fg', '222222': 'fg', '404245': 'fg', '70757A': 'fg', '9A9FA4': 'fg_muted', 'ABB5BE': 'fg_muted',
	'FFFFFF': 'selection_fg'}
FG_KEY_HINTS = ('foreground', 'text', 'caret', 'titlecolor', 'foregroundcolor', 'disabledcolor', 'lockedcolor',
	'inactiveforeground', 'acceleratorforeground')
LINE_KEY_HINTS = ('border', 'grid', 'line', 'shadow', 'highlight', 'separator', 'contour', 'focus')
ICON_KEY_SKIP = ('OptionPane', 'RootPane', 'InternalFrame', 'FileView', 'FileChooser')
# Text must read on the ground it is painted over: WCAG contrast on linear luminance, 3.0 so that antialiased glyph
# edges still read. Disabled and inactive text may be dimmer.
MIN_CONTRAST = 3.0
DIM_CONTRAST = 2.5
# The light LAF's grey ladder, over its 406 PNGs: faces at luma 220-255 (DADDE0 is the menu bar
# and docking title face, E6EAEE/EDF0F4 panels, FAFAFB/FFFFFF surfaces), lines at 207 and under (C0C5CA, CCCCCC),
# nothing between 208 and 219. A grey at or above FACE_LUMA is a face, never a line.
FACE_LUMA = 220.0
LINE_LUMA = 207.0
# Image pixels this saturated or more are tints (D5EEFF hover and selected-title faces), not greys.
TINT_SAT = 0.1
STATE_DISABLED = 8  # javax.swing.plaf.synth.SynthConstants.DISABLED
# The JxBrowser view is never refreshed, applied or not: synchronous calls into the browser on the EDT can hang the
# Designer.
BROWSER_CLASSES = frozenset([
	'com.inductiveautomation.perspective.designer.workspace.design.BrowserPanel',
	'com.teamdev.jxbrowser.view.swing.BrowserView',
])
_browser = {}  # memo: Java class -> is a JxBrowser host
# JIDE LabeledTextField (every QuickFilterField / QuickTableFilterField) copies its text field's colours in setEnabled,
# which its updateUI runs before the text field's own updateUI: after a refresh it shows the previous LAF's colours.
LABELED = frozenset(['com.jidesoft.swing.LabeledTextField'])
_labeled = {}  # memo: Java class -> is a LabeledTextField


def _kit():
	return lib.Kit


def _state():
	return _kit().State()


def _synthetica():
	"""(SyntheticaLookAndFeel, SyntheticaPainter, ImagePainter, StyleWrapper), or None off the Designer classpath."""
	try:
		from de.javasoft.plaf.synthetica import SyntheticaLookAndFeel
		from de.javasoft.plaf.synthetica.painter import ImagePainter, SyntheticaPainter
		from de.javasoft.plaf.synthetica.styles import StyleWrapper
		return SyntheticaLookAndFeel, SyntheticaPainter, ImagePainter, StyleWrapper
	except ImportError:
		return None


# ---------------------------------------------------------------- EDT and error discipline

class _Call(Runnable):
	def __init__(self, fn):
		self.fn = fn
		self.result = None
		self.error = None

	def run(self):
		try:
			self.result = self.fn()
		except InterruptedException:
			raise
		except (Exception, Throwable), e:
			self.error = e


def _on_edt(fn):
	"""fn() on the EDT, waiting for it off the EDT (the Script Console); re-raises what fn raised."""
	if SwingUtilities.isEventDispatchThread():
		return fn()
	call = _Call(fn)
	SwingUtilities.invokeAndWait(call)
	if call.error is not None:
		raise call.error
	return call.result


def _entry(what, fn):
	"""Public entry point body: on the EDT, every failure logged and swallowed except an interrupt."""
	try:
		return _on_edt(fn)
	except InterruptedException:
		raise
	except (Exception, Throwable), e:
		_kit().LOG.warn('Laf.%s failed: %s' % (what, e))


def _name(obj):
	"""A root's class name for log labels; never raises (the label is built outside _entry's guard)."""
	try:
		return _kit().ClassName(obj)
	except InterruptedException:
		raise
	except (Exception, Throwable):
		return type(obj).__name__  # not repr: toString raises where getClass does (the Tag Browser tree)


def _step(what, fn, *args):
	"""One store's recolour/restore; a failure (e.g. reflection denied) is logged and the other stores still run."""
	try:
		return fn(*args)
	except InterruptedException:
		raise
	except (Exception, Throwable), e:
		_kit().LOG.warn('Laf %s skipped: %s' % (what, e))
		return 0


# ---------------------------------------------------------------- colour mapping

def _luma(c):
	return 0.2126 * c.getRed() + 0.7152 * c.getGreen() + 0.0722 * c.getBlue()


def _mix(a, b, t):
	return Color(int(round(a.getRed() + (b.getRed() - a.getRed()) * t)),
		int(round(a.getGreen() + (b.getGreen() - a.getGreen()) * t)),
		int(round(a.getBlue() + (b.getBlue() - a.getBlue()) * t)))


def _sat(c):
	mx = max(c.getRed(), c.getGreen(), c.getBlue())
	mn = min(c.getRed(), c.getGreen(), c.getBlue())
	if mx == 0:
		return 0.0
	return (mx - mn) / float(mx)


def _hex(c):
	return '%02X%02X%02X' % (c.getRed(), c.getGreen(), c.getBlue())


def _linear(v):
	v = v / 255.0
	if v <= 0.03928:
		return v / 12.92
	return ((v + 0.055) / 1.055) ** 2.4


def _luminance(c):
	"""Relative (linear) luminance, 0-1, as WCAG defines it."""
	return 0.2126 * _linear(c.getRed()) + 0.7152 * _linear(c.getGreen()) + 0.0722 * _linear(c.getBlue())


def Contrast(a, b):
	"""WCAG contrast ratio of two colours, 1-21."""
	la, lb = _luminance(a), _luminance(b)
	if la < lb:
		la, lb = lb, la
	return (la + 0.05) / (lb + 0.05)


def Readable(fg, grounds, ratio=MIN_CONTRAST):
	"""fg, moved toward white or black in tenths until it reaches ratio against every ground (the worst one decides the
	direction each step); the best candidate when no step reaches it. A plain Color; the caller wraps it."""
	grounds = [g for g in grounds if g is not None]
	if not grounds:
		return fg
	best, best_ratio = fg, min([Contrast(fg, g) for g in grounds])
	out = fg
	for _ in range(10):
		if best_ratio >= ratio:
			break
		worst = min(grounds, key=lambda g: Contrast(out, g))
		L = _luminance(worst)
		target = Color.WHITE if 1.05 / (L + 0.05) >= (L + 0.05) / 0.05 else Color.BLACK
		out = _mix(out, target, 0.2)
		r = min([Contrast(out, g) for g in grounds])
		if r > best_ratio:
			best, best_ratio = out, r
	return best


def _grey_anchor(L, face, P):
	"""Piecewise-linear remap of a light-theme grey level: light faces become the face role, mid greys lines, dark
	glyphs text. 'inverse' is for surfaces already dark in the light theme (tool tips)."""
	if face == 'inverse':
		anchors = [(255.0, P['border']), (200.0, P['border']), (150.0, P['fg_muted']), (100.0, P['inverse']),
			(0.0, P['inverse'])]
	else:
		anchors = [(255.0, P[face]), (236.0, P[face]), (FACE_LUMA, _mix(P[face], P['border'], 0.3)),
			(LINE_LUMA, P['border']), (178.0, P['fg_muted']), (120.0, _mix(P['fg_muted'], P['fg'], 0.5)),
			(70.0, P['fg']), (0.0, P['fg'])]
	if L >= anchors[0][0]:
		return anchors[0][1]
	for i in range(len(anchors) - 1):
		hi, chi = anchors[i]
		lo, clo = anchors[i + 1]
		if lo <= L <= hi:
			t = 0.0
			if hi != lo:
				t = (hi - L) / (hi - lo)
			return _mix(chi, clo, t)
	return anchors[-1][1]


def _map_fg(c, P, grounds=(), dim=False):
	"""A text colour: by role for the LAF's known greys, else by luma; then made readable on every ground given (the
	state's background, the paired *.background key, or the face it is painted over)."""
	role = FG_ROLES.get(_hex(c))
	if role:
		out = P[role]
	else:
		L = _luma(c)
		if _sat(c) >= 0.25:
			out = _mix(c, Color.WHITE, 0.45) if L < 120 else c
		elif L < 140:
			out = P['fg']
		elif L < 205:
			out = P['fg_muted']
		else:
			out = P['selection_fg']
	return Readable(out, grounds, dim and DIM_CONTRAST or MIN_CONTRAST)


def _ground(face, P):
	"""The ground text sits on when only the image face is known: the face at its darkest light-theme grey (DADDE0),
	the lightest it gets under a dark theme, so a text colour that reads there reads on the whole face."""
	if face == 'inverse':
		return P['inverse']
	return _grey_anchor(FACE_LUMA, face, P)


def _opaque(c):
	return c is not None and c.getAlpha() >= 200


def _map_bg(c, P, face='surface'):
	role = BG_ROLES.get(_hex(c))
	if role:
		return P[role]
	L = _luma(c)
	if _sat(c) >= 0.25:
		if L >= 150:
			return P['selection_bg']
		return P['accent_fill']
	if L < 110:
		return P['inverse']
	return _grey_anchor(L, face, P)


def _with_alpha(newc, orig):
	a = orig.getAlpha()
	if a == 255:
		return ColorUIResource(newc)
	return ColorUIResource(Color(newc.getRed(), newc.getGreen(), newc.getBlue(), a))


def _map_slot(c, idx, P, grounds=(), dim=False):
	"""A StateInfo colour by ColorType id: 0 FOREGROUND, 1 BACKGROUND, 2 TEXT_FOREGROUND, 3 TEXT_BACKGROUND, 4 FOCUS."""
	if idx == 4:
		return _with_alpha(P['focus'], c)
	if idx in (0, 2):
		return _with_alpha(_map_fg(c, P, grounds, dim), c)
	return _with_alpha(_map_bg(c, P), c)


def _text_key(k):
	"""True when a lower-cased UIDefaults or style-data key names a text colour (a *background is never one, whatever
	else its name says: TextField.background is a ground; textHighlight is the selection ground)."""
	if 'background' in k or k == 'texthighlight':
		return False
	for h in FG_KEY_HINTS:
		if h in k:
			return True
	return False


def _key_grounds(key, P, paired=None):
	"""Where a text key's colour is painted: the mapped value of its *.background twin when there is one, else the
	image face its name implies; the selected top-level menu sits on the accent fill its image becomes."""
	if paired is not None:
		return [paired]
	k = key.lower()
	if 'menu' in k and 'selected' in k:
		return [P['accent_fill'], _ground('menu', P)]
	return [_ground(_face_role(key), P)]


def _map_key(key, c, P, grounds=()):
	"""A UIDefaults or style-data colour by what its key name says it paints."""
	k = key.lower()
	if _text_key(k):
		dim = 'disabled' in k or 'inactive' in k
		return _with_alpha(_map_fg(c, P, grounds, dim), c)
	if 'background' in k or k == 'texthighlight':
		return _with_alpha(_map_bg(c, P), c)
	for h in LINE_KEY_HINTS:
		if h in k and _sat(c) < 0.25:
			return _with_alpha(P['border'], c)
	return _with_alpha(_map_bg(c, P), c)


def _twin_key(key):
	"""The *.background key a text key pairs with (Table.selectionForeground -> Table.selectionBackground), or None."""
	for fg, bg in (('Foreground', 'Background'), ('foreground', 'background'), ('TextColor', 'Background'),
			('textColor', 'background')):
		if fg in key:
			return key.replace(fg, bg, 1)
	return None


def _face_role(path):
	"""The palette role a LAF image's white face becomes, from its path."""
	n = path.lower()
	for hint in ('textfield', 'textarea', 'editorpane', 'textpane', 'passwordfield', 'formattedtextfield', 'spinner',
			'combobox', 'list'):
		if hint in n:
			return 'input'
	if 'thumb' in n:
		return 'scroll_thumb'
	if 'track' in n:
		return 'bg'
	if 'tooltip' in n:
		return 'inverse'
	for hint in ('menubar', 'toolbar', 'popup', 'menu'):
		if hint in n:
			return 'menu'
	for hint in ('titlebar', 'titlepane', 'docking', 'dockbar', 'header'):
		if hint in n:
			return 'titlebar'
	for hint in ('tab', 'button', 'checkbox', 'radio', 'arrow', 'progress'):
		if hint in n:
			return 'raised'
	return 'surface'


def _pack(a, c):
	v = (a << 24) | (c.getRed() << 16) | (c.getGreen() << 8) | c.getBlue()
	if v >= 2147483648:
		v -= 4294967296
	return int(v)


def _map_pixel(p, face, P):
	"""One ARGB pixel: alpha kept; greys by _grey_anchor, pastels toward selection_bg, saturated fills to accent_fill
	shaded by their own luma (stays under the bright-tile limit)."""
	u = p & 0xFFFFFFFF
	a = (u >> 24) & 255
	if a == 0:
		return p
	c = Color((u >> 16) & 255, (u >> 8) & 255, u & 255)
	L = _luma(c)
	if _sat(c) < TINT_SAT:
		return _pack(a, _grey_anchor(L, face, P))
	if L >= 200 and _sat(c) < 0.6:
		return _pack(a, _mix(P['selection_bg'], c, 0.25))
	f = max(0.55, min(1.1, L / 170.0))
	base = P['accent_fill']
	return _pack(a, Color(min(255, int(base.getRed() * f)), min(255, int(base.getGreen() * f)),
		min(255, int(base.getBlue() * f))))


# ---------------------------------------------------------------- reflection (isolated: Java 11 permit mode)

def _field(obj, name):
	cls = _kit().JavaClass(obj)
	while cls is not None:
		try:
			f = cls.getDeclaredField(name)
			f.setAccessible(True)
			return f.get(obj)
		except InterruptedException:
			raise
		except (Exception, Throwable):
			cls = cls.getSuperclass()
	return None


def _static_field(cls, name):
	f = cls.getDeclaredField(name)
	f.setAccessible(True)
	return f.get(None)


def _call(obj, name):
	"""Public no-arg method through reflection with setAccessible: sun.swing.plaf.synth classes are not exported."""
	m = _kit().JavaClass(obj).getMethod(name, jarray.array([], Class))
	m.setAccessible(True)
	return m.invoke(obj, jarray.array([], Object))


def _same(a, b):
	return a is not None and b is not None and System.identityHashCode(a) == System.identityHashCode(b) and a.equals(b)


# ---------------------------------------------------------------- store 1: synth style tables

def _styles():
	"""Every DefaultSynthStyle the LAF can hand out: XML source styles, merged (resolved) styles and the default
	style, from Synthetica's StyleFactory and the JDK DefaultSynthStyleFactory inside it."""
	out = []
	seen = Collections.newSetFromMap(IdentityHashMap())
	sf = SynthLookAndFeel.getStyleFactory()
	inners = [sf]
	for fname in ('syntheticaStyleFactory', 'synthStyleFactory'):
		inner = _field(sf, fname)
		if inner is not None:
			inners.append(inner)
	for inner in inners:
		for lf in ('styles', '_styles'):
			lst = _field(inner, lf)
			if lst is not None:
				for assoc in list(lst):
					s = _call(assoc, 'getStyle')
					if s is not None and seen.add(s):
						out.append(s)
		for mf in ('resolvedStyles', '_resolvedStyles'):
			m = _field(inner, mf)
			if m is not None:
				for s in list(m.values()):
					if s is not None and seen.add(s):
						out.append(s)
		for df in ('defaultStyle', '_defaultStyle'):
			s = _field(inner, df)
			if s is not None and seen.add(s):
				out.append(s)
	return out


def _state_infos(style):
	try:
		infos = _call(style, 'getStateInfo')
	except InterruptedException:
		raise
	except (Exception, Throwable):
		return []
	if infos is None:
		return []
	return list(infos)


def _data_maps(style):
	maps = []
	for holder in [style] + _state_infos(style):
		try:
			d = _call(holder, 'getData')
			if d is not None:
				maps.append(d)
		except InterruptedException:
			raise
		except (Exception, Throwable):
			pass
	return maps


def _style_hints():
	"""IdentityHashMap style -> the bind text of its StyleAssociation (a region name such as ToolTip or Menu, or a
	component-name pattern): the image face a style's text is painted over when its states carry no background."""
	hints = IdentityHashMap()
	sf = SynthLookAndFeel.getStyleFactory()
	inners = [sf]
	for fname in ('syntheticaStyleFactory', 'synthStyleFactory'):
		inner = _field(sf, fname)
		if inner is not None:
			inners.append(inner)
	for inner in inners:
		for lf in ('styles', '_styles'):
			lst = _field(inner, lf)
			if lst is None:
				continue
			for assoc in list(lst):
				s = _kit().Guard('style association', _call, assoc, 'getStyle')
				text = _kit().Guard('style association text', _call, assoc, 'getText')
				if s is not None and text is not None and not hints.containsKey(s):
					hints.put(s, str(text))
	return hints


def _state_value(si):
	v = _kit().Guard('state value', _call, si, 'getComponentState')
	return v is None and 0 or int(v)


def _icon_key(key):
	"""Style icons that are LAF chrome (check/radio boxes, menu marks and arrows, tree handles)."""
	if 'icon' not in key.lower():
		return False
	for skip in ICON_KEY_SKIP:
		if key.startswith(skip):
			return False
	return True


def _recolor_styles(P, back, fwd, icons):
	"""Replace every colour in every StateInfo colour table and style data map, plus chrome icons. back maps our
	object -> original (identity), fwd original -> ours so a shared original always becomes the same object. Grounds
	go first (slots 1 and 3) so each state's text (slots 0 and 2) is made readable on its own mapped background, else
	on the style's default-state background, else on the face the style's bind name implies."""
	n = 0
	hints = _style_hints()
	for st in _styles():
		face = _face_role(hints.get(st) or '')
		tables = []
		base = None
		for si in _state_infos(st):
			cols = _call(si, 'getColors')
			if cols is None:
				continue
			for i in (1, 3):
				if i >= len(cols):
					continue
				c = cols[i]
				if c is None or back.containsKey(c):
					continue
				nc = fwd.get(c)
				if nc is None:
					nc = _map_slot(c, i, P)
					fwd.put(c, nc)
					back.put(nc, c)
				cols[i] = nc
				n += 1
			state = _state_value(si)
			own = len(cols) > 1 and _opaque(cols[1]) and cols[1] or None
			if own is not None and state == 0:
				base = own
			tables.append((cols, state, own))
		for cols, state, own in tables:
			grounds = [own or base or _ground(face, P)]
			dim = bool(state & STATE_DISABLED)
			for i in (0, 2, 4):
				if i >= len(cols):
					continue
				c = cols[i]
				if c is None or back.containsKey(c):
					continue
				nc = fwd.get(c)
				if nc is None:
					nc = _map_slot(c, i, P, grounds, dim)
					fwd.put(c, nc)
					back.put(nc, c)
				cols[i] = nc
				n += 1
		for m in _data_maps(st):
			for k in list(m.keySet()):
				v = m.get(k)
				if v is None or back.containsKey(v):
					continue
				if isinstance(v, Color):
					nc = fwd.get(v)
					if nc is None:
						nc = _map_key(str(k), v, P, _key_grounds(str(k), P, base))
						fwd.put(v, nc)
						back.put(nc, v)
				elif isinstance(v, Icon) and _icon_key(str(k)):
					nc = fwd.get(v)
					if nc is None:
						nc = icons.get(v)
						if nc is None:
							nc = _recolor_icon(v, _face_role(str(k)), P)
							if nc is None:
								continue
							icons.put(v, nc)
						fwd.put(v, nc)
						back.put(nc, v)
				else:
					continue
				m.put(k, nc)
				n += 1
	return n


def _restore_styles(back):
	n = 0
	for st in _styles():
		for si in _state_infos(st):
			cols = _call(si, 'getColors')
			if cols is None:
				continue
			for i in range(len(cols)):
				c = cols[i]
				if c is not None and back.containsKey(c):
					cols[i] = back.get(c)
					n += 1
		for m in _data_maps(st):
			for k in list(m.keySet()):
				v = m.get(k)
				if v is not None and back.containsKey(v):
					m.put(k, back.get(v))
					n += 1
	back.clear()
	return n


# ---------------------------------------------------------------- store 2: UIDefaults colours

def _all_keys():
	keys = []
	e = UIManager.getDefaults().keys()
	while e.hasMoreElements():
		keys.append(e.nextElement())
	return keys


def _recolor_defaults(P, uiOrig):
	"""UIManager.put a mapped ColorUIResource for every colour-valued key; remember whether the effective value came
	from the LAF table (revert = drop our override) or from a user-table override (revert = put it back). Grounds go
	in the first pass so a text key is made readable on its mapped *.background twin in the second."""
	d = UIManager.getDefaults()
	laf = UIManager.getLookAndFeelDefaults()
	n = 0
	keys = _all_keys()
	text = [k for k in keys if _text_key(str(k).lower())]
	for k in [k for k in keys if not _text_key(str(k).lower())] + text:
		v = d.get(k)
		if not isinstance(v, Color) or uiOrig.containsKey(k):
			continue
		if _same(laf.get(k), v):
			uiOrig.put(k, MISSING)  # effective value is the LAF table's: revert = drop our override
		else:
			uiOrig.put(k, v)  # a user-table value (e.g. DesignerStartupHook's): revert = put it back
		grounds = ()
		if _text_key(str(k).lower()):
			twin = _twin_key(str(k))
			paired = twin is not None and d.get(twin) or None
			grounds = _key_grounds(str(k), P, isinstance(paired, Color) and _opaque(paired) and paired or None)
		UIManager.put(k, _map_key(str(k), v, P, grounds))
		n += 1
	return n


def _restore_defaults(uiOrig):
	n = 0
	for k in list(uiOrig.keySet()):
		v = uiOrig.get(k)
		if v == MISSING:
			UIManager.put(k, None)  # drops our user-table override; the LAF table value shows through again
		else:
			UIManager.put(k, v)
		n += 1
	uiOrig.clear()
	return n


# ---------------------------------------------------------------- store 3: LAF images

class _UIImageIcon(ImageIcon, UIResource):
	"""ImageIcon tagged UIResource, like the parser's own LazyImageIcon."""
	pass


def _to_buffered(img):
	if isinstance(img, BufferedImage):
		return img
	bi = BufferedImage(img.getWidth(None), img.getHeight(None), BufferedImage.TYPE_INT_ARGB)
	g = bi.createGraphics()
	g.drawImage(img, 0, 0, None)
	g.dispose()
	return bi


def _recolor_image(src, face, P, memo):
	"""A recoloured ARGB copy of src. memo[face] maps every distinct ARGB value seen in images of that face; the
	distinct values come from Java (Arrays.stream) and the output goes through map(), so no per-pixel Python loop
	runs (the 406 LAF PNGs are 828k pixels but only ~5.8k distinct values: 0.6 s instead of 1.7 s cold)."""
	src = _to_buffered(src)
	w = src.getWidth()
	h = src.getHeight()
	px = src.getRGB(0, 0, w, h, None, 0, w)
	m = memo.get(face)
	if m is None:
		m = memo[face] = {}
	for p in Arrays.stream(px).distinct().toArray():
		if p not in m:
			m[p] = _map_pixel(p, face, P)
	bi = BufferedImage(w, h, BufferedImage.TYPE_INT_ARGB)
	bi.setRGB(0, 0, w, h, jarray.array(map(m.__getitem__, px), 'i'), 0, w)
	return bi


def _recolor_icon(icon, face, P):
	"""Render a style icon to pixels, recolour it, wrap it as an ImageIcon+UIResource; None when it cannot be drawn."""
	try:
		w = icon.getIconWidth()
		h = icon.getIconHeight()
		if w <= 0 or h <= 0:
			return None
		bi = BufferedImage(w, h, BufferedImage.TYPE_INT_ARGB)
		g = bi.createGraphics()
		icon.paintIcon(None, g, 0, 0)
		g.dispose()
		return _UIImageIcon(_recolor_image(bi, face, P, {}))
	except InterruptedException:
		raise
	except (Exception, Throwable):
		return None


def _image_caches():
	"""[('synthetica', HashMap), ('jide', HashMap)]: the static path -> Image caches both ImagePainter copies paint
	from (de.javasoft...painter.ImagePainter and com.jidesoft.plaf.synthetica.ImagePainter), same relative paths."""
	caches = []
	syn = _synthetica()
	if syn is not None:
		try:
			caches.append(('synthetica', _static_field(syn[2], 'imageCache')))
		except InterruptedException:
			raise
		except (Exception, Throwable), e:
			_kit().LOG.warn('Laf: Synthetica image cache unreachable: %s' % e)
	try:
		from com.jidesoft.plaf.synthetica import ImagePainter as JideImagePainter
		caches.append(('jide', _static_field(JideImagePainter, 'imageCache')))
	except InterruptedException:
		raise
	except (ImportError, Exception, Throwable), e:
		_kit().LOG.debug('Laf: JIDE image cache unreachable: %s' % e)
	return caches


def _image_paths():
	"""Every LAF PNG path the defaults name (a value ending in .png, comma lists split), in a stable order."""
	paths = []
	seen = set()
	d = UIManager.getDefaults()
	for k in _all_keys():
		v = d.get(k)
		if isinstance(v, basestring) and v.endswith('.png'):
			for part in v.split(','):
				part = part.strip()
				if part and part not in seen:
					seen.add(part)
					paths.append(part)
	return paths


def _theme_map(prefix, key, identity=False):
	"""The per-theme cache map in state (created on first use)."""
	st = _state()
	m = st.get(prefix + key)
	if m is None:
		if identity:
			m = IdentityHashMap()
		else:
			m = HashMap()
		st.put(prefix + key, m)
	return m


def _evict(st, key):
	"""Keep the image and icon caches of key and of the CACHE_KEEP-1 themes applied before it; drop the rest."""
	recent = st.get(K_RECENT)
	if recent is None:
		recent = ArrayList()
		st.put(K_RECENT, recent)
	# Jython gives a java.util.List Python's remove(value) semantics; the Java overloads are reached otherwise
	recent.removeAll(Collections.singleton(key))
	recent.add(0, key)
	old = [recent.get(i) for i in range(CACHE_KEEP, recent.size())]
	if old:
		recent.subList(CACHE_KEEP, recent.size()).clear()
	for k in old:
		st.remove(K_IMAGES + k)
		st.remove(K_ICONS + k)


def _load_image(path):
	syn = _synthetica()
	if syn is None:
		return None
	url = syn[0].getResource(path)
	if url is None:
		return None
	stream = None
	try:
		stream = url.openStream()
		# ImageIO.read(url) caches every image in a temp file; creating and deleting one per PNG, hundreds of them, held
		# the EDT long enough for the Designer to report it unresponsive. A memory cache reads the same PNG.
		return ImageIO.read(MemoryCacheImageInputStream(stream))
	except InterruptedException:
		raise
	except (Exception, Throwable):
		return None
	finally:
		if stream is not None:
			stream.close()


def _image_sources(key):
	"""EDT: [(path, original Image or None)] for every path the theme cache does not hold yet. While a theme is
	applied the caches hold our copies, so the original comes from laf.imgOrig (None when it was not cached)."""
	have = _theme_map(K_IMAGES, key)
	io = _state().get(K_IMG_ORIG)
	caches = _image_caches()
	out = []
	for path in _image_paths():
		if have.containsKey(path):
			continue
		src = None
		for cname, cache in caches:
			ckey = cname + '|' + path
			if io is not None and io.containsKey(ckey):
				orig = io.get(ckey)
				if orig != MISSING:
					src = orig
					break
				continue
			src = cache.get(path)
			if src is not None:
				break
		out.append((path, src))
	return out


def _prepare_images(P, sources):
	"""Pure pixel work (safe off the EDT): recolour every listed path into {path: Image}."""
	memo = {}
	done = {}
	for path, src in sources:
		if src is None:
			src = _load_image(path)
			if src is None:
				continue
		done[path] = _recolor_image(src, _face_role(path), P, memo)
	return done


def _recolor_images(P, imgOrig, imgNew, prepared):
	"""Put a recoloured copy of every LAF PNG under its path in both caches, remembering the entry it replaced."""
	key = P['key']
	have = _theme_map(K_IMAGES, key)
	have.putAll(prepared)
	missing = [(p, s) for p, s in _image_sources(key)]
	if missing:
		have.putAll(_prepare_images(P, missing))
	n = 0
	for cname, cache in _image_caches():
		for path in _image_paths():
			ckey = cname + '|' + path
			if imgOrig.containsKey(ckey):
				continue
			new = have.get(path)
			if new is None:
				continue
			orig = cache.get(path)
			if orig is None:
				imgOrig.put(ckey, MISSING)
			else:
				imgOrig.put(ckey, orig)
			cache.put(path, new)
			imgNew.put(ckey, new)
			n += 1
	return n


def _restore_images(imgOrig, imgNew):
	n = 0
	caches = dict(_image_caches())
	for ckey in list(imgOrig.keySet()):
		cname, path = ckey.split('|', 1)
		cache = caches.get(cname)
		if cache is None:
			continue
		orig = imgOrig.get(ckey)
		cur = cache.get(path)
		ours = imgNew.get(ckey)
		if cur is not None and ours is not None and not _same(cur, ours):
			pass  # somebody else replaced it meanwhile: leave theirs alone
		elif orig == MISSING:
			cache.remove(path)
		else:
			cache.put(path, orig)
		n += 1
	imgOrig.clear()
	imgNew.clear()
	return n


# ---------------------------------------------------------------- refresh

def _windows():
	return [w for w in Window.getWindows() if w is not None and w.isDisplayable()]


def _mark_target(root):
	"""Where a root's mark lives: a window's root pane, else the component itself (marks are client properties)."""
	if isinstance(root, RootPaneContainer):
		return root.getRootPane()
	if isinstance(root, JComponent):
		return root
	return None


def _mark(root, key):
	t = _mark_target(root)
	if t is not None:
		_kit().Mark(t, LAYER, key)


def _marked(root):
	t = _mark_target(root)
	if t is None:
		return None
	return _kit().Marked(t, LAYER)


def _layout_tree(c):
	"""Lay out a hierarchy that has no peer (validate() needs one; doLayout() does not)."""
	c.doLayout()
	for child in _kit().Children(c):
		if isinstance(child, Container):
			_layout_tree(child)


def _relayout(root):
	"""Second layout pass after updateUI: Synthetica fixes some layout state from inside paint (tool-bar button
	margins, JToolBar.Separator sizes) and only invalidate()s, so the first pass alone leaves 1 px dots."""
	if isinstance(root, Window):
		root.invalidate()
		root.validate()
		root.repaint()
	elif root.isDisplayable() and isinstance(root, JComponent):
		root.revalidate()
		root.repaint()
	else:
		root.invalidate()
		_layout_tree(root)
		root.repaint()


def _browser_class(cls):
	"""True when cls or a superclass is a JxBrowser host (by name, so no browser class is ever loaded or built here)."""
	hit = _browser.get(cls)
	if hit is None:
		hit = False
		k = cls
		while k is not None and not hit:
			hit = Class.getName(k) in BROWSER_CLASSES
			k = Class.getSuperclass(k)
		_browser[cls] = hit
	return hit


def _is_browser(c):
	return _browser_class(_kit().JavaClass(c))


def _skips(c, kit, applied):
	"""Subtrees a refresh leaves alone: the JxBrowser view always; every design canvas (Kit.IsExcluded) while a theme
	is applied. When none is applied the canvases are entered, so Swing content built under one while a theme was on
	returns to the native UI: updateUI re-installs UIResource values only and leaves design colours alone."""
	return _is_browser(c) or (applied and kit.IsExcluded(c))


def _visit(c, kit, seen, labeled, popups, applied):
	"""Refresh one component of a walk: updateUI, note a LabeledTextField and a component popup menu. False when c's
	subtree is left alone (_skips)."""
	if _skips(c, kit, applied):
		return False
	if isinstance(c, JComponent) and seen.add(c):
		kit.Guard('updateUI %s' % _name(c), c.updateUI)
		jc = kit.JavaClass(c)
		hit = _labeled.get(jc)
		if hit is None:
			hit = _labeled[jc] = kit.IsA(c, LABELED)
		if hit:
			labeled.append(c)
		popup = c.getComponentPopupMenu()
		if popup is not None:
			popups.append(popup)
	return True


def _update_tree(root, kit, seen, labeled, applied):
	"""updateUI every JComponent under root, parents first, component popup menus included; subtrees _skips names are
	left out, which is the one difference from SwingUtilities.updateComponentTreeUI. Each component is guarded on its
	own, so one that raises (a class Jython cannot introspect) costs that component, not the rest of the window.
	LabeledTextFields are collected for the resync that must follow."""
	popups = []
	stack = [root]
	while stack:
		c = stack.pop()
		if c is None or kit.Guard('Laf refresh', _visit, c, kit, seen, labeled, popups, applied) is False:
			continue
		# children are read after the parent's updateUI, as updateComponentTreeUI does: a DockableFrame rebuilds its
		# title pane in there, and the new one is what must be walked
		stack.extend(kit.Guard('Laf refresh children', kit.Children, c) or [])
	for popup in popups:
		_update_tree(popup, kit, seen, labeled, applied)


def _refresh_root(root):
	"""Re-resolve root (a window, a subtree or a detached piece): updateUI throughout, lay it out, and queue the second
	layout pass behind the repaint. Design canvases are entered only when no theme is applied (a revert)."""
	kit = _kit()
	labeled = []
	_update_tree(root, kit, Collections.newSetFromMap(IdentityHashMap()), labeled, IsApplied())
	for field in labeled:
		kit.Guard('resync %s' % _name(field), lambda f=field: f.setEnabled(f.isEnabled()))
	_relayout(root)
	if root.isDisplayable():
		SwingUtilities.invokeLater(lambda: _relayout(root))


def _refresh_all():
	"""Drop Synthetica's painted-image and scalable-icon caches, then re-resolve every displayable window."""
	syn = _synthetica()
	if syn is not None:
		_kit().Guard('SyntheticaPainter.clearCache', syn[1].clearCache)
		_kit().Guard('StyleWrapper.reinitialize', syn[3].reinitialize)
	for w in _windows():
		_kit().Guard('refresh %s' % _name(w), _refresh_root, w)


# ---------------------------------------------------------------- apply / revert

def _recorded(st):
	"""True when state holds anything a revert must put back (also after a half-finished Apply)."""
	for k in (K_BACK, K_UI, K_IMG_ORIG):
		m = st.get(k)
		if m is not None and not m.isEmpty():
			return True
	return False


def _restore(st):
	"""Put every original object back in all three stores; no refresh."""
	counts = {'styles': 0, 'defaults': 0, 'images': 0}
	back = st.get(K_BACK)
	if back is not None:
		counts['styles'] = _step('style restore', _restore_styles, back)
	ui = st.get(K_UI)
	if ui is not None:
		counts['defaults'] = _step('defaults restore', _restore_defaults, ui)
	io = st.get(K_IMG_ORIG)
	if io is not None:
		inew = st.get(K_IMG_NEW)
		if inew is None:
			inew = HashMap()
		counts['images'] = _step('image restore', _restore_images, io, inew)
	st.put(K_APPLIED, False)
	st.remove(K_THEME)
	return counts


def _apply(P, prepared):
	st = _state()
	key = P['key']
	if _recorded(st):
		_restore(st)  # theme switch: originals back first, one refresh at the end
	back = IdentityHashMap()
	fwd = IdentityHashMap()
	ui = HashMap()
	io = HashMap()
	inew = HashMap()
	st.put(K_BACK, back)
	st.put(K_UI, ui)
	st.put(K_IMG_ORIG, io)
	st.put(K_IMG_NEW, inew)
	counts = {}
	counts['styles'] = _step('synth styles', _recolor_styles, P, back, fwd, _theme_map(K_ICONS, key, True))
	counts['defaults'] = _step('UIDefaults', _recolor_defaults, P, ui)
	counts['images'] = _step('images', _recolor_images, P, io, inew, prepared)
	_step('cache eviction', _evict, st, key)
	st.put(K_APPLIED, True)
	st.put(K_THEME, key)
	_refresh_all()
	for w in _windows():
		_mark(w, key)
	return counts


def _revert():
	st = _state()
	if not _recorded(st):
		st.put(K_APPLIED, False)
		return None
	counts = _restore(st)
	_refresh_all()
	for w in _windows():
		_mark(w, None)
	return counts


# ---------------------------------------------------------------- public API

def Apply(pal):
	"""Theme the LAF stores with pal (Palette.Build) and re-resolve every displayable window. A second Apply switches
	themes in one refresh. Returns {'styles', 'defaults', 'images'} counts; None when nothing was done (logged)."""
	if pal is None:
		return Revert()
	if not isinstance(pal, dict) or not pal.get('key'):
		_kit().LOG.warn('Laf.Apply: expected a Palette.Build dict, got %s' % type(pal).__name__)
		return None
	prepared = {}
	if not SwingUtilities.isEventDispatchThread():
		# the Script Console path: the pixel loop runs here, off the EDT, and only the swap blocks the UI
		try:
			prepared = _prepare_images(pal, _on_edt(lambda: _image_sources(pal['key'])))
		except InterruptedException:
			raise
		except (Exception, Throwable), e:
			_kit().LOG.warn('Laf.Apply(%s): image preparation off the EDT failed, doing it on the EDT: %s' % (pal.get('key'), e))
			prepared = {}
	return _entry('Apply(%s)' % pal.get('key'), lambda: _apply(pal, prepared))


def Revert():
	"""Put the identical original objects back in all three stores and re-resolve every window. No-op when nothing
	is applied. Returns the counts restored, or None."""
	return _entry('Revert', _revert)


def IsApplied():
	return bool(_state().get(K_APPLIED))


def Refresh(root=None):
	"""Re-resolve one root (window or component subtree), or every displayable window with Synthetica's caches dropped."""
	if root is None:
		_entry('Refresh', _refresh_all)
	else:
		_entry('Refresh(%s)' % _name(root), lambda: _refresh_root(root))


def ApplyTree(root, pal):
	"""Make one root that the last refresh did not reach (a window opened later, a popup, a detached piece) pick up
	the themed LAF; skipped when it already carries pal's key."""
	if root is None or pal is None:
		return

	def run():
		key = pal['key']
		if not IsApplied() or _marked(root) == key:
			return
		_refresh_root(root)
		_mark(root, key)
	_entry('ApplyTree(%s)' % _name(root), run)


def RevertTree(root):
	"""Forget root's mark; when Laf is no longer applied, refresh root so a detached piece returns to native."""
	if root is None:
		return

	def run():
		_mark(root, None)
		if not IsApplied():
			_refresh_root(root)
	_entry('RevertTree(%s)' % _name(root), run)
