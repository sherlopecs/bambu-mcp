"""Build data/settings_catalog.json from the Bambu Studio C++ sources (dev tool, run when Studio updates).

Usage: python build_catalog.py <dir with PrintConfig.cpp, Tab.cpp, Preset.cpp, PresetBundle.cpp> <studio version>

Sources: github.com/bambulab/BambuStudio at the tag of the installed version, files
src/libslic3r/PrintConfig.cpp, src/slic3r/GUI/Tab.cpp, src/libslic3r/Preset.cpp, src/libslic3r/PresetBundle.cpp.
For every option it records: GUI label, tab/page/group where Studio shows it, wiki link, type, unit, min/max,
mode (simple/advanced/develop), enum values + GUI labels, default (raw C++), which preset kind owns it
(process / filament / printer / project) and whether it has one value per nozzle variant."""
import json, os, re, sys

SRC, VERSION = sys.argv[1], sys.argv[2]
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "settings_catalog.json")
WIKI = "https://wiki.bambulab.com/en/software/bambu-studio/"


def read(name):
    return open(os.path.join(SRC, name), encoding="utf-8").read()


STR = r'"((?:[^"\\]|\\.)*)"'


def c_strings(expr):
    """Concatenate the C string literals in an expression (L("a" "b") -> ab), unescaping simple escapes."""
    parts = re.findall(STR, expr)
    s = "".join(parts)
    return s.replace('\\n', '\n').replace('\\"', '"').replace("\\t", "\t").replace("\\\\", "\\")


def statement(body, field):
    """Text of `def->field = ... ;` (handles multi-line string concatenation)."""
    m = re.search(r"def->" + field + r"\s*=\s*", body)
    if not m:
        return None
    i, depth, in_str, out = m.end(), 0, False, []
    while i < len(body):
        ch = body[i]
        if in_str:
            if ch == "\\":
                out.append(body[i:i + 2]); i += 2; continue
            if ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif ch == ";" and depth <= 0:
                break
        out.append(ch); i += 1
    return "".join(out)


# ---------------------------------------------------------------- PrintConfig.cpp: option definitions
pc = read("PrintConfig.cpp")
opts = {}
for m in re.finditer(r'def\s*=\s*this->add(?:_nullable)?\("([a-z0-9_]+)",\s*(co\w+)\);(.*?)(?=def\s*=\s*this->add|\n\}\n)', pc, re.S):
    key, typ, body = m.groups()
    if key in opts:          # CLI defs at the end reuse some names; keep the first (print config)
        continue
    o = {"type": typ.replace("co", "")}
    for field in ("label", "full_label", "category", "tooltip", "sidetext"):
        st = statement(body, field)
        if st is not None:
            s = c_strings(st)
            if s:
                o[field] = s
    for field in ("min", "max"):
        st = statement(body, field)
        if st is not None:
            o[field] = st.strip()
    st = statement(body, "mode")
    if st:
        o["mode"] = st.strip().replace("com", "").lower()
    vals = re.findall(r"def->enum_values\.(?:push_back|emplace_back)\(" + STR + r"\)", body)
    labs = [c_strings(x) for x in re.findall(r"def->enum_labels\.(?:push_back|emplace_back)\((.*?)\);", body)]
    if vals:
        o["enum_values"] = vals
        if labs:
            o["enum_labels"] = labs
    d = re.search(r"set_default_value\((.*?)\);\s*\n", body, re.S)
    if d:
        o["default_raw"] = re.sub(r"\s+", " ", d.group(1))[:200]
    opts[key] = o
print("options parsed:", len(opts))

# variant sets (one value per nozzle variant, e.g. Direct Drive Standard / High Flow)
def cpp_set(text, name):
    m = re.search(r"std::set<std::string>\s+" + name + r"\s*=\s*\{(.*?)\};", text, re.S)
    return set(re.findall(STR, m.group(1))) if m else set()


