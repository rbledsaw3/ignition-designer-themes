# Components layer of the Designer theme: what a component paints itself that the Laf layer cannot reach. Synth only
# re-resolves UIResource colours, so a colour or border that a constructor or later code set as a plain value shows
# through every updateUI: IgnitionLookAndFeel$Colors fills (PaletteFrame, FilterablePalette, BottomButtonPanel, the
# JSON property editor's Color.WHITE rows), black label and key text, and line borders built from Color.WHITE,
# Colors.Border or a UIManager colour copied at construction (NavTreePanel's tree, PropertyEditorFrame,
# StandardBannerPanel, TreeTablePanel, SimpleTreeTable). Fills a paintComponent draws from static colours with no setter
# (NodeEditor's gutter, PaddingEditor's box) are repainted by a zero-inset decorator border, which paints after
# paintComponent and before the children. JIDE's LabeledTextField copies its text field's colours before that field is
# refreshed, so it is resynced after every Laf refresh. Components whose own code sets a colour again on every hover,
# selection, enable, message or fade frame (the named query editor's tabs, the binding type list, LinkButtons, the
# welcome pages' create tiles, the status bar message and user badge) carry a listener that themes the new value.
#
# ApplyTree(root, pal) themes a subtree after Laf (again with another palette to switch); RevertTree(root) restores it.
# Every change is a Kit.Set (first capture wins) and the props this layer set are listed on the component, so a theme
# switch or a reload of these modules still reverts exactly. Values set here are plain Colors, which Laf's updateUI keeps.
# Never touched: design canvases (Kit.IsExcluded, also above root), colour-value displays and style previews, the
# Editors layer's text surfaces, cell renderers and editors with their hosts' colours (the Renderers layer), and
# component classes a project script defined in Jython.

from java.awt import BasicStroke, Color, Insets, RenderingHints
from java.beans import PropertyChangeListener
from java.lang import Class, InterruptedException, Runnable, Throwable
from java.util import HashMap
from javax.swing import JComponent, SwingUtilities
from javax.swing.border import AbstractBorder, CompoundBorder, LineBorder, MatteBorder, TitledBorder
from javax.swing.plaf import UIResource

LAYER = 'comp'
PROPS_KEY = 'designerThemes.comp.props'  # HashMap on a component: prop -> the value this layer last set
THEME_KEY = 'designerThemes.comp.theme'  # the palette key a component was last themed with
TITLED_KEY = 'designerThemes.comp.titled'  # the in-place themed TitledBorder subclass on a component
BUSY_KEY = 'designerThemes.comp.busy'  # set while this layer changes a held component (its listener ignores those events)
HOLD_KEY = 'comp.hold'  # Kit.Listen key of the hold listener

