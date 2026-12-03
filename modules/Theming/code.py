# Theming: the Designer theming entry point.
#
# Owns the public API, three buttons appended to the Designer's main toolbar (theme menu, repaint, default theme), the
# environment (menu bar colour and a status-bar field), the one AWT listener that themes UI created while a theme is
# active, and the order the paint layers run in: each layer's global Apply (Laf's, and any other layer that defines
# one) and then Laf, Components, Renderers, Editors, Canvas, Icons .ApplyTree per window; the reverse to revert, the
# globals after the windows and Laf.Revert last.
#
# Usage (Script Console, after `import designerthemes`):
#   designerthemes.lib.Theming.Install()          # toolbar buttons, listener, env bar and field; safe to repeat
#   designerthemes.lib.Theming.Apply('dracula')   # same as picking it from the toolbar's theme menu
#   designerthemes.lib.Theming.Repaint()          # theme every window again, for one that came up half themed
#   designerthemes.lib.Theming.Revert()           # the default look; the env bar keeps its colour
#
# Environment: Install(name) colours the menu bar with ENV_COLORS[name] for the first Designer open on that environment
# on this machine, and with that colour's hue turned a step for each further Designer. ENV_COLORS is lib.Environments.COLORS,
# which build.py fills in. The count is one lock file per slot in the temp folder, held for the life of the Designer's
# JVM, so a closed Designer frees its slot and a crashed one cannot keep it.
#
# Every public entry point runs on the EDT (invokeAndWait from the Script Console, which is off it), except Laf.Apply
# when Apply is called off the EDT: Laf prepares the theme's images on the calling thread and only swaps them on the
# EDT, so a theme's first Apply does not freeze the Designer for the pixel work. Designer-lifetime state is kept in
# lib.Kit.State() under shell.*, so it outlives a reload of these modules; a re-Install after one
# replaces the listener, the buttons and the field instead of adding second ones.

import threading
import traceback

from java.awt import AWTEvent, Color, Image, Insets, Toolkit, Window
from java.awt.event import ActionListener, AWTEventListener, AWTEventListenerProxy, ContainerEvent, HierarchyEvent, \
	HierarchyListener, WindowEvent
from java.io import File, RandomAccessFile
from java.nio.channels import OverlappingFileLockException
from java.lang import InterruptedException, System, Thread, ThreadDeath, Throwable, VirtualMachineError
from java.util import Collections, IdentityHashMap, WeakHashMap
from java.util.concurrent.locks import ReentrantLock
from javax.swing import AbstractAction, Action, ButtonGroup, CellRendererPane, ImageIcon, JLabel, JMenu, JPopupMenu, \
	JRadioButtonMenuItem, SwingUtilities
from javax.swing.border import AbstractBorder

MARKER = 'designerThemes.shell'
ACTIVE = 'shell.active'
ENV = 'shell.env'
SLOT = 'shell.slot'  # [env, slot index, FileChannel, FileLock] of this Designer's environment slot
FIELD = 'shell.envField'  # the status-bar label naming the environment
TOOLS = 'shell.tools'  # the separator and buttons this module appended to the main toolbar
LISTENER = 'shell.listener'
BUSY = 'shell.busy'  # lock: toolbar actions run one at a time, off the EDT
DETACHED = 'shell.detached'
DESIGNER_CLASSNAME = 'IgnitionDesigner'
HEAVY_POPUP = 'javax.swing.Popup$HeavyWeightWindow'
LAYERS = ('Laf', 'Components', 'Renderers', 'Editors', 'Canvas', 'Icons')
ENV_COLORS = lib.Environments.COLORS  # environment name -> menu bar colour, filled in by build.py
# Hue turned per further Designer on the same environment (a fraction of the colour wheel).
ENV_HUE_STEP = 0.06
ENV_SLOTS = 10
# The Designer's main toolbar (IgnitionDesigner registers it with its DockableBarManager under this key) and the
# glyphs in designer.jar the three buttons show, scaled to the toolbar's 16 px.
MAIN_TOOLBAR = 'main'
GLYPH = '/images/glyphicons/glyphicons_%s.png'
TOOL_GLYPHS = {'themes': '234_brush', 'repaint': '081_refresh', 'reset': '057_history'}
TOOL_TIPS = {'themes': 'Designer theme', 'repaint': 'Repaint the current theme on every window',
	'reset': 'Default theme'}
