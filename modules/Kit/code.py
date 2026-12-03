# Shared plumbing for the theming layers and Theming: Designer-lifetime state, a subtree walk
# that skips design canvases, revertible property sets, once-only listeners, EDT dispatch.

from java.awt import Component, Container, Window
from java.lang import Class, InterruptedException, Object, ThreadDeath, Throwable, VirtualMachineError
from java.util import HashMap, WeakHashMap
from java.util.concurrent import ConcurrentHashMap
from javax.swing import JComponent, JMenu, SwingUtilities

DESIGNER_CLASSNAME = 'IgnitionDesigner'
STATE_KEY = 'designerThemes.state'
ORIG_KEY = 'designerThemes.orig'
MARK_KEY = 'designerThemes.mark.'
LISTENERS_KEY = 'designerThemes.listeners'
# Props a Component inherits from its parent while unset; Set records them as None so Reset makes them inherit again.
INHERITABLE = ('Background', 'Foreground', 'Font')

# Subtrees that render design content or a property's value; never themed. Matched on the class or any superclass.
EXCLUDED_CLASSES = frozenset([
	'com.inductiveautomation.perspective.designer.workspace.design.BrowserPanel',
	'com.teamdev.jxbrowser.view.swing.BrowserView',
	'com.inductiveautomation.ignition.designer.designable.DesignPanel$DesignableContainerLayer',
	'org.apache.batik.swing.JSVGCanvas',
	'com.inductiveautomation.ignition.client.jsonedit.ColorSwatch',
])

LOG = system.util.getLogger('designerThemes')

_excluded = {}
_plain_getter = {}
_unbound_types = set()  # Python types whose instances raise on obj.getClass()
# Used only when no Designer frame exists (never inside the Designer); not reload-safe.
_fallback_state = ConcurrentHashMap()


def Guard(what, fn, *args):
	"""fn(*args); a failure is logged at debug and swallowed so one odd component never stops a pass. The JVM's own
	failures (out of memory, stack overflow, thread death) are not ours to swallow."""
	try:
		return fn(*args)
	except (InterruptedException, VirtualMachineError, ThreadDeath):
		raise
	except (Exception, Throwable), e:
		LOG.debug('%s failed: %s' % (what, e))


def JavaClass(obj):
	"""obj's Java class. `obj.getClass()` raises on classes whose bean properties Jython mistakes for events (the Tag
	Browser's TagFrameTree: a DoubleClickEditListener class-typed property makes getClass, hashCode, toString and equals
	fail with IllegalArgumentException); those Python types fall back to the unbound Object.getClass, which in turn
	raises on Jython-defined subclasses (no super__getClass on a proxy), so neither call alone covers both."""
	t = type(obj)
	if t in _unbound_types:
		return Object.getClass(obj)
	try:
		return obj.getClass()
	except (InterruptedException, VirtualMachineError, ThreadDeath):
		raise
	except (Exception, Throwable):
		_unbound_types.add(t)
		return Object.getClass(obj)


def ClassName(obj):
	"""Fully-qualified Java class name (safe where obj's class defines its own getName())."""
	return Class.getName(JavaClass(obj))


def IsA(obj, fqcns):
	"""True when obj's class or any superclass is named in fqcns."""
	cls = JavaClass(obj)
	while cls is not None:
		if Class.getName(cls) in fqcns:
			return True
		cls = Class.getSuperclass(cls)
	return False


def IsExcluded(c):
	name = ClassName(c)
	hit = _excluded.get(name)
	if hit is None:
		hit = IsA(c, EXCLUDED_CLASSES)
		_excluded[name] = hit
	return hit


def Children(c):
	"""Child components by count and index: the `components` bean attribute breaks on classes like FilterablePalette,
	and the unbound Container.getComponents(c) raises on Jython subclasses. A JMenu also yields its popup menu."""
	if not isinstance(c, Container):
		return []
	kids = []
	for i in range(c.getComponentCount()):
		Guard('child %d' % i, lambda: kids.append(c.getComponent(i)))
	if isinstance(c, JMenu):
		kids.append(c.getPopupMenu())
	return kids


def Walk(root, skip_excluded=True):
	"""root and every descendant, depth-first; with skip_excluded a design-canvas subtree is skipped whole."""
	stack = [root]
	while stack:
		c = stack.pop()
		if c is None or (skip_excluded and Guard('excluded?', IsExcluded, c)):
			continue
		yield c
		stack.extend(Children(c))


def FindDesigner():
	"""The live IgnitionDesigner frame; a disposed one (it stays in Window.getWindows()) only when no live one exists."""
	found = None
	for w in Window.getWindows():
		if w is not None and w.__class__.__name__ == DESIGNER_CLASSNAME:
			if w.isDisplayable():
				return w
			found = found or w
	return found


def State():
	"""Designer-lifetime ConcurrentHashMap on the Designer frame's root pane, so it survives script-module reloads."""
	d = FindDesigner()
	if d is None:
		return _fallback_state
	rp = d.getRootPane()
	s = rp.getClientProperty(STATE_KEY)
	if s is None:
		s = ConcurrentHashMap()
		rp.putClientProperty(STATE_KEY, s)
	return s


