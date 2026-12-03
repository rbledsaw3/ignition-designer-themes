# Editors layer of the Designer theme: the text surfaces. RSyntaxTextArea editors with their gutter, fold and error
# strips (token colours from the palette's syntax roles), the JIDE expression CodeEditor, the Output Console and
# Script Console documents, and the autocomplete windows.
# ApplyTree(root, pal) themes a subtree (call it again to switch), RevertTree(root) restores it exactly.
# Originals live in Kit (first capture wins), listeners are Kit.Listen'ed once; nothing here outlives a reload.

from java.awt import Color
from java.beans import PropertyChangeListener
from java.lang import Class, InterruptedException, Runnable, Throwable
from java.util import Collections, HashMap, HashSet, WeakHashMap
from javax.swing import JComponent, ListCellRenderer, SwingUtilities
from javax.swing.text import AbstractDocument, DocumentFilter, SimpleAttributeSet, StyleConstants

from org.fife.ui.rsyntaxtextarea import RSyntaxTextArea, RSyntaxUtilities, Style, SyntaxScheme, Token
from org.fife.ui.rtextarea import RTextScrollPane

LAYER = 'edit'
LISTEN_KEY = 'edit.scheme'
PROPS_KEY = 'designerThemes.edit.props'
UNSET_KEY = 'designerThemes.edit.unset'
SCHEME_KEY = 'designerThemes.edit.scheme'
BUSY_KEY = 'designerThemes.edit.busy'
PENDING_KEY = 'designerThemes.edit.pending'
RUNS_KEY = 'designerThemes.edit.runs'
RUN_ATTR = 'designerThemes.edit.fg'
MIN_CONTRAST = 3.0  # WCAG contrast error text keeps on the editor background

# Most-derived match wins, so JTextPane is found before JEditorPane.
KINDS = {
	'org.fife.ui.rsyntaxtextarea.RSyntaxTextArea': 'rsta',
	'org.fife.ui.rsyntaxtextarea.ErrorStrip': 'strip',
	'com.jidesoft.editor.CodeEditor': 'jide',
	'com.inductiveautomation.ignition.designer.gui.tools.PythonTextArea': 'python',
	'org.fife.ui.autocomplete.AutoCompletePopupWindow$PopupList': 'completions',
	'javax.swing.JTextPane': 'pane',
	'javax.swing.JEditorPane': 'html',
}
OUTPUT_CONSOLE = ('com.inductiveautomation.ignition.client.util.gui.OutputConsole',)
SCRIPT_CONSOLE = ('com.inductiveautomation.ignition.designer.gui.tools.ConsolePanel',)
DESC_WINDOW = ('org.fife.ui.autocomplete.AutoCompleteDescWindow',)
INHERITED = ('Background', 'Foreground', 'Font')

# RSyntaxTextArea token -> syntax role. The first block is the code tokens; the second covers the ones RSyntaxTextArea
# would otherwise leave at its light defaults (markup, regex, errors).
TOKEN_ROLES = (
	('IDENTIFIER', 'variable'), ('VARIABLE', 'variable'), ('WHITESPACE', 'base'), ('SEPARATOR', 'base'),
	('LITERAL_BOOLEAN', 'keyword'), ('RESERVED_WORD', 'keyword'), ('RESERVED_WORD_2', 'keyword'), ('OPERATOR', 'keyword'),
	('LITERAL_NUMBER_DECIMAL_INT', 'number'), ('LITERAL_NUMBER_FLOAT', 'number'), ('LITERAL_NUMBER_HEXADECIMAL', 'number'),
	('FUNCTION', 'function'), ('DATA_TYPE', 'class'),
	('LITERAL_STRING_DOUBLE_QUOTE', 'string'), ('LITERAL_CHAR', 'string'), ('LITERAL_BACKQUOTE', 'string'),
	('COMMENT_EOL', 'comment'), ('COMMENT_MULTILINE', 'comment'), ('COMMENT_DOCUMENTATION', 'comment'),
	('COMMENT_KEYWORD', 'comment'), ('COMMENT_MARKUP', 'comment'), ('ANNOTATION', 'class'),

	('NULL', 'base'), ('REGEX', 'string'), ('PREPROCESSOR', 'keyword'),
	('MARKUP_TAG_DELIMITER', 'base'), ('MARKUP_TAG_NAME', 'keyword'), ('MARKUP_TAG_ATTRIBUTE', 'function'),
	('MARKUP_TAG_ATTRIBUTE_VALUE', 'string'), ('MARKUP_COMMENT', 'comment'), ('MARKUP_DTD', 'comment'),
	('MARKUP_PROCESSING_INSTRUCTION', 'comment'), ('MARKUP_CDATA_DELIMITER', 'keyword'), ('MARKUP_CDATA', 'string'),
	('MARKUP_ENTITY_REFERENCE', 'number'),
	('ERROR_IDENTIFIER', 'variable'), ('ERROR_NUMBER_FORMAT', 'number'), ('ERROR_STRING_DOUBLE', 'string'),
	('ERROR_CHAR', 'string'),
)
ERROR_TOKENS = ('ERROR_IDENTIFIER', 'ERROR_NUMBER_FORMAT', 'ERROR_STRING_DOUBLE', 'ERROR_CHAR')

