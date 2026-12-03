# Canvas layer: the Designer's design surfaces, which a theme reaches only through what they paint.
#
# Perspective workspace. The view canvas is a JxBrowser page, so Swing colours never reach it: one
# <style id="designerThemes-canvas"> goes into each Designer browser's main frame and is put back after every page load. Only
# the workspace backdrop and the rulers change; the view root (.designer-workspace) and everything inside the view keep
# their true colours. Browser.mainFrame() is a blocking round trip to the Chromium process, so it never runs on the EDT:
# the first injection and the removal run on one background thread, in the order they were asked for, and a page load
# re-injects into the frame its load event names (Frame.executeJavaScript with a callback does not block).
# Roles: backdrop = input (the deepest surface, so the view root stands out most); ruler = surface with border edges and
# border_strong nested-container edges; ruler numbers = fg_muted, or fg where fg_muted sits within 80 luma of the ruler;
# the guide tooltip and column-span label = raised / fg (tooltip_bg is too light for solarized-atom's fg). The tick
# marks are an inline SVG stroke (#486797) that no stylesheet rule sets, so they stay native.
#
# SFC chart editor and alarm notification pipeline editor. Both draw on a DesignPanel whose designable is an
# SfcDesignableContainer or a BlockDesignableContainer, and their painters use fixed colours that no property reaches:
# steps, transitions, links and notes in Color.BLACK/WHITE/GRAY, the chart's white ground and its grid, the area
# outside the canvas (IgnitionLookAndFeel$Colors.WorkspaceBackground through an overridden getBackground), the rulers'
# black numbers, resize handles, error marks and guides. So the panel's view (DesignPanel$LayerParent: canvas, outside
# area and interaction layer), its two rulers and its corner each get a zero-inset border that paints the component
# again into an image, maps that image through a colour matrix and draws it in place; the component's children are then
# left unpainted, the image already holds them. The image is first lightened by a tone curve (mid-tones only), then
# mapped by a matrix that mirrors luminance and keeps hue (an inversion followed by a 180 degree hue rotation): white
# becomes the palette's ground, black a light ink, and a running step, an error mark, a selected block or a pipeline
# block keep their hue, only their lightness flips; the curve keeps dark text on a mid-tone fill (START) readable once
# it is light text on a dark fill. Rulers and the corner are painted
# over white without their own background first, so whatever colour another layer or the canvas's focus listener gave
# them, they map the same way. Swing labels inside the content (pipeline block titles and pins, SFC popups) are held at
# plain black while themed, also the ones added later, so a label built under a theme does not map back to dark.
# Vision windows and every other DesignPanel are left alone. Light palettes leave all of it native.

import jarray

from java.awt import Color, Rectangle
from java.awt.event import ContainerListener
from java.awt.geom import AffineTransform
from java.awt.image import BufferedImage, ByteLookupTable, LookupOp
from java.lang import Class, Float, InterruptedException, Runnable, Thread, Throwable
from java.lang.ref import WeakReference
from java.lang.reflect import Array
from java.util import WeakHashMap
from java.util.concurrent import LinkedBlockingQueue, ThreadFactory, ThreadPoolExecutor, TimeUnit
from java.util.function import Consumer
from javax.swing import JComponent, JPanel, JScrollPane
from javax.swing.border import AbstractBorder
from javax.swing.plaf import UIResource

try:
	from org.apache.batik.ext.awt.image import GraphicsUtil
	from org.apache.batik.ext.awt.image.rendered import ColorMatrixRed
except ImportError:
	GraphicsUtil = ColorMatrixRed = None

LAYER = 'cnv'

# ---- Perspective workspace -------------------------------------------------------------------------------------------
# BrowserView is final, so the exact class name is enough; BrowserPanel is the design canvas around it.
BROWSER_VIEW_CLASSES = frozenset(['com.teamdev.jxbrowser.view.swing.BrowserView'])
BROWSER_PANEL = 'com.inductiveautomation.perspective.designer.workspace.design.BrowserPanel'
# A frame's DOM is ready (DOMContentLoaded): the earliest point a reloaded page can take the style again.
LOAD_EVENT_CLASS = 'com.teamdev.jxbrowser.navigation.event.FrameDocumentLoadFinished'
STATE_KEY = 'cnv.browsers'
WORKER_KEY = 'cnv.worker'
STYLE_ID = 'designerThemes-canvas'

