# The theme modules, loaded from this jar: each lib/<Name>/code.py is the module lib.<Name>. Its globals hold lib and
# system, and its code runs the first time lib.<Name> is used. A module whose code raises runs again on its next use.
# A loaded module is a plain attribute of lib, so reaching it takes no lock.
import sys
import threading
import types

from java.lang import ClassLoader
from org.python.core.util import FileUtil

MODULES = ()
_LIB = 'designerthemes/lib/'
_lock = threading.RLock()
_pending = {}


class _Lib(object):
	def __init__(self):
		self._modules = {}

	def __getattr__(self, name):
		module = self._modules.get(name) if not name.startswith('_') else None
		if module is None:
			raise AttributeError('lib has no module %s' % name)
		return _run(module)


def _source(name):
	path = _LIB + name + '/code.py'
	stream = ClassLoader.getSystemResourceAsStream(path)
	if stream is None:
		raise ImportError('%s not on the classpath' % path)
	try:
		return FileUtil.readBytes(stream).tostring()
	finally:
		stream.close()


def _run(mod):
	with _lock:
		name = _pending.pop(mod, None)
		if name is not None:
			try:
				mod.__dict__['lib'] = lib
				mod.__dict__['system'] = sys.modules['system']
				exec compile(_source(name), '<jar>/' + name + '/code.py', 'exec') in mod.__dict__
			except:
				_pending[mod] = name
				raise
			lib.__dict__[name] = mod
	return mod


lib = _Lib()
for _name in MODULES:
	_mod = types.ModuleType(_name)
	_mod.__package__ = ''
	_pending[_mod] = _name
	lib._modules[_name] = _mod


def Activate(env=None):
	lib.Startup.Activate(env)
