# Icons layer of the Designer theme: Ignition's own icons take the palette's colours, and Revert gives every component
# its identical icon object back with its native pixels.
#
# Ignition's own glyphs are slate 0x354A59 (nav PNGs), IconDefault 0x5C7080 / IconNeutral 0x829DB3 (vector icons) and
# 0x445C6D (Perspective SVG folders), with an orange accent 0xF37C18 / 0xF7901E and pure white "-selected" variants.
#
# How the Designer hands them out, and what this layer does with each:
# - IconUtil and ClientIconUtil keep one ImageIcon per resource path in a static map (getRootIcon, the incors getIcon)
#   and draw new copies from it (scaleIcon: NavTreeIcon.createIcon draws 16 px nodes from 32 px nav sources, ScriptTab
#   its tab icon). A cached icon is shared by every caller and is the source of every later copy, so it is never
#   recoloured: a copy drawn from it while themed would keep the theme's pixels after Revert with nothing to restore.
# - A component that shows a plain ImageIcon or VectorIcon through a public setter (JLabel, AbstractButton incl. menu
#   items and JIDE buttons, JTabbedPane tabs, JInternalFrame / DockableFrame / CollapsiblePane title icons) is given a
#   recoloured twin; Revert sets the original back where the component still shows the twin. Setting the icon also
#   drops the disabled icon Synthetica derived from the old one, so a disabled item derives it again from the new one.
# - Icons that carry their own variants (InteractiveIcon: NavTreeIcon, InteractiveVectorIcon, InteractiveSvgIcon) and
#   SVG icons are recoloured in place with their variants (ImageIcon.setImage, VectorIcon.setColor, the batik painters'
#   setPaint, the way SvgDocumentUtilities colours them); Revert puts the identical Image, Color and Paint objects
#   back, and the components showing them derive their disabled icons again.
# - A loaded project-browser node (AbstractNavTreeNode, read without triggering a lazy load, so no gateway call) has
#   its NavTreeIcon or vector icon recoloured in place and a plain ImageIcon in its icon field replaced by a twin;
#   NavTreePanel's renderer derives the selected, focused, inherited and badged variants from it on every paint. One
#   model and expansion listener per nav tree themes the nodes that load while a theme is active.
# - A workspace tab opened while themed: theming the tab's content also themes its icon in the parent JTabbedPane.
#
# Colour rule, one function for every kind: a colour whose saturation is under NEUTRAL_SAT (slate, grey, black) is ink
# and becomes fg or fg_muted by its brightness; near-white becomes selection_fg (the "-selected" variants are white on
# the selection colour); the orange accent becomes the palette accent in PNG and SVG icons; any other hue (IconNegative
# red, IconPositive green, Primary blue, IndicatorWarning yellow, the navy product logo) is semantic and untouched. A
# VectorIcon's orange is IconWarning, a state, so it is kept; IconBadge is kept. An image is themed only when it is
# icon-sized and mostly ink or accent (coloured clip-art, logos and thumbnails are left alone); icons from the look
# and feel (UIResource) belong to the look and feel. Design canvases are never entered (Kit.Walk skips them), and
# renderer parts are left to their renderers.
#
# Cost: pixel work once per distinct image per theme (memoised per distinct ARGB value), nothing per paint. State lives
# in Kit.State() under icon.*, keyed by identity in WeakHashMaps (none of these classes overrides equals), so a
# reload of these modules still reverts exactly and a dropped component or icon costs nothing.
# RevertTree of one subtree while the theme stays active also restores the in-place icons it shares with components
# outside it; the next ApplyTree themes them again. Twins are per component, so they never cross a subtree.

import jarray
from java.awt import Color, Component, Window
from java.awt.image import BufferedImage
from java.lang import Class, InterruptedException, Runnable, Thread, Throwable
from java.lang.ref import WeakReference
from java.util import ArrayList, HashMap, WeakHashMap
from javax.swing import (AbstractButton, CellRendererPane, ImageIcon, JInternalFrame, JLabel, JTabbedPane, JTree,
	SwingUtilities)
from javax.swing.event import TreeExpansionListener, TreeModelListener
from javax.swing.plaf import UIResource