variant = {"process": cpp_set(pc, "print_options_with_variant"),
           "filament": cpp_set(pc, "filament_options_with_variant"),
           "printer": cpp_set(pc, "printer_options_with_variant_1") | cpp_set(pc, "printer_options_with_variant_2")}

# ---------------------------------------------------------------- Preset.cpp / PresetBundle.cpp: who owns which key
pr = read("Preset.cpp")


def cpp_vector(text, name):
    m = re.search(r"static std::vector<std::string>\s+" + name + r"\s*\{(.*?)\};", text, re.S)
    body = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S) if m else ""
    body = re.sub(r"//[^\n]*", "", body)
    return re.findall(STR, body)


kinds = {"process": cpp_vector(pr, "s_Preset_print_options"),
         "filament": cpp_vector(pr, "s_Preset_filament_options"),
         "printer": cpp_vector(pr, "s_Preset_printer_options") + cpp_vector(pr, "s_Preset_machine_limits_options"),
         "project": cpp_vector(read("PresetBundle.cpp"), "s_project_options")}
for k, v in kinds.items():
    print(k, len(v))

# ---------------------------------------------------------------- Tab.cpp: where the GUI shows each option
tab = read("Tab.cpp")
TABS = [("Process", r"void TabPrint::build\(\)"), ("Filament", r"void TabFilament::build\(\)"),
        ("Printer", r"void TabPrinter::build_fff\(\)"), ("Printer", r"void TabPrinter::build_unregular_pages"),
        ("Plate", r"void TabPrintPlate::build\(\)"), ("Object", r"void TabPrintModel::build\(\)")]
where = {}
for tab_name, pat in TABS:
    m = re.search(pat, tab)
    if not m:
        continue
    start = m.end()
    nxt = re.search(r"\n(void|bool|int|wxSizer\*|std::\S+)\s+Tab\w*::", tab[start:])
    seg = tab[start:start + (nxt.start() if nxt else 40000)]
    page = group = None
    tokens = re.finditer(r'add_options_page\(L\("([^"]+)"\)|new_optgroup\(L\("([^"]+)"\)'
                         r'|append_single_option_line\("([a-z0-9_]+)"(?:,\s*"([^"]*)")?'
                         r'|(?:append_multi_nozzle_auto_line|append_nozzle_scaled_option)\(\s*\w+,\s*"([a-z0-9_]+)"(?:,\s*"([^"]*)")?'
                         r'|create_single_option_line\("([a-z0-9_]+)"(?:,\s*"([^"]*)")?'
                         r'|get_option\("([a-z0-9_]+)"', seg)
    for t in tokens:
        p, g, k1, path1, k2, path2, k4, path4, k3 = t.groups()
        if p:
            page, group = p, None
        elif g:
            group = g
        else:
            key, path = k1 or k2 or k4 or k3, path1 or path2 or path4
            if key and key not in where:
                w = {"tab": tab_name, "page": page, "group": group}
                if path:
                    w["wiki"] = WIKI + path
                where[key] = w
print("GUI locations:", len(where))

# ---------------------------------------------------------------- merge
catalog = {}
for key, o in opts.items():
    o = dict(o)
    owner = [k for k, v in kinds.items() if key in v]
    if owner:
        o["kind"] = owner[0] if len(owner) == 1 else owner
    if any(key in v for v in variant.values()):
        o["per_nozzle_variant"] = True
    if key in where:
        o["gui"] = where[key]
    catalog[key] = o
os.makedirs(os.path.dirname(OUT), exist_ok=True)
json.dump({"studio_version": VERSION, "source": "github.com/bambulab/BambuStudio tag v" + VERSION,
           "options": catalog}, open(OUT, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
print("wrote", OUT, len(catalog), "options;",
      sum(1 for o in catalog.values() if "gui" in o), "with GUI location;",
      sum(1 for o in catalog.values() if "kind" in o), "with preset kind")
