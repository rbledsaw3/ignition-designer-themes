# Renderers layer of the Designer theme: the cells of every JTree, JTable, JList and JComboBox (JIDE and Ignition
# subclasses included) and the listeners that hold the theme on hosts that re-assert native colours. Laf themes what
# UIResource colours reach; this layer covers what they cannot:
# - host colours: the selection colours always (one cell highlight for tree painter, list, table and wrappers; a dark
#   theme's bright selection is sunk), background, foreground and grid only where code set them. Plain Colors via
#   Kit.Set, so Laf's updateUI keeps them. A DefaultTableCellRenderer is never coloured: it inherits these.
# - renderer setters: DefaultTreeCellRenderer and PanelBasedTreeCellRenderer (project browser, tag browser, named
#   queries) snapshot their colours, so their text, background and border colours are set on the instance; Synthetica's
#   TreePainter takes the row highlight from the tree's IgnitionTreeSelectionBackground client property.
# - wrapping delegates, per host, only for the WRAP_* classes, which hard-set colours on every call (Color.BLACK text,
#   white cells) and which no Designer code casts back to their own class. Renderers that are cast back keep their
#   class and get setters or nothing: TagRenderer (TagBrowserTree.getTagRenderer, TagFrameTree.setProvider), the
#   PanelBasedTreeCellRenderer of StagingTree, DefaultTreeCellRenderer itself, AlarmListPanel's and JListHpr's list
#   renderers. A JIDE CheckBoxTree (Export / Import Project Resources) wraps the renderer it was given in its own
#   check-box renderer on every getCellRenderer, so there the wrapper replaces the actual renderer, never the outer one.
# - cell editors whose colours code set (non-UIResource): table and combo editor components.
# - holding: one keyed PropertyChangeListener per host re-themes a renderer, editor or colour code replaces later (it
#   becomes the original RevertTree restores), and one column-model listener per table re-wraps rebuilt columns.
# Originals go through Kit.Set/Kit.Reset, renderers included, so RevertTree puts back the identical object. Which
# objects and props this layer set is indexed in host client properties, so a reloaded module reverts what an earlier
# one applied. The autocomplete lists and their renderers belong to the Editors layer and are skipped.

from java.awt import Color
from java.beans import PropertyChangeListener
from java.lang import Class, Object, Runnable
from java.util import HashMap, HashSet, WeakHashMap
from javax.swing import (CellRendererPane, DefaultCellEditor, JComboBox, JComponent, JList, JTable, JTree,
	ListCellRenderer, SwingUtilities, UIManager)
from javax.swing.border import CompoundBorder, MatteBorder
from javax.swing.event import TableColumnModelListener
from javax.swing.plaf import UIResource
from javax.swing.table import DefaultTableCellRenderer, TableCellRenderer
from javax.swing.tree import DefaultTreeCellRenderer, TreeCellRenderer

LAYER = 'rend'
HOLD_KEY = 'rend.hold'
INDEX_KEY = 'designerThemes.rend.index'  # host: WeakHashMap object -> HashSet of the props this layer Kit.Set on it
DEFAULTS_KEY = 'designerThemes.rend.defaults'  # table: HashMap column class -> the default renderer a wrapper replaced
CPROPS_KEY = 'designerThemes.rend.cprops'  # host: HashMap client-property key -> original value
COLHOOK_KEY = 'designerThemes.rend.colhook'  # table: [TableColumnModelListener, the TableColumnModel it is on]
BUSY_KEY = 'designerThemes.rend.busy'
PENDING_KEY = 'designerThemes.rend.pending'
TREE_SELECTION = 'IgnitionTreeSelectionBackground'  # read by com.inductiveautomation.plaf.painter.TreePainter
DARK_SELECTION_MAX = 110.0  # a dark theme's cell highlight above this luma is sunk toward black (hotdog-stand's yellow)
SEL_CONTRAST = 2.2  # ... and further, to this luminance contrast with the cell, when the cell is bright enough to allow it
SEL_APART_MIN_CELL = 0.06  # (relative luminance of the cell above which a darker highlight can reach SEL_CONTRAST)