# Every selector is one of app-2.1.28.jar mounted/css/PerspectiveDesigner*.css; only colours change, !important so a
# stylesheet the page adds later cannot win.
CSS_TEMPLATE = (
	'.view-editor .view-editor-backdrop{background-color:%(backdrop)s !important}'
	'.ruler{background-color:%(ruler)s !important;border-color:%(ruler_border)s !important}'
	'.ruler.ruler-x.ruler-nested>.ruler-wrapper{border-left-color:%(ruler_nested)s !important}'
	'.ruler.ruler-y.ruler-nested>.ruler-wrapper{border-top-color:%(ruler_nested)s !important}'
	'.ruler .mark-segment .pixel-count-label{color:%(ruler_text)s !important}'
	'.ruler .guide-wrapper .guide-tooltip{background-color:%(label_bg)s !important;color:%(label_fg)s !important}'
	'.ruler .selection-wrapper .column-span-wrapper .column-span-label'
	'{background-color:%(label_bg)s !important;color:%(label_fg)s !important}'
)

# One statement block, single quotes only, no line breaks; does nothing on a page that is not the Perspective designer
# (designer.html sets window._perspective_designer before DOMContentLoaded).
INJECT_JS = (
	"(function(){if(!window._perspective_designer){return;}"
	"var d=document,c='%(css)s',s=d.getElementById('%(id)s');"
	"if(!s){var p=d.head||d.documentElement;if(!p){return;}"
	"s=d.createElement('style');s.id='%(id)s';p.appendChild(s);}"
	"if(s.textContent!==c){s.textContent=c;}})();"
)
REMOVE_JS = (
	"(function(){var s=document.getElementById('%(id)s');"
	"if(s&&s.parentNode){s.parentNode.removeChild(s);}})();"
)

# ---- SFC and pipeline editors ----------------------------------------------------------------------------------------
DESIGN_PANEL = 'com.inductiveautomation.ignition.designer.designable.DesignPanel'
LAYER_PARENT = DESIGN_PANEL + '$LayerParent'
BASE_LAYER = DESIGN_PANEL + '$DesignableContainerLayer'
# The designables whose DesignPanel this layer themes; any other DesignPanel (Vision) is never touched.
DESIGNABLES = frozenset([
	'com.inductiveautomation.sfc.designer.workspace.SfcDesignableContainer',
	'com.inductiveautomation.ignition.designer.blockandconnector.BlockDesignableContainer',
])
# SfcDesignPanel's grid rulers and the plain DesignPanel's rulers (the pipeline editor's).
RULERS = frozenset([
	'com.inductiveautomation.sfc.designer.workspace.GridRuler',
	'com.inductiveautomation.ignition.designer.designable.Ruler',
])
PANELS_KEY = 'cnv.panels'
PINNED_KEY = 'designerThemes.cnv.pinned'  # client property: the props this layer pinned on a content component
LISTEN_KEY = 'cnv.adds'
# What a label inside the content is held at while themed: the native ink, which the matrix turns light.
NATIVE_INK = Color.BLACK
NATIVE_PAPER = Color.WHITE
# Hue rotation by 180 degrees (the luminance-preserving matrix of the CSS hue-rotate filter): 2L - I.
HUE_180 = ((-0.574, 1.430, 0.144), (0.426, 0.430, 0.144), (0.426, 1.430, -0.856))
LUMA_W = (0.2126, 0.7152, 0.0722)
# Each channel is lightened to 255 * (v / 255) ** (1 / TONE_GAMMA) before the mirror. A plain mirror puts a mid-tone
# fill (the orange START block, black text natively 7:1) at about 3:1 under the light ink; this keeps it near 4.5:1
# while the faint chart grid stays visible and black, white and pure colours are unchanged.
TONE_GAMMA = 1.5
# The content ground keeps the palette's hue but at most this far (per channel) from its own grey, so a strongly
# coloured theme (a red or deep blue input colour) does not tint the elements' state colours out of recognition.
GROUND_CHROMA = 40.0
# Content ink: a neutral light grey at the palette's text luma, kept between these so labels stay crisp on the ground.
INK_LUMA = (200.0, 235.0)


class _Ignore(Consumer):
	"""Result callback for the async executeJavaScript; the result is not needed."""
	def accept(self, value):
		pass