LAYER = 'icon'
K_THEME = 'icon.theme'  # the applied theme key, absent when reverted
K_IMG = 'icon.imgOrig'  # WeakHashMap ImageIcon recoloured in place -> its original Image
K_VEC = 'icon.vecOrig'  # WeakHashMap VectorIcon recoloured in place -> its original Color
K_SVG = 'icon.svgOrig'  # WeakHashMap batik ShapePainter -> its original Paint
K_TWIN = 'icon.twin'  # WeakHashMap twin -> the icon it stands in for
K_HOLD = 'icon.hold'  # WeakHashMap component -> map slot -> [original, twin] (a tab's slot is its weakly held content)
K_NODE = 'icon.node'  # WeakHashMap nav node -> [original, twin] for its icon field
K_SKIP = 'icon.skip'  # WeakHashMap icon -> True: judged not one of Ignition's own glyphs
K_TREES = 'icon.trees'  # WeakHashMap JTree -> [weak TreeModel, _TreeHook]; nothing in a value reaches its tree
REGISTRIES = (K_IMG, K_VEC, K_SVG, K_TWIN, K_HOLD, K_NODE, K_SKIP, K_TREES)

# Colour families, thresholds from Ignition's own icon colours: slate 0x354A59 s=.40 b=.35, IconDefault 0x5C7080
# s=.28 b=.50, IconNeutral 0x829DB3 s=.27 b=.70, 0x445C6D s=.38, DisabledForeground 0xABB5BE s=.10 b=.75, Base100
# 0xFAFAFB; the orange 0xF37C18 h=27 s=.90, 0xF7901E h=31, IconWarning 0xDC8E40 h=30 s=.71; kept: Primary 0x47A9E6
# s=.69, IconPositive s=.76, IconNegative s=.66, IndicatorWarning 0xF8E71C h=55, the incors blues s>=.5, the product
# logo navy 0x002143 s=1.
NEUTRAL_SAT = 0.46
LIGHT_SAT = 0.12
LIGHT_MIN = 0.80
INK_MAX = 0.56
ACCENT_HUE = (0.03, 0.14)  # 11..50 degrees
ACCENT_SAT = 0.50
ROLE = {'ink': 'fg', 'mid': 'fg_muted', 'light': 'selection_fg', 'accent': 'accent'}
VECTOR_ROLE = {'ink': 'fg', 'mid': 'fg_muted', 'light': 'selection_fg'}
# IgnitionLookAndFeel$Colors a caller passes on purpose: exact RGB -> role; None keeps the colour.
VECTOR_EXACT = {0x5C7080: 'fg', 0x829DB3: 'fg_muted', 0xABB5BE: 'fg_disabled', 0xFAFAFB: 'selection_fg',
	0x435C6D: None, 0xDC8E40: None, 0xDE4B4B: None, 0x27A380: None, 0x47A9E6: None, 0x2E93D1: None}
# An image is themed when it is at most MAX_ICON px, at most OTHER_MAX of its opaque pixels are another hue, and it
# has NEUTRAL_MIN ink or is a LIGHT_ONLY white glyph (an orange-only mark is a brand mark, not an accent).
MAX_ICON = 48
OTHER_MAX = 0.25
NEUTRAL_MIN = 0.10
LIGHT_ONLY = 0.90
OPAQUE = 128
MAX_NODES = 20000
PLAIN_IMAGE_ICON = 'javax.swing.ImageIcon'
CLASSES = {
	'VectorIcon': 'com.inductiveautomation.ignition.client.icons.VectorIcon',
	'InteractiveIcon': 'com.inductiveautomation.ignition.client.icons.InteractiveIcon',
	'AbstractSvgIcon': 'com.inductiveautomation.ignition.client.icons.SvgIconUtil$AbstractSvgIcon',
	'NavNode': 'com.inductiveautomation.ignition.designer.navtree.model.AbstractNavTreeNode',
	'Composite': 'org.apache.batik.gvt.CompositeGraphicsNode',
	'ShapeNode': 'org.apache.batik.gvt.ShapeNode',
	'CompositePainter': 'org.apache.batik.gvt.CompositeShapePainter',
	'Fill': 'org.apache.batik.gvt.FillShapePainter',
	'Stroke': 'org.apache.batik.gvt.StrokeShapePainter',
	'CollapsiblePane': 'com.jidesoft.pane.CollapsiblePane',
	'DockableFrame': 'com.jidesoft.docking.DockableFrame',  # a JComponent, not a JInternalFrame
}
SUB_ICONS = ('getSelected', 'getFocused', 'getDisabled', 'getInherited')

_classes = {}
_fields = {}
_family_memo = {}
_pixel_memo = {}  # theme key -> {ARGB: ARGB}, the current theme only
_judge_memo = WeakHashMap()  # Image -> Boolean themable
_image_memo = WeakHashMap()  # original Image -> [theme key, recoloured Image]


def _kit():
	return lib.Kit