# Exact classes (never subclasses, which a caller could cast) that hard-set colours on every call: wrapped per host.
WRAP_TABLE = frozenset([
	'com.inductiveautomation.ignition.designer.tags.tree.ValueRenderer',  # the Tag Browser's Value column
	'com.inductiveautomation.ignition.designer.tags.tree.treetable.ValueRenderer',
	'com.inductiveautomation.ignition.designer.tags.tree.treetable.DataTypeRenderer',
	'com.inductiveautomation.ignition.designer.tags.tree.treetable.BadgeRenderer',
	'com.inductiveautomation.perspective.designer.binding.ExpressionField$ExpressionFieldTableCellRenderer',
	'com.inductiveautomation.ignition.designer.findreplace.SearchReplaceDialog$ResultsTableModel$Renderer',
	# Database Query Browser results: white / light grey rows and the edit-state pastels on every call
	'com.inductiveautomation.ignition.designer.querybrowser.ResultTableColumnResolver$ResultTableCellRenderer',
])
WRAP_HEADER = frozenset([
	'com.inductiveautomation.ignition.designer.tags.tree.treetable.HeaderRenderer',
	'com.inductiveautomation.ignition.client.util.gui.SimpleTreeTable$SimpleHeaderRenderer',
])
WRAP_LIST = frozenset([
	'com.inductiveautomation.plaf.ComboListCellRenderer',
	'com.inductiveautomation.perspective.designer.workspace.palette.FilterablePalette$FilterListCellRenderer',
	'com.inductiveautomation.perspective.designer.workspace.pageconfig.PagesConfigPanel$Renderer',
	'com.inductiveautomation.ignition.designer.gui.AbstractListMultiPageDialogPane$CellRenderer',
	# Gateway Event Scripts: the timer, message handler and other script lists (Color.BLACK / Color.GRAY per row)
	'com.inductiveautomation.ignition.designer.scripteditor.AbstractMultiScriptEditor$1',
	'com.inductiveautomation.ignition.designer.scripteditor.AbstractMultiExtensionFunctionScriptEditor$1',
])
WRAP_TREE = frozenset([
	'com.inductiveautomation.perspective.designer.workspace.palette.list.PaletteItem$CellRenderer',
	'com.inductiveautomation.ignition.designer.tags.tree.treetable.BadgeRenderer',
	# Export / Import Project Resources: Color.BLACK on every local resource row
	'com.inductiveautomation.ignition.designer.gui.import_export.ProjectTreeRenderer',
])
CHECKBOX_TREE = ('com.jidesoft.swing.CheckBoxTree',)
# The Editors layer's: the autocomplete list, its windows and the completion renderers.
EDITORS_OWNED = ('org.fife.ui.autocomplete.AutoCompletePopupWindow$PopupList',)
EDITORS_WINDOWS = ('org.fife.ui.autocomplete.AutoCompletePopupWindow', 'org.fife.ui.autocomplete.AutoCompleteDescWindow')
EDITORS_RENDERERS = ('org.fife.ui.autocomplete.DelegatingCellRenderer',
	'com.inductiveautomation.ignition.designer.gui.tools.autocomplete.CompletionListRenderer')

# Tree renderer setter -> role, and the UIManager key PanelBasedTreeCellRenderer snapshots it from in its constructor.
TREE_SETTERS = (
	('TextNonSelectionColor', 'text', 'Tree.textForeground'),
	('TextSelectionColor', 'sel_text', 'Tree.selectionForeground'),
	('BackgroundNonSelectionColor', 'cell', 'Tree.textBackground'),
	('BackgroundSelectionColor', 'sel', 'Tree.selectionBackground'),
	('BorderSelectionColor', 'focus', 'Tree.selectionBorderColor'),
)
UI_KEYS = dict([(p, k) for p, _, k in TREE_SETTERS])
# Renderers that read UIDefaults into a colour map once, in their constructor: map key -> UIManager key.
SNAPSHOT_MAPS = {
	'com.inductiveautomation.ignition.designer.tags.tree.ValueRenderer': (('default', 'Tree.textForeground'),
		('selected', 'Tree.selectionForeground'), ('background', 'Tree.textBackground'),
		('background-selected', 'Tree.selectionBackground')),
}
RENDERER_PROPS = ('CellRenderer', 'Renderer', 'DefaultRenderer', 'HeaderRenderer')
HOST_PROPS = {
	'tree': (('Background', 'cell'), ('Foreground', 'text')),
	'list': (('Background', 'cell'), ('Foreground', 'text'), ('SelectionBackground', 'sel'),
		('SelectionForeground', 'sel_text')),
	'table': (('Background', 'cell'), ('Foreground', 'text'), ('SelectionBackground', 'sel'),
		('SelectionForeground', 'sel_text'), ('GridColor', 'grid')),
	'combo': (),
}
EVENT_PROPS = {'background': 'Background', 'foreground': 'Foreground', 'selectionBackground': 'SelectionBackground',
	'selectionForeground': 'SelectionForeground', 'gridColor': 'GridColor'}
WATCHED = frozenset(['cellRenderer', 'renderer', 'model', 'columnModel', 'editor', 'editable'] + EVENT_PROPS.keys())

# Memo caches only, each bounded by themes, classes, colours or live borders; layer state lives on the components and
# in Kit. A border that comes out unchanged is never memoised: some renderers build a fresh border on every call.
_roles = {}
_kinds = {}
_checkbox = {}
_plains = {}
_mattes = {}  # (theme, insets, matte rgb, base rgb) -> the themed MatteBorder
_compounds = {}  # theme -> WeakHashMap original CompoundBorder -> themed copy (which never references the original)
_unselected = {}  # prop -> the accessible DefaultTableCellRenderer field


def _kit():
	return lib.Kit


# ---- colours -------------------------------------------------------------------------------------