_IGNORE = _Ignore()
# Identifies this module instance: after a reload of these modules the fresh module replaces the old observers with its own.
_OWNER = object()
# Java class -> 'view' | 'browser_panel' | 'panel' | '' (memo only; a reload rebuilds it)
_kinds = {}


def _kit():
	return lib.Kit


def _guard(what, fn, *args):
	return _kit().Guard(what, fn, *args)


def _hex(c):
	return '#%02x%02x%02x' % (c.getRed(), c.getGreen(), c.getBlue())


def _js_str(text):
	"""text as the body of a single-quoted JS string."""
	return text.replace('\\', '\\\\').replace("'", "\\'")


def _kind(c):
	kit = _kit()
	jc = kit.JavaClass(c)
	k = _kinds.get(jc)
	if k is None:
		if kit.IsA(c, BROWSER_VIEW_CLASSES):
			k = 'view'
		elif kit.IsA(c, [BROWSER_PANEL]):
			k = 'browser_panel'
		elif kit.IsA(c, [DESIGN_PANEL]):
			k = 'panel'
		else:
			k = ''
		_kinds[jc] = k
	return k


def _surfaces(root):
	"""(browser views, design panels) under root. Design canvases are not entered, except a Perspective BrowserPanel
	for the BrowserView inside it; a DesignPanel is reported without walking into it."""
	kit = _kit()
	views, panels = [], []
	stack = [root]
	while stack:
		c = stack.pop()
		if c is None:
			continue
		k = _guard('canvas kind', _kind, c)
		if k == 'view':
			views.append(c)
			continue
		if k == 'panel':
			panels.append(c)
			continue
		if k != 'browser_panel' and _guard('canvas excluded?', kit.IsExcluded, c):
			continue
		stack.extend(kit.Children(c))
	return views, panels


# ---- Perspective workspace -------------------------------------------------------------------------------------------

def Css(pal):
	"""The style sheet injected for a palette: backdrop and ruler colours only."""
	luma = lib.Palette.Luma
	ruler = pal['surface']
	text = pal['fg_muted']
	if abs(luma(text) - luma(ruler)) < 80:
		text = pal['fg']
	return CSS_TEMPLATE % {
		'backdrop': _hex(pal['input']),
		'ruler': _hex(ruler),
		'ruler_border': _hex(pal['border']),
		'ruler_nested': _hex(pal['border_strong']),
		'ruler_text': _hex(text),
		'label_bg': _hex(pal['raised']),
		'label_fg': _hex(pal['fg']),
	}


def _inject_js(css):
	return INJECT_JS % {'css': _js_str(css), 'id': STYLE_ID}


def _registry():
	"""WeakHashMap Browser -> {'css', 'sub', 'owner'} in Kit.State(), so every module instance finds the same one.
	Touched on the EDT only."""
	state = _kit().State()
	reg = state.get(STATE_KEY)
	if reg is None:
		state.putIfAbsent(STATE_KEY, WeakHashMap())
		reg = state.get(STATE_KEY)
	return reg


def _closed(browser):
	try:
		return bool(browser.isClosed())
	except InterruptedException:
		raise
	except (Exception, Throwable):
		return True


class _Daemon(ThreadFactory):
	def newThread(self, runnable):
		t = Thread(runnable, 'designerThemes-canvas')
		t.setDaemon(True)
		return t


def _worker():
	"""The one background thread (shared by every module instance through Kit.State) that runs the blocking JxBrowser
	calls in order; it ends after 30 s idle and starts again on the next task."""
	state = _kit().State()
	ex = state.get(WORKER_KEY)
	if ex is None:
		ex = ThreadPoolExecutor(0, 1, 30, TimeUnit.SECONDS, LinkedBlockingQueue(), _Daemon())
		prev = state.putIfAbsent(WORKER_KEY, ex)
		if prev is not None:
			ex.shutdown()
			ex = prev
	return ex


class _Script(Runnable):
	"""On the worker: browser.mainFrame() (a round trip to Chromium) and an async executeJavaScript there. A closed
	browser or an absent frame is skipped; nothing escapes."""

	def __init__(self, browser, js):
		self.browser = browser
		self.js = js

	def run(self):
		try:
			if _closed(self.browser):
				return
			frame = self.browser.mainFrame()
			if frame is not None and frame.isPresent():
				frame.get().executeJavaScript(self.js, _IGNORE)
		except InterruptedException:
			raise
		except (Exception, Throwable), e:
			_kit().LOG.debug('canvas script failed: %s' % e)


