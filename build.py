#!/usr/bin/env python3
"""Build designerThemes.jar for the Ignition Designer: the Java agent, the Jython loader and the theme modules.

    python3 build.py [out.jar] [--environments environments.json]

Needs a JDK (javac, release 11) and Python 3. The default output is dist/designerThemes.jar.
The modules hold no hostnames and no environment names. An environments file maps a gateway address to an
environment name and menu bar color (see environments.example.json) and is used only when --environments names it,
so a plain build never contains an address. Without one no environment is detected or shown.
Entries carry a fixed timestamp, so the same sources, JDK, OS and environments give the same jar.
The jar is written beside the target and moved into place, so a jar a running Designer holds open
is never half overwritten.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
MODULES = os.path.join(HERE, 'modules')
AGENT = os.path.join(HERE, 'src', 'DesignerThemesAgent.java')
LOADER = os.path.join(HERE, 'src', 'loader_template.py')
STAMP = (1980, 1, 1, 0, 0, 0)
MANIFEST = b'Manifest-Version: 1.0\r\nPremain-Class: DesignerThemesAgent\r\n\r\n'
PLACEHOLDER = 'MODULES = ()'
ENVIRONMENTS_MODULE = 'Environments'
ADDRESSES_EMPTY = re.compile(r'^ADDRESSES = \{\}$', re.M)
COLORS_EMPTY = re.compile(r'^COLORS = \{\}$', re.M)
MODULE_NAME = re.compile(r'[A-Za-z][A-Za-z0-9]*')
ADDRESS = re.compile(r'https?://[A-Za-z0-9._-]+:[0-9]{1,5}')
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,15}')
COLOR = re.compile(r'#[0-9A-Fa-f]{6}')


def one_of_each(pairs):
    """json object_pairs_hook: a repeated key is an error, not a silent last-one-wins."""
    table = dict(pairs)
    if len(table) != len(pairs):
        raise ValueError('a key appears twice')
    return table


def load_environments(path):
    """(addresses, colors) from an environments file: gateway address -> name, and name -> #RRGGBB. Empty for None."""
    if path is None:
        return {}, {}
    try:
        with open(path, encoding='utf-8') as f:
            table = json.load(f, object_pairs_hook=one_of_each)
    except (OSError, ValueError) as e:
        sys.exit('cannot read %s: %s' % (path, e))
    if not isinstance(table, dict):
        sys.exit('%s must hold one JSON object of "address": {"name": ..., "color": ...}' % path)
    addresses, colors = {}, {}
    for address, entry in table.items():
        if not ADDRESS.fullmatch(address) or not 1 <= int(address.rsplit(':', 1)[1]) <= 65535:
            sys.exit('%s: bad address %r (copy it from the agent log line: https:// or http://, the host, and the port '
                     'even when it is the default, as in https://host:443; no path, no trailing slash, no spaces)'
                     % (path, address))
        if not isinstance(entry, dict) or set(entry) != {'name', 'color'}:
            sys.exit('%s: %s must be {"name": ..., "color": ...}' % (path, address))
        name, color = entry['name'], entry['color']
        if not isinstance(name, str) or not NAME.fullmatch(name):
            sys.exit('%s: bad name %r for %s (1 to 16 letters, digits, _ or -, starting with a letter or digit)'
                     % (path, name, address))
        if not isinstance(color, str) or not COLOR.fullmatch(color):
            sys.exit('%s: bad color %r for %s (use #RRGGBB)' % (path, color, address))
        name, color = name.upper(), color.upper()
        if colors.setdefault(name, color) != color:
            sys.exit('%s: environment %s has two colors (%s and %s)' % (path, name, colors[name], color))
        addresses[address] = name
    return addresses, colors


