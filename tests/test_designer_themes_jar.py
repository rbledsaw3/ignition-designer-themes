#!/usr/bin/env python3
"""The jar built by build.py: contents, manifest, loader and the environment tables.

    python3 tests/test_designer_themes_jar.py

1. The jar holds every modules/<Name>/code.py under designerthemes/lib/ and nothing else there. All of them are
   byte for byte the source except Environments, which has its two tables filled in from the environments file
   and is otherwise the source. The module list is read from the folder here, not from build.py.
2. Every lib.<Name> the modules name is a module the jar holds.
3. The manifest is the first entry and names DesignerThemesAgent as Premain-Class; the class is Java 11 bytecode.
4. The loader's module list is the modules folder, and the loader and the modules compile as Python 2.7.
5. No URL is in modules/ or src/, and the rest of the repo names only placeholder hosts. The example environments
   file names only its placeholders, built tables equal the file they came from, and a bad file is refused.
6. The command line, run from a copy of the repo that has an environments.json beside build.py, builds a jar with
   no address unless --environments names the file, and refuses an output that is not a .jar. .gitignore keeps
   built jars and environments files out of git.
7. Every name the modules read is defined, and every lib.<Module> use resolves (tests/names_check.py under python2.7):
   no half-done rename and no misspelled lib.<Module>.<name>. The checker is tested on a clean tree and on a tree
   with each kind of defect planted.
8. The loader, run under python2.7 with stand-ins for its two Java classes (tests/loader_check.py): a module runs
   once on first use, one that raises runs again on its next use, and a loaded one is a plain attribute of lib.
9. Every entry has the fixed 1980 timestamp, and two builds give the same jar.

Each check prints `ok - <id>: ...` or `FAIL - <id>: ...`. Needs a JDK and python2.7 on PATH. Exit 0 when every
check holds, 1 on a failure, 2 when a tool is missing. Stdlib only.
"""
import ast
import importlib.util
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = 'designerthemes/lib/'
ENVIRONMENTS = LIB + 'Environments/code.py'
EPOCH = (1980, 1, 1, 0, 0, 0)
COMPILE = "import sys; compile(open(sys.argv[1]).read(), sys.argv[1], 'exec')"
REFERENCE = re.compile(r'\blib\.(\w+)')
URL = re.compile(rb'https?://([A-Za-z0-9._-]+(?::[0-9]+)?)')
ADDRESSES_LINE = re.compile(r'^ADDRESSES = (\{.*\})$', re.M)
COLORS_LINE = re.compile(r'^COLORS = (\{.*\})$', re.M)
PLACEHOLDER_ADDRESSES = {'https://foo.corp.com:443': 'ALPHA', 'https://bar.baz.com:8802': 'BRAVO',
                         'https://qux.example.org:443': 'CHARLIE'}
PLACEHOLDER_COLORS = {'ALPHA': '#9AD0F5', 'BRAVO': '#F5D49A', 'CHARLIE': '#D5A6F0'}
# The placeholders, the generic format example in build.py's usage message, and the test's own fixture.
ALLOWED_HOSTS = {b'foo.corp.com', b'foo.corp.com:0', b'foo.corp.com:80', b'foo.corp.com:443', b'foo.corp.com:8080',
                 b'foo.corp.com:8802', b'foo.corp.com:65536', b'bar.baz.com:443', b'bar.baz.com:8802', b'qux.example.org:443',
                 b'host:443', b'leak.example.net:443', b'foo_bar:8088'}
failures = []