TOOL_ICON = 16
MENU_GROUPS = [
	('Retro Themes', ['amber-term', 'borland', 'c64', 'dos', 'hotdog-stand', 'zenburn']),
	('Light Themes', ['atom-one-light', 'github-light', 'gruvbox-light', 'mellow', 'morning', 'solarized-light',
		'tomorrow', 'vscode-light', 'xcode']),
	('Dark Themes', ['arnulf', 'dracula', 'gruvbox-dark', 'holi', 'monokai-google', 'night-owl', 'rosepine', 'skeletor',
		'solarized-atom', 'synthwave84', 'vercel']),
]

_layers = {}
_warned = set()


# ---- public API ---------------------------------------------------------------------------------------------------
def Install(env=None):
	"""The toolbar buttons, exactly one shell listener, the environment's menu bar colour and status-bar field. env is
	an ENV_COLORS key in any case (None: no environment). Repeat- and reload-safe."""
	_edt('Install', _install, env)


def SetEnvironment(env):
	"""An ENV_COLORS key in any case, stored upper-case; anything else is ignored. ColorMyMenu() paints it."""
	_edt('SetEnvironment', _set_env, env)


def Environment():
	"""(name, Color) of this Designer's environment as shown (its name, with a number for a further Designer), or None."""
	return _edt('Environment', _env_look)


def ColorMyMenu():
	"""Menu bar in this Designer's environment colour, with black or white menu text, whichever reads better on it."""
	_edt('ColorMyMenu', _color_menu)


def Repaint():
	"""Theme every window again with the active theme (for a window that came up half themed) and repaint the env bar."""
	_edt('Repaint', _repaint)


def Apply(theme_key):
	"""Activate a theme everywhere; None or 'native' reverts, an unknown key falls back (Palette.ThemeKey)."""
	if SwingUtilities.isEventDispatchThread() or _native(theme_key):
		return _edt('Apply', _apply, theme_key)
	key = _edt('Apply', _begin, theme_key)
	pal = _palette().Build(key)
	_call('Laf', 'Apply', pal)
	_edt('Apply', _finish, key, pal)


def Revert():
	"""Back to the native look everywhere and stop theming new UI."""
	_edt('Revert', _revert)


def ApplyTree(root, theme_key=None):
	"""Theme one subtree (a Window included) with the active theme, or with theme_key."""
	_edt('ApplyTree', _apply_tree, root, theme_key)


def RevertTree(root):
	"""Revert one subtree; works on a detached piece after Revert() too."""
	_edt('RevertTree', _revert_tree, root)


# ---- plumbing -----------------------------------------------------------------------------------------------------
def _kit():
	return lib.Kit


def _palette():
	return lib.Palette


def _edt(what, fn, *args):
	"""fn(*args) on the EDT: directly when already there, else invokeAndWait so the caller sees completion and errors."""
	if SwingUtilities.isEventDispatchThread():
		return fn(*args)
	box = [None, None]

	def run():
		try:
			box[0] = fn(*args)
		except InterruptedException:
			raise
		except (Exception, Throwable) as e:
			_kit().LOG.warn('%s failed on the EDT: %s\n%s' % (what, e, traceback.format_exc()))
			box[1] = e
	SwingUtilities.invokeAndWait(run)
	if box[1] is not None:
		raise box[1]
	return box[0]


def _guard(what, fn, *args):
	"""fn(*args); a failure is swallowed so one layer cannot stop a pass: the first per `what` is logged at warn, the rest
	at debug (the listener would otherwise repeat it for every subtree the Designer adds)."""
	try:
		return fn(*args)
	except (InterruptedException, VirtualMachineError, ThreadDeath):
		raise
	except (Exception, Throwable) as e:
		log = what in _warned and _kit().LOG.debug or _kit().LOG.warn
		_warned.add(what)
		log('%s failed: %s\n%s' % (what, e, traceback.format_exc()))