def _luma(c):
	return 0.2126 * c.getRed() + 0.7152 * c.getGreen() + 0.0722 * c.getBlue()


def _chroma(c):
	"""Max minus min channel, 0-255: a hue that reads as colour (a dark theme's bluish grey stays neutral)."""
	return max(c.getRed(), c.getGreen(), c.getBlue()) - min(c.getRed(), c.getGreen(), c.getBlue())


def _plain(c):
	"""c as a plain Color (Laf's updateUI replaces UIResource ones), memoised per RGB."""
	if c is None or not isinstance(c, UIResource):
		return c
	rgb = c.getRGB()
	p = _plains.get(rgb)
	if p is None:
		p = _plains[rgb] = Color(rgb, True)
	return p


def _mix(a, b, t):
	return Color(
		int(round(a.getRed() + (b.getRed() - a.getRed()) * t)),
		int(round(a.getGreen() + (b.getGreen() - a.getGreen()) * t)),
		int(round(a.getBlue() + (b.getBlue() - a.getBlue()) * t)))


def _lum(c):
	"""WCAG relative luminance, 0-1."""
	def lin(v):
		v = v / 255.0
		return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
	return 0.2126 * lin(c.getRed()) + 0.7152 * lin(c.getGreen()) + 0.0722 * lin(c.getBlue())


def _contrast(a, b):
	la, lb = _lum(a), _lum(b)
	return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def _readable(fg, bg, gap=100):
	"""fg pushed toward white or black until it is at least gap luma away from bg."""
	target = Color.BLACK if _luma(bg) >= 128 else Color.WHITE
	out, t = fg, 0.0
	while abs(_luma(out) - _luma(bg)) < gap and t < 1.0:
		t += 0.1
		out = _mix(fg, target, t)
	return out


def Roles(pal):
	"""Cell colours for pal (Palette.Build): the same roles Laf maps the native cell colours to, except that a dark
	theme's bright selection is sunk toward black until it is dark enough not to glare and, on a cell bright enough to
	allow it, until it stands apart from the cell by luminance and not by hue alone (hotdog-stand's yellow on red)."""
	key = pal['key']
	r = _roles.get(key)
	if r is None:
		sel, sel_text = pal['selection_bg'], pal['selection_fg']
		if pal['is_dark'] and _luma(sel) > DARK_SELECTION_MAX:
			cell = pal['input']
			apart = _lum(cell) > SEL_APART_MIN_CELL
			t = 0.0
			while (_luma(sel) > DARK_SELECTION_MAX or (apart and _contrast(sel, cell) < SEL_CONTRAST)) and t < 1.0:
				t += 0.05
				sel = _mix(pal['selection_bg'], Color.BLACK, t)
			sel_text = _readable(pal['fg'], sel)
		r = {'key': key, 'dark': pal['is_dark'], 'cell': pal['input'], 'surface': pal['surface'], 'text': pal['fg'],
			'muted': pal['fg_muted'], 'sel': sel, 'sel_text': sel_text, 'hover': pal['hover'], 'grid': pal['border'],
			'focus': pal['focus']}
		_roles[key] = r
	return r


def _cell_bg(c, selected, R, base):
	"""Theme colour for the background a renderer just set, or None to leave it (unset, already themed, or dark)."""
	if selected:
		return R['sel']
	if c is None or c == base or _luma(c) < 150:
		return None
	return R['hover'] if _chroma(c) >= 40 else base


def _cell_fg(c, bg, selected, R):
	"""Theme colour for the foreground a renderer just set: greys become text roles, hues stay readable on bg."""
	if c is None or c in (R['text'], R['muted'], R['sel_text']):
		return None
	if _chroma(c) >= 60:
		out = _readable(c, bg, 80)
		return out != c and out or None
	if selected:
		return R['sel_text']
	return R['muted'] if 100 <= _luma(c) < 205 else R['text']  # Color.GRAY and Base800 mark disabled or inherited rows


def _host_color(c, role, R):
	"""Theme colour for a host colour code set (Laf cannot reach it): mapped from the native value, like Laf maps."""
	if c is None:
		return R[role]
	if role == 'text':
		return _cell_fg(c, R['cell'], False, R) or c
	L = _luma(c)
	if role == 'grid':
		return R['cell'] if L >= 240 else R['grid']
	if L < 150:
		return c
	if _chroma(c) >= 40:
		return R['hover']
	return R['cell'] if L >= 245 else R['surface']