# JIDE com.jidesoft.editor.tokenmarker.Token ids -> role: NULL, COMMENT1, COMMENT2, LITERAL1, LITERAL2, LABEL,
# KEYWORD1-3, OPERATOR. INVALID (10) takes the error colour; other ids keep their meaning on the theme fg.
JIDE_ROLES = {0: 'base', 1: 'comment', 2: 'comment', 3: 'string', 4: 'variable', 5: 'function', 6: 'keyword',
	7: 'function', 8: 'class', 9: 'keyword'}
JIDE_INVALID = 10

# Memo caches only (class -> kind, theme -> scheme, getter lookups): a module reload rebuilds them together with the
# Themes they derive from. Layer state lives on the components and in Kit.
_kinds = {}
_schemes = {}
_plain_getters = {}


# ---- palette helpers ---------------------------------------------------------------------------

def _mix(a, b, t):
	"""Color a moved toward b by fraction t."""
	return Color(
		int(round(a.getRed() + (b.getRed() - a.getRed()) * t)),
		int(round(a.getGreen() + (b.getGreen() - a.getGreen()) * t)),
		int(round(a.getBlue() + (b.getBlue() - a.getBlue()) * t)))


def Role(pal, role):
	"""The syntax colour for role; a theme that omits it falls back to a related role, then to base."""
	syn = pal['syntax']
	base = syn.get('base', pal['fg'])
	if role == 'function':
		return syn.get('function', base)
	if role == 'class':
		return syn.get('class', syn.get('function', syn.get('keyword', base)))
	if role == 'variable':
		return syn.get('variable', base)
	return syn.get(role, base)


def _linear(v):
	v = v / 255.0
	if v <= 0.03928:
		return v / 12.92
	return ((v + 0.055) / 1.055) ** 2.4


def Contrast(a, b):
	"""WCAG contrast ratio of two colours (linear luminance), 1-21."""
	la = 0.2126 * _linear(a.getRed()) + 0.7152 * _linear(a.getGreen()) + 0.0722 * _linear(a.getBlue())
	lb = 0.2126 * _linear(b.getRed()) + 0.7152 * _linear(b.getGreen()) + 0.0722 * _linear(b.getBlue())
	if la < lb:
		la, lb = lb, la
	return (la + 0.05) / (lb + 0.05)


def ErrorColor(pal):
	"""Error text (stderr, Script Console errors): a red that reads on the theme background, moved toward white (or
	black on a light one) in fifths until it does, since a red theme (hotdog-stand) swallows a plain red."""
	bg = pal['bg']
	red = Color(0xFF, 0x6E, 0x6E) if pal['is_dark'] else Color(0xC6, 0x28, 0x28)
	target = Color.WHITE if pal['is_dark'] else Color.BLACK
	out = red
	for _ in range(5):
		if Contrast(out, bg) >= MIN_CONTRAST:
			break
		out = _mix(out, target, 0.2)
	return out