def _designer():
	"""The live IgnitionDesigner frame: a disposed one stays in Window.getWindows(), so only a displayable one counts."""
	for w in Window.getWindows():
		if w is not None and w.isDisplayable() and w.__class__.__name__ == DESIGNER_CLASSNAME:
			return w
	return _kit().FindDesigner()


def _layer(name, fn, optional=False):
	"""Callable fn of layer module lib.<name>, or None (logged once) when the module is missing,
	fails to load or lacks fn (not logged for an optional fn). A reload of these modules reloads this one too, so the cache lives
	exactly as long as its answer."""
	if name not in _layers:
		mod = None
		try:
			mod = getattr(lib, name)
		except InterruptedException:
			raise
		except (Exception, Throwable) as e:
			_kit().LOG.warn('layer %s unavailable, skipped: %s' % (name, e))
		_layers[name] = mod
	f = _layers[name] is not None and getattr(_layers[name], fn, None) or None
	if callable(f):
		return f
	if _layers[name] is not None and not optional and (name, fn) not in _warned:
		_warned.add((name, fn))
		_kit().LOG.warn('layer %s has no %s, skipped' % (name, fn))
	return None


def _call(name, fn, *args):
	f = _layer(name, fn, fn in ('Apply', 'Revert') and name != 'Laf')
	if f is not None:
		_guard('%s.%s' % (name, fn), f, *args)


def _native(theme_key):
	return theme_key is None or theme_key == '' or theme_key == 'native'


def _apply_layers(root, pal):
	for name in LAYERS:
		_call(name, 'ApplyTree', root, pal)


def _revert_layers(root):
	for name in reversed(LAYERS):
		_call(name, 'RevertTree', root)


def _tree_root(root):
	"""A heavyweight popup shell is never themed itself (Synthetica keeps it translucent); its root pane is."""
	if isinstance(root, Window) and _kit().ClassName(root) == HEAVY_POPUP:
		return root.getRootPane()
	return root


def _roots():
	"""Every displayable window as a subtree root, in Window.getWindows() order."""
	return [_tree_root(w) for w in Window.getWindows() if w is not None and w.isDisplayable()]


def _detached(state):
	"""Weak set of subtrees and windows that left the window tree while a theme was active (a closed or auto-hidden JIDE
	panel, a disposed dialog): no window pass reaches them, so Revert reverts the ones still detached."""
	m = state.get(DETACHED)
	if m is None:
		state.putIfAbsent(DETACHED, Collections.synchronizedMap(WeakHashMap()))
		m = state.get(DETACHED)
	return m


def _inside_excluded(c):
	"""True when c or an ancestor is a design canvas (Kit.IsExcluded): never themed, whoever asks."""
	kit = _kit()
	while c is not None:
		if kit.IsExcluded(c):
			return True
		c = c.getParent()
	return False


# ---- apply / revert -----------------------------------------------------------------------------------------------
def _apply(theme_key):
	if _native(theme_key):
		return _revert()
	key = _begin(theme_key)
	pal = _palette().Build(key)
	_call('Laf', 'Apply', pal)
	_finish(key, pal)


def _begin(theme_key):
	"""The palette key to apply; the listener goes quiet, since the window passes theme everything it would catch."""
	if not isinstance(theme_key, basestring):
		theme_key = str(theme_key)
	kit = _kit()
	key = _palette().ThemeKey(theme_key)
	if key != theme_key:
		kit.LOG.warn('unknown theme %r, using %s' % (theme_key, key))
	kit.State().remove(ACTIVE)
	return key


def _finish(key, pal):
	"""After Laf.Apply: the other layers' global Apply, every window's ApplyTree, then the listener and the menu."""
	for name in LAYERS[1:]:
		_call(name, 'Apply', pal)
	for root in _roots():
		_apply_layers(root, pal)
	_kit().State().put(ACTIVE, key)
	_color_menu()
	_kit().LOG.info('theme %s applied' % key)


def _revert():
	kit = _kit()
	kit.State().remove(ACTIVE)
	for root in _roots():
		_revert_layers(root)
	for name in reversed(LAYERS):
		_call(name, 'Revert')
	# After Laf.Revert, as for a loose piece: Laf.RevertTree then refreshes the piece to the native UI.
	gone = _detached(kit.State())
	pieces = gone.keySet().toArray()
	gone.clear()
	for piece in pieces:
		if not piece.isDisplayable():
			_revert_layers(_tree_root(piece))
	_color_menu()
	kit.LOG.info('theme reverted to native')