def with_environments(source, addresses, colors):
    """The Environments module text with its two empty tables replaced by the given ones."""
    for pattern, line in ((ADDRESSES_EMPTY, 'ADDRESSES = {}'), (COLORS_EMPTY, 'COLORS = {}')):
        if len(pattern.findall(source)) != 1:
            sys.exit('%s must hold exactly one "%s" line' % (ENVIRONMENTS_MODULE, line))
    source = ADDRESSES_EMPTY.sub(lambda m: 'ADDRESSES = %r' % (dict(sorted(addresses.items())),), source)
    return COLORS_EMPTY.sub(lambda m: 'COLORS = %r' % (dict(sorted(colors.items())),), source)


def find_modules():
    """Sorted names of every modules/<Name>/code.py."""
    names = sorted(d for d in os.listdir(MODULES) if os.path.isfile(os.path.join(MODULES, d, 'code.py')))
    for name in names:
        if not MODULE_NAME.fullmatch(name):
            sys.exit('module folder %r is not a plain name' % name)
    return names


def compile_agent():
    """The bytes of DesignerThemesAgent.class, compiled for Java 11."""
    with tempfile.TemporaryDirectory() as tmp:
        try:
            subprocess.check_call(['javac', '--release', '11', '-d', tmp, AGENT])
        except FileNotFoundError:
            sys.exit('javac not found: install a JDK (11 or newer)')
        with open(os.path.join(tmp, 'DesignerThemesAgent.class'), 'rb') as f:
            return f.read()


def add(z, name, data):
    info = zipfile.ZipInfo(name, STAMP)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    z.writestr(info, data)


def module_bytes(name, addresses, colors):
    with open(os.path.join(MODULES, name, 'code.py'), 'rb') as f:
        data = f.read()
    if name == ENVIRONMENTS_MODULE:
        data = with_environments(data.decode('utf-8'), addresses, colors).encode('utf-8')
    return data


def build(out, addresses=None, colors=None):
    """Write the jar to out and return the module names it holds."""
    if not str(out).lower().endswith('.jar'):
        sys.exit('the output %r must be a .jar file (did --environments get left out before the file name?)' % (out,))
    addresses, colors = addresses or {}, colors or {}
    names = find_modules()
    if ENVIRONMENTS_MODULE not in names:
        sys.exit('%s is missing from %s' % (ENVIRONMENTS_MODULE, MODULES))
    with open(LOADER, encoding='utf-8') as f:
        loader = f.read()
    if loader.count(PLACEHOLDER) != 1:
        sys.exit('loader_template.py must hold exactly one "%s" line' % PLACEHOLDER)
    loader = loader.replace(PLACEHOLDER, 'MODULES = %r' % (tuple(names),))
    agent = compile_agent()
    out = os.path.abspath(out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    partial = out + '.tmp'
    try:
        with zipfile.ZipFile(partial, 'w') as z:
            add(z, 'META-INF/MANIFEST.MF', MANIFEST)
            add(z, 'DesignerThemesAgent.class', agent)
            add(z, 'designerthemes/__init__.py', loader.encode('utf-8'))
            for name in names:
                add(z, 'designerthemes/lib/%s/code.py' % name, module_bytes(name, addresses, colors))
        os.replace(partial, out)
    except OSError as e:
        if os.path.exists(partial):
            os.remove(partial)
        sys.exit('cannot write %s: %s\nClose every Designer that has the jar open, then build again.' % (out, e))
    return names


def main(argv):
    parser = argparse.ArgumentParser(description='Build designerThemes.jar for the Ignition Designer.')
    parser.add_argument('out', nargs='?', default=os.path.join(HERE, 'dist', 'designerThemes.jar'),
                        help='jar to write (default: dist/designerThemes.jar)')
    parser.add_argument('--environments', metavar='FILE',
                        help='JSON object of gateway address -> {"name", "color"} to build into the jar '
                             '(without it the jar holds no address and no environment is shown)')
    args = parser.parse_args(argv)
    addresses, colors = load_environments(args.environments)
    held = build(args.out, addresses, colors)
    print('environments: %s' % ('%d gateways, %d names, from %s' % (len(addresses), len(colors), args.environments)
                                if addresses else 'none, no environment is shown'))
    print('wrote %s (%d modules)' % (args.out, len(held)))


if __name__ == '__main__':
    main(sys.argv[1:])