def GutterBg(pal):
	"""gutter_bg, or bg when a dark theme gives a bright gutter (hotdog-stand), so the gutter does not glare."""
	gutter = pal['gutter_bg']
	if pal['is_dark'] and lib.Palette.Luma(gutter) >= 128:
		return pal['bg']
	return gutter


def Scheme(pal):
	"""The RSyntaxTextArea SyntaxScheme for pal: every token a plain Style in its role colour, shared per theme."""
	key = pal['key']
	scheme = _schemes.get(key)
	if scheme is None:
		scheme = SyntaxScheme(True)
		styles = scheme.getStyles()
		base = Role(pal, 'base')
		for i in range(len(styles)):
			styles[i] = Style(base)
		for name, role in TOKEN_ROLES:
			index = getattr(Token, name, None)
			if index is not None and index < len(styles):
				style = Style(Role(pal, role))
				style.underline = name in ERROR_TOKENS
				styles[index] = style
		_schemes[key] = scheme
	return scheme


def _rsta_values(pal):
	"""(property, value) for an RSyntaxTextArea; every property here is one a Theme.apply also sets."""
	bg, fg, accent = pal['bg'], pal['fg'], pal['accent']
	return [
		('Background', bg),
		('CaretColor', pal['caret']),
		('SelectionColor', pal['selection_bg']),
		('SelectedTextColor', pal['selection_fg']),
		('UseSelectedTextColor', True),
		('CurrentLineHighlightColor', pal['line_highlight']),
		('FadeCurrentLineHighlight', False),
		('TabLineColor', _mix(bg, fg, 0.15)),
		('MarginLineColor', pal['border']),
		('MarkAllHighlightColor', _mix(bg, accent, 0.40)),
		('MarkOccurrencesColor', _mix(bg, fg, 0.20)),
		('MatchedBracketBGColor', _mix(bg, accent, 0.30)),
		('MatchedBracketBorderColor', accent),
		('HyperlinkForeground', pal['link']),
		('SyntaxScheme', Scheme(pal)),
	]


def _gutter_values(gutter, pal):
	"""(property, value) for an RTextScrollPane Gutter; all are Theme.apply properties too."""
	values = [
		('Background', GutterBg(pal)),
		('BorderColor', GutterBg(pal)),
		('LineNumberColor', pal['gutter_fg']),
		('ActiveLineRangeColor', pal['accent']),
		('FoldIndicatorForeground', pal['gutter_fg']),
		('FoldBackground', GutterBg(pal)),
		('ArmedFoldBackground', _mix(GutterBg(pal), pal['fg'], 0.12)),
	]
	had, native = lib.Kit.Remembered(gutter, 'CurrentLineNumberColor')
	if not had:
		native = gutter.getCurrentLineNumberColor()
	if native is not None:
		values.append(('CurrentLineNumberColor', pal['fg']))
	return values


# ---- bookkeeping -------------------------------------------------------------------------------

def _kind(c):
	"""The KINDS entry for c's class or nearest superclass, '' for none; cached per class."""
	jc = lib.Kit.JavaClass(c)
	k = _kinds.get(jc)
	if k is None:
		k = ''
		cls = jc
		while cls is not None and not k:
			k = KINDS.get(Class.getName(cls), '')
			cls = Class.getSuperclass(cls)
		_kinds[jc] = k
	return k


def _set(obj, prop, value, getter=None):
	"""Kit.Set, skipped when obj already shows value; on a JComponent the prop is recorded for _reset, and a colour or
	font it only inherited from its parent is recorded as such (Kit would capture the parent's value)."""
	kit = lib.Kit
	had, _ = kit.Remembered(obj, prop)
	if had and getattr(obj, getter or ('get' + prop))() == value:
		return
	inherited = not had and _inherits(obj, prop)
	kit.Set(obj, prop, value, getter)
	if isinstance(obj, JComponent):
		_note(obj, PROPS_KEY, prop)
		if inherited:
			_note(obj, UNSET_KEY, prop)