def _origins(obj, create, owner=None):
	"""The prop -> original map of obj: on obj itself for a JComponent; on owner (a JComponent the caller names) in a
	weak map for anything else that owner holds, such as a table's TableColumn, so the originals die with the owner even
	when an original reaches back to obj (a column's renderer that holds its table); else in a Designer-lifetime weak
	map, for objects whose originals never reach back to them (colours, borders)."""
	if isinstance(obj, JComponent):
		m = obj.getClientProperty(ORIG_KEY)
		if m is None and create:
			m = HashMap()
			obj.putClientProperty(ORIG_KEY, m)
		return m
	if owner is not None:
		weak = owner.getClientProperty(ORIG_KEY + '.owned')
		if weak is None:
			if not create:
				return None
			weak = WeakHashMap()
			owner.putClientProperty(ORIG_KEY + '.owned', weak)
		m = weak.get(obj)
		if m is None and create:
			m = HashMap()
			weak.put(obj, m)
		return m
	weak = State().get(ORIG_KEY)
	if weak is None:
		if not create:
			return None
		weak = WeakHashMap()
		State().put(ORIG_KEY, weak)
	m = weak.get(obj)
	if m is None and create:
		m = HashMap()
		weak.put(obj, m)
	return m


def _inherited(obj, prop):
	"""True when obj only shows its parent's prop: unset, and answered by Component's own getter (RTextAreaBase keeps
	its own background and reports it unset, so an overriding getter counts as set)."""
	if prop not in INHERITABLE or not isinstance(obj, Component) or getattr(obj, 'is%sSet' % prop)():
		return False
	jc = JavaClass(obj)
	key = (jc, prop)
	plain = _plain_getter.get(key)
	if plain is None:
		plain = Class.getName(jc.getMethod('get' + prop, []).getDeclaringClass()) == 'java.awt.Component'
		_plain_getter[key] = plain
	return plain


def Set(obj, prop, value, getter=None, owner=None):
	"""obj.set<prop>(value); the first time, the current value (obj.get<prop>() or getter) is remembered for Reset, or
	None for an inherited colour/font, so Reset makes it inherit again instead of pinning the parent's value. owner:
	the JComponent holding a non-component obj (see _origins); Remembered and Reset must name the same one."""
	m = _origins(obj, True, owner)
	if not m.containsKey(prop):
		m.put(prop, None if getter is None and _inherited(obj, prop) else getattr(obj, getter or ('get' + prop))())
	getattr(obj, 'set' + prop)(value)


def Remembered(obj, prop, owner=None):
	"""(True, original) when prop was changed through Set, else (False, None)."""
	m = _origins(obj, False, owner)
	if m is None or not m.containsKey(prop):
		return False, None
	return True, m.get(prop)


def Reset(obj, prop=None, owner=None):
	"""Restore one remembered prop, or all of them, to the exact original value and forget it."""
	m = _origins(obj, False, owner)
	if m is None:
		return
	for p in ([prop] if prop else list(m.keySet())):
		if m.containsKey(p):
			Guard('reset %s' % p, getattr(obj, 'set' + p), m.remove(p))
	if m.isEmpty() and isinstance(obj, JComponent):
		obj.putClientProperty(ORIG_KEY, None)
	elif m.isEmpty() and owner is not None:
		owner.getClientProperty(ORIG_KEY + '.owned').remove(obj)


def Mark(c, layer, theme_key):
	"""Record that layer themed c with theme_key (None clears it)."""
	c.putClientProperty(MARK_KEY + layer, theme_key)


def Marked(c, layer):
	return c.getClientProperty(MARK_KEY + layer)


def Listen(c, key, listener, add='addPropertyChangeListener', remove='removePropertyChangeListener', args=()):
	"""Attach listener to c once per key (c.<add>(*args, listener)); Unlisten(c, key) detaches it."""
	reg = c.getClientProperty(LISTENERS_KEY)
	if reg is None:
		reg = HashMap()
		c.putClientProperty(LISTENERS_KEY, reg)
	if reg.containsKey(key):
		return False
	getattr(c, add)(*(tuple(args) + (listener,)))
	reg.put(key, [listener, remove, tuple(args)])
	return True


def Unlisten(c, key=None):
	"""Detach one keyed listener, or every one Listen attached to c."""
	reg = c.getClientProperty(LISTENERS_KEY)
	if reg is None:
		return
	for k in ([key] if key else list(reg.keySet())):
		entry = reg.remove(k)
		if entry is not None:
			listener, remove, args = entry
			Guard('unlisten %s' % k, getattr(c, remove), *(tuple(args) + (listener,)))
	if reg.isEmpty():
		c.putClientProperty(LISTENERS_KEY, None)


def OnEdt(fn):
	"""Run fn now when on the EDT, else queue it there (the Script Console runs off the EDT)."""
	if SwingUtilities.isEventDispatchThread():
		fn()
	else:
		SwingUtilities.invokeLater(fn)