def _themed_border(b, R, base):
	"""b with every light MatteBorder colour (SimpleTreeTable's 8 px Color.WHITE, a grid line) mapped; b itself when
	nothing changes. A themed MatteBorder is shared per insets and colours, a themed CompoundBorder is kept per original
	(weakly); an unchanged border is not remembered at all."""
	if isinstance(b, CompoundBorder):
		o, i = b.getOutsideBorder(), b.getInsideBorder()
		to, ti = _themed_border(o, R, base), _themed_border(i, R, base)
		if to is o and ti is i:
			return b
		memo = _compounds.get(R['key'])
		if memo is None:
			memo = _compounds[R['key']] = WeakHashMap()
		out = memo.get(b)
		if out is None or out.getOutsideBorder() is not to or out.getInsideBorder() is not ti:
			out = CompoundBorder(to, ti)
			memo.put(b, out)
		return out
	if not isinstance(b, MatteBorder) or b.getTileIcon() is not None:
		return b
	c = b.getMatteColor()
	if c is None or _luma(c) < 150 or _chroma(c) >= 40:
		return b
	ins = b.getBorderInsets()
	key = (R['key'], ins.top, ins.left, ins.bottom, ins.right, c.getRGB(), base.getRGB())
	out = _mattes.get(key)
	if out is None:
		out = _mattes[key] = MatteBorder(ins, base if _luma(c) >= 245 else R['grid'])
	return out


# ---- bookkeeping ---------------------------------------------------------------------------------

def _index(host, create=True):
	m = host.getClientProperty(INDEX_KEY)
	if m is None and create:
		m = WeakHashMap()
		host.putClientProperty(INDEX_KEY, m)
	return m


def _is_checkbox_tree(c):
	jc = _kit().JavaClass(c)
	hit = _checkbox.get(jc)
	if hit is None:
		hit = _checkbox[jc] = isinstance(c, JTree) and _kit().IsA(c, CHECKBOX_TREE)
	return hit


def _getter(obj, prop):
	"""The getter that answers what set<prop> was given: a JIDE CheckBoxTree's getCellRenderer hands out its check-box
	renderer around that one (setting it back would make it delegate to itself), getActualCellRenderer the one itself."""
	if prop == 'CellRenderer' and _is_checkbox_tree(obj):
		return 'getActualCellRenderer'
	return 'get' + prop


def _unselected_field(prop):
	"""DefaultTableCellRenderer's private unselectedForeground / unselectedBackground, made accessible (memo)."""
	f = _unselected.get(prop)
	if f is None:
		f = _unselected[prop] = DefaultTableCellRenderer.getDeclaredField('unselected' + prop)
		f.setAccessible(True)
	return f


def _put(host, obj, prop, value):
	"""Kit.Set(obj, prop, value) once (first capture wins), plain sets after that; recorded in host's index. A
	DefaultTableCellRenderer is coloured for this paint only: its setForeground / setBackground also store the colour as
	its unselected colour, which it would keep (and a revert would pin) after the wrapper is gone, while the renderer it
	serves sets its colours again on every call anyway."""
	if prop in ('Foreground', 'Background') and isinstance(obj, DefaultTableCellRenderer):
		field = _unselected_field(prop)
		kept = field.get(obj)
		getattr(obj, 'set' + prop)(value)
		field.set(obj, kept)
		return
	index = _index(host)
	props = index.get(obj)
	getter = _getter(obj, prop)
	if props is None or not props.contains(prop):
		_kit().Set(obj, prop, value, getter, owner=host)
		if props is None:
			props = HashSet()
			index.put(obj, props)
		props.add(prop)
	else:
		cur = getattr(obj, getter)()
		if cur != value or isinstance(cur, UIResource) != isinstance(value, UIResource):  # Color equality ignores that
			getattr(obj, 'set' + prop)(value)


def _forget(host, obj, prop):
	"""obj's current prop becomes its original (someone else set it after ApplyTree): Kit forgets what it remembered."""
	kit = _kit()
	had, _ = kit.Remembered(obj, prop, owner=host)
	if had:
		current = getattr(obj, _getter(obj, prop))()
		kit.Reset(obj, prop, owner=host)
		getattr(obj, 'set' + prop)(current)
	index = _index(host, False)
	props = index.get(obj) if index is not None else None
	if props is not None and props.contains(prop):  # Jython gives java.util.Set Python's raising remove()
		props.remove(prop)


def _cprop(host, key, value):
	"""putClientProperty with the original remembered once in host's CPROPS_KEY map."""
	m = host.getClientProperty(CPROPS_KEY)
	if m is None:
		m = HashMap()
		host.putClientProperty(CPROPS_KEY, m)
	if not m.containsKey(key):
		m.put(key, host.getClientProperty(key))
	host.putClientProperty(key, value)


def _wrapper(r):
	return r is not None and getattr(r, 'designerThemesRend', False)


def _name(obj):
	return _kit().ClassName(obj)


# ---- wrapping delegates --------------------------------------------------------------------------