NAMES_CHECK = os.path.join(ROOT, 'tests', 'names_check.py')
LOADER_CHECK = os.path.join(ROOT, 'tests', 'loader_check.py')
KIT = 'LOG = 1\n\n\ndef Set():\n    return LOG\n\n\ndef ApplyTree():\n    pass\n\n\ndef RevertTree():\n    pass\n'
CLEAN_MODULES = {
    'Kit': KIT,
    'Good': ('def _kit():\n    return lib.Kit\n\n\ndef _twice(x):\n    return x * 2\n\n\ndef Run():\n'
             '    kit = lib.Kit\n    kit.Set()\n    _kit().Set()\n    lib.Kit.Set()\n    return _twice(lib.Kit.LOG)\n\n\n'
             'def Passed(kit, other):\n    other.anything()\n    return kit.Set()\n\n\n'
             "LAYERS = ('Kit',)\n"),
}
BROKEN_MODULES = {
    'Kit': KIT,
    'Weak': 'def ApplyTree():\n    pass\n',
    'Bad': ('def _call(name, fn, *args):\n    pass\n\n\ndef _kit():\n    return lib.Kit\n\n\ndef Run():\n'
            "    kit = lib.Kit\n    _twicee(1)\n    lib.Kit.Setx()\n    kit.Sety()\n    _kit().Setz()\n    lib.Missing.Run()\n"
            "    _call('Kit', 'Setw')\n    getattr(lib, 'Gone')\n\n\ndef Passed(kit):\n    return kit.Setp()\n\n\n"
            "LAYERS = ('Kit', 'Weak', 'Nope')\n"),
}
PLANTED = ('_twicee is read but never defined', 'Kit.Setx is used but never defined', 'Kit.Sety is used but never defined',
           'Kit.Setz is used but never defined', 'Kit.Setp is used but never defined', 'lib.Missing is not a theme module',
           '_call names Kit.Setw',
           "getattr(lib, 'Gone')", 'LAYERS names Nope', 'layer Weak does not define RevertTree')


def check(case, ok, what):
    print('%s - %s: %s' % ('ok  ' if ok else 'FAIL', case, what))
    if not ok:
        failures.append(case)