# Subtrees this layer never enters: the Editors layer's text surfaces, cell renderers (Renderers layer), and
# components that display a value rather than chrome (a colour swatch, a style preview).
SKIP = frozenset([
	'org.fife.ui.rtextarea.RTextScrollPane',
	'org.fife.ui.rtextarea.RTextArea',
	'org.fife.ui.rtextarea.Gutter',
	'org.fife.ui.rsyntaxtextarea.ErrorStrip',
	'org.fife.ui.autocomplete.AutoCompletePopupWindow',
	'org.fife.ui.autocomplete.AutoCompleteDescWindow',
	'com.jidesoft.editor.CodeEditor',
	'com.inductiveautomation.ignition.designer.gui.tools.PythonTextArea',
	'com.inductiveautomation.ignition.designer.gui.tools.ConsolePanel',
	'com.inductiveautomation.ignition.client.util.gui.OutputConsole',
	'javax.swing.CellRendererPane',
	'javax.swing.JColorChooser',
	'com.inductiveautomation.perspective.designer.styles.editors.ColorPickerTextField',
	'com.inductiveautomation.perspective.designer.styles.preview.StylePreviewBlock',
])
# Renderer hosts: their own border is chrome (NavTreePanel's tree, TreeTablePanel's table and header); their colours
# and their children (renderer pane, cell editor) belong to the Renderers layer.
HOSTS = frozenset(['javax.swing.JTable', 'javax.swing.JTree', 'javax.swing.JList', 'javax.swing.table.JTableHeader'])
BORDERLESS = frozenset(['com.inductiveautomation.ignition.client.jsonedit.BorderlessField'])
# JIDE LabeledTextField (QuickFilterField: every filter box) copies its text field's colours in setEnabled, which its
# updateUI calls before the text field's own updateUI runs, so after any refresh it shows the previous theme's colours.
LABELED = frozenset(['com.jidesoft.swing.LabeledTextField'])
# Vision's rulers paint their ticks in Color.black (no setter): on a dark theme a mid-tone ruler keeps them readable.
RULERS = frozenset(['com.inductiveautomation.ignition.designer.designable.Ruler'])
NODE_EDITOR = 'com.inductiveautomation.ignition.client.jsonedit.NodeEditor'
# Components whose own code sets a colour or border again on every state change: FancyQueryTabs$Tab.updateStyle on
# hover and selection, ItemSelectionPanel$ItemLabel.setSelected, CreateResourceTile.refresh, LinkButton on enable and
# press, ConcurrentUsersButton.setFadeValue on every fade frame, NodeEditor$MainEditor.updateEditorState on hover
# (HOVER_BACKGROUND, then Color.WHITE). A listener themes the new value, which becomes the original RevertTree restores.
HOLD = frozenset([
	NODE_EDITOR + '$MainEditor',
	'com.inductiveautomation.ignition.designer.db.namedquery.workspace.NamedQueryResourceEditor$FancyQueryTabs$Tab',
	'com.inductiveautomation.ignition.client.util.gui.ItemSelectionPanel$ItemLabel',
	'com.inductiveautomation.ignition.designer.workspacewelcome.ResourceBuilderPanel$CreateResourceTile',
	'com.inductiveautomation.ignition.client.util.gui.LinkButton',
	'com.inductiveautomation.ignition.designer.concurrency.ui.ConcurrentUsersButton',
])
# Owners whose code recolours a child on every call, and the fields holding it: StatusBar.setMessage forces its message
# label to Color.black (setErrorMessage to Color.red); a binding preview label takes a colour per received value.
HOLD_FIELDS = {
	'com.inductiveautomation.ignition.designer.gui.StatusBar': ('label',),
	'com.inductiveautomation.perspective.designer.workspace.bindingeditor.BindingEditor$PreviewPanel$PreviewLabel':
		('preview',),
}
HOLD_PROPS = frozenset(['background', 'foreground', 'border'])
# RoundRectPanel (the welcome pages' cards and create tiles) strokes its outline in its foreground: a line, not text.
ROUND = frozenset(['com.inductiveautomation.ignition.designer.workspacewelcome.RoundRectPanel'])
# TitledBorder subclasses whose users cast the border back (CategorySectionBorder.setChanged), so a copy cannot replace
# them: only the title colour (EditorBorder.FIELD_BORDER_FONT_COLOR, Color.BLACK) is themed, on the instance itself.
TITLED_INPLACE = frozenset(['com.inductiveautomation.ignition.designer.sqltags.editor.borders.CategorySectionBorder'])
# Classes whose paintComponent fills from static colours with no setter (repainted by _Overlay).
OVERLAY_KINDS = {
	NODE_EDITOR + '$MainEditor': 'row',
	NODE_EDITOR + '$ChildEditors': 'children',
	NODE_EDITOR: 'node',
	'com.inductiveautomation.perspective.designer.styles.editors.MarginAndPaddingEditor$PaddingEditor': 'padding',
	# Database Query Browser's Auto Refresh / Edit / Apply / Discard: a white gradient, its lines, icon and text, all
	# painted by its own paintComponent
	'com.inductiveautomation.ignition.designer.querybrowser.ResultTable$EditButton': 'button',
}
OVERLAY = frozenset(OVERLAY_KINDS.values())
NODE_EDITORS = frozenset([NODE_EDITOR])
ROOT_BORDER = NODE_EDITOR + '$RootEditorBorder'
# The border classes MapBorder can recolour (exact classes: a subclass may paint differently).
BORDER_CLASSES = frozenset(['javax.swing.border.CompoundBorder', 'javax.swing.border.MatteBorder',
	'javax.swing.border.LineBorder', 'javax.swing.border.TitledBorder'])
# A Swing class a project script defined in Jython: its colours are the script's choice, so it is walked through but
# never repainted here (a script-defined canvas is one, and Kit.IsExcluded does not name it).
SCRIPT_PREFIX = 'org.python.proxies.'

# NodeEditor's gutter: GUTTER_BACKGROUND, GUTTER_BORDER and INDENT_LINE (public/private static finals, no setter), an
# 18 px fill with a 1 px edge, and one guide per depth level at 19 + i * INDENT_SIZE.width + INDENT_SIZE.width / 2 + 1.
GUTTER_BG = Color(0xFAFAFB)
GUTTER_EDGE = Color(0xD8D8D8)
ROW_BG = Color.WHITE
GUTTER_WIDTH = 18
# MarginAndPaddingEditor.BACKGROUND (private static) and the Colors.Primary outline PaddingEditor draws around it.
PADDING_BG = Color(0xA9D9F7)
PRIMARY = Color(0x47A9E6)