def _repaint():
	"""Laf re-resolves every window (whatever it marked), then every other layer themes each window again; the env bar
	goes last, over anything a layer did to the menu bar."""
	key = _kit().State().get(ACTIVE)
	if key is not None:
		pal = _palette().Build(key)
		_call('Laf', 'Refresh')
		for root in _roots():
			for name in LAYERS[1:]:
				_call(name, 'ApplyTree', root, pal)
	_color_menu()
	for w in Window.getWindows():
		if w is not None and w.isDisplayable():
			w.repaint()


def _apply_tree(root, theme_key):
	key = theme_key if theme_key is not None else _kit().State().get(ACTIVE)
	if root is None or key is None:
		return
	root = _tree_root(root)
	if _inside_excluded(root):
		return
	_apply_layers(root, _palette().Build(key))


def _revert_tree(root):
	if root is None:
		return
	_revert_layers(_tree_root(root))


# ---- install: listener, menu, environment -------------------------------------------------------------------------
def _install(env):
	kit = _kit()
	designer = _designer()
	if designer is None:
		kit.LOG.warn('no IgnitionDesigner window found; Theming not installed')
		return
	state = kit.State()
	_install_listener(state)
	_guard('toolbar buttons', _install_tools, designer, state)
	if env is not None:
		_set_env(env)
	_guard('environment field', _install_field, designer, state)
	_color_menu()
	look = _env_look()
	kit.LOG.info('Theming installed: env %s, theme %s' % (look and look[0], state.get(ACTIVE) or 'native'))


def _is_ours(listener):
	try:
		return listener.toString() == MARKER
	except InterruptedException:
		raise
	except (Exception, Throwable):
		return False


def _install_listener(state):
	"""Exactly one shell listener on the Toolkit: any earlier one, this module instance's or a previous one's, goes first."""
	tk = Toolkit.getDefaultToolkit()
	for entry in tk.getAWTEventListeners():
		target = entry.getListener() if isinstance(entry, AWTEventListenerProxy) else entry
		if _is_ours(target):
			tk.removeAWTEventListener(target)
	listener = _Listener(state)
	tk.addAWTEventListener(listener, AWTEvent.WINDOW_EVENT_MASK | AWTEvent.CONTAINER_EVENT_MASK)
	state.put(LISTENER, listener)


# ---- toolbar: theme menu, repaint, default --------------------------------------------------------------------------
def _main_toolbar(designer):
	"""The Designer's main toolbar (a DesignerToolbar), or None outside the Designer."""
	manager = getattr(designer, 'getDockableBarManager', None)
	manager = manager is not None and manager() or None
	return manager is not None and manager.getDockableBar(MAIN_TOOLBAR) or None


def _remove_tools(state):
	for c in state.get(TOOLS) or []:
		parent = c.getParent()
		if parent is not None:
			parent.remove(c)
			parent.revalidate()
			parent.repaint()
	state.remove(TOOLS)


def _install_tools(designer, state):
	"""A separator and the three buttons at the end of the main toolbar; an earlier Install's are removed first."""
	_remove_tools(state)
	bar = _main_toolbar(designer)
	if bar is None:
		_kit().LOG.warn('no main toolbar on the Designer; theme buttons not installed')
		return
	before = IdentityHashMap()
	for c in bar.getComponents():
		before.put(c, True)
	bar.addSeparator()
	added = [c for c in bar.getComponents() if not before.containsKey(c)]
	for kind in ('themes', 'repaint', 'reset'):
		added.append(bar.addButton(_Tool(kind)))
	bar.revalidate()
	bar.repaint()
	state.put(TOOLS, added)


def _glyph(kind):
	"""The kind's designer.jar glyph at the toolbar's icon size, or None when the jar does not have it."""
	designer = _designer()
	url = designer is not None and _kit().JavaClass(designer).getResource(GLYPH % TOOL_GLYPHS[kind]) or None
	if url is None:
		return None
	img = ImageIcon(url).getImage()
	return ImageIcon(img.getScaledInstance(TOOL_ICON, TOOL_ICON, Image.SCALE_SMOOTH))