def _inherits(obj, prop):
	"""True when obj only shows its parent's colour/font for prop: never set, and Component's getter is not overridden
	(RTextAreaBase keeps its own background and reports it unset)."""
	if prop not in INHERITED or getattr(obj, 'is%sSet' % prop)():
		return False
	jc = lib.Kit.JavaClass(obj)
	key = (jc, prop)
	plain = _plain_getters.get(key)
	if plain is None:
		getter = jc.getMethod('get' + prop, [])
		plain = Class.getName(getter.getDeclaringClass()) == 'java.awt.Component'
		_plain_getters[key] = plain
	return plain


def _note(c, key, prop):
	names = c.getClientProperty(key)
	if names is None:
		names = HashSet()
		c.putClientProperty(key, names)
	names.add(prop)


def _reset(c):
	"""Kit.Reset every prop this layer set on JComponent c (other layers' props stay); inherited ones inherit again."""
	props = c.getClientProperty(PROPS_KEY)
	if props is None:
		return
	unset = c.getClientProperty(UNSET_KEY)
	for prop in list(props):
		lib.Kit.Reset(c, prop)
		if unset is not None and unset.contains(prop):
			getattr(c, 'set' + prop)(None)
	c.putClientProperty(PROPS_KEY, None)
	c.putClientProperty(UNSET_KEY, None)


def _adopt(obj, values, whole):
	"""After a foreign re-theme the props it changed become the new originals. whole: it was a full Theme.apply, so
	every prop counts as changed, even one that happens to equal ours (a light theme's white over NamedTheme.Default)."""
	kit = lib.Kit
	for prop, ours in values:
		had, _ = kit.Remembered(obj, prop)
		if not had:
			continue
		current = getattr(obj, 'get' + prop)()
		if not whole and current == ours:
			continue
		kit.Reset(obj, prop)
		getattr(obj, 'set' + prop)(current)


def _named_theme_scheme(scheme):
	"""True when scheme is one of Ignition's NamedTheme schemes, i.e. a PythonTextArea/CodeEditor Theme.apply."""
	try:
		from com.inductiveautomation.ignition.common.gui import NamedTheme
		for named in NamedTheme.values():
			theme = named.getTheme()
			if theme is not None and theme.scheme == scheme:
				return True
	except InterruptedException:
		raise
	except (Exception, Throwable), e:
		lib.Kit.LOG.debug('NamedTheme lookup failed: %s' % e)
	return False


# ---- RSyntaxTextArea ----------------------------------------------------------------------------

class _Later(Runnable):
	def __init__(self, fn, arg):
		self.fn = fn
		self.arg = arg

	def run(self):
		lib.Kit.Guard('edit later', self.fn, self.arg)


class _SchemeWatch(PropertyChangeListener):
	"""Re-themes an editor whose SyntaxScheme someone else replaced (PythonTextArea.setEnabled applies a NamedTheme)."""
	def __init__(self, ta):
		self.ta = ta

	def propertyChange(self, event):
		lib.Kit.Guard('edit scheme watch', _scheme_changed, self.ta, event.getNewValue())


def _scheme_changed(ta, scheme):
	if ta.getClientProperty(BUSY_KEY) or ta.getClientProperty(PENDING_KEY):
		return
	if lib.Kit.Marked(ta, LAYER) is None or scheme == ta.getClientProperty(SCHEME_KEY):
		return
	# Theme.apply sets the scheme before the gutter: re-theme once the whole foreign apply has run.
	ta.putClientProperty(PENDING_KEY, True)
	SwingUtilities.invokeLater(_Later(_reassert, ta))


def _reassert(ta):
	ta.putClientProperty(PENDING_KEY, None)
	key = lib.Kit.Marked(ta, LAYER)
	if key is None or ta.getSyntaxScheme() == ta.getClientProperty(SCHEME_KEY):
		return
	pal = lib.Palette.Build(key)
	gutter = RSyntaxUtilities.getGutter(ta)
	whole = _named_theme_scheme(ta.getSyntaxScheme())
	ta.putClientProperty(BUSY_KEY, True)
	try:
		_adopt(ta, _rsta_values(pal), whole)
		if gutter is not None:
			_adopt(gutter, _gutter_values(gutter, pal), whole)
	finally:
		ta.putClientProperty(BUSY_KEY, None)
	_apply_rsta(ta, pal)