def _run(browser, js):
	"""Queue js for browser's main frame on the worker; the EDT never waits for Chromium."""
	_worker().execute(_Script(browser, js))


def _event_class(browser):
	"""The load-event Class from the loader that loaded JxBrowser; the script loader may not see it."""
	loaders = []
	try:
		loaders.append(_kit().JavaClass(browser).getClassLoader())
	except InterruptedException:
		raise
	except (Exception, Throwable):
		pass
	loaders.append(Thread.currentThread().getContextClassLoader())
	for loader in loaders:
		if loader is not None:
			try:
				return Class.forName(LOAD_EVENT_CLASS, False, loader)
			except InterruptedException:
				raise
			except (Exception, Throwable):
				pass
	return Class.forName(LOAD_EVENT_CLASS)


def _reinject(ref, frame):
	"""On the EDT after a page load: the loaded main frame takes the style of its browser's entry, if it still has one."""
	browser = ref.get()
	if browser is None or frame is None or _closed(browser) or not frame.isMain():
		return
	entry = _registry().get(browser)
	if entry is not None:
		frame.executeJavaScript(_inject_js(entry['css']), _IGNORE)


def _observer(ref):
	"""Page-load observer (a JxBrowser thread): takes the frame from the event and re-injects on the EDT. Holds the
	browser weakly; never raises."""
	def on(event):
		try:
			frame = event.frame()
			_on_edt('canvas reinject', _reinject, ref, frame)
		except InterruptedException:
			raise
		except (Exception, Throwable):
			pass
	return on


def _subscribe(browser):
	return browser.navigation().on(_event_class(browser), _observer(WeakReference(browser)))


def _unsubscribe(entry):
	sub = entry.get('sub')
	entry['sub'] = None
	if sub is not None:
		_guard('canvas unsubscribe', sub.unsubscribe)


def _attach(reg, browser, css):
	"""Remember css for browser and keep exactly one live load subscription, owned by this module instance."""
	entry = reg.get(browser)
	if entry is not None and entry.get('owner') is _OWNER and entry.get('sub') is not None:
		entry['css'] = css
		return
	if entry is not None:
		_unsubscribe(entry)
	reg.put(browser, {'css': css, 'sub': _guard('canvas subscribe', _subscribe, browser), 'owner': _OWNER})


def _detach(reg, browser):
	entry = reg.remove(browser)
	if entry is not None:
		_unsubscribe(entry)
	_guard('canvas remove', _run, browser, REMOVE_JS % {'id': STYLE_ID})


def _prune(reg):
	"""Forget browsers that have closed (their view tab was closed)."""
	for b in list(reg.keySet()):
		if _closed(b):
			entry = reg.remove(b)
			if entry is not None:
				_unsubscribe(entry)


def _browsers(views):
	"""The Browser of each BrowserView, once each."""
	out = []
	for v in views:
		b = _guard('canvas getBrowser', v.getBrowser)
		if b is not None and b not in out:
			out.append(b)
	return out


def _apply_browsers(views, pal):
	css = Css(pal)
	js = _inject_js(css)
	reg = _registry()
	_prune(reg)
	for b in _browsers(views):
		if not _closed(b):
			_attach(reg, b, css)
			_guard('canvas inject', _run, b, js)


def _revert_browsers(views):
	reg = _registry()
	_prune(reg)
	for b in _browsers(views):
		_detach(reg, b)


# ---- SFC and pipeline editors ----------------------------------------------------------------------------------------

def _coefficients(ground, ink):
	"""(rows, offsets) of the mirror: z[i] = offsets[i] + sum(rows[i][j] * x[j]). The luminance mirror runs between the
	grey of the ground and the grey of the ink; the ground's and the ink's own tints are then added in proportion to
	how light (ground) or dark (ink) the source colour is, so white lands exactly on ground, black on ink, and a
	saturated colour keeps its hue on a tinted ground."""
	luma = lib.Palette.Luma
	g = (ground.getRed(), ground.getGreen(), ground.getBlue())
	k = (ink.getRed(), ink.getGreen(), ink.getBlue())
	g0, k0 = luma(ground), luma(ink)
	rows = []
	for i in range(3):
		tint = (g[i] - g0) - (k[i] - k0)
		rows.append([(-(k0 - g0) * HUE_180[i][j] + tint * LUMA_W[j]) / 255.0 for j in range(3)])
	return rows, k


