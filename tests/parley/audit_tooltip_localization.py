"""Inventory Parley's tooltip entry points and validate their text in each shipped language.

Run with --game pointing to the installed CK3 game directory (contains localization/).
The output indexes source declarations; it does not simulate GUI rendering.
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter
import hashlib
import json
from pathlib import Path
import re


LANGUAGES = ("english", "french", "german", "japanese", "korean", "polish",
             "russian", "simp_chinese", "spanish")
MOD = Path(__file__).resolve().parents[2] / "mod/parley"
KEY = r"[A-Za-z0-9_.\-]+"
LOC_LINE = re.compile(rf'^\s*({KEY}):\s*\d*\s*"((?:\\.|[^"\\])*)"\s*(?:#.*)?$')
DB_SUBS = re.compile(r"\$([\w.\-]+)\$")
FORMAT = re.compile(r"#([A-Za-z0-9_;]+|!)")
NO_TEXT = {"tnt_threat_cooldown_empty", "tnt_ai_goal_blank"}
SCRIPT_LEX = re.compile(r'"(?:\\.|[^"\\])*"|#[^\n]*|[{}]')
GUI_PROP = re.compile(r'\b(tooltip|tooltipwidget)\s*=\s*("(?:\\.|[^"\\])*"|\{)')
FULL_LOC = re.compile(rf'\bLocalize\s*\(\s*[\']({KEY})[\']\s*\)')
SCRIPTED_TIP = re.compile(r"\bTntTip\s*\(\s*'([-\w.]+)'\s*\)")
TEXT_PROP = re.compile(rf'\b(text|raw_text|tooltip)\s*=\s*"({KEY})"')
STATIC_SCRIPT_PROP = re.compile(
    r"\b(text|desc|description|selection_tooltip|confirm_text|localization_key|"
    r"custom_tooltip|custom_tooltip_with_no_bullet|TT|TITLE|MESSAGE)\s*=\s*([-\w.$:]+)")
REASON = re.compile(r"\b(custom_description|custom_tooltip|custom_tooltip_with_no_bullet)\s*=\s*(\{|[A-Za-z0-9_.$-]+)")
DEFINITION = re.compile(rf'(?m)^({KEY})\s*=\s*(\{{)')
LOC_VALUE = re.compile(r"\[([^\[\]]+)\]")
LOCALIZED_CONCEPT = re.compile(r"""Concept\(\s*'([^']+)'\s*,\s*'(?:\\.|[^'])*'\s*\)""", re.I)
DYNAMIC_VALUE = re.compile(r"""\b(?:ScriptValue|TntSV|TntBreakdown)\s*\(\s*'(tnt_\w+)'\s*\)""")


def read_text(path):
    return path.read_text(encoding="utf-8-sig")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def substitutions(value, concepts):
    """A declined concept label and a casing flag may differ across languages."""
    expressions = []
    for expr in LOC_VALUE.findall(value):
        expr = LOCALIZED_CONCEPT.sub(r"\1", expr)
        expr = re.sub(r"\|[ELUlc]+$", "", expr)
        expressions.append(concepts.get(expr, expr))
    return Counter(DB_SUBS.findall(value)), Counter(expressions), Counter(re.findall(r"@[\w]+!", value))


def localization_files(mod):
    return {folder.name: sorted(folder.rglob("*.yml")) for folder in (mod / "localization").iterdir()
            if folder.is_dir()}


def locales(mod, concepts, issues):
    result = {}
    localized_files = localization_files(mod)
    for lang in sorted(localized_files.keys() - set(LANGUAGES)):
        issues.append(f"{lang}: unexpected localization directory")
    for lang in LANGUAGES:
        table = {}
        files = localized_files.get(lang, [])
        if not files:
            issues.append(f"{lang}: missing localization directory or files")
        for file in files:
            content = read_text(file)
            lines = content.splitlines()
            if not file.read_bytes().startswith(b"\xef\xbb\xbf") or not lines or lines[0].strip() != f"l_{lang}:":
                issues.append(f"{file.name}: BOM or language header")
            for n, line in enumerate(lines[1:], 2):
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                match = LOC_LINE.fullmatch(line)
                if not match:
                    issues.append(f"{file.name}:{n}: malformed localization entry")
                    continue
                key, value = match.groups()
                if key in table:
                    issues.append(f"{file.name}:{n}: duplicate {key}")
                table[key] = value
                if not value and key not in NO_TEXT:
                    issues.append(f"{file.name}:{n}: empty {key}")
                if value.count("[") != value.count("]") or value.count("$") != 2 * len(DB_SUBS.findall(value)):
                    issues.append(f"{file.name}:{n}: unbalanced substitution in {key}")
                depth = 0
                for tag in FORMAT.findall(value):
                    depth += -1 if tag == "!" else 1
                    if depth < 0:
                        break
                if depth:
                    issues.append(f"{file.name}:{n}: unbalanced format in {key}")
        result[lang] = table
    en = result["english"]
    for lang, table in result.items():
        for key in sorted(en.keys() ^ table.keys()):
            issues.append(f"{lang}: missing or extra key {key}")
        for key in en.keys() & table.keys():
            if substitutions(en[key], concepts) != substitutions(table[key], concepts):
                issues.append(f"{lang}: altered substitution in {key}")
            if Counter(FORMAT.findall(en[key])) != Counter(FORMAT.findall(table[key])):
                issues.append(f"{lang}: inconsistent emphasis or coloring in {key}")
            if en[key].count(r"\n") != table[key].count(r"\n"):
                issues.append(f"{lang}: inconsistent line breaks in {key}")
    return result


class Source:
    def __init__(self, file, mod):
        self.name = file.relative_to(mod).as_posix()
        code = read_text(file)
        # Blanking comments preserves both line numbers and byte-independent string offsets.
        self.code = SCRIPT_LEX.sub(lambda m: " " * len(m[0]) if m[0].startswith("#") else m[0], code)
        self.lines = [m.start() for m in re.finditer("\n", self.code)]
        self.end = {}
        stack = []
        for token in SCRIPT_LEX.finditer(self.code):
            if token[0] == "{":
                stack.append(token.start())
            elif token[0] == "}":
                self.end[stack.pop()] = token.end()
        if stack:
            raise ValueError(f"Unclosed block in {file}")

    def site(self, match):
        return f"{self.name}:{bisect_right(self.lines, match.start()) + 1}"

    def body(self, start):
        return self.code[start:self.end[start]]


def named_refs(text):
    return {key for _, key in TEXT_PROP.findall(text)}


def game_concepts(game):
    """The game defines grammatical plural aliases such as alliances → alliance."""
    out = {}
    for file in (game / "common/game_concepts").glob("*.txt"):
        source = Source(file, game)
        for node in DEFINITION.finditer(source.code):
            key = node[1]
            out[key] = key
            for alias in re.finditer(r"\balias\s*=\s*\{([^{}]+)\}", source.body(node.start(2))):
                out.update(dict.fromkeys(alias[1].split(), key))
    return out


def resolve_loc_template(template, parameters):
    matches = set(DB_SUBS.findall(template))
    if not matches:
        return {template}
    # In the shipped script TT is a whole key and WALLET supplies a resource.
    # Raise for future unknown parameters instead of validating the literal stem.
    resolved = {template}
    for parameter in sorted(matches):
        values = parameters[parameter]
        resolved = {text.replace("$" + parameter + "$", value) for text in resolved for value in values}
    return resolved


def inspect(mod, game):
    errors = []
    concepts = game_concepts(game)
    loc = locales(mod, concepts, errors)
    en = loc["english"]
    files = sorted(p for p in mod.rglob("*") if p.suffix in {".gui", ".txt"})
    files_parsed = [Source(file, mod) for file in files]
    projections = []
    reasons = []
    all_text = set()
    conditional_descriptions = set()
    scripted = {}
    script_items = []
    all_gui_calls = set()
    script_values = set()
    value_calls = set(DYNAMIC_VALUE.findall("\n".join(en.values())))
    script = "\n".join(s.code for s in files_parsed if s.name.startswith(("common/", "events/")))
    parameters = {key: set(re.findall(rf"\b{key}\s*=\s*({KEY})", script)) for key in ("WALLET", "TT")}
    for source in files_parsed:
        text = source.code
        is_gui = source.name.startswith(("gui/", "data_binding/"))
        for m in DEFINITION.finditer(text):
            if any(t in source.name for t in ("/important_actions/", "/decisions/", "/hook_types/", "/character_interactions/")):
                all_text.add(m[1])
            if "/character_interactions/" in source.name and re.search(r"\bextra_icon\s*=", source.body(m.start(2))):
                all_text.add(m[1] + "_extra_icon")
            if "/important_actions/" in source.name:
                for suffix in ("_label", "_desc", "_click", "_combined_label", "_combined_group_label",
                               "_combined_group_name", "_combined_group_description"):
                    all_text.add(m[1] + suffix)
            if "/script_values/" in source.name:
                script_values.add(m[1])
            if "/scripted_guis/" in source.name or "/scripted_triggers/" in source.name:
                scripted[m[1]] = (source, m, source.body(m.start(2)))
        if is_gui:
            value_calls.update(DYNAMIC_VALUE.findall(text))
            all_gui_calls.update(SCRIPTED_TIP.findall(text))
            all_text.update(FULL_LOC.findall(text))
            all_text.update(named_refs(text))
            for m in GUI_PROP.finditer(text):
                prop, value = m.groups()
                payload = source.body(m.start(2)) if value == "{" else value[1:-1]
                keys = set(FULL_LOC.findall(payload)) | named_refs(payload)
                if value != "{" and re.fullmatch(KEY, payload):
                    keys.add(payload)
                functions = set(DYNAMIC_VALUE.findall(payload))
                projections.append({"site":source.site(m), "kind":prop,
                                    "binding":payload.strip() if value != "{" else payload[1:].strip().split()[0],
                                    "text_keys":sorted(keys), "scripted_guis":sorted(set(SCRIPTED_TIP.findall(payload))),
                                    "script_values":sorted(functions)})
            continue
        for m in STATIC_SCRIPT_PROP.finditer(text):
            kind, key = m.groups()
            if ":" in key:
                continue  # A scoped title passed to a macro rather than a localization key.
            all_text.update(resolve_loc_template(key, parameters))
            script_items.append({"site":source.site(m), "property":kind, "key":key})
        if source.name.startswith("events/"):
            all_text.update(re.findall(r"\btitle\s*=\s*(tnt_[\w.]+)", text))
            for option in re.finditer(r"\boption\s*=\s*(\{)", text):
                label = re.search(r"\bname\s*=\s*(tnt_[\w.]+)", source.body(option.start(1)))
                if label:
                    all_text.add(label[1])
        if "/game_rules/" in source.name:
            for rule in DEFINITION.finditer(text):
                all_text.add("rule_" + rule[1])
                for option in re.finditer(r"(?m)^\s*(tnt_\w+)\s*=\s*\{", source.body(rule.start(2))):
                    all_text.update(("setting_" + option[1], "setting_" + option[1] + "_desc"))
        for m in REASON.finditer(text):
            kind, key = m.groups()
            condition = ""
            if key == "{":
                condition = source.body(m.start(2))
                key_match = re.search(r'\btext\s*=\s*"?([-\w.$]+)', condition)
                if not key_match:
                    continue
                key = key_match[1]
            keys = sorted(resolve_loc_template(key, parameters))
            all_text.update(keys)
            failable = kind == 'custom_description' and bool(condition) and not re.fullmatch(
                rf"\{{\s*text\s*=\s*{re.escape(key)}\s+always\s*=\s*yes\s*\}}", condition)
            if failable:
                conditional_descriptions.add(key)
            reasons.append({"site":source.site(m), "kind":kind, "key":key, "expanded_keys":keys,
                            "requires_failure_variant":failable})

    gui_reasons = {}
    missing_gui = sorted(all_gui_calls-scripted.keys())
    errors.extend(f"Tooltip calls missing scripted GUI {k}" for k in missing_gui)
    for key in all_gui_calls & scripted.keys():
        source, match, body = scripted[key]
        valid = re.search(r"\bis_valid\s*=\s*\{", body)
        subtree = source.body(match.start(2) + valid.end() - 1) if valid else ""
        todo = [subtree]
        indirect = set()
        visited_calls = set()
        texts = set()
        while todo:
            part = todo.pop()
            for m in STATIC_SCRIPT_PROP.finditer(part):
                if m[1] in {"text","custom_tooltip"}:
                    texts.update(resolve_loc_template(m[2], parameters))
            # Trigger parameters can select another trigger (e.g. TERM=camp) or
            # localize a specific child key (e.g. WALLET=treasury). A trigger
            # reused with different arguments can therefore expose different text.
            for call in re.finditer(r"\b(tnt_\w+_trigger)\s*=\s*(yes|no|\{[^{}]*\})", part):
                callee = call[1]
                if callee not in scripted:
                    continue
                body = scripted[callee][2]
                arguments = dict(re.findall(r"\b([A-Z][A-Z_0-9]*)\s*=\s*([\w.:$-]+)", call[2]))
                used = tuple(sorted((arg, arguments[arg]) for arg in set(DB_SUBS.findall(body)) & arguments.keys()))
                call_id = (callee, used)
                if call_id not in visited_calls:
                    visited_calls.add(call_id)
                    indirect.add(callee)
                    for arg, value in used:
                        body = body.replace("$" + arg + "$", value)
                    todo.append(body)
        gui_reasons[key] = {"site":source.site(match), "reasons":sorted(texts), "triggers":sorted(indirect)}

    all_text.update(k for s in en.values() for k in DB_SUBS.findall(s))
    for key in sorted(conditional_descriptions):
        for lang, table in loc.items():
            if key in en and not ({"NOT_"+key,"not_"+key+"_first"} & table.keys()):
                errors.append(f"{lang}: missing dynamic failure variant for {key}")
    def expand(key, table, expanded, path=()):
        if key in path:
            raise ValueError(f"cyclic localization reference {' → '.join((*path, key))}")
        if key not in expanded:
            expanded[key] = DB_SUBS.sub(
                lambda m: expand(m[1], table, expanded, (*path, key)) if m[1] in table else m[0], table[key])
        return expanded[key]

    negative_forms = {key: {} for key in sorted(conditional_descriptions)}
    errors.extend(f"Missing script value {key}" for key in sorted(value_calls - script_values))
    for lang, table in loc.items():
        expanded = {}
        for key, value in table.items():
            expand(key, table, expanded)
            for expr in LOC_VALUE.findall(value):
                expr = LOCALIZED_CONCEPT.sub(r"\1", expr).split("|")[0]
                if re.fullmatch(r"[a-z_]+", expr) and expr not in concepts:
                    errors.append(f"{lang}: unknown game concept {expr} in {key}")
        for key, forms in negative_forms.items():
            forms[lang] = {form: expanded[form] for form in ("NOT_" + key, "not_" + key + "_first")
                           if form in expanded}
    foreign = all_text - en.keys()
    vanilla = {}
    wanted = {k.encode("ascii"):k for k in foreign}
    for lang in LANGUAGES:
        found = set()
        root = game / "localization" / lang
        for file in sorted(root.rglob("*.yml")):
            if len(found)==len(wanted):
                break
            for key in re.findall(rb'(?m)^[ \t]*([A-Za-z0-9_.-]+):',file.read_bytes()):
                if key in wanted:
                    found.add(wanted[key])
        vanilla[lang] = sorted(found)
        errors.extend(f"{lang}: missing local or installed-game text {k}" for k in sorted(foreign - found))
    project_hashes = {str(f.relative_to(mod).as_posix()):digest(f) for f in sorted(mod.rglob("*"))
                      if f.is_file() and f.suffix in {".txt",".gui",".yml"}}
    return {"scope":"Source inventory of GUI tooltip properties and custom widget instances, script reason rows, GUI validity checks, game-rule tooltips and text substitutions. Physical layout and individual game-state coverage require separate evidence.",
            "source":str(mod.resolve()), "game":str(game.resolve()), "runtime_text_sha256":project_hashes,
            "counts":{"languages":len(loc), "localized_keys":len(en),
                      "gui_tooltip_declarations":len(projections), "label_bindings":sum(x['kind']=='tooltip' for x in projections),
                      "custom_widget_bindings":sum(x['kind']=='tooltipwidget' for x in projections),
                      "unique_scripted_gui_tooltip_calls":len(gui_reasons), "script_reason_declarations":len(reasons),
                      "custom_description_keys_requiring_failure_variant":len(conditional_descriptions),
                      "referenced_script_values":len(value_calls), "referenced_parley_keys":len(all_text&en.keys()), "referenced_vanilla_keys":len(foreign)},
            "gui_sites":projections, "scripted_gui_failure_keys":gui_reasons, "script_reason_sites":reasons,
            "failable_description_variants":negative_forms, "script_value_bindings":sorted(value_calls),
            "script_text_sites":script_items, "referenced_vanilla_by_locale":vanilla, "errors":errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mod", type=Path, default=MOD)
    parser.add_argument("--game", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not (args.game/"localization/english").is_dir():
        parser.error("--game must contain localization/english")
    result = inspect(args.mod, args.game)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n", encoding="utf-8")
    print(json.dumps(result["counts"],ensure_ascii=False))
    print(f"Errors: {len(result['errors'])}")
    if result["errors"]:
        print("\n".join(result["errors"][:50]))
    return int(bool(result["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())