# Light chrome fills -> role, as the Laf layer maps the same synth.xml / IgnitionLookAndFeel$Colors values.
BG_ROLES = {'FFFFFF': 'input', 'FAFAFB': 'surface', 'F1F1F1': 'surface', 'EDF0F4': 'raised', 'E6EAEE': 'raised',
	'DADDE0': 'menu', 'D8D8D8': 'menu', 'C0C5CA': 'border'}
# Strong fills that are chrome, not meaning (Colors.Primary as an active fill); dark themes only, since a light theme
# keeps the white text these carry readable only on the native colour. Never selection_bg: some dark palettes make it
# bright (hotdog-stand's is luma 236).
STRONG_ROLES = {'47A9E6': 'accent_fill'}
# Other light neutrals by luma, highest first; anything darker than the last step is already dark and kept.
LADDER = ((253, 'input'), (246, 'surface'), (225, 'raised'), (205, 'menu'), (150, 'border'))

# Memo caches only (Java class -> kind, static fields read once, mapped colours per palette); a reload rebuilds them.
# Layer state lives on the components (PROPS_KEY, THEME_KEY, Kit's originals and marks).
_kinds = {}
_holds = {}
_owners = {}
_statics = {}
_maps = {}
_palettes = {}
_MISS = object()


def _kit():
	return lib.Kit


# ---- colour mapping ------------------------------------------------------------------------------

def _luma(c):
	return 0.2126 * c.getRed() + 0.7152 * c.getGreen() + 0.0722 * c.getBlue()


def _sat(c):
	mx = max(c.getRed(), c.getGreen(), c.getBlue())
	mn = min(c.getRed(), c.getGreen(), c.getBlue())
	if mx == 0:
		return 0.0
	return (mx - mn) / float(mx)


def _hex(c):
	return '%02X%02X%02X' % (c.getRed(), c.getGreen(), c.getBlue())


def _mix(a, b, t):
	"""Color a moved toward b by fraction t."""
	return Color(
		int(round(a.getRed() + (b.getRed() - a.getRed()) * t)),
		int(round(a.getGreen() + (b.getGreen() - a.getGreen()) * t)),
		int(round(a.getBlue() + (b.getBlue() - a.getBlue()) * t)))


def _alpha(new, orig):
	"""new as a plain Color carrying orig's alpha (a translucent overlay stays translucent)."""
	if orig.getAlpha() == 255:
		return Color(new.getRGB())
	return Color(new.getRed(), new.getGreen(), new.getBlue(), orig.getAlpha())


def MapBackground(c, pal):
	"""The theme colour for a native light chrome fill c, or None to keep c (dark fills, accents and badges carry
	meaning). A tinted pastel (hover, active, warning row) keeps a trace of its hue."""
	if c is None:
		return None
	key = _hex(c)
	role = BG_ROLES.get(key)
	if role is not None:
		return _alpha(pal[role], c)
	role = STRONG_ROLES.get(key)
	if role is not None:
		return pal['is_dark'] and _alpha(pal[role], c) or None
	L = _luma(c)
	s = _sat(c)
	if s >= 0.45 or L < LADDER[-1][0]:
		return None
	for floor, step in LADDER:
		if L >= floor:
			role = step
			break
	new = pal[role]
	if s >= 0.05:
		new = _mix(new, c, 0.15)
	return _alpha(new, c)


def MapForeground(c, pal):
	"""The theme colour for native text c: dark neutrals become fg, mid greys fg_muted; on a dark theme a dark accent
	is lifted toward white. None keeps c (light text sits on a coloured fill that is kept or made dark)."""
	if c is None:
		return None
	L = _luma(c)
	if _sat(c) < 0.25:
		if L < 140:
			return _alpha(pal['fg'], c)
		if L < 205:
			return _alpha(pal['fg_muted'], c)
		return None
	if pal['is_dark'] and L < 120:
		return _alpha(_mix(c, Color.WHITE, 0.45), c)
	return None


def MapLine(c, pal):
	"""The theme colour for a native neutral line c (a separator or frame); a near-white line is a fill-coloured spacer
	and follows MapBackground. Coloured lines (focus, error) are kept."""
	if c is None or _sat(c) >= 0.25:
		return None
	L = _luma(c)
	if L >= 236:
		return MapBackground(c, pal)
	if L >= 150:
		return _alpha(pal['border'], c)
	return _alpha(pal['border_strong'], c)