def _matrix(ground, ink):
	"""4x5 colour matrix (raw 0-255 offsets, Batik's ColorMatrixRed) of the mirror; alpha is kept. Results are clamped
	to 0-255."""
	rows, k = _coefficients(ground, ink)
	m = Array.newInstance(Float.TYPE, 4, 5)
	for i in range(3):
		for j in range(3):
			m[i][j] = rows[i][j]
		m[i][4] = float(k[i])
	m[3][3] = 1.0
	return m


def _tone(v):
	return int(round(255.0 * (v / 255.0) ** (1.0 / TONE_GAMMA)))


def _tone_op():
	"""LookupOp applying _tone to the colour channels of an image (one table: alpha passes through)."""
	table = [_tone(v) for v in range(256)]
	return LookupOp(ByteLookupTable(0, jarray.array([v - 256 if v > 127 else v for v in table], 'b')), None)


_TONE = _tone_op()


def _ink(pal):
	luma = lib.Palette.Luma(pal['fg'])
	v = int(round(min(INK_LUMA[1], max(INK_LUMA[0], luma))))
	return Color(v, v, v)


def _muted(c):
	"""c moved toward its own grey until no channel is more than GROUND_CHROMA from it."""
	grey = lib.Palette.Luma(c)
	rgb = (c.getRed(), c.getGreen(), c.getBlue())
	spread = max([abs(v - grey) for v in rgb])
	if spread <= GROUND_CHROMA:
		return c
	t = GROUND_CHROMA / spread
	return Color(*[int(round(grey + (v - grey) * t)) for v in rgb])


def Grounds(pal):
	"""{'content': (ground, ink), 'ruler': (ground, ink)} for a dark palette: content ground = input (the canvas is the
	deepest surface) with its tint held to GROUND_CHROMA, ink a neutral light grey; rulers and the corner as the
	Perspective rulers (surface, fg_muted or fg when that sits within 80 luma of the ruler)."""
	luma = lib.Palette.Luma
	ruler = pal['surface']
	text = pal['fg_muted']
	if abs(luma(text) - luma(ruler)) < 80:
		text = pal['fg']
	return {'content': (_muted(pal['input']), _ink(pal)), 'ruler': (ruler, text)}


def MapColor(c, ground, ink):
	"""What the filter for (ground, ink) makes of Color c: the tone curve, then the mirror, in plain Python for a
	caller that needs the resulting colour."""
	x = [_tone(v) for v in (c.getRed(), c.getGreen(), c.getBlue())]
	rows, k = _coefficients(ground, ink)
	out = [int(round(max(0.0, min(255.0, k[i] + sum([rows[i][j] * x[j] for j in range(3)]))))) for i in range(3)]
	return Color(out[0], out[1], out[2], c.getAlpha())


class _Filter(AbstractBorder):
	"""Zero-inset border (it wraps the component's own border) that repaints its component through a colour matrix:
	after paintComponent it paints the component again, children included, into an image, maps it and draws it in
	place, then clips the Graphics empty so paintChildren adds nothing. native: repaint over white without the
	component's own background (rulers and the corner, whose background another layer or a focus listener may set)."""

	designerthemes_cnv = True

	def __init__(self, inner, matrix, native):
		AbstractBorder.__init__(self)
		self.inner = inner
		self.matrix = matrix
		self.native = native
		self.busy = False
		self.failed = False

	def getBorderInsets(self, c, insets=None):
		if self.inner is not None:
			i = self.inner.getBorderInsets(c)
			if insets is None:
				return i
			insets.set(i.top, i.left, i.bottom, i.right)
			return insets
		if insets is None:
			return AbstractBorder.getBorderInsets(self, c)
		insets.set(0, 0, 0, 0)
		return insets

	def isBorderOpaque(self):
		return self.inner is not None and self.inner.isBorderOpaque()

	def paintBorder(self, c, g, x, y, w, h):
		if self.inner is not None:
			self.inner.paintBorder(c, g, x, y, w, h)
		if self.busy or self.matrix is None or ColorMatrixRed is None:
			return
		self.busy = True
		try:
			_repaint(self, c, g, w, h)
		except InterruptedException:
			raise
		except (Exception, Throwable), e:
			if not self.failed:
				self.failed = True
				_kit().LOG.debug('canvas filter failed on %s: %s' % (_kit().ClassName(c), e))
		finally:
			self.busy = False