def _apply_rsta(ta, pal):
	gutter = RSyntaxUtilities.getGutter(ta)
	scroll = SwingUtilities.getAncestorOfClass(RTextScrollPane, ta)
	ta.putClientProperty(BUSY_KEY, True)
	try:
		for prop, value in _rsta_values(pal):
			_set(ta, prop, value)
		_set(ta, 'Foreground', pal['fg'])
		ta.putClientProperty(SCHEME_KEY, ta.getSyntaxScheme())
		if gutter is not None:
			for prop, value in _gutter_values(gutter, pal):
				_set(gutter, prop, value)
		if scroll is not None:
			if scroll.getViewport() is not None:
				_set(scroll.getViewport(), 'Background', pal['bg'])
			if scroll.getRowHeader() is not None:
				_set(scroll.getRowHeader(), 'Background', GutterBg(pal))
	finally:
		ta.putClientProperty(BUSY_KEY, None)
	lib.Kit.Listen(ta, LISTEN_KEY, _SchemeWatch(ta), args=(RSyntaxTextArea.SYNTAX_SCHEME_PROPERTY,))
	lib.Kit.Mark(ta, LAYER, pal['key'])


def _revert_rsta(ta):
	kit = lib.Kit
	kit.Unlisten(ta, LISTEN_KEY)
	gutter = RSyntaxUtilities.getGutter(ta)
	scroll = SwingUtilities.getAncestorOfClass(RTextScrollPane, ta)
	ta.putClientProperty(BUSY_KEY, True)
	try:
		_reset(ta)
		if gutter is not None:
			_reset(gutter)
		if scroll is not None:
			for vp in (scroll.getViewport(), scroll.getRowHeader()):
				if vp is not None:
					_reset(vp)
	finally:
		ta.putClientProperty(BUSY_KEY, None)
	ta.putClientProperty(SCHEME_KEY, None)
	ta.putClientProperty(PENDING_KEY, None)


def _apply_strip(strip, pal):
	_set(strip, 'Background', GutterBg(pal))
	_set(strip, 'CaretMarkerColor', pal['caret'])
	lib.Kit.Mark(strip, LAYER, pal['key'])


# ---- JIDE CodeEditor (expressions) ----------------------------------------------------------------

def JideStyles(base, pal):
	"""A new JIDE SyntaxStyleSchema from base: role colours by token id, font style and effects kept."""
	from com.jidesoft.editor import SyntaxStyle, SyntaxStyleSchema
	out = SyntaxStyleSchema()
	for i in range(128):
		s = base.getStyle(i)
		if s is None:
			continue
		n = SyntaxStyle()
		n.setFontStyle(s.getFontStyle())
		n.setEffect(s.getEffect())
		n.setEffectColor(s.getEffectColor())
		n.setStripeColor(s.getStripeColor())
		if i in JIDE_ROLES:
			n.setForeground(Role(pal, JIDE_ROLES[i]))
		elif i == JIDE_INVALID:
			n.setForeground(ErrorColor(pal))
		elif s.getForeground() is not None:
			n.setForeground(pal['fg'])
		if s.getBackground() is not None:
			n.setBackground(_mix(pal['bg'], s.getBackground(), 0.25))
		out.addStyle(i, n)
	return out


def _apply_jide(ce, pal):
	kit = lib.Kit
	had, native = kit.Remembered(ce, 'Styles')
	base = had and native or ce.getStyles()
	# setBracketHighlightColor is left alone: CodeEditor repaints the bracket line on it and throws while none is
	# matched (line -1); the highlight is a translucent fill that reads on any background.
	for prop, value in [('CaretColor', pal['caret']), ('SelectionColor', pal['selection_bg']),
						('LineHighlightColor', pal['line_highlight'])]:
		kit.Guard('edit jide %s' % prop, _set, ce, prop, value)
	if base is not None:
		kit.Guard('edit jide styles', _set, ce, 'Styles', JideStyles(base, pal))
	painter = ce.getPainter()
	if painter is not None:
		_set(painter, 'Background', pal['bg'])
		_set(painter, 'Foreground', pal['fg'])
	margin = ce.getMarginArea()
	if margin is not None:
		_set(margin, 'Background', GutterBg(pal))
		_set(margin, 'Foreground', pal['gutter_fg'])
		for child in kit.Children(margin):
			if isinstance(child, JComponent):
				_set(child, 'Background', GutterBg(pal))
				_set(child, 'Foreground', pal['gutter_fg'])
	markers = ce.getMarkerArea()
	if isinstance(markers, JComponent):
		_set(markers, 'Background', GutterBg(pal))
	ce.repaint()
	kit.Mark(ce, LAYER, pal['key'])