def _recolor(w, c, selected):
	"""Rewrite what the wrapped renderer just set on c (and on c's opaque children) to the theme roles."""
	host = w.host
	if host is None or not isinstance(c, JComponent):
		return
	R = w.roles
	base = w.base == 'cell' and _plain(host.getBackground()) or R[w.base]
	border = c.getBorder()
	themed = _themed_border(border, R, base)
	if themed is not border:
		_put(host, c, 'Border', themed)
	stack = [(c, True)]
	while stack:
		comp, root = stack.pop()
		bg = comp.getBackground()
		if root or comp.isOpaque():
			new = _cell_bg(bg, selected, R, base)
			if new is not None:
				_put(host, comp, 'Background', new)
				bg = new
		cur = comp.getForeground()
		fg = _cell_fg(cur, bg or base, selected, R)
		if fg is None and isinstance(cur, UIResource):
			fg = _plain(cur)  # Synth paints a UIResource foreground in its style's colour (Synthetica's combo list text)
		if fg is not None:
			_put(host, comp, 'Foreground', fg)
		for k in _kit().Children(comp):
			if isinstance(k, JComponent):
				stack.append((k, False))


class _TableCells(TableCellRenderer):
	"""Per-host wrapper of a table cell or header renderer that hard-sets light colours."""
	designerThemesRend = True

	def __init__(self, inner, roles, host, base='cell'):
		self.inner = inner
		self.roles = roles
		self.host = host
		self.base = base

	def getTableCellRendererComponent(self, table, value, selected, focused, row, col):
		c = self.inner.getTableCellRendererComponent(table, value, selected, focused, row, col)
		_kit().Guard('rend table cell', _recolor, self, c, selected and self.base == 'cell')
		return c


class _ListCells(ListCellRenderer):
	"""Per-host wrapper of a list or combo renderer that hard-sets light colours. Index -1 (a combo's own display) is
	left to the combo's layers."""
	designerThemesRend = True

	def __init__(self, inner, roles, host):
		self.inner = inner
		self.roles = roles
		self.host = host
		self.base = 'cell'

	def getListCellRendererComponent(self, lst, value, index, selected, focused):
		c = self.inner.getListCellRendererComponent(lst, value, index, selected, focused)
		if index >= 0:
			_kit().Guard('rend list cell', _recolor, self, c, selected)
		return c


class _TreeCells(TreeCellRenderer):
	"""Per-host wrapper of a tree renderer that hard-sets light colours (WRAP_TREE only: other trees are cast back)."""
	designerThemesRend = True

	def __init__(self, inner, roles, host):
		self.inner = inner
		self.roles = roles
		self.host = host
		self.base = 'cell'

	def getTreeCellRendererComponent(self, tree, value, selected, expanded, leaf, row, focused):
		c = self.inner.getTreeCellRendererComponent(tree, value, selected, expanded, leaf, row, focused)
		_kit().Guard('rend tree cell', _recolor, self, c, selected)
		return c


# ---- per kind ------------------------------------------------------------------------------------

def _kind(c):
	jc = _kit().JavaClass(c)  # c.getClass() raises on the Tag Browser's TagFrameTree
	k = _kinds.get(jc)
	if k is None:
		k = ''
		if isinstance(c, JTree):
			k = 'tree'
		elif isinstance(c, JTable):
			k = 'table'
		elif isinstance(c, JComboBox):
			k = 'combo'
		elif isinstance(c, JList):
			k = 'list'
		if k and _kit().IsA(c, EDITORS_OWNED):
			k = ''
		_kinds[jc] = k
	return k


def _skipped(c):
	"""True for a host the layer must not touch: renderer parts (under a CellRendererPane) and the Editors layer's."""
	p = c.getParent()
	while p is not None:
		if isinstance(p, CellRendererPane):
			return True
		p = p.getParent()
	w = SwingUtilities.getWindowAncestor(c)
	return w is not None and _kit().IsA(w, EDITORS_WINDOWS)


def _host_colors(host, kind, R):
	"""Selection colours always (the cell highlight must match the tree painter's and the wrappers'); the others only
	where code set them, mapped from the value before ApplyTree (UIResource ones are Laf's)."""
	kit = _kit()
	for prop, role in HOST_PROPS[kind]:
		if role in ('sel', 'sel_text'):
			_put(host, host, prop, R[role])
			continue
		had, orig = kit.Remembered(host, prop)
		cur = getattr(host, 'get' + prop)()
		if had or (cur is not None and not isinstance(cur, UIResource)):
			value = _host_color(orig if had else cur, role, R)
			if had or value != cur:
				_put(host, host, prop, value)


def _setters(host, r, R):
	"""DefaultTreeCellRenderer-style colour setters on r (its unselected background is the host's own colour)."""
	if not (hasattr(r, 'setTextNonSelectionColor') and hasattr(r, 'setBackgroundSelectionColor')):
		return
	for prop, role, _ in TREE_SETTERS:
		value = R[role]
		if role == 'cell':
			value = _plain(host.getBackground()) or value
		_put(host, r, prop, value)