class _Tool(AbstractAction):
	"""One toolbar button: the theme menu, a repaint of the current theme, or the default theme."""

	def __init__(self, kind):
		AbstractAction.__init__(self)
		self.kind = kind
		icon = _glyph(kind)
		if icon is None:
			self.putValue(Action.NAME, TOOL_TIPS[kind])
		else:
			self.putValue(Action.SMALL_ICON, icon)
		self.putValue(Action.SHORT_DESCRIPTION, TOOL_TIPS[kind])

	def actionPerformed(self, event):
		if self.kind == 'themes':
			button = event.getSource()
			_guard('theme menu', lambda: _theme_menu().show(button, 0, button.getHeight()))
		elif self.kind == 'repaint':
			_off_edt('repaint', Repaint)
		else:
			_off_edt('default theme', Revert)


def _off_edt(what, fn, *args):
	"""fn(*args) on a background thread, one action at a time: a theme's image loading and recolouring then runs off
	the EDT and only the swap blocks the UI (a click runs on the EDT, where Apply would do all of it); a second click
	waits for the first instead of interleaving with it."""
	state = _kit().State()
	state.putIfAbsent(BUSY, ReentrantLock())
	lock = state.get(BUSY)

	def run():
		lock.lock()
		try:
			_guard(what, fn, *args)
		finally:
			lock.unlock()
	t = Thread(run, 'designerThemes ' + what)
	t.setDaemon(True)
	t.start()


def _theme_menu():
	"""Default, then the three groups holding every key Themes defines (a key in no group lands in Light or Dark by its
	palette), the active one selected; built on each click, so it always reflects the current theme."""
	available = lib.Themes.AVAILABLE_THEMES
	groups = [(title, [k for k in keys if k in available]) for title, keys in MENU_GROUPS]
	listed = set([k for _, keys in groups for k in keys])
	for k in sorted(available):
		if k not in listed:
			groups[2 if _palette().IsDark(k) else 1][1].append(k)
	active = _kit().State().get(ACTIVE)
	menu = JPopupMenu()
	group = ButtonGroup()
	menu.add(_radio('Default', None, group, active is None))
	menu.addSeparator()
	for title, keys in groups:
		sub = JMenu(title)
		for k in keys:
			sub.add(_radio(k, k, group, k == active))
		menu.add(sub)
	return menu


def _radio(label, key, group, selected):
	rb = JRadioButtonMenuItem(label, selected)
	rb.addActionListener(_Pick(key))
	group.add(rb)
	return rb


class _Pick(ActionListener):
	"""One theme menu radio: Apply(key), or Revert() for Default."""

	def __init__(self, key):
		self.key = key

	def actionPerformed(self, event):
		_off_edt('theme pick %s' % (self.key or 'native'), Apply, self.key)


# ---- environment: slot, colour, menu bar, status-bar field ----------------------------------------------------------
def _set_env(env):
	e = isinstance(env, basestring) and env.strip().upper() or ''
	if e not in ENV_COLORS:
		_kit().LOG.warn('environment %r ignored (one of %s)' % (env, ', '.join(sorted(ENV_COLORS))))
		return False
	_kit().State().put(ENV, e)
	return True


def _slot(env):
	"""This Designer's index among the Designers open on env on this machine: the lowest slot whose lock file no other
	process holds. The lock stays held (in Kit.State) for the life of this JVM; 0 when no lock can be taken."""
	state = _kit().State()
	held = state.get(SLOT)
	if held is not None:
		if held[0] == env and (held[3] is None or held[3].isValid()):
			return held[1]
		_release(held)
		state.remove(SLOT)
	folder = File(System.getProperty('java.io.tmpdir'), 'designerThemes')
	folder.mkdirs()
	for i in range(ENV_SLOTS):
		channel = None
		try:
			channel = RandomAccessFile(File(folder, '%s.%d.lock' % (env, i)), 'rw').getChannel()
			lock = channel.tryLock()
		except OverlappingFileLockException:
			# this JVM already holds the slot (state kept elsewhere, such as on an earlier Designer frame): one JVM
			# is one Designer, so the slot is this Designer's; the holder keeps the lock
			channel.close()
			state.put(SLOT, [env, i, None, None])
			return i
		except InterruptedException:
			raise
		except (Exception, Throwable):
			lock = None  # the file cannot be opened: the next slot
		if lock is not None:
			state.put(SLOT, [env, i, channel, lock])
			return i
		if channel is not None:
			channel.close()
	return 0