def _repaint(f, c, g, w, h):
	area = Rectangle(0, 0, w, h)
	clip = g.getClipBounds()
	if clip is not None:
		area = area.intersection(clip)
	if area.isEmpty():
		return
	at = g.getTransform()
	deviceBounds = at.createTransformedShape(area).getBounds()
	if deviceBounds.isEmpty():
		return
	img = BufferedImage(deviceBounds.width, deviceBounds.height, BufferedImage.TYPE_INT_ARGB)
	ig = img.createGraphics()
	try:
		ig.setRenderingHints(g.getRenderingHints())
		if f.native:
			ig.setColor(NATIVE_PAPER)
			ig.fillRect(0, 0, deviceBounds.width, deviceBounds.height)
		t = AffineTransform.getTranslateInstance(-deviceBounds.x, -deviceBounds.y)
		t.concatenate(at)
		ig.setTransform(t)
		ig.clip(area)
		lift = f.native and c.isOpaque()
		if lift:
			c.setOpaque(False)
		try:
			c.paint(ig)
		finally:
			if lift:
				c.setOpaque(True)
	finally:
		ig.dispose()
	ColorMatrixRed(GraphicsUtil.wrap(_TONE.filter(img, None)), f.matrix).copyData(img.getRaster())
	g2 = g.create()
	try:
		g2.setTransform(AffineTransform())
		g2.drawImage(img, deviceBounds.x, deviceBounds.y, None)
	finally:
		g2.dispose()
	g.clipRect(0, 0, 0, 0)


def _ours(panel):
	"""True for a DesignPanel showing an SFC chart or an alarm pipeline."""
	d = _guard('canvas designable', panel.getDesignableComponent)
	return d is not None and _kit().IsA(d, DESIGNABLES)


def _parts(panel):
	"""(view, [rulers and corner]) of a DesignPanel: the LayerParent it scrolls and what sits in its headers."""
	kit = _kit()
	view = panel.getViewport().getView()
	if view is None or not kit.IsA(view, [LAYER_PARENT]):
		view = None
	edges = []
	for header in (panel.getColumnHeader(), panel.getRowHeader()):
		v = header is not None and header.getView() or None
		if v is not None and kit.IsA(v, RULERS):
			edges.append(v)
	corner = panel.getCorner(JScrollPane.UPPER_LEFT_CORNER)
	if isinstance(corner, JComponent):
		edges.append(corner)
	return view, edges


def _hook(c, matrix, native):
	"""Give c the filter (or a new matrix when it has one already) and repaint it."""
	b = c.getBorder()
	if getattr(b, 'designerthemes_cnv', False):
		b.matrix = matrix
	else:
		_kit().Set(c, 'Border', _Filter(b, matrix, native))
	c.repaint()


def _unhook(c):
	if getattr(c.getBorder(), 'designerthemes_cnv', False) or _kit().Remembered(c, 'Border')[0]:
		_kit().Reset(c, 'Border')
		c.repaint()


class _Adds(ContainerListener):
	"""A component added inside themed content (a new block, a rebuilt block body, an SFC popup) is pinned at once."""

	def componentAdded(self, event):
		try:
			if _kit().Marked(event.getContainer(), LAYER) is not None:
				_pin_tree(event.getChild(), _kit().Marked(event.getContainer(), LAYER))
		except InterruptedException:
			raise
		except (Exception, Throwable), e:
			_kit().LOG.debug('canvas pin failed: %s' % e)

	def componentRemoved(self, event):
		pass


_ADDS = _Adds()


def _content(view):
	"""Every component in a LayerParent's base layer (the designable and its children), base layer first."""
	kit = _kit()
	out = []
	for layer in kit.Children(view):
		if kit.IsA(layer, [BASE_LAYER]):
			out.extend(kit.Walk(layer, skip_excluded=False))
	return out