def _tree_renderer(tree, r, R, outer=True):
	"""Setters on r, and a wrapper when r is the tree's own WRAP_TREE renderer. On a JIDE CheckBoxTree r is the
	check-box renderer it builds around the actual one: the actual renderer is themed (and wrapped through
	setCellRenderer, which the check-box renderer then delegates to); the outer one is never wrapped."""
	if r is None:
		return
	if _wrapper(r):
		r.roles = R
		_setters(tree, r.inner, R)  # a theme switch: the wrapped renderer paints its selection from its setters
		return
	if outer and _is_checkbox_tree(tree):
		actual = tree.getActualCellRenderer()
		if actual is not r:
			_tree_renderer(tree, actual, R)
			return
	actual = getattr(r, 'getActualTreeRenderer', None)
	if callable(actual):
		_tree_renderer(tree, actual(), R, False)
	_setters(tree, r, R)
	if outer and _name(r) in WRAP_TREE:
		_put(tree, tree, 'CellRenderer', _TreeCells(r, R, tree))


def _apply_tree(tree, R):
	_host_colors(tree, 'tree', R)
	_cprop(tree, TREE_SELECTION, R['sel'])
	_tree_renderer(tree, tree.getCellRenderer(), R)


def _list_renderer(host, prop, r, R):
	"""prop is 'CellRenderer' (JList) or 'Renderer' (JComboBox)."""
	if r is None or _name(r) in EDITORS_RENDERERS or getattr(r, 'designerThemesEdit', False):
		return
	if _wrapper(r):
		if r.host is host:
			r.roles = R
		return  # else a combo's wrapper on that combo's popup list: the combo owns it
	if _name(r) in WRAP_LIST:
		_put(host, host, prop, _ListCells(r, R, host))
	else:
		_setters(host, r, R)  # PanelBasedTreeCellRenderer also renders lists


def _apply_list(lst, R):
	_host_colors(lst, 'list', R)
	_list_renderer(lst, 'CellRenderer', lst.getCellRenderer(), R)


def _editor_comp(host, comp, R):
	"""An editor component's colours, where code set them (Laf re-themes UIResource ones when it is added)."""
	if not isinstance(comp, JComponent):
		return
	kit = _kit()
	for prop, role in (('Background', 'cell'), ('Foreground', 'text')):
		had, _ = kit.Remembered(comp, prop)
		cur = getattr(comp, 'get' + prop)()
		if had or (cur is not None and not isinstance(cur, UIResource)):
			_put(host, comp, prop, R[role])


def _apply_combo(combo, R):
	_list_renderer(combo, 'Renderer', combo.getRenderer(), R)
	editor = combo.getEditor()
	if editor is not None and combo.isEditable():
		_editor_comp(combo, editor.getEditorComponent(), R)


def _registered_at(table, cls, r):
	"""The class whose JTable default-renderer entry yields r for cls (JTable.getDefaultRenderer walks superclasses,
	interfaces fall back to Object)."""
	k = cls
	while k is not None and k is not Object:
		up = Class.getSuperclass(k)
		if up is None:
			up = Object
		if table.getDefaultRenderer(up) is not r:
			return k
		k = up
	return Object


def _table_default(table, cls, R):
	r = table.getDefaultRenderer(cls)
	if r is None:
		return
	if _wrapper(r):
		r.roles = R
		return
	if _name(r) not in WRAP_TABLE:
		return
	k = _registered_at(table, cls, r)
	m = table.getClientProperty(DEFAULTS_KEY)
	if m is None:
		m = HashMap()
		table.putClientProperty(DEFAULTS_KEY, m)
	if not m.containsKey(k):
		m.put(k, r)
	table.setDefaultRenderer(k, _TableCells(r, R, table))


def _table_columns(table, R):
	cm = table.getColumnModel()
	for i in range(cm.getColumnCount()):
		col = cm.getColumn(i)
		cls = table.getColumnClass(i)
		r = col.getCellRenderer()
		if r is None:
			_table_default(table, cls, R)
		elif _wrapper(r):
			r.roles = R
		elif _name(r) in WRAP_TABLE:
			_put(table, col, 'CellRenderer', _TableCells(r, R, table))
		hr = col.getHeaderRenderer()
		if _wrapper(hr):
			hr.roles = R
		elif hr is not None and _name(hr) in WRAP_HEADER:
			_put(table, col, 'HeaderRenderer', _TableCells(hr, R, table, 'surface'))
		editor = col.getCellEditor() or table.getDefaultEditor(cls)
		if isinstance(editor, DefaultCellEditor):
			_editor_comp(table, editor.getComponent(), R)
	header = table.getTableHeader()
	if header is not None:
		hr = header.getDefaultRenderer()
		if _wrapper(hr):
			hr.roles = R
		elif hr is not None and _name(hr) in WRAP_HEADER:
			_put(table, header, 'DefaultRenderer', _TableCells(hr, R, table, 'surface'))
		header.repaint()


def _apply_table(table, R):
	_host_colors(table, 'table', R)
	_table_columns(table, R)
	_hook_columns(table)


# ---- holding the theme ---------------------------------------------------------------------------

class _Later(Runnable):
	def __init__(self, fn, arg):
		self.fn = fn
		self.arg = arg

	def run(self):
		_kit().Guard('rend later', self.fn, self.arg)