def _palette():
	return lib.Palette


def _state():
	return _kit().State()


# ---------------------------------------------------------------- EDT and error discipline

class _Call(Runnable):
	def __init__(self, fn):
		self.fn = fn
		self.result = None
		self.error = None

	def run(self):
		try:
			self.result = self.fn()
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


def _entry(what, fn, *args):
	"""Public entry point body: on the EDT, every failure logged and swallowed except an interrupt."""
	try:
		return _on_edt(lambda: fn(*args))
	except InterruptedException:
		raise
	except (Exception, Throwable), e:
		_kit().LOG.warn('Icons.%s failed: %s' % (what, e))


# ---------------------------------------------------------------- classes and reflection

def _load(fq):
	try:
		return Class.forName(fq)
	except (Exception, Throwable):
		try:
			return Class.forName(fq, True, Thread.currentThread().getContextClassLoader())
		except (Exception, Throwable):
			return None


def _cls():
	"""Icon and host classes by short name; None where the jar is not on this classpath (gateway scope)."""
	if not _classes:
		for key, fq in CLASSES.items():
			_classes[key] = _load(fq)
	return _classes


def _field(cls, name):
	"""A declared field made accessible, memoised; None when cls is None or has no such field."""
	key = (cls, name)
	if key not in _fields:
		f = None
		if cls is not None:
			try:
				f = cls.getDeclaredField(name)
				f.setAccessible(True)
			except (Exception, Throwable), e:
				_kit().LOG.debug('Icons: field %s.%s unreachable: %s' % (cls, name, e))
		_fields[key] = f
	return _fields[key]


def _is(key, obj):
	c = _cls().get(key)
	return c is not None and c.isInstance(obj)


def _same(a, b):
	"""Identity of two Java objects (none of the icon or component classes here overrides equals)."""
	return a is not None and b is not None and a.equals(b)


# ---------------------------------------------------------------- colour mapping