# ---- consoles -------------------------------------------------------------------------------------

def _console_kind(pane):
	"""'output' for the Output Console's pane, 'script' for a Script Console (ConsolePanel), else None."""
	kit = lib.Kit
	p = pane.getParent()
	for _ in range(6):
		if p is None:
			return None
		if kit.IsA(p, OUTPUT_CONSOLE):
			return 'output'
		if kit.IsA(p, SCRIPT_CONSOLE):
			return 'script'
		p = p.getParent()
	return None


def RunColors(kind, pal):
	"""Native run colour -> theme colour for a console document (java HashMap, read by the insert filter)."""
	runs = HashMap()
	if kind == 'output':
		runs.put(Color.black, pal['fg'])
	else:
		runs.put(Color.blue, Role(pal, 'keyword'))
	runs.put(Color.red, ErrorColor(pal))
	return runs


def _themed_attrs(runs, attrs):
	"""attrs with a mapped foreground swapped for its theme colour and the native one kept under RUN_ATTR."""
	if runs is None or attrs is None or not attrs.isDefined(StyleConstants.Foreground):
		return attrs
	if attrs.isDefined(RUN_ATTR):
		native = attrs.getAttribute(RUN_ATTR)
	else:
		native = StyleConstants.getForeground(attrs)
	target = runs.get(native)
	if target is None:
		return attrs
	out = SimpleAttributeSet(attrs)
	out.addAttribute(RUN_ATTR, native)
	StyleConstants.setForeground(out, target)
	return out


class _RunFilter(DocumentFilter):
	"""Recolours runs as they are inserted (OutputConsole writes stdout black, stderr red), then defers to the native
	filter it wraps."""
	designerThemesEdit = True

	def __init__(self, pane, inner):
		DocumentFilter.__init__(self)
		self.pane = pane
		self.inner = inner

	def _attrs(self, attrs):
		try:
			return _themed_attrs(self.pane.getClientProperty(RUNS_KEY), attrs)
		except InterruptedException:
			raise
		except (Exception, Throwable):
			return attrs

	def insertString(self, fb, offset, text, attrs):
		attrs = self._attrs(attrs)
		if self.inner is None:
			fb.insertString(offset, text, attrs)
		else:
			self.inner.insertString(fb, offset, text, attrs)

	def replace(self, fb, offset, length, text, attrs):
		attrs = self._attrs(attrs)
		if self.inner is None:
			fb.replace(offset, length, text, attrs)
		else:
			self.inner.replace(fb, offset, length, text, attrs)

	def remove(self, fb, offset, length):
		if self.inner is None:
			fb.remove(offset, length)
		else:
			self.inner.remove(fb, offset, length)


def _leaves(doc):
	out = []
	stack = [doc.getDefaultRootElement()]
	while stack:
		e = stack.pop()
		if e.isLeaf():
			out.append(e)
		else:
			for i in range(e.getElementCount()):
				stack.append(e.getElement(i))
	return out


def _sweep(doc, runs):
	"""Recolour the existing runs of doc (themed again from their native colour on a theme switch)."""
	edits = []
	for leaf in _leaves(doc):
		attrs = leaf.getAttributes()
		themed = _themed_attrs(runs, attrs)
		if themed is not attrs and StyleConstants.getForeground(themed) != StyleConstants.getForeground(attrs):
			edits.append((leaf.getStartOffset(), leaf.getEndOffset() - leaf.getStartOffset(), themed))
	for start, length, attrs in edits:
		doc.setCharacterAttributes(start, length, attrs, True)


