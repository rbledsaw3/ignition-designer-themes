#!/usr/bin/env python2.7
"""The loader run under python2.7, with stand-ins for the two Java classes it imports and a few small modules.

    python2.7 tests/loader_check.py src/loader_template.py

1. No module runs before its first use. A module runs once, and its globals hold lib and system.
2. A loaded module is a plain attribute of lib. An unknown name or one starting with _ raises AttributeError.
3. A module whose code raises is not kept half built: its next use runs it again and raises the same error, and it
   loads once the cause is gone. The same holds when system is missing and when a module has no source.
4. Two modules that read each other while loading both load. Two threads that use a module at once run it once.
5. Activate(env) calls lib.Startup.Activate(env).

Exit 0 when clean; exit 1 with one line per finding.
"""
import sys
import threading
import types

PREFIX, SUFFIX = 'designerthemes/lib/', '/code.py'
SOURCES = {
    'Plain': "system.RUNS.append('Plain')\nVALUE = (lib is not None, system.MARK)\n",
    'Flaky': "system.RUNS.append('Flaky')\nHALF = 1\nif system.FLAGS['fail']:\n    raise ValueError('flaky failed')\nDONE = 1\n",
    'Ping': "system.RUNS.append('Ping')\nA = 1\nOTHER = lib.Pong\nB = 2\n",
    'Pong': "system.RUNS.append('Pong')\nSEEN = (hasattr(lib.Ping, 'A'), hasattr(lib.Ping, 'B'))\n",
    'Slow': "system.RUNS.append('Slow')\nimport time\ntime.sleep(0.3)\nREADY = 1\n",
    'Startup': "def Activate(env=None):\n    system.CALLS.append(env)\n",
}
NAMES = tuple(sorted(SOURCES)) + ('Sourceless',)
findings = []


class Stream(object):
    def __init__(self, data):
        self.data = data

    def close(self):
        pass


class Bytes(object):
    def __init__(self, data):
        self.data = data

    def tostring(self):
        return self.data


class ClassLoader(object):
    @staticmethod
    def getSystemResourceAsStream(path):
        name = path[len(PREFIX):-len(SUFFIX)]
        if path.startswith(PREFIX) and path.endswith(SUFFIX) and name in SOURCES:
            return Stream(SOURCES[name])
        return None


class FileUtil(object):
    @staticmethod
    def readBytes(stream):
        return Bytes(stream.data)


def stand_in(dotted, **attrs):
    """Put a module at dotted in sys.modules, with its parents, holding attrs."""
    parent = None
    parts = dotted.split('.')
    for i in range(len(parts)):
        name = '.'.join(parts[:i + 1])
        module = sys.modules.setdefault(name, types.ModuleType(name))
        if parent is not None:
            setattr(parent, parts[i], module)
        parent = module
    parent.__dict__.update(attrs)


def expect(ok, what):
    if not ok:
        findings.append(what)


def raised(error, fn):
    """The message of the error fn raises when it is an instance of error, else None."""
    try:
        fn()
    except error as e:
        return str(e) or error.__name__
    except Exception:
        return None
    return None


def main(argv):
    if len(argv) != 1:
        sys.exit('usage: loader_check.py LOADER_TEMPLATE')
    with open(argv[0]) as f:
        text = f.read()
    if text.count('MODULES = ()') != 1:
        sys.exit('%s must hold exactly one "MODULES = ()" line' % argv[0])
    stand_in('java.lang', ClassLoader=ClassLoader)
    stand_in('org.python.core.util', FileUtil=FileUtil)
    system = types.ModuleType('system')
    system.RUNS, system.CALLS, system.FLAGS, system.MARK = [], [], {'fail': True}, 'stand-in'
    loader = types.ModuleType('designerthemes')
    exec(compile(text.replace('MODULES = ()', 'MODULES = %r' % (NAMES,)), argv[0], 'exec'), loader.__dict__)
    lib, runs = loader.lib, system.RUNS

    sys.modules.pop('system', None)
    expect(raised(KeyError, lambda: lib.Plain) is not None, 'with system missing, a first use does not raise KeyError')
    expect(raised(KeyError, lambda: lib.Plain) is not None, 'with system missing, the second use does not raise again')
    sys.modules['system'] = system
    expect(runs == [], 'a module ran before its first use, or while system was missing: %r' % runs)

    expect(getattr(lib.Plain, 'VALUE', None) == (True, 'stand-in'), 'a module does not see lib and system')
    lib.Plain
    expect(runs == ['Plain'], 'a module does not run exactly once: %r' % runs)
    expect(lib.__dict__.get('Plain') is lib.Plain, 'a loaded module is not a plain attribute of lib')
    expect(raised(AttributeError, lambda: lib.Nope) is not None, 'an unknown name does not raise AttributeError')
    expect(raised(AttributeError, lambda: lib._modules_) is not None, 'a name starting with _ does not raise AttributeError')
    expect(getattr(lib, 'Nope', None) is None, 'getattr(lib, name, None) does not give None for an unknown name')

    expect(raised(ValueError, lambda: lib.Flaky) == 'flaky failed', 'a failing module does not raise its own error')
    expect(raised(ValueError, lambda: lib.Flaky) == 'flaky failed', 'a module that failed is handed back half built on its next use')
    expect(runs.count('Flaky') == 2 and 'Flaky' not in lib.__dict__, 'a module that failed is kept: ran %d times' % runs.count('Flaky'))
    system.FLAGS['fail'] = False
    expect(getattr(lib.Flaky, 'DONE', None) == 1 and runs.count('Flaky') == 3, 'a module does not load once its failure is gone')
    expect(lib.__dict__.get('Flaky') is lib.Flaky, 'a module that loaded on a later use is not a plain attribute of lib')
    expect(raised(ImportError, lambda: lib.Sourceless) is not None, 'a module with no source does not raise ImportError')
    expect(raised(ImportError, lambda: lib.Sourceless) is not None, 'a module with no source does not raise ImportError again')

    expect(getattr(lib.Ping, 'B', None) == 2 and getattr(lib.Pong, 'SEEN', None) == (True, False),
           'two modules that read each other while loading do not both load')
    expect(runs.count('Ping') == 1 and runs.count('Pong') == 1, 'a module in a cycle does not run exactly once')

    seen = []
    threads = [threading.Thread(target=lambda: seen.append(getattr(lib.Slow, 'READY', None))) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    expect(seen == [1, 1] and runs.count('Slow') == 1, 'two threads using a module at once: saw %r, ran %d times' % (seen, runs.count('Slow')))

    loader.Activate('here')
    expect(system.CALLS == ['here'], 'Activate(env) does not call lib.Startup.Activate(env): %r' % system.CALLS)

    for line in findings:
        print(line)
    if findings:
        print('%d loader problem(s)' % len(findings))
        return 1
    print('loader ok')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