class _Hold(PropertyChangeListener):
	"""Re-themes a host when a renderer, model, column model, editor or one of its colours is replaced after ApplyTree;
	the replacement becomes the original RevertTree restores. Reads the theme from the host's mark, so a listener left
	by an earlier module instance keeps working."""
	designerThemesRend = True

	def __init__(self, host):
		self.host = host

	def propertyChange(self, event):
		if event.getPropertyName() in WATCHED:
			_kit().Guard('rend hold', _held, self.host, event)

	def toString(self):
		return 'designerThemes.rend.hold'


class _Columns(TableColumnModelListener):
	"""Re-wraps a table's columns after they are rebuilt (a model reload recreates them with the original renderers)."""
	designerThemesRend = True

	def __init__(self, table):
		self.table = table

	def columnAdded(self, event):
		_kit().Guard('rend columns', _later_refresh, self.table)

	def columnRemoved(self, event):
		pass

	def columnMoved(self, event):
		pass

	def columnMarginChanged(self, event):
		pass

	def columnSelectionChanged(self, event):
		pass

	def toString(self):
		return 'designerThemes.rend.columns'


def _later_refresh(table):
	"""Once per EDT tick: re-apply a marked table's columns after the code that rebuilt them has finished."""
	if _kit().Marked(table, LAYER) is None or table.getClientProperty(PENDING_KEY):
		return
	table.putClientProperty(PENDING_KEY, True)
	SwingUtilities.invokeLater(_Later(_refresh_table, table))


def _refresh_table(table):
	table.putClientProperty(PENDING_KEY, None)
	key = _kit().Marked(table, LAYER)
	if key is None:
		return
	R = Roles(lib.Palette.Build(key))
	_busy(table, lambda: (_table_columns(table, R), _hook_columns(table)))
	table.repaint()


def _hook_columns(table):
	"""One _Columns listener on the table's current column model (moved when the model is replaced)."""
	cm = table.getColumnModel()
	hook = table.getClientProperty(COLHOOK_KEY)
	if hook is not None:
		if hook[1] is cm:
			return
		_unhook_columns(table)
	if cm is None:
		return
	listener = _Columns(table)
	cm.addColumnModelListener(listener)
	table.putClientProperty(COLHOOK_KEY, [listener, cm])


def _unhook_columns(table):
	hook = table.getClientProperty(COLHOOK_KEY)
	if hook is not None:
		_kit().Guard('rend unhook', hook[1].removeColumnModelListener, hook[0])
		table.putClientProperty(COLHOOK_KEY, None)


def _busy(host, fn):
	host.putClientProperty(BUSY_KEY, True)
	try:
		return fn()
	finally:
		host.putClientProperty(BUSY_KEY, None)


def _held(host, event):
	if host.getClientProperty(BUSY_KEY):
		return
	key = _kit().Marked(host, LAYER)
	if key is None:
		return
	name = event.getPropertyName()
	new = event.getNewValue()
	kind = _kind(host)
	if name in ('model', 'columnModel'):
		if kind == 'table':
			_later_refresh(host)
		return
	if (name in ('cellRenderer', 'renderer') and (new is None or _wrapper(new))) or (name == 'editor' and new is None):
		return
	R = Roles(lib.Palette.Build(key))
	_busy(host, lambda: _reassert(host, kind, name, new, R))
	host.repaint()


def _reassert(host, kind, name, new, R):
	"""What code installed after ApplyTree becomes the original RevertTree restores; then it is themed like ApplyTree
	would. A UIResource colour is a LAF install (Laf's to theme), except the selection, which is always this layer's."""
	if name in ('cellRenderer', 'renderer'):
		prop = kind == 'combo' and 'Renderer' or 'CellRenderer'
		_forget(host, host, prop)
		if kind == 'tree':
			_tree_renderer(host, new, R)
		else:
			_list_renderer(host, prop, new, R)
	elif name in ('editor', 'editable'):
		editor = kind == 'combo' and host.getEditor() or None  # a JTree fires 'editable' too
		if editor is not None and host.isEditable():
			_editor_comp(host, editor.getEditorComponent(), R)
	else:
		prop = EVENT_PROPS[name]
		role = dict(HOST_PROPS.get(kind, ())).get(prop)
		if role is None:
			return
		if role in ('sel', 'sel_text'):
			if new != R[role]:
				_forget(host, host, prop)
				_put(host, host, prop, R[role])
		elif new is not None and not isinstance(new, UIResource):
			_forget(host, host, prop)
			value = _host_color(new, role, R)
			if value != new:
				_put(host, host, prop, value)


# ---- apply / revert ------------------------------------------------------------------------------

APPLY = {'tree': _apply_tree, 'list': _apply_list, 'table': _apply_table, 'combo': _apply_combo}


def _apply_one(c, R):
	kind = _kind(c)
	if not kind or _skipped(c):
		return
	_busy(c, lambda: APPLY[kind](c, R))
	_kit().Listen(c, HOLD_KEY, _Hold(c))
	_kit().Mark(c, LAYER, R['key'])
	c.repaint()


