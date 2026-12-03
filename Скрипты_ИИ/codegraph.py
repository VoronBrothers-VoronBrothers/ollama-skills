#!/usr/bin/env python3
"""codegraph.py — local AST-based code graph for tracing cross-file dependencies.

Solves: "a small-window/quantized LLM agent forgets how files/functions interweave".
We precompute the global structure OUTSIDE the model (into SQLite), then the agent
only queries it + reads tiny snippets = local neighborhood only.

Stdlib only (ast, sqlite3, os, argparse). Run:
  python scripts/codegraph.py build            # rebuild index (seconds)
  python scripts/codegraph.py symbol <name>    # find a function/class; show file/lines/callers/callees/imports
  python scripts/codegraph.py imports <file|module>   # who imports it / what it imports
  python scripts/codegraph.py impact <file|symbol>     # transitive reverse reachability = blast radius
  python scripts/codegraph.py callers <qname>          # cross-file callers of a function/method
  python scripts/codegraph.py callees <qname>          # who/what this calls across files
  python scripts/codegraph.py dead                   # файлы без своих def = фасады/re-export

Schema:
  files(id, path, module_dotted, loc)
  symbols(id, file_id, dotted_name, qname, kind, start_line, end_line)   -- qname = File.Class.func style
  import_edges(src_file_id, dst_file_id, alias, dst_module, local_name)  -- src imports dst (alias->dst)
  call_edges(caller_qname, callee_qname, caller_file_path, callee_file_path, start_line, confidence)

qname convention: `<module_dotted>.<ClassName?>.<func>` e.g. `game.building.panels.chest_panel._on_draw`
"""
import argparse, ast, os, sqlite3, sys, re
_CONSTS = {}   # global {NAME: str_value} of action constants across all files
def collect_consts(path):
    """Map module-level `ACTION_X = 'string'` (or any ALLCAPS string constant) to its value."""
    try: t=ast.parse(open(path,encoding="utf-8",errors="ignore").read())
    except Exception: return {}
    out={}
    for n in t.body:
        if isinstance(n, ast.Assign):
            tgt=n.targets[0]
            if (isinstance(tgt,ast.Name) and isinstance(n.value,ast.Constant)
                    and isinstance(n.value.value,str) and tgt.id.isupper()):
                out[tgt.id]=n.value.value
    return out

# Method names that also exist on builtin containers/objects: never used for
# last-resort heuristic resolution (dict.get vs BadgeLayer.get etc.).
_BUILTIN_METHODS = {
    "get", "add", "append", "extend", "update", "pop", "remove", "discard",
    "clear", "copy", "keys", "values", "items", "insert", "count", "index",
    "sort", "reverse", "join", "split", "strip", "startswith", "endswith",
    "format", "encode", "decode", "read", "write", "close", "fill", "blit",
    "render", "draw", "setdefault", "union", "difference", "intersection",
    "lower", "upper", "replace", "find", "match", "group", "groups", "search",
    "sub", "findall", "compile", "now", "time", "sleep", "exit", "start",
    "stop", "run", "call", "wait", "send", "recv", "flush", "seek", "tell",
}

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DB   = os.path.join(ROOT, "scripts", "codegraph.db")


# ---------- path <-> dotted module resolution ----------
def file_to_module(path):
    rel = os.path.relpath(path, ROOT).replace(os.sep, ".")
    if rel.endswith(".py"): rel = rel[:-3]
    if rel.endswith(".__init__"): rel = rel[: -len(".__init__")]
    return rel

def module_to_file(mod):
    p = mod.replace(".", os.sep) + ".py"
    cands = [os.path.join(ROOT, p),
             os.path.join(ROOT, mod.replace(".", os.sep), "__init__.py")]
    for c in cands:
        if os.path.isfile(c): return c
    return None

def resolve_relative(base_module, level, mod):
    """base_module dotted of importing file; convert `from .x import y` (level=1) to absolute dotted."""
    parts = base_module.split(".")
    # a module's *package* is its parent for relative imports at level>=2? In CPython:
    # '.' -> the module's own package (strip last if it's a file-module, keep if __init__?) Simplify:
    pkg = parts[:-1] if not os.path.exists(os.path.join(ROOT, mod.replace('.',os.sep),'__init__.py')) and level>=2 else parts
    # Simpler robust approach used below via helper.
    return None

def abs_for_relative(file_path, level, node_module):
    base = file_to_module(file_path).split(".")
    if level == 0:
        return node_module or ""
    # для `pkg/__init__.py` сам модуль УЖЕ пакет: '.x' -> pkg.x, а не p.x
    is_pkg = os.path.basename(file_path) == "__init__.py"
    keep = level - 1 if is_pkg else level
    pkg = base[: max(0, len(base) - keep)]
    parts = pkg + (node_module.split('.') if node_module else [])
    return ".".join(x for x in parts if x)