def load_build():
    spec = importlib.util.spec_from_file_location('designer_themes_build', os.path.join(ROOT, 'build.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read(path):
    with open(path, 'rb') as f:
        return f.read()


def module_path(name):
    return os.path.join(ROOT, 'modules', name, 'code.py')


def modules_on_disk():
    """Names of every modules/<Name>/code.py, listed here and not through build.py."""
    root = pathlib.Path(ROOT, 'modules')
    return sorted(p.parent.name for p in root.rglob('code.py'))


def unbundled_references(names):
    """The lib.<Name> modules that some module names but the folder does not hold."""
    held, missing = set(names), set()
    for name in names:
        for wanted in REFERENCE.findall(read(module_path(name)).decode('utf-8')):
            if wanted not in held:
                missing.add(wanted)
    return sorted(missing)


def source_urls():
    """Every file under modules/ and src/ that holds an http(s) URL."""
    found = []
    for folder in ('modules', 'src'):
        for path in pathlib.Path(ROOT, folder).rglob('*'):
            if path.is_file() and URL.search(path.read_bytes()):
                found.append(str(path.relative_to(ROOT)))
    return sorted(found)


def unexpected_urls():
    """`file: host` for every URL host in the repo that is not a placeholder. A user's own environments file is skipped."""
    found = []
    for path in sorted(pathlib.Path(ROOT).rglob('*')):
        parts = path.relative_to(ROOT).parts
        if not path.is_file() or parts[0] in ('.git', 'dist') or '__pycache__' in parts:
            continue
        if 'environments' in path.name and path.name != 'environments.example.json':
            continue
        for host in URL.findall(path.read_bytes()):
            if host not in ALLOWED_HOSTS:
                found.append('%s: %s' % ('/'.join(parts), host.decode('ascii', 'replace')))
    return found


def tables(text):
    """(ADDRESSES, COLORS) as the Environments module text holds them, or None when a line is missing."""
    found_addresses, found_colors = ADDRESSES_LINE.search(text), COLORS_LINE.search(text)
    if not found_addresses or not found_colors:
        return None
    return ast.literal_eval(found_addresses.group(1)), ast.literal_eval(found_colors.group(1))


def emptied(text):
    """The Environments module text with both tables put back to empty."""
    return COLORS_LINE.sub('COLORS = {}', ADDRESSES_LINE.sub('ADDRESSES = {}', text, 1), 1)


def compiles_as_python27(tmp, data):
    path = os.path.join(tmp, 'compile.py')
    with open(path, 'wb') as f:
        f.write(data)
    return subprocess.call(['python2.7', '-c', COMPILE, path], stderr=subprocess.DEVNULL) == 0


def refused(build, tmp, text):
    """True when build.load_environments exits on a file holding text."""
    path = os.path.join(tmp, 'bad.json')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)
    try:
        build.load_environments(path)
    except SystemExit:
        return True
    return False


def names_check(*paths):
    """(exit code, output) of tests/names_check.py under python2.7."""
    done = subprocess.run(['python2.7', NAMES_CHECK] + list(paths), capture_output=True, text=True)
    return done.returncode, done.stdout


def write_modules(root, modules):
    for name, text in modules.items():
        os.makedirs(os.path.join(root, name))
        with open(os.path.join(root, name, 'code.py'), 'w') as f:
            f.write(text)


def command_line(tmp):
    """Build twice with build.py's command line from a copy of the repo that has an environments.json beside it."""
    copy = os.path.join(tmp, 'cli')
    os.makedirs(copy)
    shutil.copy(os.path.join(ROOT, 'build.py'), copy)
    for folder in ('src', 'modules'):
        shutil.copytree(os.path.join(ROOT, folder), os.path.join(copy, folder), ignore=shutil.ignore_patterns('__pycache__'))
    with open(os.path.join(copy, 'environments.json'), 'w', encoding='utf-8') as f:
        f.write('{"https://leak.example.net:443": {"name": "ZULU", "color": "#112233"}}')
    ran = {}
    before = read(os.path.join(copy, 'environments.json'))
    dropped = subprocess.run([sys.executable, 'build.py', 'environments.json'], cwd=copy, capture_output=True, text=True)
    ran['dropped'] = (dropped.returncode, dropped.stderr, read(os.path.join(copy, 'environments.json')) == before
                      and not os.path.exists(os.path.join(copy, 'environments.json.tmp')))
    for label, extra in (('plain', []), ('named', ['--environments', 'environments.json'])):
        out = os.path.join(copy, label + '.jar')
        done = subprocess.run([sys.executable, 'build.py', out] + extra, cwd=copy, capture_output=True, text=True)
        text = zipfile.ZipFile(out).read(ENVIRONMENTS).decode('utf-8') if done.returncode == 0 else ''
        ran[label] = (done.returncode, done.stdout, text)
    return ran


def main():
    for tool in ('javac', 'python2.7'):
        if shutil.which(tool) is None:
            print('cannot run: %s is not on PATH' % tool)
            return 2
    build = load_build()
    expected = modules_on_disk()
    check('modules-found', len(expected) > 0, '%d modules under modules/' % len(expected))
    missing = unbundled_references(expected)
    check('refs-bundled', not missing, 'every lib.<Name> a module names is held' + (': missing ' + ', '.join(missing) if missing else ''))
    urls = source_urls()
    check('no-urls-in-sources', not urls, 'no http(s) URL under modules/ or src/' + (': ' + ', '.join(urls) if urls else ''))
    stray = unexpected_urls()
    check('urls-placeholders-only', not stray, 'every URL in the repo names a placeholder host' + (': ' + '; '.join(stray) if stray else ''))

    example = build.load_environments(os.path.join(ROOT, 'environments.example.json'))
    check('example-placeholders', example == (PLACEHOLDER_ADDRESSES, PLACEHOLDER_COLORS),
          'environments.example.json names only its three placeholder gateways')

    with tempfile.TemporaryDirectory() as tmp:
        plain, again, filled = (os.path.join(tmp, n) for n in ('plain.jar', 'again.jar', 'filled.jar'))
        names = build.build(plain)
        build.build(again)
        build.build(filled, *example)
        check('module-list', names == expected, 'build.py finds the modules the folder holds')

        z = zipfile.ZipFile(plain)
        entries = [i.filename for i in z.infolist()]
        check('zip-intact', z.testzip() is None, 'the zip is intact')
        check('manifest-first', entries[0] == 'META-INF/MANIFEST.MF', 'the manifest is the first entry')
        check('manifest-agent', b'Premain-Class: DesignerThemesAgent' in z.read('META-INF/MANIFEST.MF'),
              'the manifest names the agent')
        agent = z.read('DesignerThemesAgent.class')
        check('agent-java11', agent[:4] == b'\xca\xfe\xba\xbe' and int.from_bytes(agent[6:8], 'big') == 55,
              'the agent class is Java 11 bytecode')

        want = sorted(LIB + n + '/code.py' for n in expected)
        check('lib-entries', sorted(e for e in entries if e.startswith(LIB)) == want,
              'lib/ holds one code.py per module and nothing else')
        others = [e for e in want if e != ENVIRONMENTS]
        check('modules-identical',
              all(z.read(e) == read(os.path.join(ROOT, 'modules', *e[len(LIB):].split('/'))) for e in others),
              'every module but Environments is byte-identical to modules/')
        source = read(module_path('Environments')).decode('utf-8')
        check('environments-empty', z.read(ENVIRONMENTS).decode('utf-8') == source and tables(source) == ({}, {}),
              'without an environments file the Environments module is the source, with empty tables')

        built = zipfile.ZipFile(filled).read(ENVIRONMENTS).decode('utf-8')
        check('environments-filled', tables(built) == example and emptied(built) == source,
              'the built tables equal the environments file, and nothing else in Environments changed')

        leaked = [i.filename for i in z.infolist() if b'://' in z.read(i.filename)]
        check('jar-no-urls', not leaked, 'a jar built without environments holds no URL' + (': ' + ', '.join(leaked) if leaked else ''))

        ran = command_line(tmp)
        plain_code, plain_out, plain_text = ran['plain']
        named_code, named_out, named_text = ran['named']
        check('cli-no-implicit-table',
              plain_code == 0 and plain_text == source and 'environments: none' in plain_out,
              'build.py with an environments.json beside it but no --environments builds a jar with no address')
        check('cli-explicit-table',
              named_code == 0 and tables(named_text) == ({'https://leak.example.net:443': 'ZULU'}, {'ZULU': '#112233'})
              and 'environments: 1 gateways' in named_out,
              'build.py --environments FILE builds the tables in')

        def entry(address='"https://foo.corp.com:443"', name='"ALPHA"', color='"#9AD0F5"'):
            return '{%s: {"name": %s, "color": %s}}' % (address, name, color)

        dropped_code, dropped_err, dropped_kept = ran['dropped']
        check('cli-refuses-non-jar', dropped_code != 0 and dropped_kept and '.jar' in dropped_err,
              'build.py environments.json (the flag left out) refuses and leaves the file alone')
        rules = set(read(os.path.join(ROOT, '.gitignore')).decode('utf-8').split())
        absent = sorted({'dist/', '*.jar', '*.jar.tmp', '*environments*.json', '!environments.example.json'} - rules)
        check('ignore-rules', not absent, '.gitignore keeps built jars and environments files out of git' + (': missing ' + ', '.join(absent) if absent else ''))

        bad = {'a repeated address': '{"https://foo.corp.com:443": {"name": "A", "color": "#000000"}, '
                                      '"https://foo.corp.com:443": {"name": "B", "color": "#000000"}}',
               'an https address with no port': entry(address='"https://foo.corp.com"'),
               'an http address with no port': entry(address='"http://foo.corp.com"'),
               'a port of zero': entry(address='"https://foo.corp.com:0"'),
               'a port above 65535': entry(address='"https://foo.corp.com:65536"'),
               'an address with a path': entry(address='"https://foo.corp.com:443/x"'),
               'an address with a trailing slash': entry(address='"https://foo.corp.com:443/"'),
               'an address with a trailing newline': entry(address='"https://foo.corp.com:443\\n"'),
               'an address with another scheme': entry(address='"ftp://foo.corp.com:443"'),
               'an empty address': entry(address='""'),
               'a non-object file': '["https://foo.corp.com:443"]',
               'an entry that is not an object': '{"https://foo.corp.com:443": "ALPHA"}',
               'an entry with no color': '{"https://foo.corp.com:443": {"name": "ALPHA"}}',
               'an entry with an extra key': '{"https://foo.corp.com:443": {"name": "A", "color": "#000000", "x": 1}}',
               'a name with a space': entry(name='"AL PHA"'),
               'a name that is too long': entry(name='"ABCDEFGHIJKLMNOPQ"'),
               'a name that is not text': entry(name='5'),
               'a color without a hash': entry(color='"9AD0F5"'),
               'a color that is too short': entry(color='"#9AD0F"'),
               'a color that is not text': entry(color='5'),
               'one name with two colors': '{"https://foo.corp.com:443": {"name": "A", "color": "#000000"}, '
                                           '"https://bar.baz.com:443": {"name": "a", "color": "#FFFFFF"}}'}
        good = ('https://foo.corp.com:443', 'https://foo.corp.com:8802', 'http://foo.corp.com:80', 'http://foo.corp.com:8080',
                'http://foo_bar:8088')
        wrongly_refused = [a for a in good if refused(build, tmp, entry(address='"%s"' % a))]
        check('addresses-accepted', not wrongly_refused,
              'an https or http address with its port is accepted: the default port, and a host name with an underscore'
              + (': refused ' + ', '.join(wrongly_refused) if wrongly_refused else ''))
        accepted = [what for what, text in bad.items() if not refused(build, tmp, text)]
        try:
            build.load_environments(os.path.join(tmp, 'missing.json'))
            accepted.append('a missing file')
        except SystemExit:
            pass
        check('bad-environments-refused', not accepted, 'a bad environments file is refused' + (': accepted ' + ', '.join(accepted) if accepted else ''))

        loader = z.read('designerthemes/__init__.py').decode('utf-8')
        check('loader-modules', 'MODULES = %r' % (tuple(expected),) in loader, "the loader's MODULES is the modules folder")

        uncompiled = [e for e in ['designerthemes/__init__.py'] + want if not compiles_as_python27(tmp, z.read(e))]
        if not compiles_as_python27(tmp, built.encode('utf-8')):
            uncompiled.append('Environments built with tables')
        check('python27-compile', not uncompiled, 'the loader and every module compile as Python 2.7' + (': ' + ', '.join(uncompiled) if uncompiled else ''))

        code, found = names_check(os.path.join(ROOT, 'modules'), os.path.join(ROOT, 'src', 'loader_template.py'))
        check('names-defined', code == 0, 'every name the modules read is defined, and every lib.<Module> use, _call, getattr(lib, ...) and layer resolves'
              + ('' if code == 0 else ': ' + ' | '.join(found.strip().splitlines()[:4])))
        clean_root, broken_root = os.path.join(tmp, 'names-clean'), os.path.join(tmp, 'names-broken')
        write_modules(clean_root, CLEAN_MODULES)
        write_modules(broken_root, BROKEN_MODULES)
        code, found = names_check(clean_root)
        check('names-checker-clean', code == 0 and found.strip() == 'names ok',
              'the checker accepts a tree that reaches a module directly, through a variable, a parameter and a helper')
        code, found = names_check(broken_root)
        missed = [needle for needle in PLANTED if needle not in found]
        check('names-checker-catches', code == 1 and not missed,
              'the checker reports every planted defect' + (': missed ' + ', '.join(missed) if missed else ''))

        done = subprocess.run(['python2.7', LOADER_CHECK, os.path.join(ROOT, 'src', 'loader_template.py')], capture_output=True, text=True)
        check('loader-behavior', done.returncode == 0 and done.stdout.strip() == 'loader ok',
              'the loader runs a module once on first use, runs a failed one again, and keeps a loaded one as a plain attribute'
              + ('' if done.returncode == 0 else ': ' + ' | '.join((done.stdout + done.stderr).strip().splitlines()[-4:])))

        check('fixed-timestamps', all(i.date_time == EPOCH for i in z.infolist()), 'every entry has the 1980 timestamp')
        check('same-jar', read(plain) == read(again), 'two builds give the same jar')
    if failures:
        print('DESIGNER THEMES JAR: %d FAILED' % len(failures))
        return 1
    print('DESIGNER THEMES JAR OK')
    return 0


if __name__ == '__main__':
    sys.exit(main())