def _unsweep(doc):
	"""Put every recoloured run of doc back to its native attributes."""
	edits = []
	for leaf in _leaves(doc):
		attrs = leaf.getAttributes()
		if attrs.isDefined(RUN_ATTR):
			native = SimpleAttributeSet(attrs)
			StyleConstants.setForeground(native, attrs.getAttribute(RUN_ATTR))
			native.removeAttribute(RUN_ATTR)
			edits.append((leaf.getStartOffset(), leaf.getEndOffset() - leaf.getStartOffset(), native))
	for start, length, attrs in edits:
		doc.setCharacterAttributes(start, length, attrs, True)


def _named_styles(doc):
	names = getattr(doc, 'getStyleNames', None)
	if names is None:
		return []
	out = []
	e = names()
	while e.hasMoreElements():
		style = doc.getStyle(e.nextElement())
		if style is not None:
			out.append(style)
	return out


def _theme_styles(doc, runs):
	"""Recolour the document's named styles (ConsolePanel's emphasize/error), so later output follows."""
	for style in _named_styles(doc):
		if style.isDefined(RUN_ATTR):
			native = style.getAttribute(RUN_ATTR)
		elif style.isDefined(StyleConstants.Foreground):
			native = StyleConstants.getForeground(style)
		else:
			continue
		target = runs.get(native)
		if target is None:
			continue
		if not style.isDefined(RUN_ATTR):
			style.addAttribute(RUN_ATTR, native)
		StyleConstants.setForeground(style, target)


def _revert_styles(doc):
	for style in _named_styles(doc):
		if style.isDefined(RUN_ATTR):
			StyleConstants.setForeground(style, style.getAttribute(RUN_ATTR))
			style.removeAttribute(RUN_ATTR)


def _apply_console(pane, kind, pal):
	runs = RunColors(kind, pal)
	pane.putClientProperty(RUNS_KEY, runs)
	_set(pane, 'Background', pal['bg'])
	_set(pane, 'Foreground', pal['fg'])
	_set(pane, 'CaretColor', pal['caret'])
	_set(pane, 'SelectionColor', pal['selection_bg'])
	_set(pane, 'SelectedTextColor', pal['selection_fg'])
	doc = pane.getStyledDocument()
	if kind == 'script':
		# ConsolePanel swaps its own DocumentFilter on clear(), so its output follows the named styles instead.
		_theme_styles(doc, runs)
	elif isinstance(doc, AbstractDocument):
		current = doc.getDocumentFilter()
		if not getattr(current, 'designerThemesEdit', False):
			lib.Kit.Set(doc, 'DocumentFilter', _RunFilter(pane, current))
	_sweep(doc, runs)
	lib.Kit.Mark(pane, LAYER, pal['key'])


def _revert_console(pane):
	doc = pane.getStyledDocument()
	if isinstance(doc, AbstractDocument):
		lib.Kit.Reset(doc, 'DocumentFilter')
	_revert_styles(doc)
	_unsweep(doc)
	pane.putClientProperty(RUNS_KEY, None)


# ---- autocomplete ---------------------------------------------------------------------------------

class _CompletionCells(ListCellRenderer):
	"""Wraps a completion provider's renderer (Ignition's CompletionListRenderer hard-sets light colours on every
	call) and recolours what it returns. Components it touched are kept for the revert."""
	designerThemesEdit = True

	def __init__(self, inner, pal):
		self.inner = inner
		self.pal = pal
		self.touched = Collections.newSetFromMap(WeakHashMap())

	def getListCellRendererComponent(self, lst, value, index, selected, focused):
		c = self.inner.getListCellRendererComponent(lst, value, index, selected, focused)
		lib.Kit.Guard('edit completion cell', _paint_cell, self, c, selected or focused)
		return c