def MapBorder(b, pal):
	"""A themed copy of a plain Matte/Line/Titled/Compound border, or None when nothing in it changes. Copies only:
	one border instance may be shared by many components (LineBorder.createBlackLineBorder)."""
	if b is None or isinstance(b, UIResource):
		return None
	name = Class.getName(_kit().JavaClass(b))
	if name == 'javax.swing.border.CompoundBorder':
		outer = b.getOutsideBorder()
		inner = b.getInsideBorder()
		new_outer = MapBorder(outer, pal)
		new_inner = MapBorder(inner, pal)
		if new_outer is None and new_inner is None:
			return None
		return CompoundBorder(new_outer or outer, new_inner or inner)
	if name == 'javax.swing.border.MatteBorder':
		if b.getTileIcon() is not None:
			return None
		col = MapLine(b.getMatteColor(), pal)
		if col is None:
			return None
		return MatteBorder(b.getBorderInsets(), col)
	if name == 'javax.swing.border.LineBorder':
		col = MapLine(b.getLineColor(), pal)
		if col is None:
			return None
		return LineBorder(col, b.getThickness(), b.getRoundedCorners())
	if name == 'javax.swing.border.TitledBorder':
		inner = b.getBorder()
		new_inner = MapBorder(inner, pal)
		title = b.getTitleColor()
		new_title = None
		if title is not None and not isinstance(title, UIResource):
			new_title = MapForeground(title, pal)
		if new_inner is None and new_title is None:
			return None
		return TitledBorder(new_inner or inner, b.getTitle(), b.getTitleJustification(), b.getTitlePosition(),
			b.getTitleFont(), new_title or title)
	return None


def _mapped(fn, c, pal):
	"""fn(c, pal) memoised per palette and ARGB value (the colour maps are pure)."""
	if c is None:
		return None
	key = (fn.__name__, pal['key'], c.getRGB())
	hit = _maps.get(key, _MISS)
	if hit is _MISS:
		hit = _maps[key] = fn(c, pal)
	return hit


def _background(v, pal):
	return _mapped(MapBackground, v, pal)


def _foreground(v, pal):
	return _mapped(MapForeground, v, pal)


def _line(v, pal):
	return _mapped(MapLine, v, pal)


def _ruler(v, pal):
	if pal['is_dark']:
		return _alpha(pal['border_strong'], v)
	return _background(v, pal)


# ---- static fills repainted by a decorator border ------------------------------------------------

