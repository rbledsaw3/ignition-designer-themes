#!/usr/bin/env python2.7
"""Names the theme modules use but never define. Run it with python2.7: the modules are Jython 2.7 sources.

    python2.7 tests/names_check.py MODULES_DIR [EXTRA_FILE ...]

MODULES_DIR holds <Name>/code.py for each theme module. Each EXTRA_FILE (the loader) gets the first check only.

1. Every name a file reads is bound where Python's own scoping can see it, is a builtin, or is a global the loader
   injects (lib, system) or a module attribute.
2. Every lib.<Module> names a module. Every <name> in lib.<Module>.<name> is a module-level definition of that
   module, whether it is written out, reached through a variable that is only ever set to lib.<Module> (or a
   parameter of that name), or reached through a function that returns lib.<Module>.
3. Every _call('Module', 'name') and getattr(lib, 'Module') with literal arguments names a module and, with a
   function name, a definition in it. Every name in a LAYERS tuple is a module that defines ApplyTree and RevertTree.

Exit 0 when clean; exit 1 with one `path:line: message` per finding.
"""
import __builtin__
import ast
import os
import symtable
import sys

INJECTED = set(['lib', 'system', '__name__', '__doc__', '__package__', '__file__'])
BUILTINS = set(dir(__builtin__))
LAYER_CONTRACT = ('ApplyTree', 'RevertTree')


def read(path):
    with open(path) as f:
        return f.read()


def definitions(source, path):
    """(symbol table, module-level names the file defines: assigned, imported, def, class, or set by a global)."""
    top = symtable.symtable(source, path, 'exec')
    names = set()
    for sym in top.get_symbols():
        if sym.is_assigned() or sym.is_imported() or sym.is_namespace():
            names.add(sym.get_name())

    def walk(table):
        for child in table.get_children():
            for sym in child.get_symbols():
                if sym.is_declared_global() and sym.is_assigned():
                    names.add(sym.get_name())
            walk(child)
    walk(top)
    return top, names


def undefined_reads(top, defined):
    """Names read in some scope that no scope can bind and that are not builtins or injected."""
    missing = set()

    def visit(table, is_module):
        for sym in table.get_symbols():
            if not sym.is_referenced():
                continue
            if is_module:
                bound = sym.is_assigned() or sym.is_imported() or sym.is_namespace()
            else:
                bound = not sym.is_global()
            name = sym.get_name()
            if not bound and name not in defined and name not in BUILTINS and name not in INJECTED:
                missing.add(name)
        for child in table.get_children():
            visit(child, False)
    visit(top, True)
    return missing


def lib_module(node):
    """The module name when node is the expression lib.<Module>, else None."""
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == 'lib':
        return node.attr
    return None


def helper_functions(tree):
    """Module-level functions whose whole body is `return lib.<Module>`: name -> Module."""
    found = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Str):
                body = body[1:]
            if len(body) == 1 and isinstance(body[0], ast.Return) and lib_module(body[0].value):
                found[node.name] = lib_module(body[0].value)
    return found


def stands_for(node, aliases, helpers):
    """The theme module an expression stands for: lib.<Module>, an alias variable, or a helper call; else None."""
    if lib_module(node):
        return lib_module(node)
    if isinstance(node, ast.Name):
        return aliases.get(node.id)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.args and node.func.id in helpers:
        return helpers[node.func.id]
    return None


def alias_variables(tree, helpers):
    """Variables that stand for one theme module: name -> Module. Every assignment to the name is that module, and a
    parameter of the same name is taken to carry it too, since a module is handed on under its own variable's name.
    Any other binding (another value, a loop, an unpacking) disqualifies the name."""
    bindings, assigned = {}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            bindings[node.id] = bindings.get(node.id, 0) + 1
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            module = stands_for(node.value, {}, helpers)
            if module:
                assigned.setdefault(node.targets[0].id, []).append(module)
    return dict((name, mods[0]) for name, mods in assigned.items()
                if len(mods) == bindings.get(name) and len(set(mods)) == 1)


def string_args(node, count):
    return len(node.args) >= count and all(isinstance(a, ast.Str) for a in node.args[:count])


def check(modules_dir, extra_files):
    findings = []
    names = sorted(d for d in os.listdir(modules_dir) if os.path.isfile(os.path.join(modules_dir, d, 'code.py')))
    parsed = {}
    for name in names:
        path = os.path.join(modules_dir, name, 'code.py')
        source = read(path)
        top, defined = definitions(source, path)
        parsed[name] = (path, source, top, defined, ast.parse(source, path))
    defs = dict((name, parsed[name][3]) for name in names)

    files = [(path, read(path)) for path in extra_files] + [(parsed[n][0], parsed[n][1]) for n in names]
    for path, source in files:
        top, defined = definitions(source, path)
        tree = ast.parse(source, path)
        for name in sorted(undefined_reads(top, defined)):
            lines = sorted(set(n.lineno for n in ast.walk(tree)
                               if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load)))
            findings.append('%s:%s: %s is read but never defined' % (path, (lines or [1])[0], name))

    for name in names:
        path, source, top, defined, tree = parsed[name]
        helpers = helper_functions(tree)
        aliases = alias_variables(tree, helpers)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                if lib_module(node) and node.attr not in names:
                    findings.append('%s:%s: lib.%s is not a theme module' % (path, node.lineno, node.attr))
                module = stands_for(node.value, aliases, helpers)
                if module in defs and not (node.attr.startswith('__') and node.attr.endswith('__')) \
                        and node.attr not in defs[module]:
                    findings.append('%s:%s: %s.%s is used but never defined' % (path, node.lineno, module, node.attr))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id == '_call' and string_args(node, 2):
                    module, function = node.args[0].s, node.args[1].s
                    if module not in names:
                        findings.append('%s:%s: _call names the module %s, which does not exist' % (path, node.lineno, module))
                    elif function not in defs[module]:
                        findings.append('%s:%s: _call names %s.%s, which is never defined' % (path, node.lineno, module, function))
                if node.func.id == 'getattr' and len(node.args) >= 2 and isinstance(node.args[0], ast.Name) \
                        and node.args[0].id == 'lib' and isinstance(node.args[1], ast.Str) and node.args[1].s not in names:
                    findings.append('%s:%s: getattr(lib, %r) names a module that does not exist' % (path, node.lineno, node.args[1].s))
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                    and node.targets[0].id == 'LAYERS' and isinstance(node.value, (ast.Tuple, ast.List)):
                for item in node.value.elts:
                    if not isinstance(item, ast.Str):
                        continue
                    if item.s not in names:
                        findings.append('%s:%s: LAYERS names %s, which is not a module' % (path, node.lineno, item.s))
                    else:
                        for needed in LAYER_CONTRACT:
                            if needed not in defs[item.s]:
                                findings.append('%s:%s: layer %s does not define %s' % (path, node.lineno, item.s, needed))
    return findings


def main(argv):
    if not argv:
        sys.exit('usage: names_check.py MODULES_DIR [EXTRA_FILE ...]')
    findings = check(argv[0], argv[1:])
    for line in findings:
        print(line)
    if findings:
        print('%d name problem(s)' % len(findings))
        return 1
    print('names ok')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