def _release(held):
	if held[3] is None:
		return  # a slot this JVM held through another state: its holder releases it
	try:
		held[3].release()
		held[2].close()
	except InterruptedException:
		raise
	except (Exception, Throwable):
		pass  # already released with its channel


def _env_look():
	"""(name, Color) of this Designer's environment: its name and base colour for the first Designer on it, else the
	base colour with its hue turned ENV_HUE_STEP per further Designer and the name with that Designer's number.
	None without an environment."""
	env = _kit().State().get(ENV)
	if env not in ENV_COLORS:
		return None
	n = _slot(env)
	base = Color.decode(ENV_COLORS[env])
	if not n:
		return env, base
	hsb = Color.RGBtoHSB(base.getRed(), base.getGreen(), base.getBlue(), None)
	return '%s #%d' % (env, n + 1), Color.getHSBColor((hsb[0] + n * ENV_HUE_STEP) % 1.0, hsb[1], hsb[2])


def _bar_text(bar):
	"""Black or white, whichever reads better on the bar colour."""
	contrast = _palette().Contrast
	return contrast(Color.BLACK, bar) >= contrast(Color.WHITE, bar) and Color.BLACK or Color.WHITE


class _EnvBar(AbstractBorder):
	"""The menu bar's border while it shows an environment: fills the whole bar with the colour, then paints the border
	it wraps. A border paints after the look and feel's background and before the menus, so the menus' text lands on the
	colour. A background colour cannot do this: Synthetica multiplies it into its menu-bar image, which is dark under a
	dark theme. Not a UIResource, so a look-and-feel refresh keeps it."""
	envBar = True

	def __init__(self, inner, color):
		AbstractBorder.__init__(self)
		self.inner = inner
		self.color = color

	def getBorderInsets(self, c, insets=None):
		found = self.inner is not None and self.inner.getBorderInsets(c) or Insets(0, 0, 0, 0)
		if insets is None:
			return found
		insets.set(found.top, found.left, found.bottom, found.right)
		return insets

	def paintBorder(self, c, g, x, y, w, h):
		g.setColor(self.color)
		g.fillRect(x, y, w, h)
		if self.inner is not None:
			self.inner.paintBorder(c, g, x, y, w, h)


def _color_menu():
	"""Menu bar in the environment colour (an _EnvBar border, set through Kit.Set), the same under every theme, and
	its top-level menus' text black or white, whichever reads better on it (Revert of the theme leaves the bar
	coloured). Natively black text is the look and feel's own."""
	kit = _kit()
	designer = _designer()
	mb = designer is not None and designer.getJMenuBar() or None
	look = _env_look()
	if mb is None or look is None:
		return
	bar = look[1]
	fg = _bar_text(bar)
	native = kit.State().get(ACTIVE) is None and fg == Color.BLACK
	current = mb.getBorder()
	# an earlier one (also from an earlier load of these modules) is replaced, never wrapped
	inner = getattr(current, 'envBar', False) and current.inner or current
	kit.Set(mb, 'Border', _EnvBar(inner, bar))
	for i in range(mb.getMenuCount()):
		m = mb.getMenu(i)
		if m is None:
			continue
		if native:
			kit.Reset(m, 'Foreground')
		else:
			kit.Set(m, 'Foreground', fg)
	mb.repaint()


def _install_field(designer, state):
	"""The environment's name as the first display on the status bar (StatusBar.addDisplay draws the separator); an
	earlier Install's field is removed first."""
	old = state.get(FIELD)
	state.remove(FIELD)
	if old is not None and old.getParent() is not None:
		parent = old.getParent()
		parent.remove(old)
		parent.revalidate()
	look = _env_look()
	getter = getattr(designer, 'getStatusBar', None)
	status = getter is not None and getter() or None
	if look is None or status is None:
		return
	field = JLabel(look[0])
	field.setToolTipText('Environment of this Designer')
	status.addDisplay(field, 0)
	state.put(FIELD, field)