def _family(rgb):
	"""'ink', 'mid', 'light', 'accent' or 'other' for one opaque RGB (see the thresholds above)."""
	fam = _family_memo.get(rgb)
	if fam is None:
		hsb = Color.RGBtoHSB((rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255, None)
		h, s, b = hsb[0], hsb[1], hsb[2]
		if s <= LIGHT_SAT and b >= LIGHT_MIN:
			fam = 'light'
		elif s < NEUTRAL_SAT:
			fam = b <= INK_MAX and 'ink' or 'mid'
		elif ACCENT_HUE[0] <= h <= ACCENT_HUE[1] and s >= ACCENT_SAT:
			fam = 'accent'
		else:
			fam = 'other'
		_family_memo[rgb] = fam
	return fam


def _argb(alpha, c):
	v = (alpha << 24) | (c.getRGB() & 0xFFFFFF)
	if v >= 0x80000000:
		v -= 0x100000000
	return v


def _with_alpha(c, alpha):
	return Color(c.getRed(), c.getGreen(), c.getBlue(), alpha)


def _map_pixel(p, P):
	alpha = (p >> 24) & 255
	if alpha < 8:
		return p
	role = ROLE.get(_family(p & 0xFFFFFF))
	if role is None:
		return p
	return _argb(alpha, P[role])


def _memo(key):
	m = _pixel_memo.get(key)
	if m is None:
		_pixel_memo.clear()
		m = _pixel_memo[key] = {}
	return m


def _counts(values):
	"""Family -> count over opaque RGB values (an iterable of RGB ints)."""
	counts = {'ink': 0, 'mid': 0, 'light': 0, 'accent': 0, 'other': 0}
	for rgb in values:
		counts[_family(rgb)] += 1
	return counts


def _themable(counts):
	n = sum(counts.values())
	if n == 0 or counts['other'] > OTHER_MAX * n:
		return False
	neutral = counts['ink'] + counts['mid']
	return neutral >= NEUTRAL_MIN * n or counts['light'] >= LIGHT_ONLY * n


def _vector_role(rgb):
	if rgb in VECTOR_EXACT:
		return VECTOR_EXACT[rgb]
	return VECTOR_ROLE.get(_family(rgb))


# ---------------------------------------------------------------- images

def _pixels(img):
	"""(w, h, int[] ARGB) of a loaded Image (an ImageIcon loads its image when it is set), or None."""
	w = img.getWidth(None)
	h = img.getHeight(None)
	if w <= 0 or h <= 0:
		return None
	if isinstance(img, BufferedImage) and img.getType() == BufferedImage.TYPE_INT_ARGB:
		bi = img
	else:
		bi = BufferedImage(w, h, BufferedImage.TYPE_INT_ARGB)
		g = bi.createGraphics()
		g.drawImage(img, 0, 0, None)
		g.dispose()
	return w, h, bi.getRGB(0, 0, w, h, None, 0, w)


def _image_themable(img):
	"""True when img is one of Ignition's own glyphs (icon-sized, mostly ink or accent); memoised per Image."""
	hit = _judge_memo.get(img)
	if hit is None:
		px = _pixels(img)
		hit = px is not None and px[0] <= MAX_ICON and px[1] <= MAX_ICON and _themable(_counts(
			[p & 0xFFFFFF for p in px[2] if ((p >> 24) & 255) >= OPAQUE]))
		_judge_memo.put(img, hit)
	return bool(hit)


def _themed_image(img, P):
	"""img recoloured for palette P: a new ARGB image, memoised per original Image for the current theme."""
	hit = _image_memo.get(img)
	if hit is not None and hit[0] == P['key']:
		return hit[1]
	w, h, px = _pixels(img)
	memo = _memo(P['key'])
	out = jarray.zeros(len(px), 'i')
	for i in xrange(len(px)):
		p = px[i]
		v = memo.get(p)
		if v is None:
			v = memo[p] = _map_pixel(p, P)
		out[i] = v
	bi = BufferedImage(w, h, BufferedImage.TYPE_INT_ARGB)
	bi.setRGB(0, 0, w, h, out, 0, w)
	_image_memo.put(img, [P['key'], bi])
	return bi


def _native_image(icon, st):
	imgs = st.get(K_IMG)
	return imgs.containsKey(icon) and imgs.get(icon) or icon.getImage()


def _vector_color(icon):
	f = _field(_cls()['VectorIcon'], 'color')
	return f is not None and f.get(icon) or None


def _native_color(icon, st):
	vecs = st.get(K_VEC)
	return vecs.containsKey(icon) and vecs.get(icon) or _vector_color(icon)


# ---------------------------------------------------------------- in place: icons that carry their own variants

def _theme_image_icon(icon, P, st):
	"""Swap the pixels of one ImageIcon (first time: judge it and remember its original Image)."""
	imgs = st.get(K_IMG)
	registered = imgs.containsKey(icon)
	src = registered and imgs.get(icon) or icon.getImage()
	if src is None:
		return
	if not registered:
		if not _image_themable(src):
			st.get(K_SKIP).put(icon, True)
			return
		imgs.put(icon, src)
	themed = _themed_image(src, P)
	if not _same(icon.getImage(), themed):  # setImage waits on a MediaTracker; a repeated pass skips it
		icon.setImage(themed)


def _theme_vector(icon, P, st):
	vecs = st.get(K_VEC)
	registered = vecs.containsKey(icon)
	orig = registered and vecs.get(icon) or _vector_color(icon)
	role = orig is not None and _vector_role(orig.getRGB() & 0xFFFFFF) or None
	if role is None:  # no colour paints with the holder's foreground, themed already; a state colour stays
		st.get(K_SKIP).put(icon, True)
		return
	if not registered:
		vecs.put(icon, orig)
	icon.setColor(_with_alpha(P[role], orig.getAlpha()))


def _painters(node, out):
	if node is None:
		return out
	if _is('ShapeNode', node):
		_painter(node.getShapePainter(), out)
	if _is('Composite', node):
		for child in list(node.getChildren()):
			_painters(child, out)
	return out


def _painter(p, out):
	if p is None:
		return
	if _is('CompositePainter', p):
		for i in xrange(p.getShapePainterCount()):
			_painter(p.getShapePainter(i), out)
	elif _is('Fill', p) or _is('Stroke', p):
		out.append(p)


def _svg_painters(icon):
	f = _field(_cls()['AbstractSvgIcon'], 'node')
	return f is not None and _painters(f.get(icon), []) or []


def _theme_svg(icon, P, st):
	svgs = st.get(K_SVG)
	pairs = []
	registered = False
	for p in _svg_painters(icon):
		if svgs.containsKey(p):
			registered = True
			paint = svgs.get(p)
		else:
			paint = p.getPaint()
		if isinstance(paint, Color):
			pairs.append((p, paint))
	if not pairs or (not registered and not _themable(_counts([c.getRGB() & 0xFFFFFF for p, c in pairs]))):
		st.get(K_SKIP).put(icon, True)
		return
	for p, paint in pairs:
		role = ROLE.get(_family(paint.getRGB() & 0xFFFFFF))
		if role is None:
			continue
		if not svgs.containsKey(p):
			svgs.put(p, paint)
		p.setPaint(_with_alpha(P[role], paint.getAlpha()))


def _in_place(icon):
	"""True for icons recoloured in place: they carry their own variants, or they are SVG."""
	return _is('InteractiveIcon', icon) or _is('AbstractSvgIcon', icon)


def _theme_icon(icon, P, st, depth=0):
	if icon is None or depth > 2 or isinstance(icon, UIResource) or st.get(K_TWIN).containsKey(icon):
		return
	if not st.get(K_SKIP).containsKey(icon):
		if isinstance(icon, ImageIcon):
			_theme_image_icon(icon, P, st)
		elif _is('VectorIcon', icon):
			_theme_vector(icon, P, st)
		elif _is('AbstractSvgIcon', icon):
			_theme_svg(icon, P, st)
		else:
			st.get(K_SKIP).put(icon, True)
	if _is('InteractiveIcon', icon):
		for getter in SUB_ICONS:
			sub = _kit().Guard(getter, getattr(icon, getter))
			if sub is not None and not sub.equals(icon):
				_theme_icon(sub, P, st, depth + 1)


def _revert_icon(icon, st, depth=0):
	if icon is None or depth > 2:
		return
	imgs = st.get(K_IMG)
	if imgs.containsKey(icon):
		icon.setImage(imgs.remove(icon))
	vecs = st.get(K_VEC)
	if vecs.containsKey(icon):
		icon.setColor(vecs.remove(icon))
	if _is('AbstractSvgIcon', icon):
		svgs = st.get(K_SVG)
		for p in _svg_painters(icon):
			if svgs.containsKey(p):
				p.setPaint(svgs.remove(p))
	if _is('InteractiveIcon', icon):
		for getter in SUB_ICONS:
			sub = _kit().Guard(getter, getattr(icon, getter))
			if sub is not None and not sub.equals(icon):
				_revert_icon(sub, st, depth + 1)


# ---------------------------------------------------------------- twins: plain ImageIcons and VectorIcons

def _make_twin(icon, P, st):
	"""A recoloured stand-in for a plain ImageIcon or VectorIcon, or None when icon is not one of Ignition's glyphs."""
	if st.get(K_SKIP).containsKey(icon):
		return None
	twin = None
	if isinstance(icon, ImageIcon):
		img = _native_image(icon, st)
		if img is not None and _image_themable(img):
			twin = ImageIcon(_themed_image(img, P))
			if icon.getDescription() is not None:
				twin.setDescription(icon.getDescription())
	elif _is('VectorIcon', icon):
		color = _native_color(icon, st)
		role = color is not None and _vector_role(color.getRGB() & 0xFFFFFF) or None
		if role is not None:
			twin = icon.copy()
			twin.setColor(_with_alpha(P[role], color.getAlpha()))
	if twin is None:
		st.get(K_SKIP).put(icon, True)
		return None
	st.get(K_TWIN).put(twin, icon)
	return twin


def _retwin(twin, icon, P, st):
	"""Recolour an existing twin for another palette, from the icon it stands in for."""
	if isinstance(twin, ImageIcon):
		twin.setImage(_themed_image(_native_image(icon, st), P))
	else:
		color = _native_color(icon, st)
		twin.setColor(_with_alpha(P[_vector_role(color.getRGB() & 0xFFFFFF)], color.getAlpha()))


# ---------------------------------------------------------------- components that show icons through setters

def _keep_rollover(b, setter):
	"""setRolloverIcon also switches rollover on; keep the button's own choice."""
	def put(v):
		enabled = b.isRolloverEnabled()
		setter(v)
		if not enabled:
			b.setRolloverEnabled(False)
	return put


def _tab_slots(pane):
	"""(key, getter, setter) per tab, keyed by its content so a reordered or closed tab is found or dropped; a tab
	without content has no stable key and is left as it is."""
	out = []
	for i in xrange(pane.getTabCount()):
		comp = pane.getComponentAt(i)
		if comp is not None:
			out.append((comp, lambda i=i: pane.getIconAt(i), lambda v, i=i: pane.setIconAt(i, v)))
	return out


def _slots(c):
	"""[(key, getter, setter)] of the icons c shows through public setters (none of these getters derives an icon)."""
	if isinstance(c, AbstractButton):
		return [('icon', c.getIcon, c.setIcon), ('selected', c.getSelectedIcon, c.setSelectedIcon),
			('pressed', c.getPressedIcon, c.setPressedIcon),
			('rollover', c.getRolloverIcon, _keep_rollover(c, c.setRolloverIcon)),
			('rolloverSelected', c.getRolloverSelectedIcon, _keep_rollover(c, c.setRolloverSelectedIcon))]
	if isinstance(c, JLabel):
		return [('icon', c.getIcon, c.setIcon)]
	if isinstance(c, JTabbedPane):
		return _tab_slots(c)
	if isinstance(c, JInternalFrame) or _is('DockableFrame', c):
		return [('frame', c.getFrameIcon, c.setFrameIcon)]
	if _is('CollapsiblePane', c):
		return [('icon', c.getIcon, c.setIcon)]
	return []


def _accessor(c, key):
	"""(getter, setter) for a recorded slot of c, or None when it is gone (a closed tab)."""
	if isinstance(c, JTabbedPane):
		i = -1
		if isinstance(key, Component):
			i = c.indexOfComponent(key)
		if i < 0:
			return None
		return (lambda: c.getIconAt(i), lambda v: c.setIconAt(i, v))
	for k, get, put in _slots(c):
		if k == key:
			return (get, put)
	return None


def _in_renderer(c):
	"""True when c is a renderer part (under a CellRendererPane): its renderer sets its icon on every paint."""
	while c is not None:
		if isinstance(c, CellRendererPane):
			return True
		c = c.getParent()
	return False


def _refresh_disabled(c):
	"""Drop the disabled icon the look and feel derived for c (an explicitly set one stays), so c derives it again
	from the pixels it shows now."""
	if isinstance(c, AbstractButton):
		pairs = ((c.getDisabledIcon, c.setDisabledIcon), (c.getDisabledSelectedIcon, c.setDisabledSelectedIcon))
		for get, put in pairs:
			if isinstance(get(), UIResource):
				put(None)
	elif isinstance(c, JLabel):
		if isinstance(c.getDisabledIcon(), UIResource):
			icon = c.getIcon()
			c.setIcon(None)
			c.setIcon(icon)
	elif isinstance(c, JTabbedPane):
		for i in xrange(c.getTabCount()):
			if isinstance(c.getDisabledIconAt(i), UIResource):
				icon = c.getIconAt(i)
				c.setIconAt(i, None)
				c.setIconAt(i, icon)


def _theme_slots(c, P, st, only=None, slots=None):
	"""Twins into c's icon setters (only the tab of component `only` when given); in-place kinds recoloured where they
	are. True when an icon c shows was recoloured in place."""
	hold = st.get(K_HOLD)
	twins = st.get(K_TWIN)
	rec = hold.get(c)
	if rec is not None and isinstance(c, JTabbedPane):
		for key in ArrayList(rec.keySet()):
			if _accessor(c, key) is None:
				rec.remove(key)  # the tab was closed
	in_place = False
	for key, get, put in (slots if slots is not None else _slots(c)):
		if only is not None and not (isinstance(key, Component) and _same(key, only)):
			continue
		icon = get()
		if icon is None or isinstance(icon, UIResource):
			continue
		if twins.containsKey(icon):
			# A twin the Designer copied here from another component (a frame icon into its dock tab): record it so
			# Revert gives this component the original as well.
			known = rec is not None and rec.get(key) or None
			if known is None or not _same(known[1], icon):
				rec = _record(hold, c, rec)
				rec.put(key, [twins.get(icon), icon])
			continue
		if _in_place(icon):
			_theme_icon(icon, P, st)
			in_place = True
			continue
		twin = _make_twin(icon, P, st)
		if twin is None:
			continue
		rec = _record(hold, c, rec)
		rec.put(key, [icon, twin])
		put(twin)
	return in_place


def _record(hold, c, rec):
	"""c's slot map, created on first use: weak for a tabbed pane (its keys are its tabs' contents, whose parent is the
	pane, so a strong map would keep a discarded pane alive), plain otherwise (string keys)."""
	if rec is None:
		if isinstance(c, JTabbedPane):
			rec = WeakHashMap()  # an empty Java collection is falsy in Jython: no `and ... or` here
		else:
			rec = HashMap()
		hold.put(c, rec)
	return rec


def _revert_slots(c, st):
	"""Set back the originals of c's twins where c still shows them (also a twin copied here after the last pass);
	restore the in-place icons it shows."""
	rec = st.get(K_HOLD).remove(c)
	if rec is not None:
		for key in ArrayList(rec.keySet()):
			entry = rec.get(key)
			acc = entry is not None and _accessor(c, key) or None
			if acc is not None and _same(acc[0](), entry[1]):
				acc[1](entry[0])
	twins = st.get(K_TWIN)
	in_place = False
	for key, get, put in _slots(c):
		icon = get()
		if icon is None:
			continue
		if twins.containsKey(icon):
			put(twins.get(icon))
		elif _in_place(icon):
			_revert_icon(icon, st)
			in_place = True
	return in_place


# ---------------------------------------------------------------- project-browser trees

def _nav_nodes(tree):
	"""Every loaded nav-tree node (AbstractNavTreeNode), read without triggering a lazy child load."""
	nav = _cls().get('NavNode')
	model = tree.getModel()
	if nav is None or model is None:
		return []
	root = model.getRoot()
	if root is None or not nav.isInstance(root):
		return []
	loaded = _field(nav, 'childrenLoaded')
	kids = _field(nav, 'children')
	out = []
	stack = [root]
	while stack and len(out) < MAX_NODES:
		node = stack.pop()
		out.append(node)
		if loaded is not None and kids is not None and loaded.getBoolean(node):
			children = kids.get(node)
			if children is not None:
				stack.extend(list(children))
	return out


def _plain(icon):
	return isinstance(icon, ImageIcon) and _kit().ClassName(icon) == PLAIN_IMAGE_ICON


def _theme_node(node, P, st):
	"""A node's own icon field: a plain ImageIcon gets a twin, any other kind is recoloured in place; an icon a node
	class answers from elsewhere is recoloured in place unless it is a plain ImageIcon (it may be a shared one)."""
	f = _field(_cls()['NavNode'], 'icon')
	icon = node.getIcon()
	field = f is not None and f.get(node) or None
	if icon is not None and not isinstance(icon, UIResource) and not st.get(K_TWIN).containsKey(icon):
		if not _plain(icon):
			_theme_icon(icon, P, st)
		elif _same(icon, field):
			twin = _make_twin(icon, P, st)
			if twin is not None:
				st.get(K_NODE).put(node, [icon, twin])
				f.set(node, twin)
	expanded = node.getExpandedIcon()
	if expanded is not None and not _same(expanded, icon) and not _plain(expanded):
		_theme_icon(expanded, P, st)


def _revert_node(node, st):
	rec = st.get(K_NODE).remove(node)
	f = _field(_cls()['NavNode'], 'icon')
	if rec is not None and f is not None:
		icon, twin = rec
		if _same(f.get(node), twin):
			f.set(node, icon)
	for icon in (node.getIcon(), node.getExpandedIcon()):
		if icon is not None:
			_revert_icon(icon, st)


class _TreeHook(TreeModelListener, TreeExpansionListener):
	"""Re-themes a nav tree's icons after nodes load or a branch opens: one coalesced EDT pass per burst."""

	def __init__(self, tree):
		self.tree = WeakReference(tree)  # the hook is a value in K_TREES, keyed weakly by this tree
		self.pending = False

	def kick(self, event=None):
		if not self.pending:
			self.pending = True
			SwingUtilities.invokeLater(self.run)

	def run(self):
		self.pending = False
		tree = self.tree.get()
		key = _state().get(K_THEME)
		if tree is not None and key is not None:
			_kit().Guard('tree icons', _theme_tree, tree, _palette().Build(key))

	def treeNodesChanged(self, event):
		self.kick()

	def treeNodesInserted(self, event):
		self.kick()

	def treeNodesRemoved(self, event):
		pass

	def treeStructureChanged(self, event):
		self.kick()

	def treeExpanded(self, event):
		self.kick()

	def treeCollapsed(self, event):
		pass


def _theme_tree(tree, P):
	st = _state()
	_ensure(st)
	guard = _kit().Guard
	for node in _nav_nodes(tree):
		guard('node icon', _theme_node, node, P, st)
	tree.repaint()


def _hook_tree(tree, st):
	trees = st.get(K_TREES)
	model = tree.getModel()
	if model is None or trees.containsKey(tree) or not _nav_nodes(tree):
		return
	hook = _TreeHook(tree)
	model.addTreeModelListener(hook)
	tree.addTreeExpansionListener(hook)
	trees.put(tree, [WeakReference(model), hook])


def _unhook_tree(tree, st):
	entry = st.get(K_TREES).remove(tree)
	if entry is not None:
		ref, hook = entry
		model = ref.get()
		if model is not None:
			_kit().Guard('unhook model', model.removeTreeModelListener, hook)
		_kit().Guard('unhook expansion', tree.removeTreeExpansionListener, hook)


# ---------------------------------------------------------------- one component

def _theme_holder(c, P, st):
	if isinstance(c, JTree):
		_theme_tree(c, P)
		_hook_tree(c, st)
		return
	slots = [s for s in _slots(c) if s[1]() is not None]
	parent = c.getParent()
	if (slots or isinstance(parent, JTabbedPane)) and _in_renderer(c):
		return
	if slots and _theme_slots(c, P, st, slots=slots):
		_refresh_disabled(c)
	if isinstance(parent, JTabbedPane) and parent.indexOfComponent(c) >= 0:
		if _theme_slots(parent, P, st, c):
			_refresh_disabled(parent)


def _revert_holder(c, st):
	if isinstance(c, JTree):
		for node in _nav_nodes(c):
			_kit().Guard('revert node', _revert_node, node, st)
		_unhook_tree(c, st)
		c.repaint()
		return
	if _slots(c) and _revert_slots(c, st):
		_refresh_disabled(c)


# ---------------------------------------------------------------- the passes

def _ensure(st):
	for k in REGISTRIES:
		if st.get(k) is None:
			st.put(k, WeakHashMap())


def _snapshot(m):
	return [(k, m.get(k)) for k in ArrayList(m.keySet()) if k is not None]


def _retheme(P, st):
	"""A theme switch without a revert: every twin and in-place icon again, from its original."""
	guard = _kit().Guard
	for twin, icon in _snapshot(st.get(K_TWIN)):
		guard('retheme twin', _retwin, twin, icon, P, st)
	for icon, _ in _snapshot(st.get(K_IMG)):
		guard('retheme image', _theme_image_icon, icon, P, st)
	for icon, _ in _snapshot(st.get(K_VEC)):
		guard('retheme vector', _theme_vector, icon, P, st)
	for painter, paint in _snapshot(st.get(K_SVG)):
		role = ROLE.get(_family(paint.getRGB() & 0xFFFFFF))
		if role is not None:
			guard('retheme svg', painter.setPaint, _with_alpha(P[role], paint.getAlpha()))


def _repaint_windows():
	for w in Window.getWindows():
		if w is not None and w.isDisplayable():
			w.repaint()


def _apply(P):
	st = _state()
	_ensure(st)
	current = st.get(K_THEME)
	st.put(K_THEME, P['key'])
	if current is not None and current != P['key']:
		_retheme(P, st)
		_repaint_windows()


def _apply_tree(root, P):
	st = _state()
	_ensure(st)
	if st.get(K_THEME) != P['key']:
		_apply(P)
	guard = _kit().Guard
	for c in _kit().Walk(root):
		guard('icons', _theme_holder, c, P, st)
	root.repaint()


def _revert():
	st = _state()
	if st.get(K_HOLD) is None and st.get(K_THEME) is None:
		return
	_ensure(st)
	guard = _kit().Guard
	for c, _ in _snapshot(st.get(K_HOLD)):
		guard('restore holder', _revert_slots, c, st)
	for node, _ in _snapshot(st.get(K_NODE)):
		guard('restore node', _revert_node, node, st)
	for icon, img in _snapshot(st.get(K_IMG)):
		guard('restore image', icon.setImage, img)
	for icon, color in _snapshot(st.get(K_VEC)):
		guard('restore vector', icon.setColor, color)
	for painter, paint in _snapshot(st.get(K_SVG)):
		guard('restore svg', painter.setPaint, paint)
	for tree, _ in _snapshot(st.get(K_TREES)):
		guard('unhook', _unhook_tree, tree, st)
	for k in REGISTRIES:
		st.remove(k)
	st.remove(K_THEME)
	_repaint_windows()


def _revert_tree(root):
	st = _state()
	if st.get(K_HOLD) is None:
		return
	guard = _kit().Guard
	for c in _kit().Walk(root):
		guard('icons', _revert_holder, c, st)
	root.repaint()


# ---------------------------------------------------------------- public API

def Apply(pal):
	"""Record the active palette; after a theme switch, recolour every icon already themed for it."""
	if pal is not None:
		_entry('Apply', _apply, pal)


def Revert():
	"""Give every component its original icons and every in-place icon its original Image, Color and Paint objects."""
	_entry('Revert', _revert)


def ApplyTree(root, pal):
	"""Theme every icon a component under root shows (design canvases skipped); Apply(pal) first if needed."""
	if root is not None and pal is not None:
		_entry('ApplyTree', _apply_tree, root, pal)


def RevertTree(root):
	"""Restore the icons the components under root show and unhook its nav trees."""
	if root is not None:
		_entry('RevertTree', _revert_tree, root)


def IsApplied():
	return _state().get(K_THEME) is not None