# ---------- AST extraction per file ----------
def extract(file_path, global_class_attrs=None, class_file_map=None, method_owners=None):
    if global_class_attrs is None: global_class_attrs = {}
    if class_file_map is None: class_file_map = {}
    if method_owners is None: method_owners = {}   # method name -> set(classes) with a UNIQUE owner only
    mod_dotted = file_to_module(file_path)
    try: src = open(file_path).read()
    except Exception: return None
    try: tree = ast.parse(src, filename=file_path)
    except SyntaxError as e: sys.stderr.write(f"!! parse fail {file_path}: {e}\n"); return None

    loc = len(src.splitlines())
    # public names defined at module top level + classes' methods -> for call resolution of `imported_name.attr`
    top_funcs, top_classes = [], []
    class_methods = {}   # ClassName -> set(method names)
    symbols = []        # (dotted_name_in_module, qname, kind, start_line, end_line)

    def _assign_target_val(stmt):
        """Normalize ast.Assign / ast.AnnAssign → (target_node, value_node)."""
        if isinstance(stmt, ast.Assign) and len(stmt.targets)==1:
            return stmt.targets[0], stmt.value
        if isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            return stmt.target, stmt.value
        return None, None

    def _ann_class(ann, known):
        """Extract a project class name from a type annotation node.

        Handles `X`, `X | None`, `Optional[X]`, `Union[X, None]`,
        quoted forward refs (`"X"`) and `list[X]`/`Iterable[X]` -> X.
        Returns None when the name is not a known project class.
        """
        if ann is None: return None
        def pick(node):
            if isinstance(node, ast.Name) and node.id != "None": return node.id
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                nm = node.value.strip().strip('"\'')
                return nm if nm.isidentifier() else None
            if isinstance(node, ast.Attribute): return node.attr
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
                return pick(node.left) or pick(node.right)
            if isinstance(node, ast.Subscript):
                el = node.slice
                els = el.elts if isinstance(el, ast.Tuple) else [el]
                for e in els:
                    r = pick(e)
                    if r and r in known: return r
                return None
            return None
        nm = pick(ann)
        return nm if nm in known else None

    for node in tree.body:
        if isinstance(node,(ast.FunctionDef, ast.AsyncFunctionDef)):
            name=node.name; q=f"{mod_dotted}.{name}"
            top_funcs.append(name); symbols.append((name,q,"function",node.lineno,node.end_lineno))
        elif isinstance(node,ast.ClassDef):
            cname=node.name; qc=f"{mod_dotted}.{cname}"; top_classes.append(cname)
            class_methods[cname]=set()
            symbols.append((cname,qc,"class",node.lineno,node.end_lineno))
            for m in node.body:
                if isinstance(m,(ast.FunctionDef, ast.AsyncFunctionDef)):
                    qcm=f"{mod_dotted}.{cname}.{m.name}"; class_methods[cname].add(m.name)
                    symbols.append((f"{cname}.{m.name}",qcm,"method",m.lineno,m.end_lineno) )

    # imports: map local name -> (dst_file, target_qname_or_module, is_attr_symbol?)
    imported = {}   # local_name -> dict(dst_file=..., dst_mod=..., kind='module'|'symbol', qname=...)
    import_targets = set()  # set of dst file paths this module imports

    def add_import(local_name, dst_file, dst_mod, target_qname, kind):
        imported[local_name]={"dst_file":dst_file,"dst_mod":dst_mod,"qname":target_qname,"kind":kind}
        if dst_file: import_targets.add(dst_file)

    for node in ast.walk(tree):
        if isinstance(node,ast.ImportFrom):
            level = node.level; mod = node.module or ""
            absmod = node.module if level==0 else abs_for_relative(file_path, level, node.module)
            dst_file = module_to_file(absmod) if absmod else None
            for a in node.names:
                aname=a.name; alias=a.asname or aname
                # `from X import y`: alias refers to symbol y in module X (if it's a symbol), else submodule.
                target_q = f"{absmod}.{aname}" if absmod else None
                add_import(alias, dst_file, absmod, target_q, "symbol")
        elif isinstance(node,ast.Import):
            for a in node.names:
                parts=a.name.split("."); alias=a.asname or parts[-1]; base=parts[-2] if len(parts)>1 else None
                absmod = a.name; dst_file = module_to_file(absmod)
                add_import(alias,dst_file,absmod,f"{absmod}.{parts[-1]}", "module")

    # call edges: caller qname of enclosing top-level func/method -> callee. Need per-node scope owner.
    # Walk with parent tracking for function-owner attribution.
    def name_of(n):
        if isinstance(n,ast.Name): return n.id
        if isinstance(n,ast.Attribute): return n.attr
        return None

    call_edges=[]
    # map each Call to its enclosing func/method qname by scanning defs and their bodies
    owners=[]  # (qname_of_owner, [nodes-in-body])
    def collect_owners(body_iter, owner_q):
        for n in body_iter:
            if isinstance(n,(ast.FunctionDef, ast.AsyncFunctionDef)):
                oq = f"{mod_dotted}.{n.name}"
                yield from walk_body(n.body) and [] or []   # placeholder (unused)
    # simpler: two-level — attribute each call to the nearest enclosing function via parent map.
    parent={}
    for p in ast.walk(tree):
        for c in ast.iter_child_nodes(p): parent[id(c)]=p
    def owner_of(n):
        cur=n
        while True:
            par=parent.get(id(cur))
            if par is None: return f"{mod_dotted}.<module>"
            if isinstance(par,(ast.FunctionDef, ast.AsyncFunctionDef)):
                nm=par.name; g=parent.get(id(par))
                cls = g.name if (g and isinstance(g,ast.ClassDef)) else None
                return f"{mod_dotted}.{cls}.{nm}" if cls else f"{mod_dotted}.{nm}"
            cur=par
    # === local type inference: track variable types within each function ===
    # Step A: class_init_attrs — for classes in THIS file, what __init__ assigns to self.attr
    class_init_attrs = {}  # ClassName -> {attr_name: InitClassName}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            ca = {}
            for m in node.body:
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and m.name == "__init__":
                    for stmt in m.body:
                        tgt, val = _assign_target_val(stmt)
                        if (tgt is not None and isinstance(tgt, ast.Attribute)
                            and isinstance(tgt.value, ast.Name) and tgt.value.id == "self"):
                            aname = tgt.attr
                            if isinstance(val, ast.Call) and isinstance(val.func, ast.Name):
                                ca[aname] = val.func.id  # e.g. self.furnace = FurnaceState(...) → {"furnace": "FurnaceState"}
            class_init_attrs[node.name] = ca
    # Step B: per-function local variable types
    # func_local_types: {func_qname: {var_name: ClassName}}
    # Use global_class_attrs (all classes project-wide) for cross-file resolution.
    gca = global_class_attrs  # alias for brevity
    func_local_types = {}
    for fn_node in ast.walk(tree):
        if not isinstance(fn_node, (ast.FunctionDef, ast.AsyncFunctionDef)): continue
        # determine enclosing class (if any)
        enc_class = None
        cur = fn_node
        while True:
            par = parent.get(id(cur))
            if par is None: break
            if isinstance(par, ast.ClassDef): enc_class = par.name; break
            cur = par
        fqn = f"{mod_dotted}.{enc_class}.{fn_node.name}" if enc_class else f"{mod_dotted}.{fn_node.name}"
        # collect parameter names (and annotation-declared types)
        param_names = set()
        all_args = list(fn_node.args.args) + list(fn_node.args.kwonlyargs) + list(getattr(fn_node.args, "posonlyargs", []))
        for a in all_args:
            param_names.add(a.arg)
        locals_map = {}
        # Rule 0: parameter annotation `def f(c: ChestState)` -> c: ChestState
        for a in all_args:
            cn = _ann_class(a.annotation, gca)
            if cn: locals_map[a.arg] = cn

        def _unwrap_ifexp(val):
            """If `x = <expr> if cond else None`, unwrap to get the real expr."""
            if isinstance(val, ast.IfExp): return val.body
            return val

        def _scan_stmts(stmts):
            for stmt in stmts:
                # recurse first: non-Assign statements (If/For/While/Try/With) must not be skipped
                if isinstance(stmt, (ast.If, ast.For, ast.While, ast.With)):
                    _scan_stmts(stmt.body)
                    _scan_stmts(getattr(stmt, "orelse", None) or [])
                elif isinstance(stmt, ast.Try):
                    _scan_stmts(stmt.body)
                    for h in stmt.handlers:
                        _scan_stmts(h.body)
                # handle both ast.Assign and ast.AnnAssign
                if isinstance(stmt, ast.Assign) and len(stmt.targets)==1:
                    tgt = stmt.targets[0]; val_raw = stmt.value
                elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                    tgt = stmt.target; val_raw = stmt.value
                else:
                    continue
                if not isinstance(tgt, ast.Name): continue
                varname = tgt.id; val = val_raw
                # Unwrap IfExp: x = <call> if cond else None → look at true branch
                real_val = _unwrap_ifexp(val)
                # Rule 1: x = SomeClass(...) — direct construction in this file
                # NB: getattr(...) is also a Call with Name func — let it fall through to Rule 4.
                if (isinstance(real_val, ast.Call) and isinstance(real_val.func, ast.Name)
                        and real_val.func.id != "getattr"):
                    if real_val.func.id in top_classes:
                        locals_map[varname] = real_val.func.id
                    elif real_val.func.id in gca:
                        locals_map[varname] = real_val.func.id  # cross-file class ref
                # Rule 2: x = self.attr — resolve via class_init_attrs
                elif (isinstance(real_val, ast.Attribute) and isinstance(real_val.value, ast.Name)
                      and real_val.value.id == "self" and enc_class is not None):
                    if real_val.attr in gca.get(enc_class, {}):
                        locals_map[varname] = gca[enc_class][real_val.attr]
                # Rule 3: x = y.attr — resolve via known type of y (local var or param)
                elif (isinstance(real_val, ast.Attribute) and isinstance(real_val.value, ast.Name)):
                    base_var = real_val.value.id
                    if base_var in locals_map:
                        bt = locals_map[base_var]
                        if real_val.attr in gca.get(bt, {}):
                            locals_map[varname] = gca[bt][real_val.attr]
                    elif base_var in param_names:
                        # Parameter heuristic: look for classes that have this attr
                        candidates = [cn for cn, attrs in gca.items() if real_val.attr in attrs]
                        if len(candidates) == 1:
                            locals_map[base_var] = candidates[0]
                            # Also resolve the current var from param type + attr
                            resolved_cls = candidates[0]
                            if real_val.attr in gca.get(resolved_cls, {}):
                                locals_map[varname] = gca[resolved_cls][real_val.attr]
                # Rule 4: x = getattr(y, "attr", ...) — resolve via known type of y
                elif (isinstance(real_val, ast.Call) and isinstance(real_val.func, ast.Name)
                      and real_val.func.id == "getattr" and len(real_val.args) >= 2
                      and isinstance(real_val.args[0], ast.Name) and isinstance(real_val.args[1], ast.Constant)):
                    base_var = real_val.args[0].id; attr_str = real_val.args[1].value
                    # param heuristic: resolve base_var type from the attribute it is read with
                    if base_var not in locals_map and base_var in param_names:
                        cands = [cn for cn, attrs in gca.items() if attr_str in attrs]
                        if len(cands) == 1:
                            locals_map[base_var] = cands[0]
                    if base_var in locals_map:
                        bt = locals_map[base_var]
                        if attr_str in gca.get(bt, {}):
                            locals_map[varname] = gca[bt][attr_str]
        _scan_stmts(fn_node.body)
        func_local_types[fqn] = locals_map
    # === end local type inference setup ===
    for n in ast.walk(tree):
        if isinstance(n,ast.Call):
            fname=name_of(n.func)
            base=None; attr=None
            fn=n.func
            if isinstance(fn,ast.Attribute):
                base = name_of(fn.value)  # Name or Attribute->its Name? only handle Name/Attribute.Name
                bv=fn.value
                base_name = bv.id if isinstance(bv,ast.Name) else (bv.attr if isinstance(bv,ast.Attribute) else None)
                attr=fn.attr; base=base_name
            elif isinstance(fn,ast.Name):
                attr=None; base=fn.id
            else: continue

            callee_qn=None; callee_file=None; conf="heuristic"
            # 1) direct name call resolved via imported map (cross-file) OR top-level same file skipped here (we record cross only)
            if attr is None and base in imported:
                info=imported[base]
                callee_qn=info["qname"]; callee_file=info["dst_file"]; conf="static"
            # 2) attribute call: base name resolves to an imported class symbol AND attr matches a method of that class.
            if attr is not None and base in imported:
                info=imported[base]
                cls_name = base   # alias == class name typically; try match by dotted last segment too
                cand_classes=[cls_name] + [info["dst_mod"].split(".")[-1]] if info.get("dst_mod") else [cls_name]
                for cc in cand_classes:
                    if cc in class_methods and attr in class_methods[cc]:
                        callee_qn=f"{info['dst_mod']}.{cc}.{attr}"; callee_file=info["dst_file"]; conf="static"
            # 3) self/cls attribute call: resolve against the enclosing class's own methods (intra-class).
            if attr is not None and base in ("self", "cls"):
                owner_q = owner_of(n)
                # owner format: mod.dotted.ClassName.method — extract ClassName
                parts = owner_q.rsplit(".", 2)   # [mod, Class, method]
                if len(parts) == 3 and parts[1] in class_methods:
                    cls_enc = parts[1]
                    if attr in class_methods[cls_enc]:
                        callee_qn = f"{mod_dotted}.{cls_enc}.{attr}"
                        callee_file = file_path   # same file
                        conf = "static"
            # 4) local variable with known type: resolve against that class's methods.
            if attr is not None and base not in ("self", "cls"):
                owner_q = owner_of(n)
                ltypes = func_local_types.get(owner_q, {})
                if base in ltypes:
                    var_cls = ltypes[base]  # e.g. "FurnaceState"
                    # try same-file class first
                    if var_cls in class_methods and attr in class_methods[var_cls]:
                        callee_qn = f"{mod_dotted}.{var_cls}.{attr}"
                        callee_file = file_path
                        conf = "inferred"
                    # cross-file: look up class in global map
                    elif var_cls in class_file_map:
                        cls_file, cls_mod = class_file_map[var_cls]
                        callee_qn = f"{cls_mod}.{var_cls}.{attr}"
                        callee_file = cls_file
                        conf = "inferred"
                # 5) last resort: method name has exactly ONE owning class project-wide.
                if not callee_qn and attr in method_owners:
                    var_cls = method_owners[attr]
                    if var_cls in class_file_map:
                        cls_file, cls_mod = class_file_map[var_cls]
                        callee_qn = f"{cls_mod}.{var_cls}.{attr}"
                        callee_file = cls_file
                        conf = "heuristic"
            # also match bare imported *module* attribute call (e.g. item.X(...) where X a function): handled by case1 when alias maps symbol qname
            if callee_qn and callee_file:
                caller_qn=owner_of(n)
                call_edges.append((caller_qn, callee_qn, file_path, callee_file, n.lineno, conf))

    # action-key catalog (dynamic dispatch by string keys: producer / consumer)
    const_map = {}
    for n in tree.body:
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
           and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
            const_map[n.targets[0].id] = n.value.value
    refs = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            for kw in n.keywords:
                if kw.arg == 'action':
                    k = None
                    k = _actval(kw.value)
                    if k and _looks_like_action(k): refs.append(("producer", k, owner_of(n), file_path, n.lineno))
        if isinstance(n, ast.Compare):
            for s in [n.left] + list(n.comparators):
                v=_actval(s)
                if v is not None and _is_action_key(v): refs.append(("consumer", v, owner_of(n), file_path, n.lineno))
        if isinstance(n, ast.Dict):
            for key in n.keys:
                v=_actval(key)
                if isinstance(v,str) and _is_action_key(v): refs.append(("consumer", v.rstrip(":"), owner_of(n), file_path, n.lineno))

        if isinstance(n, ast.Match):
            for c in n.cases:
                for v in _match_keyvals(c.pattern):
                    if _is_action_key(v): refs.append(("consumer", v.rstrip(":"), owner_of(n), file_path, n.lineno))
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr in ("startswith", "endswith") and n.args):
            v=_actval(n.args[0])
            if isinstance(v,str): refs.append(("consumer", v.rstrip(":"), owner_of(n), file_path, n.lineno))
    return dict(mod_dotted=mod_dotted, path=file_path, loc=loc, symbols=symbols,
                import_targets=sorted(import_targets), call_edges=call_edges, refs=refs)