# ---- the listener -------------------------------------------------------------------------------------------------
class _Listener(AWTEventListener):
	"""Themes UI created while a theme is active: a new window as soon as it becomes displayable (pack or show creates
	its peer, before its first paint, so it never shows its native colours first), WINDOW_OPENED -> a window that was
	not caught that way, COMPONENT_ADDED -> the added subtree. Events are coalesced per EDT tick (an identity set and one
	invokeLater); a root whose ancestor is also queued is dropped, as is anything under a CellRendererPane or a design
	canvas, so the work is the new subtrees and nothing more. COMPONENT_REMOVED and WINDOW_CLOSED only record what left
	the tree, for Revert."""

	def __init__(self, state):
		self.state = state
		self.detached = _detached(state)
		self.guard = _kit().Guard  # bound once: this runs on every container event in the JVM while a theme is active
		self.lock = threading.Lock()
		self.pending = IdentityHashMap()
		self.queued = False
		self.early = Collections.synchronizedMap(WeakHashMap())  # windows queued when they became displayable

	def toString(self):
		return MARKER

	def eventDispatched(self, event):
		if self.state.get(ACTIVE) is None:
			return
		self.guard('shell listener', self._collect, event)

	def _collect(self, event):
		eid = event.getID()
		if eid == WindowEvent.WINDOW_OPENED:
			target = event.getWindow()
			if self.early.remove(target) is not None:
				return
		elif eid == ContainerEvent.COMPONENT_ADDED:
			target = event.getChild()
			parent = event.getContainer()
			if isinstance(parent, CellRendererPane) or isinstance(target, CellRendererPane):
				return
			if isinstance(parent, Window) and not parent.isDisplayable():
				# a window under construction (its root pane going in): theme it when its peer is created
				parent.addHierarchyListener(_ShowHook(self, parent))
				return
		elif eid == ContainerEvent.COMPONENT_REMOVED or eid == WindowEvent.WINDOW_CLOSED:
			gone = event.getSource() if eid == WindowEvent.WINDOW_CLOSED else event.getChild()
			# Renderers swap their own parts on every paint (JIDE's CheckBoxTreeCellRenderer), under a CellRendererPane.
			if gone is not None and not isinstance(gone, CellRendererPane) and not _in_renderer(event.getSource()):
				self.detached.put(gone, True)
			return
		else:
			return
		if target is not None:
			self.queue(target)

	def queue(self, target):
		with self.lock:
			self.pending.put(target, True)
			if self.queued:
				return
			self.queued = True
		SwingUtilities.invokeLater(self._flush)

	def _flush(self):
		with self.lock:
			batch, self.pending = self.pending, IdentityHashMap()
			self.queued = False
		if self.state.get(ACTIVE) is None:
			return
		for c in batch.keySet():
			if c.isDisplayable() and not _covered(c, batch):
				self.guard('listener ApplyTree', ApplyTree, c)


class _ShowHook(HierarchyListener):
	"""One-shot, on a window under construction: when pack or show creates its peer (DISPLAYABILITY_CHANGED, inside
	addNotify), the window is queued; the queued pass runs before the paint events the showing posts, so the first
	frame is already themed. WINDOW_OPENED, posted after that first paint, then skips it."""

	def __init__(self, listener, window):
		self.listener = listener
		self.window = window

	def hierarchyChanged(self, event):
		if event.getChangeFlags() & HierarchyEvent.DISPLAYABILITY_CHANGED and self.window.isDisplayable():
			self.window.removeHierarchyListener(self)
			self.listener.early.put(self.window, True)
			self.listener.queue(self.window)


def _in_renderer(c):
	"""True when c is or sits under a CellRendererPane (renderer parts, re-parented on every paint)."""
	while c is not None:
		if isinstance(c, CellRendererPane):
			return True
		c = c.getParent()
	return False


def _covered(c, batch):
	"""True when an ancestor of c is queued too (it gets themed whole), is a CellRendererPane, or is a design canvas."""
	kit = _kit()
	p = c.getParent()
	while p is not None:
		if batch.containsKey(p) or isinstance(p, CellRendererPane) or kit.IsExcluded(p):
			return True
		p = p.getParent()
	return False