class _Overlay(AbstractBorder):
	"""Zero-inset decorator: paints the wrapped border, then repaints in theme colours a fill the component's own
	paintComponent just drew from static colours (no setter reaches them), before the children paint. mode 'gutter':
	NodeEditor's 18 px gutter, its 1 px edge and the indent guides; 'box': PaddingEditor's outlined round rect;
	'button': the query browser's EditButton, whose whole face (fill, lines, icon, text) is drawn again. Not a
	UIResource, so a later updateUI keeps it."""

	def __init__(self, inner, mode, fill, line, guide=None, guides=(), arc=0, faces=None):
		AbstractBorder.__init__(self)
		self.inner = inner
		self.mode = mode
		self.fill = fill
		self.line = line
		self.guide = guide
		self.guides = guides
		self.arc = arc
		self.faces = faces
		self.icons = {}

	def getBorderInsets(self, c, insets=None):
		if self.inner is not None:
			found = self.inner.getBorderInsets(c)
		else:
			found = Insets(0, 0, 0, 0)
		if insets is None:
			return found
		insets.set(found.top, found.left, found.bottom, found.right)
		return insets

	def isBorderOpaque(self):
		return self.inner is not None and self.inner.isBorderOpaque()

	def paintBorder(self, c, g, x, y, w, h):
		if self.inner is not None:
			self.inner.paintBorder(c, g, x, y, w, h)
		g2 = g.create()
		try:
			g2.translate(x, y)
			if self.mode == 'button':
				self._button(c, g2)
			elif self.mode == 'gutter':
				g2.setColor(self.fill)
				g2.fillRect(0, 0, GUTTER_WIDTH, h)
				g2.setColor(self.line)
				g2.fillRect(GUTTER_WIDTH, 0, 1, h)
				if self.guides:
					g2.setColor(self.guide)
					for gx in self.guides:
						g2.drawLine(gx, 0, gx, h)
			else:
				g2.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON)
				g2.setColor(self.fill)
				g2.fillRoundRect(0, 0, w - 1, h - 1, self.arc, self.arc)
				g2.setColor(self.line)
				g2.setStroke(BasicStroke(2.0))
				g2.drawRoundRect(0, 0, w - 1, h - 1, self.arc, self.arc)
		finally:
			g2.dispose()

	def _button(self, c, g2):
		"""The face from the button's own state flags, the accent around a hovered or focused one, then its icon
		(recoloured to the text colour) and text centred as its paintComponent centres them."""
		f = self.faces
		enabled = c.isEnabled()
		over = _field(c, 'isMouseOver')
		if not enabled:
			face = f['disabled']
		elif _field(c, 'isMouseDown'):
			face = f['pressed']
		elif _field(c, 'toggle') and _field(c, 'toggleVal'):
			face = f['toggled']
		elif over:
			face = f['hover']
		else:
			face = f['normal']
		r = SwingUtilities.calculateInnerArea(c, None)
		g2.setColor(face)
		g2.fill(r)
		g2.setColor(enabled and (over or c.hasFocus()) and self.guide or self.line)
		g2.drawRect(r.x, r.y, r.width - 1, r.height - 1)
		fg = enabled and c.getForeground() or f['text_off']
		font = c.getFont()
		fm = g2.getFontMetrics(font)
		text = c.getText() or ''
		icon = self._icon(_field(c, 'regIcon'), fg)
		iw = icon is not None and icon.getIconWidth() or 0
		gap = icon is not None and text and c.getIconTextGap() or 0
		x = r.x + (r.width - iw - gap - fm.stringWidth(text)) // 2
		if icon is not None:
			icon.paintIcon(c, g2, x, r.y + (r.height - icon.getIconHeight()) // 2)
		g2.setRenderingHint(RenderingHints.KEY_TEXT_ANTIALIASING, RenderingHints.VALUE_TEXT_ANTIALIAS_ON)
		g2.setFont(font)
		g2.setColor(fg)
		g2.drawString(text, x + iw + gap, r.y + (r.height - fm.getHeight()) // 2 + fm.getAscent())

	def _icon(self, icon, color):
		"""A copy of the button's vector icon in color, made once per colour."""
		if icon is None:
			return None
		out = self.icons.get(color.getRGB())
		if out is None:
			out = self.icons[color.getRGB()] = icon.copy().setColor(color)
		return out


def _declared(cls, name):
	"""cls's or a superclass's declared field name, made readable, or None. Field lists, not getDeclaredField: a miss
	there is a Java NoSuchFieldException, which `except Exception` does not catch in Jython."""
	while cls is not None:
		for f in Class.getDeclaredFields(cls):
			if f.getName() == name:
				f.setAccessible(True)
				return f
		cls = Class.getSuperclass(cls)
	return None


def _field(obj, name):
	"""A declared field of obj's class or a superclass, read through reflection (read only); None when absent or
	unreadable."""
	try:
		f = _declared(_kit().JavaClass(obj), name)
		if f is None:
			return None
		return f.get(obj)
	except InterruptedException:
		raise
	except (Exception, Throwable), e:
		_kit().LOG.debug('comp field %s: %s' % (name, e))
		return None


def _static(obj, name):
	"""A static field read once per (class, name) through obj's class (memo)."""
	key = (_kit().JavaClass(obj), name)
	if key not in _statics:
		_statics[key] = _field(obj, name)
	return _statics[key]


def _overlay(c, kind, border, pal):
	"""The decorator for a component whose paintComponent fills from static colours, or None when this one does not.
	'row' (NodeEditor$MainEditor: gutter and guides), 'children' (the root's ChildEditors), 'node' (the root NodeEditor,
	whose RootEditorBorder draws the gutter), 'padding' (MarginAndPaddingEditor$PaddingEditor)."""
	if kind == 'button':
		faces = {'normal': pal['raised'], 'hover': pal['hover'], 'pressed': pal['pressed'], 'toggled': pal['accent_fill'],
			'disabled': pal['surface'], 'text_off': pal['fg_disabled']}
		return _Overlay(border, 'button', None, pal['border'], pal['accent'], faces=faces)
	if kind == 'padding':
		outer = _field(c, 'this$0')
		arc = outer is not None and _static(outer, 'ARC_SIZE') or 0
		return _Overlay(border, 'box', _background(PADDING_BG, pal), PRIMARY, arc=arc)
	guides = []
	if kind == 'node':
		if border is None or Class.getName(_kit().JavaClass(border)) != ROOT_BORDER:
			return None
	else:
		outer = _field(c, 'this$0')
		if outer is None:
			return None
		if kind == 'children' and outer.getParentEditor() is not None:
			return None
		if kind == 'row':
			size = _static(outer, 'INDENT_SIZE')
			w = size is not None and size.width or 0
			guides = [19 + i * w + w // 2 + 1 for i in range(outer.getDepth())]
	edge = MapLine(GUTTER_EDGE, pal)
	return _Overlay(border, 'gutter', _background(GUTTER_BG, pal), edge, _mix(_background(ROW_BG, pal), edge, 0.5),
		guides)


# ---- bookkeeping ---------------------------------------------------------------------------------

def _same(a, b):
	if a is None or b is None:
		return a is None and b is None
	return a == b


def _bare(v):
	"""v without the borders other layers wrap around a value of ours (the canvas filter, the environment bar); they
	keep it as .inner, and a wrapped value of ours is not a change the component made."""
	while getattr(v, 'designerthemes_cnv', False) or getattr(v, 'envBar', False):
		v = v.inner
	return v


def _plain(v):
	return v is not None and not isinstance(v, UIResource)


def _plain_value(c, v):
	return _plain(v)


def _own_background(c, v):
	return c.isBackgroundSet() and _plain(v)


def _own_foreground(c, v):
	return c.isForegroundSet() and _plain(v)


def _theme_prop(c, prop, mapper, pal, check=None, getter=None, keep=False):
	"""Theme one property of c through Kit.Set: mapper(original, pal) gives the value, or None to keep the original.
	Once this layer set prop, the original is Kit's remembered native value; a value the component's own code set since
	(a state change) becomes the new original. A prop another layer set is left alone; a new one must pass
	check(c, value). keep: c already carries pal, so a value of ours still showing stays. True when prop is ours."""
	kit = _kit()
	props = c.getClientProperty(PROPS_KEY)
	current = getattr(c, getter or ('get' + prop))()
	ours = props is not None and props.containsKey(prop)
	if ours and not _same(_bare(current), props.get(prop)):
		kit.Reset(c, prop)
		getattr(c, 'set' + prop)(current)
		props.remove(prop)
		ours = False
	if ours:
		if keep:
			return True
		had, base = kit.Remembered(c, prop)
		if not had:
			props.remove(prop)
			ours = False
	if not ours:
		if check is not None and not check(c, current):
			return False
		if kit.Remembered(c, prop)[0]:
			return False
		base = current
	new = mapper(base, pal)
	if new is None:
		if ours:
			kit.Reset(c, prop)
			props.remove(prop)
		return False
	if not (ours and _same(_bare(current), new)):
		kit.Set(c, prop, new, getter)
	if props is None:
		props = HashMap()
		c.putClientProperty(PROPS_KEY, props)
	props.put(prop, new)
	return True


def _candidate(c):
	"""Cheap first look at a component of no special kind that this layer has not themed: a plain colour or a
	Matte/Line/Titled/Compound border, the only things the generic rules map. Most components carry neither."""
	b = c.getBorder()
	if b is not None:
		name = Class.getName(_kit().JavaClass(b))
		if name in BORDER_CLASSES or name in TITLED_INPLACE:
			return True
	if c.isBackgroundSet() and _plain(c.getBackground()):
		return True
	return c.isForegroundSet() and _plain(c.getForeground())


def _kind(c):
	"""'skip', 'host', 'field', 'labeled', 'ruler', 'round', 'script', an OVERLAY_KINDS kind or '' for c's class;
	memoised."""
	jc = _kit().JavaClass(c)
	k = _kinds.get(jc)
	if k is None:
		kit = _kit()
		if kit.IsA(c, SKIP):
			k = 'skip'
		elif kit.IsA(c, HOSTS):
			k = 'host'
		elif kit.IsA(c, BORDERLESS):
			k = 'field'
		elif kit.IsA(c, LABELED):
			k = 'labeled'
		elif kit.IsA(c, RULERS):
			k = 'ruler'
		elif kit.IsA(c, ROUND):
			k = 'round'
		else:
			name = kit.ClassName(c)
			if name.startswith(SCRIPT_PREFIX):
				k = 'script'
			else:
				k = OVERLAY_KINDS.get(name, '')
				if not k and kit.IsA(c, NODE_EDITORS):
					# The Perspective property editor's root rows are NodeEditor subclasses (PerspectiveNodeEditor,
					# ComponentScopeEditor$BindingCompatibleNodeEditor, ViewParamsEditor$ParamCompatibleNodeEditor).
					k = 'node'
		_kinds[jc] = k
	return k


def _blocked(root):
	"""True when root sits inside a subtree this layer does not touch: a design canvas (a component dropped on a Vision
	window arrives here through the shell's listener), an editor, a renderer or a cell editor."""
	kit = _kit()
	p = root.getParent()
	while p is not None:
		if kit.IsExcluded(p) or _kind(p) in ('skip', 'host'):
			return True
		p = p.getParent()
	return False


def _walk(root):
	"""(component, kind) for Kit.Walk(root) minus SKIP subtrees and the children of renderer hosts. Kit.Walk yields a
	parent before its children, so a cut parent is always known when its children come."""
	cut = set()
	for c in _kit().Walk(root):
		parent = c.getParent()
		if parent is not None and parent in cut:
			cut.add(c)
			continue
		k = _kind(c)
		if k == 'skip':
			cut.add(c)
			continue
		if k == 'host':
			cut.add(c)
		yield c, k


# ---- apply / revert ------------------------------------------------------------------------------

def _apply_one(c, k, pal):
	"""Themes one component; one that can carry a hold listener is marked busy meanwhile, so the listener ignores
	the changes made here."""
	if k == 'script' or not isinstance(c, JComponent):
		return
	if c.getClientProperty(BUSY_KEY) or (c.getClientProperty(THEME_KEY) is None and not _held_class(c)):
		_apply_comp(c, k, pal)
		return
	c.putClientProperty(BUSY_KEY, True)
	try:
		_apply_comp(c, k, pal)
	finally:
		c.putClientProperty(BUSY_KEY, None)


def _apply_comp(c, k, pal):
	held = _held_class(c)
	_hold_fields(c, pal)
	ours = c.getClientProperty(PROPS_KEY) is not None
	if k == '' and not ours and not held and not _candidate(c):
		return
	keep = ours and c.getClientProperty(THEME_KEY) == pal['key']
	if k in OVERLAY:
		if not _theme_prop(c, 'Border', lambda b, p: _overlay(c, k, b, p), pal, keep=keep):
			_theme_prop(c, 'Border', MapBorder, pal, _plain_value, keep=keep)
	else:
		_theme_prop(c, 'Border', MapBorder, pal, _plain_value, keep=keep)
	if k != 'host':
		_colours(c, k, pal, keep)
	_title(c, pal)
	if held:
		_hold(c, pal)
	elif c.getClientProperty(PROPS_KEY) is not None or c.getClientProperty(TITLED_KEY) is not None:
		c.putClientProperty(THEME_KEY, pal['key'])


def _colours(c, k, pal, keep):
	if k == 'ruler':
		_theme_prop(c, 'Background', _ruler, pal, _plain_value, keep=keep)
	else:
		_theme_prop(c, 'Background', _background, pal, _own_background, keep=keep)
	if k == 'round':
		# RoundRectPanel strokes its outline in its foreground.
		_theme_prop(c, 'Foreground', _line, pal, _own_foreground, keep=keep)
	elif k == 'field' and not c.isEditable():
		# BorderlessField shows uneditableForeground (KeyEditorField: Color.BLACK) while read only; setForeground would
		# also overwrite editableForeground, so theme the read-only colour and let setEditable re-show it.
		if _theme_prop(c, 'UneditableForeground', _foreground, pal, _plain_value, 'getForeground', keep):
			c.setEditable(False)
	else:
		_theme_prop(c, 'Foreground', _foreground, pal, _own_foreground, keep=keep)
	if k == 'labeled':
		# Laf's refresh just left it one theme behind its text field: JIDE's own resync, nothing to remember.
		c.setEnabled(c.isEnabled())
		_kit().Mark(c, LAYER, pal['key'])


def _title(c, pal):
	"""Themes the title colour of an in-place TitledBorder subclass on c (the border instance stays; Kit remembers its
	original title colour); a border replaced since is restored and forgotten."""
	kit = _kit()
	b = c.getBorder()
	old = c.getClientProperty(TITLED_KEY)
	if old is not None and old is not b:
		kit.Reset(old, 'TitleColor')
		c.putClientProperty(TITLED_KEY, None)
	if b is None or Class.getName(kit.JavaClass(b)) not in TITLED_INPLACE:
		return
	had, orig = kit.Remembered(b, 'TitleColor')
	base = had and orig or b.getTitleColor()
	new = None
	if base is not None and not isinstance(base, UIResource):
		new = _foreground(base, pal)
	if new is None:
		if had:
			kit.Reset(b, 'TitleColor')
			c.putClientProperty(TITLED_KEY, None)
			c.repaint()
		return
	if not _same(b.getTitleColor(), new):
		kit.Set(b, 'TitleColor', new)
		c.repaint()
	c.putClientProperty(TITLED_KEY, b)


# ---- holds: components whose code sets a colour again on every state change ------------------------

class _Hold(PropertyChangeListener):
	"""Themes a held component again when its own code sets a background, foreground or border; reads the theme from
	the component and reaches the module by its dotted name, so a listener left by an earlier module instance (before
	a reload of these modules) keeps working."""
	designerThemesComp = True

	def __init__(self, c):
		self.c = c

	def propertyChange(self, event):
		if event.getPropertyName() in HOLD_PROPS and not self.c.getClientProperty(BUSY_KEY):
			mod = lib.Components
			mod._kit().Guard('comp hold', mod._held, self.c)

	def toString(self):
		return 'designerThemes.comp.hold'


def _held_class(c):
	"""True when c's class re-sets its colours on state changes (HOLD); memoised."""
	jc = _kit().JavaClass(c)
	h = _holds.get(jc)
	if h is None:
		h = _holds[jc] = _kit().IsA(c, HOLD)
	return h


def _hold_fields(c, pal):
	"""Holds the children an owner in HOLD_FIELDS recolours on every call (the status bar's message label)."""
	jc = _kit().JavaClass(c)
	names = _owners.get(jc)
	if names is None:
		names = _owners[jc] = HOLD_FIELDS.get(Class.getName(jc), ())
	for name in names:
		child = _field(c, name)
		if isinstance(child, JComponent):
			# themed before it is marked: the mark says the child already carries pal, so a theme switch that marked
			# first would leave the previous theme's colours on it
			_apply_one(child, _kind(child), pal)
			_hold(child, pal)


def _hold(c, pal):
	"""c carries pal's key and one hold listener (Kit.Listen attaches it once)."""
	c.putClientProperty(THEME_KEY, pal['key'])
	_kit().Listen(c, HOLD_KEY, _Hold(c))


def _palette(key):
	pal = _palettes.get(key)
	if pal is None:
		pal = _palettes[key] = lib.Palette.Build(key)
	return pal


def _held(c):
	"""A held component's own code just set a colour or border: theme it again with the palette it carries."""
	key = c.getClientProperty(THEME_KEY)
	if key is None:
		return
	_apply_one(c, _kind(c), _palette(key))
	c.repaint()


class _Resync(Runnable):
	"""LabeledTextField resync queued by RevertTree: it runs after the Laf refresh that follows a revert."""

	def __init__(self, field):
		self.field = field

	def run(self):
		_kit().Guard('comp resync', lambda: self.field.setEnabled(self.field.isEnabled()))


def _revert_one(c):
	kit = _kit()
	if kit.Marked(c, LAYER) is not None:
		kit.Mark(c, LAYER, None)
		SwingUtilities.invokeLater(_Resync(c))
	kit.Unlisten(c, HOLD_KEY)
	titled = c.getClientProperty(TITLED_KEY)
	if titled is not None:
		kit.Reset(titled, 'TitleColor')
		c.putClientProperty(TITLED_KEY, None)
		c.repaint()
	c.putClientProperty(THEME_KEY, None)
	props = c.getClientProperty(PROPS_KEY)
	if props is None:
		return
	c.putClientProperty(BUSY_KEY, True)
	try:
		reshow = props.containsKey('UneditableForeground')
		for prop in list(props.keySet()):
			kit.Reset(c, prop)
		c.putClientProperty(PROPS_KEY, None)
		if reshow:
			c.setEditable(c.isEditable())
	finally:
		c.putClientProperty(BUSY_KEY, None)


def _apply_tree(root, pal):
	kit = _kit()
	if kit.IsExcluded(root) or _blocked(root):
		return
	for c, k in _walk(root):
		kit.Guard('comp apply', _apply_one, c, k, pal)


def _revert_tree(root):
	kit = _kit()
	for c in kit.Walk(root):
		if isinstance(c, JComponent):
			kit.Guard('comp revert', _revert_one, c)


def ApplyTree(root, pal):
	"""Theme what every component under root paints itself (any Component, a Window included) with pal; call it again
	with another palette to switch. Run after Laf.ApplyTree."""
	if root is None or pal is None:
		return
	kit = _kit()
	kit.OnEdt(lambda: kit.Guard('Components.ApplyTree', _apply_tree, root, pal))


def RevertTree(root):
	"""Restore every prop this layer set under root to its exact original. Run before Laf's refresh."""
	if root is None:
		return
	kit = _kit()
	kit.OnEdt(lambda: kit.Guard('Components.RevertTree', _revert_tree, root))