def _paint_cell(cells, c, hot):
	pal = cells.pal
	bg = hot and pal['selection_bg'] or pal['bg']
	fg = hot and pal['selection_fg'] or pal['fg']
	muted = hot and pal['selection_fg'] or pal['fg_muted']
	parts = [(c, fg)]
	kids = [k for k in lib.Kit.Children(c) if isinstance(k, JComponent)]
	for i in range(len(kids)):
		parts.append((kids[i], i == 0 and fg or muted))
	for comp, text in parts:
		if not isinstance(comp, JComponent):
			continue
		if comp is c or comp.isOpaque():
			_set(comp, 'Background', bg)
		_set(comp, 'Foreground', text)
		cells.touched.add(comp)


def _apply_python(pta, pal):
	provider = pta.getCompletionProvider()
	if provider is None:
		return
	current = provider.getListCellRenderer()
	if getattr(current, 'designerThemesEdit', False):
		current.pal = pal
	elif current is not None:
		lib.Kit.Set(provider, 'ListCellRenderer', _CompletionCells(current, pal))
	lib.Kit.Mark(pta, LAYER, pal['key'])


def _revert_python(pta):
	provider = pta.getCompletionProvider()
	if provider is None:
		return
	current = provider.getListCellRenderer()
	if getattr(current, 'designerThemesEdit', False):
		for comp in list(current.touched):
			_reset(comp)
		current.touched.clear()
	lib.Kit.Reset(provider, 'ListCellRenderer')


def _apply_completions(lst, pal):
	_set(lst, 'Background', pal['bg'])
	_set(lst, 'Foreground', pal['fg'])
	_set(lst, 'SelectionBackground', pal['selection_bg'])
	_set(lst, 'SelectionForeground', pal['selection_fg'])
	lib.Kit.Mark(lst, LAYER, pal['key'])


def _in_desc_window(c):
	w = SwingUtilities.getWindowAncestor(c)
	return w is not None and lib.Kit.IsA(w, DESC_WINDOW)


def _apply_desc(pane, pal):
	"""The description HTML is styled white by TipUtil, so it only gets a dark ground; light themes leave it native."""
	if pal['is_dark']:
		_set(pane, 'Opaque', True, 'isOpaque')
		_set(pane, 'Background', pal['tooltip_bg'])
		lib.Kit.Mark(pane, LAYER, pal['key'])
	else:
		_reset(pane)
		lib.Kit.Mark(pane, LAYER, None)


# ---- entry points ---------------------------------------------------------------------------------

def _apply_one(c, pal):
	k = _kind(c)
	if not k:
		return
	if k == 'rsta':
		_apply_rsta(c, pal)
	elif k == 'strip':
		_apply_strip(c, pal)
	elif k == 'jide':
		_apply_jide(c, pal)
	elif k == 'python':
		_apply_python(c, pal)
	elif k == 'completions':
		_apply_completions(c, pal)
	elif k == 'pane':
		kind = _console_kind(c)
		if kind is not None:
			_apply_console(c, kind, pal)
	elif k == 'html' and _in_desc_window(c):
		_apply_desc(c, pal)


def _revert_one(c):
	kit = lib.Kit
	if not isinstance(c, JComponent):
		return
	marked = kit.Marked(c, LAYER) is not None
	if marked:
		k = _kind(c)
		if k == 'rsta':
			_revert_rsta(c)
		elif k == 'python':
			_revert_python(c)
		elif k == 'pane':
			_revert_console(c)
		elif k == 'jide':
			c.repaint()
		kit.Mark(c, LAYER, None)
	_reset(c)


def _apply_tree(root, pal):
	kit = lib.Kit
	for c in kit.Walk(root):
		kit.Guard('edit apply', _apply_one, c, pal)


def _revert_tree(root):
	kit = lib.Kit
	for c in kit.Walk(root):
		kit.Guard('edit revert', _revert_one, c)


def ApplyTree(root, pal):
	"""Theme every editor surface under root (any Component, a Window included) with pal; again to switch themes."""
	if root is None or pal is None:
		return
	lib.Kit.OnEdt(lambda: _apply_tree(root, pal))


def RevertTree(root):
	"""Restore every editor surface under root to exactly what it was before ApplyTree; detach the listeners."""
	if root is None:
		return
	lib.Kit.OnEdt(lambda: _revert_tree(root))