def _reread(entries):
	"""After the revert pass and Laf.Revert: a PanelBasedTreeCellRenderer, or a renderer with a SNAPSHOT_MAPS colour map,
	built while a theme was active snapshotted themed UIDefaults, so a UIResource original is read again from UIManager;
	a no-op for one built before, and skipped while Laf is still applied (a piece reverted under an active theme keeps
	its exact original)."""
	laf = getattr(lib, 'Laf', None)
	if laf is not None and laf.IsApplied():
		return
	for obj, prop in entries:
		if prop is None:
			colors = obj.getColors()
			for key, ui_key in SNAPSHOT_MAPS.get(_name(obj), ()):
				old, value = colors.get(key), UIManager.getColor(ui_key)
				if isinstance(old, UIResource) and value is not None and old != value:
					colors.put(key, value)
			continue
		value = UIManager.getColor(UI_KEYS[prop])
		if value is not None and getattr(obj, 'get' + prop)() != value:
			getattr(obj, 'set' + prop)(value)


def _snapshot_map(obj, prop, reread):
	"""Queue the colour map of the renderer obj holds again (after its wrapper came off) for _reread."""
	r = getattr(obj, _getter(obj, prop))()
	if r is not None and not _wrapper(r) and _name(r) in SNAPSHOT_MAPS:
		reread.append((r, None))


def _restore_renderer(obj, prop, host):
	"""Put the original renderer back while obj still holds this layer's wrapper; a renderer code installed since stays
	(no event reached the hold for a TableColumn or a table default) and Kit forgets the original."""
	current = getattr(obj, _getter(obj, prop))()
	_kit().Reset(obj, prop, owner=host)
	if not _wrapper(current):
		getattr(obj, 'set' + prop)(current)


def _revert_one(c):
	kit = _kit()
	kit.Unlisten(c, HOLD_KEY)
	_unhook_columns(c)
	index = c.getClientProperty(INDEX_KEY)
	defaults = c.getClientProperty(DEFAULTS_KEY)
	cprops = c.getClientProperty(CPROPS_KEY)
	reread = []

	def restore():
		entries = []
		if index is not None:
			entries = [(e.getKey(), list(e.getValue())) for e in list(index.entrySet()) if e.getKey() is not None]
		for obj, props in entries:  # renderers first, so no wrapper paints after its colours are back
			for prop in props:
				if prop in RENDERER_PROPS:
					kit.Guard('rend reset %s' % prop, _restore_renderer, obj, prop, c)
					kit.Guard('rend snapshot map', _snapshot_map, obj, prop, reread)
		if defaults is not None:
			for e in list(defaults.entrySet()):
				if _wrapper(c.getDefaultRenderer(e.getKey())):
					kit.Guard('rend default renderer', c.setDefaultRenderer, e.getKey(), e.getValue())
		for obj, props in entries:
			for prop in props:
				if prop in RENDERER_PROPS:
					continue
				had, orig = kit.Remembered(obj, prop, owner=c)
				if had and prop in UI_KEYS and isinstance(orig, UIResource) and not isinstance(obj, DefaultTreeCellRenderer):
					reread.append((obj, prop))
				kit.Guard('rend reset %s' % prop, kit.Reset, obj, prop, c)
		if cprops is not None:
			for e in list(cprops.entrySet()):
				c.putClientProperty(e.getKey(), e.getValue())
	_busy(c, restore)
	for k in (INDEX_KEY, DEFAULTS_KEY, CPROPS_KEY, PENDING_KEY):
		c.putClientProperty(k, None)
	kit.Mark(c, LAYER, None)
	if reread:
		SwingUtilities.invokeLater(_Later(_reread, reread))
	c.repaint()


def _touched(c):
	return (_kit().Marked(c, LAYER) is not None or c.getClientProperty(INDEX_KEY) is not None
		or c.getClientProperty(COLHOOK_KEY) is not None or c.getClientProperty(DEFAULTS_KEY) is not None)


def _apply_tree_root(root, pal):
	kit = _kit()
	R = Roles(pal)
	for c in kit.Walk(root):
		if isinstance(c, JComponent) and _kind(c):
			kit.Guard('rend apply %s' % kit.ClassName(c), _apply_one, c, R)


def _revert_tree_root(root):
	kit = _kit()
	for c in kit.Walk(root):
		if isinstance(c, JComponent) and _touched(c):
			kit.Guard('rend revert %s' % kit.ClassName(c), _revert_one, c)


def ApplyTree(root, pal):
	"""Theme every tree, table, list and combo cell under root (any Component, a Window included) with pal (Palette.Build);
	again to switch themes. Runs on the EDT; never raises."""
	if root is None or pal is None:
		return
	_kit().OnEdt(lambda: _kit().Guard('Renderers.ApplyTree', _apply_tree_root, root, pal))


def RevertTree(root):
	"""Put back every renderer object, colour and client property this layer changed under root; detach its listeners."""
	if root is None:
		return
	_kit().OnEdt(lambda: _kit().Guard('Renderers.RevertTree', _revert_tree_root, root))