# ---------- build ----------
def build():
    global _ACTKEYS
    files=list(iter_pyfiles()); all_refs=[]
    _ACTKEYS=collect_action_keys()
    _ACTKEYS=collect_action_keys()
    global _CONSTS; _CONSTS={}
    for p in files: _CONSTS.update(collect_consts(p))
    conn=sqlite3.connect(DB); cur=conn.cursor()
    cur.executescript("""drop table if exists files; drop table if exists symbols;
      drop table if exists import_edges; drop table if exists call_edges;
      drop table if exists meta; drop table if exists refs;""")
    cur.execute("create table files(id integer primary key, path text unique, module_dotted text, loc int)")
    cur.execute("create table symbols(id integer primary key, file_id int, dotted_name text, qname text, kind text, start_line int, end_line int)")
    cur.execute("create index idx_sym_qname on symbols(qname)")
    cur.execute("create index idx_sym_file on symbols(file_id)")
    cur.execute("create table import_edges(src_file_id int, dst_file_id int, alias text, dst_module text, local_name text)")
    cur.execute("create table call_edges(caller_qname text, callee_qname text, caller_file_path text, callee_file_path text, start_line int, confidence text)")
    cur.execute("create index idx_call_callee on call_edges(callee_qname)")
    cur.execute("create table meta(key text primary key,value text)")
    cur.execute("create table refs(role text,key text,qname text,file_path text,line int)")
    # pass 1: register files to get file_id map
    path2id={}
    for f in sorted(set(files)):
        cur.execute("insert into files(path,module_dotted,loc) values(?,?,?)",(f,file_to_module(f),0)); fid=cur.lastrowid; path2id[f]=fid
    conn.commit()
    # pass 2: extract per file -> symbols + edges
    # Pre-pass: collect global class_init_attrs for cross-file local type inference
    global_class_attrs = {}
    class_file_map = {}
    method_owners = {}
    for f in sorted(set(files)):
        try: _t = ast.parse(open(f).read())
        except Exception: continue
        for node in _t.body:
            if isinstance(node, ast.ClassDef):
                for _m in node.body:   # method-owner map: name -> class (only when unique)
                    if isinstance(_m, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if _m.name in _BUILTIN_METHODS or _m.name.startswith("__"): continue
                        _owner = method_owners.get(_m.name)
                        if _owner is None: method_owners[_m.name] = node.name
                        elif _owner != node.name: method_owners[_m.name] = ""   # ambiguous -> drop
                ca = {}
                for m in node.body:
                    if isinstance(m, (ast.FunctionDef,)) and m.name == "__init__":
                        for stmt in m.body:
                            # handle both Assign and AnnAssign
                            if isinstance(stmt, ast.Assign) and len(stmt.targets)==1:
                                _tgt = stmt.targets[0]; _val = stmt.value
                            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                                _tgt = stmt.target; _val = stmt.value
                            else:
                                continue
                            if (isinstance(_tgt, ast.Attribute)
                                and isinstance(_tgt.value, ast.Name)
                                and _tgt.value.id == "self"):
                                if isinstance(_val, ast.IfExp): _val = _val.body
                                if isinstance(_val, ast.Call) and isinstance(_val.func, ast.Name):
                                    ca[_tgt.attr] = _val.func.id
                                # Also: type annotation `self.attr: SomeClass | None = ...`
                                elif (isinstance(stmt, ast.AnnAssign)
                                      and stmt.annotation is not None):
                                    ann = stmt.annotation
                                    cls_from_ann = None
                                    if isinstance(ann, ast.Name) and ann.id != "None":
                                        cls_from_ann = ann.id
                                    # Handle `X | None` (BinOp BitOr in py<3.10, Union in 3.10+)
                                    elif isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
                                        for part in [ann.left, ann.right]:
                                            if isinstance(part, ast.Name) and part.id != "None":
                                                cls_from_ann = part.id; break
                                    # Handle typing.Optional[X] / Union[X, None]
                                    elif (isinstance(ann, ast.Subscript)
                                          and isinstance(ann.value, ast.Name)):
                                        _uname = ann.value.id
                                        if _uname in ("Optional", "Union"):
                                            slice_val = ann.slice
                                            elems = slice_val.elts if isinstance(slice_val, ast.Tuple) else [slice_val]
                                            for e in elems:
                                                if isinstance(e, ast.Name) and e.id != "None":
                                                    cls_from_ann = e.id; break
                                    if cls_from_ann and _tgt.attr not in ca:
                                        ca[_tgt.attr] = cls_from_ann
                global_class_attrs[node.name] = ca
                class_file_map[node.name] = (f, file_to_module(f))
    import_targets_by_file={}
    for f in sorted(set(files)):
        d=extract(f, global_class_attrs, class_file_map, method_owners)
        if not d: continue
        fid=path2id[f]
        cur.execute("update files set loc=? where path=?",(d["loc"],f))
        for (dnm,qn,kind,s,e) in d["symbols"]:
            cur.execute("insert into symbols(file_id,dotted_name,qname,kind,start_line,end_line) values(?,?,?,?,?,?)",(fid,dnm,qn,kind,s,e))
        import_targets_by_file[f]=d["import_targets"]
        all_refs.extend(d.get("refs",[]))
    conn.commit()
    # pass 3: resolve import edges to dst file ids (need module->file map; recompute on demand)
    for f in sorted(set(files)):
        d=extract(f, global_class_attrs, class_file_map, method_owners); fid=path2id[f]
        if not d: continue
        for t in d["import_targets"]:
            did=path2id.get(t)
            if did is None: continue   # imported module outside indexed set (pygame, dataclasses...) skip cross-file-only
            cur.execute("insert into import_edges(src_file_id,dst_file_id) values(?,?)",(fid,did))
    for f in sorted(set(files)):
        d=extract(f, global_class_attrs, class_file_map, method_owners); fid=path2id[f]
        if not d: continue
        for (cqn,cqn2,cf,cp,l,cnf) in d["call_edges"]:
            cur.execute("insert into call_edges values(?,?,?,?,?,?)",(cqn,cqn2,f,cp,l,cnf))
    conn.commit()
    for (role,k,qn,fp,l) in all_refs: cur.execute("insert into refs(role,key,qname,file_path,line) values(?,?,?,?,?)",(role,k,qn,fp,l)); conn.commit()
    cur.execute("delete from meta where key='pyhash'"); cur.execute("insert into meta(key,value) values('pyhash',?)",(compute_pyhash(),)); conn.commit()
    n_files=len(path2id); n_sym=cur.execute("select count(*) from symbols").fetchone()[0]
    n_imp=cur.execute("select count(*) from import_edges").fetchone()[0]; n_call=cur.execute("select count(*) from call_edges").fetchone()[0]
    conn.close()
    print(f"OK indexed: {n_files} files, {n_sym} symbols, {n_imp} import edges, {n_call} cross-file calls -> {os.path.relpath(DB,ROOT)}")


SKIP = (".venv","__pycache__",".git","/tests","/docs")
CAP=40   # max rows shown per query, to keep small-context models' window clean
_ACTKEYS=set()   # canonical action keys/prefixes, filled by collect_action_keys()


def _is_action_key(v):
    if not _ACTKEYS: return False
    if v in _ACTKEYS: return True
    return any(v.startswith(p[:-1]) for p in _ACTKEYS if p.endswith(":"))


_ARGP = {"store_true","store_false","count","append","help","version"}
def _actval(node):
    """Resolve an action-value node to str (string literal or known ALLCAPS constant)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str): return node.value
    if isinstance(node, ast.Name) and node.id in _CONSTS: return _CONSTS[node.id]
    return None
def _match_keyvals(pattern):
    """Yield action-like str values from a match-case pattern (Constant/Name/ValuePattern/Or)."""
    out=[]
    def walk(p):
        if p is None: return
        v=_actval(p)
        if isinstance(v,str): out.append(v)
        MV=getattr(ast, "MatchValue", None); MO=getattr(ast, "MatchOr", None)
        if MV is not None and isinstance(p, MV): walk(p.value)
        elif MO is not None and isinstance(p, MO): [walk(x) for x in p.patterns]
    walk(pattern); return out

def _looks_like_action(k):
    if k in _ARGP: return False
    return (_is_action_key(k) or bool(re.fullmatch(r"[a-z_][a-z0-9_:]{1,}", k)))


def collect_action_keys():
    import ast as _ast
    keys=set()
    for p in iter_pyfiles():
        try: t=_ast.parse(open(p).read(), filename=p)
        except Exception: continue
        for n in t.body:
            if (isinstance(n,_ast.Assign) and len(n.targets)==1 and isinstance(n.targets[0],_ast.Name)
                and (n.targets[0].id.startswith("ACTION_") or n.targets[0].id.endswith("_PREFIX"))
                and isinstance(n.value,_ast.Constant) and isinstance(n.value.value,str)):
                keys.add(n.value.value)
        for n in _ast.walk(t):
            if isinstance(n,_ast.Call):
                for kw in n.keywords:
                    if kw.arg=="action" and isinstance(kw.value,_ast.Constant) and isinstance(kw.value.value,str): keys.add(kw.value.value)
    return keys


def iter_pyfiles():
    for dirp,dn,fn in os.walk(ROOT):
        if any(s in dirp for s in SKIP): continue
        for f in fn:
            if f.endswith(".py") and not f.startswith("codegraph.py"):
                yield os.path.join(dirp,f)


def compute_pyhash():
    import hashlib
    parts=[]
    for p in sorted(iter_pyfiles()):
        st=os.stat(p); parts.append(f"{os.path.relpath(p,ROOT)}|{st.st_size}|{int(st.st_mtime)}")
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def is_stale():
    conn=connect(); r=conn.execute("select value from meta where key='pyhash'").fetchone(); conn.close()
    if not r: return True
    return r[0] != compute_pyhash()


def connect(): return sqlite3.connect(DB)

# ---------- queries ----------
def cmd_symbol(q):
    conn=connect(); cur=conn.cursor()
    rows=cur.execute("select qname,kind,start_line,end_line,f.path,f.module_dotted from symbols s join files f on s.file_id=f.id where s.qname like ? order by length(s.qname)",(f"%{q}%",)).fetchall()
    print(f"== символы по '{q}': {len(rows)} ==")
    for qn,kind,s,e,path,mod in rows[:20]:
        print(f"  [{kind}] {qn}\n       {os.path.relpath(path,ROOT)}:{s}-{e}")
    # callers/callees of matched symbols (cross-file)
    if rows:
        for qn,*_ in rows[:5]:
            cal=cur.execute("select distinct caller_qname,start_line from call_edges where callee_qname=?",(qn,)).fetchall()
            cac=cur.execute("select distinct callee_qname,callee_file_path,start_line,confidence from call_edges where caller_qname=?",(qn,)).fetchall()
            if cal: print(f"    callers({qn}): "+", ".join(f"{c}[L{l}]" for c,l in cal))
            if cac: print(f"    callees({qn}): "+", ".join(f"{c}(conf={cf})@{os.path.relpath(cp,ROOT)}[L{l}]" for c,cp,l,cf in cac))
    conn.close()

def cmd_impact(target):
    """transitive reverse reachability: which files depend on this file (blast radius)."""
    conn=connect(); cur=conn.cursor()
    r=None
    if target.endswith(".py"):
        p=os.path.abspath(target); r=cur.execute("select id,path from files where path=?",(p,)).fetchone()
    else:
        m=target; # treat as dotted module name
        r=cur.execute("select id,path from files where module_dotted=?",(m,)).fetchone() or \
            cur.execute("select id,path from files where path=?",(os.path.join(ROOT,m.replace('.','/')+'.py'),)).fetchone()
    if not r: print(f"не найден файл/модуль: {target}"); conn.close(); return
    fid=r[0]
    # BFS reverse over import_edges (who imports me) 
    seen={fid}; stack=[fid]; out=[]
    while stack:
        x=stack.pop()
        for (sid,) in cur.execute("select src_file_id from import_edges where dst_file_id=?",(x,)).fetchall():
            if sid not in seen: seen.add(sid); stack.append(sid)
    names=cur.execute(f"select path,module_dotted,loc from files where id in ({','.join('?'*len(seen))})",list(seen)).fetchall()
    print(f"\n== БЛАСТ RADIUS (зависят от): {os.path.relpath(r[1],ROOT)} ==")
    for p,m,l in sorted(names,key=lambda x:-x[2]):
        print(f"  {l:6d} стр   {m:45s} {os.path.relpath(p,ROOT)}")
    print(f"  → всего затронуты файлы: {len(seen)-1}")
    conn.close()

def cmd_callers(qn):
    conn=connect(); cur=conn.cursor().execute("select distinct caller_qname,c.start_line,f2.path from call_edges c join files f2 on c.caller_file_path=f2.path where callee_qname=? order by f2.path,start_line",(qn,)).fetchall()
    print(f"callers({qn}): {len(cur)}")
    for a,l,p in cur[:CAP]: print(f"  {a} @ {os.path.relpath(p,ROOT)}:{l}")
    if len(cur)>CAP: print(f"   …ещё {len(cur)-CAP} (повысить CAP в codegraph.py)"); conn.close()

def cmd_callees(qn):
    conn=connect(); cur=conn.cursor().execute("select distinct callee_qname,callee_file_path,start_line from call_edges where caller_qname=? order by callee_file_path,start_line",(qn,)).fetchall()
    print(f"callees({qn}): {len(cur)}")
    for a,p,l in cur[:CAP]: print(f"  {a} @ {os.path.relpath(p,ROOT)}:{l}")
    if len(cur)>CAP: print(f"   …ещё {len(cur)-CAP} (повысить CAP в codegraph.py)"); conn.close()


def cmd_paths(a,b):
    conn=connect(); cur=conn.cursor()
    # all qnames in the call graph
    qset=set()
    for (cq,cq2) in cur.execute("select caller_qname,callee_qname from call_edges").fetchall(): qset.add(cq); qset.add(cq2)
    for (qn,) in cur.execute("select distinct qname from symbols"): qset.add(qn)
    # adjacency both directions
    fwd={}; rev={}
    for cq,cq2,cf,cp in cur.execute("select caller_qname,callee_qname,caller_file_path,callee_file_path from call_edges").fetchall():
        fwd.setdefault(cq,set()).add((cq2,cp)); rev.setdefault(cq2,set()).add((cq,cf))
    srcs={q for q in qset if a.lower() in q.lower()}
    dst_exact={q for q in qset if (q==b or q.endswith('.'+b))}
    dsts = dst_exact if dst_exact else {q for q in qset if b.lower() in q.lower()}
    def bfs(adj, start, goal):
        from collections import deque
        prev={start:None}; dq=deque([start]); found=None
        while dq and not found:
            n=dq.popleft()
            if n in goal: found=n; break
            for nx,_ in adj.get(n,()):
                if nx not in prev: prev[nx]=n; dq.append(nx)
        return (prev,found) if found else None
    best=None; blen=10**9
    for adj,st,goal,d in ((fwd,srcs,dsts,'f'),(rev,dsts,srcs,'r')):
        res=bfs(adj,next(iter(st)),goal)
        if not res: continue
        prev,found=res; chain=[found]
        while prev[chain[-1]] is not None: chain.append(prev[chain[-1]])
        if len(chain)<blen: blen=len(chain); best=(d,chain[::-1])
    if not best:
        print(f"пути между '{a}' и '{b}': НЕ найден (динамические вызовы/getattr не отслеживаются)"); conn.close(); return
    d,chain=best; print(f"== путь ({d}) {a} → {b}: {len(chain)} узлов ==")
    for i,q in enumerate(chain):
        loc=cur.execute("select f.path,start_line from symbols s join files f on s.file_id=f.id where s.qname=?",(q,)).fetchone()
        tail = "" if not loc else f"  [{os.path.relpath(loc[0],ROOT)}:{loc[1]}]"
        print(f"  {i+1}. {q}{tail}")
    conn.close()


def cmd_actions():
    conn=connect(); cur=conn.cursor()
    rows=cur.execute("select key, sum(role='producer') p, sum(role='consumer') c from refs group by key order by (c+p) desc,key").fetchall()
    print(f"action-ключей: {len(rows)}")
    for k,p,c in rows[:CAP]: print(f"  {k}   producer={p or 0} consumer={c or 0}")
    if len(rows)>CAP: print(f"   …ещё {len(rows)-CAP}"); conn.close()


def all_rows(cur,k):
    rows=cur.execute("select role,key,qname,file_path,line from refs").fetchall()
    base=k.rstrip(":")
    out=[]
    for r in rows:
        role,kr=r[0],r[1]
        if role=="producer":
            ok = kr==base or (kr.endswith(":") and base.startswith(kr[:-1]))
        else:   # consumer
            ok = kr==base or base.startswith(kr)  # family prefixes like "furnace_"
        if ok: out.append(r)
    return sorted(out,key=lambda r:(r[0]!="consumer",r[4]))
def cmd_ref(k):
    conn=connect(); cur=conn.cursor()
    rows=all_rows(cur,k)
    if not rows: print(f"action-ключ '{k}' не найден"); conn.close(); return
    pro=[r for r in rows if r[0]=="producer"]; con=[r for r in rows if r[0]=="consumer"]
    def show(lst,tag):
        if not lst: return
        print(f"{tag}: {len(lst)}")
        for _,_,q,p,l in lst[:CAP]: print(f"  [{q}] {os.path.relpath(p,ROOT)}:{l}")
    show(pro,"PRODUCERS (где создаётся Row)"); show(con,"CONSUMERS (кто обрабатывает)")
    conn.close()


def cmd_dead():
    """Файлы без собственных def — только import→re-export (фасады/агрегаторы).

    Отличает живые фасады (их импортируют) от настоящих мертвецов (не импортирует
    никто и они ничего не реэкспортируют). Так агент узнаёт «этот файл не трогать»
    из графа, а не из заметок в документации.
    """
    conn=connect(); cur=conn.cursor()
    rows=cur.execute("""
        select f.path, f.module_dotted, f.loc,
               (select count(*) from symbols s where s.file_id=f.id) nsym,
               (select count(*) from import_edges i where i.src_file_id=f.id) nout,
               (select count(*) from import_edges i where i.dst_file_id=f.id) nin
        from files f""").fetchall()
    facade, orphan, markers = [], [], []
    for p,mod,loc,nsym,nout,nin in rows:
        if nsym: continue                      # есть свои def — обычный модуль
        rel=os.path.relpath(p,ROOT)
        if not nout:                           # ни def, ни import — маркер пакета
            markers.append((rel,loc))          # (__init__.py, conftest.py)
        elif nin: facade.append((rel,loc,nout,nin))
        else: orphan.append((rel,loc,nout))
    if facade:
        print(f"ФАСАДЫ (re-export, живые): {len(facade)}")
        for rel,loc,nout,nin in sorted(facade,key=lambda x:-x[3]):
            print(f"  {loc:5d} стр  ← импортируют {nin:2d}  экспорт {nout:2d}  {rel}")
    if orphan:
        print(f"\nСИРОТЫ (re-export, но никто не импортирует — код без потребителей): {len(orphan)}")
        for rel,loc,nout in sorted(orphan):
            print(f"  {loc:5d} стр  экспорт {nout:2d}  {rel}")
    if markers:
        print(f"\nМАРКЕРЫ (маркер пакета / инфраструктура — не код): {len(markers)}")
        for rel,loc in sorted(markers): print(f"  {loc:5d} стр  {rel}")
    if not (facade or orphan or markers): print("файлов-реэкспортёров нет")
    conn.close()


def cmd_check():
    print("stale" if is_stale() else "fresh")


def cmd_rebuild(force=False):
    if not force and not is_stale():
        print("index fresh — rebuild skipped (use `build` to force)")
        return
    build()


def cmd_install_hook():
    hook=os.path.join(ROOT,".git","hooks","pre-commit")
    os.makedirs(os.path.dirname(hook),exist_ok=True)
    txt=("#!/bin/sh\n"
         "# auto-rebuild codegraph index when .py files change\n"
         f"{sys.executable} {os.path.abspath(__file__)} rebuild || true\n")
    open(hook,"w").write(txt); os.chmod(hook,0o755)
    print("installed "+hook)


if __name__=="__main__":
    ap=argparse.ArgumentParser(); sub=ap.add_subparsers(dest="cmd",required=True)
    sub.add_parser("build")
    sp=sub.add_parser("symbol"); sp.add_argument("q")
    sp=sub.add_parser("impact"); sp.add_argument("target")
    sp=sub.add_parser("callers"); sp.add_argument("qn")
    sub.add_parser("callees").add_argument("qn")
    sub.add_parser("check")
    sub.add_parser("dead")
    sp=sub.add_parser("rebuild"); sp.add_argument("--force",action="store_true")
    sub.add_parser("install-hook")
    sp=sub.add_parser("paths"); sp.add_argument("a"); sp.add_argument("b")
    sub.add_parser("actions"); sp=sub.add_parser("ref"); sp.add_argument("k")
    args=ap.parse_args()
    if args.cmd=="build": build()
    elif args.cmd=="symbol": cmd_symbol(args.q)
    elif args.cmd=="impact": cmd_impact(args.target)
    elif args.cmd=="callers": cmd_callers(args.qn)
    elif args.cmd=="callees": cmd_callees(args.qn)
    elif args.cmd=="check": cmd_check()
    elif args.cmd=="dead": cmd_dead()
    elif args.cmd=="rebuild": cmd_rebuild(args.force)
    elif args.cmd=="install-hook": cmd_install_hook()
    elif args.cmd=="paths": cmd_paths(args.a,args.b)
    elif args.cmd=="actions": cmd_actions()
    elif args.cmd=="ref": cmd_ref(args.k)