def _pin(c, key):
	"""Hold c's look-and-feel colours at the native ones (plain colours are the content's own and stay)."""
	kit = _kit()
	if not isinstance(c, JComponent):
		return
	pinned = c.getClientProperty(PINNED_KEY)
	if c.isForegroundSet() and isinstance(c.getForeground(), UIResource):
		kit.Set(c, 'Foreground', NATIVE_INK)
		pinned = (pinned or ()) + ('Foreground',)
	if c.isOpaque() and c.isBackgroundSet() and isinstance(c.getBackground(), UIResource):
		kit.Set(c, 'Background', NATIVE_PAPER)
		pinned = (pinned or ()) + ('Background',)
	if pinned:
		c.putClientProperty(PINNED_KEY, tuple(sorted(set(pinned))))
	if isinstance(c, JPanel) or c.getComponentCount() > 0:
		# panels are where the Designer adds content later (a block, a rebuilt block body, the chart's elements)
		kit.Listen(c, LISTEN_KEY, _ADDS, 'addContainerListener', 'removeContainerListener')
		kit.Mark(c, LAYER, key)


def _pin_tree(root, key):
	for c in _kit().Walk(root, skip_excluded=False):
		_guard('canvas pin', _pin, c, key)


def _unpin(c):
	kit = _kit()
	if not isinstance(c, JComponent):
		return
	pinned = c.getClientProperty(PINNED_KEY)
	if pinned:
		for prop in pinned:
			kit.Reset(c, prop)
		c.putClientProperty(PINNED_KEY, None)
	kit.Unlisten(c, LISTEN_KEY)
	if kit.Marked(c, LAYER) is not None:
		kit.Mark(c, LAYER, None)


def _panels():
	"""WeakHashMap DesignPanel -> True of every panel any module instance themed (Kit.State, EDT only)."""
	state = _kit().State()
	reg = state.get(PANELS_KEY)
	if reg is None:
		state.putIfAbsent(PANELS_KEY, WeakHashMap())
		reg = state.get(PANELS_KEY)
	return reg


def _apply_panel(panel, pal):
	view, edges = _parts(panel)
	grounds = Grounds(pal)
	if view is not None:
		for c in _content(view):
			_guard('canvas pin', _pin, c, pal['key'])
		_hook(view, _matrix(*grounds['content']), False)
	ruler = _matrix(*grounds['ruler'])
	for c in edges:
		_guard('canvas ruler', _hook, c, ruler, True)
	_panels().put(panel, True)


def _revert_panel(panel):
	view, edges = _parts(panel)
	for c in edges:
		_guard('canvas ruler revert', _unhook, c)
	if view is not None:
		_unhook(view)
		for c in _content(view):
			_guard('canvas unpin', _unpin, c)
	_panels().remove(panel)


def _enclosing_panel(c):
	"""The SFC or pipeline DesignPanel that c sits in, if any (a subtree the Designer added to an open chart)."""
	p = c
	while p is not None:
		if _guard('canvas kind', _kind, p) == 'panel' and _ours(p):
			return p
		p = p.getParent()
	return None


def _apply_tree(root, pal):
	if not pal or not pal.get('is_dark'):
		_revert_tree(root)
		return
	views, panels = _surfaces(root)
	_apply_browsers(views, pal)
	inside = _enclosing_panel(root.getParent()) if root.getParent() is not None else None
	for p in panels + (inside is not None and [inside] or []):
		if _ours(p):
			_guard('canvas panel', _apply_panel, p, pal)


def _revert_tree(root):
	views, panels = _surfaces(root)
	_revert_browsers(views)
	for p in panels:
		if _panels().containsKey(p) or _ours(p):
			_guard('canvas panel revert', _revert_panel, p)


def _revert_all():
	reg = _registry()
	for b in list(reg.keySet()):
		_detach(reg, b)
	for p in list(_panels().keySet()):
		_guard('canvas panel revert', _revert_panel, p)


def _on_edt(what, fn, *args):
	"""fn(*args) on the EDT (now, or queued from the Script Console's thread); nothing escapes to the caller."""
	kit = _kit()
	kit.Guard(what, kit.OnEdt, lambda: kit.Guard(what, fn, *args))


def ApplyTree(root, pal):
	"""Darken every Perspective workspace backdrop and ruler and every SFC chart and alarm pipeline editor under root,
	and keep them dark across page loads and content changes. A light palette (or None) leaves them native."""
	_on_edt('canvas apply', _apply_tree, root, pal)


def RevertTree(root):
	"""Put every design surface under root back to native: styles, load subscriptions, filters and pins."""
	_on_edt('canvas revert', _revert_tree, root)


def Revert():
	"""Revert every browser and design panel any module instance themed, wherever it is now."""
	_on_edt('canvas revert all', _revert_all)
