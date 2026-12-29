"""Écrire dans le code de l'orchestrator les mappings qu'il faut au DAG d'une ressource, à sa création ou après.

Le transform d'une ressource lit des mappings dans le dictionnaire du client : s'il en manque un, le DAG plante. Les
valeurs viennent de la feuille de correspondance du client, que le DAG <client>-reverse_mappings de l'orchestrator écrit
déjà en Python, un fichier par onglet (« MAPPING_NOM = {…} »), dans data/<client>/mapping/reverse_mapping/<dossier>/sheets
quand il est lancé en « full_local ». Il reste à ne garder que les onglets utiles à la ressource et à les ranger : c'est
ce que fait ce module, sans Claude (une copie : aucune valeur inventée, et le contenu de la feuille n'est lu par personne).

- read : ce que lit le transform de chaque ressource et ce que le dictionnaire du client contient déjà, par
  sync/dags/generer_catalogue.py --mappings (le composant est résolu comme le fait l'orchestrator) ; gardé par version du clone ;
- sheets : la feuille inversée la plus récente du client ;
- plan : pour chaque ressource, l'état de chaque mapping (voir Line.state) et le fichier où il irait ;
- write : écrit les mappings choisis : un fichier par domaine dans le dossier du client (le nom que lui donnent les autres
  clients du même logiciel), et leurs lignes dans son dictionnaire. Rien n'est commité.

Jarvis ne montre d'un onglet que son nom et son nombre de lignes, jamais son contenu.
"""
from __future__ import annotations

import ast
import io
import json
import re
import shutil
import subprocess
import tokenize
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from jarvis.config import PROJECT_ROOT, child_environment

GENERATOR = ["uv", "run", "--script", str(PROJECT_ROOT / "sync" / "dags" / "generer_catalogue.py")]
READ_TIMEOUT_S = 15 * 60  # premier passage : uv télécharge Python et les paquets (comme le catalogue)
SHEETS = ("data", "{customer}", "mapping", "reverse_mapping")  # dans le clone : là où l'Airflow local écrit la feuille inversée
LINE = 120  # longueur de ligne de l'orchestrator (pyproject.toml, tool.ruff)

READY, DECLARED, INHERITED, NO_TAB = "prêt", "déjà dans le code", "hérité du logiciel", "sans onglet"
UNREADABLE = "onglet illisible"  # l'onglet existe mais n'est pas un dictionnaire Python : ni copié, ni remplacé par un vide


@dataclass(frozen=True)
class Sheets:
    """La feuille inversée la plus récente d'un client : son dossier, sa date, et le fichier de chaque onglet (par nom de mapping)."""
    folder: Path
    when: datetime
    tabs: dict[str, Path]


@dataclass(frozen=True)
class Line:
    """Un mapping lu par le transform d'une ressource. state : READY (un onglet rempli, pas encore dans le dictionnaire du
    client : à écrire dans target), DECLARED (le client l'a déjà), INHERITED (il vient du dictionnaire du logiciel et la
    feuille n'en dit rien), NO_TAB (nulle part : le transform planterait ; écrit vide « {} » dans le dictionnaire),
    UNREADABLE (la feuille a un onglet que Jarvis ne sait pas lire : à corriger dans la feuille, rien n'est écrit)."""
    name: str
    state: str
    rows: int = 0
    target: str = ""  # nom du fichier où il s'écrit (READY)


@dataclass
class ResourcePlan:
    resource: str
    component: str = ""
    error: str = ""
    lines: list[Line] = field(default_factory=list)

    def count(self, state: str) -> int:
        return sum(1 for line in self.lines if line.state == state)


_reports: dict[tuple, dict] = {}  # (clone, version, client) → rapport du générateur, complété ressource par ressource
KEPT = 8  # rapports gardés : les versions récentes du clone


def read(repo: Path, version: str, customer: str, resources: list[str], generator: list[str] | None = None) -> tuple[dict, str]:
    """(rapport de generer_catalogue.py --mappings, "") ou ({}, ce qui a empêché de le lire). version : celle du clone
    (DagSource) : tant que rien n'y change, seules les ressources pas encore relevées sont lues (quelques secondes)."""
    key = (str(repo), version, customer)
    known = _reports.get(key) if version else None
    todo = sorted(set(resources) - set(known["ressources"])) if known else sorted(set(resources))
    if known and not todo:
        return known, ""
    env = {**child_environment(), "AIRFLOW__CORE__DAGS_FOLDER": str(repo), "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        run = subprocess.run([*(generator or GENERATOR), str(repo), "--mappings", customer, *todo], capture_output=True,
                             text=True, env=env, timeout=READ_TIMEOUT_S, check=False, cwd=PROJECT_ROOT, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return {}, f"Lecture des mappings impossible dans le clone de l'orchestrator ({e.__class__.__name__})."
    lines = [line for line in (run.stdout if run.returncode == 0 else run.stderr or run.stdout).splitlines() if line.strip()]
    try:
        report = json.loads(lines[-1]) if run.returncode == 0 and lines else None
    except ValueError:
        report = None
    if not isinstance(report, dict) or not isinstance(report.get("ressources"), dict):
        return {}, f"Lecture des mappings impossible dans le clone de l'orchestrator : {lines[-1][:300] if lines else f'code de sortie {run.returncode}'}"
    if known:
        report["ressources"] = {**known["ressources"], **report["ressources"]}
    if version:  # gardé sans les ressources en erreur : elles sont relues la fois suivante
        _reports.pop(key, None)
        _reports[key] = {**report, "ressources": {r: e for r, e in report["ressources"].items() if "erreur" not in e}}
        for old in list(_reports)[:-KEPT]:
            del _reports[old]
    return report, ""


def _rows(path: Path, name: str) -> int | None:
    """Nombre de lignes d'un onglet inversé (0 : fichier vide) ; None s'il n'est pas « MAPPING_NOM = {…} » et rien d'autre."""
    try:
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
    except (OSError, ValueError, SyntaxError):
        return None
    if not text.strip():
        return 0
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.Assign) or not isinstance(tree.body[0].value, ast.Dict):
        return None
    targets = tree.body[0].targets
    return len(tree.body[0].value.keys) if len(targets) == 1 and isinstance(targets[0], ast.Name) and targets[0].id == f"MAPPING_{name}" else None


def sheets(repo: Path, customer: str) -> Sheets | None:
    """La feuille inversée la plus récente du client dans le clone (dossier « sheets » modifié en dernier) ; None sans aucune."""
    root = repo.joinpath(*(part.format(customer=customer) for part in SHEETS))
    try:
        folders = sorted((f for f in root.glob("*/sheets") if f.is_dir()), key=lambda f: f.stat().st_mtime)
    except OSError:
        return None
    if not folders:
        return None
    tabs = {f.stem.upper(): f for f in sorted(folders[-1].glob("*.txt"))}
    return Sheets(folders[-1].parent, datetime.fromtimestamp(folders[-1].stat().st_mtime), tabs)


def _own(repo: Path, report: dict) -> set[str]:
    """Mappings que le client déclare déjà lui-même : les clés citées dans les fichiers de son dossier (son dictionnaire
    peut être assemblé à partir de plusieurs)."""
    found = set()
    try:
        files = sorted((repo / report["fichier"]).parent.glob("*.py"))
    except (KeyError, OSError):
        return found
    for file in files:
        try:
            found |= set(re.findall(r"MAPPING_NAMES\.(\w+)\s*:", file.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return found


def _target(repo: Path, report: dict, name: str, resource: str) -> str:
    """Fichier du dossier du client où ranger un mapping : celui où les autres clients du même logiciel le définissent (le
    plus fréquent), sinon mappings_<ressource>.py ; jamais le fichier du dictionnaire lui-même."""
    own = repo / report["fichier"]
    define = re.compile(rf"^MAPPING_{re.escape(name)}\s*(?::[^=]+)?=", re.MULTILINE)
    seen = Counter()
    for other in sorted(own.parent.parent.glob("*/*.py")):
        try:
            if other.parent != own.parent and other.name != own.name and define.search(other.read_text(encoding="utf-8")):
                seen[other.name] += 1
        except (OSError, ValueError):
            continue
    return max(sorted(seen), key=seen.__getitem__) if seen else f"mappings_{resource}.py"


def plan(repo: Path, report: dict, found: Sheets | None, resources: list[str]) -> list[ResourcePlan]:
    """L'état des mappings de chaque ressource, dans l'ordre demandé."""
    own, declared, tabs = _own(repo, report), report.get("declares") or {}, found.tabs if found else {}
    plans = []
    for resource in resources:
        entry = (report.get("ressources") or {}).get(resource) or {"erreur": "ressource absente du relevé"}
        p = ResourcePlan(resource, entry.get("composant", ""), entry.get("erreur", ""))
        for name in entry.get("mappings") or []:
            rows = _rows(tabs[name], name) if name in tabs else 0
            if name in own:
                p.lines.append(Line(name, DECLARED))
            elif rows is None:
                p.lines.append(Line(name, UNREADABLE))
            elif rows:
                p.lines.append(Line(name, READY, rows, _target(repo, report, name, resource)))
            else:
                p.lines.append(Line(name, INHERITED if name in declared else NO_TAB))
        plans.append(p)
    return plans


def problem(report: dict, customer: str) -> str:
    """Ce qui empêche d'écrire les mappings de ce client ("" : rien)."""
    if not report.get("fichier") or not report.get("dictionnaire"):
        return (f"{customer} n'a pas encore de dictionnaire de mappings à lui dans src/mappings/software/mappings_by_customer.py : "
                "il se crée à l'initialisation du client.")
    return ""


def _import(module: str, names: set[str]) -> str:
    """« from module import … » comme l'écrit ruff : sur une ligne si elle tient, sinon un nom par ligne."""
    one = f"from {module} import {', '.join(sorted(names))}"
    return one if len(one) <= LINE else f"from {module} import (\n" + "".join(f"    {n},\n" for n in sorted(names)) + ")"


def _with_imports(text: str, wanted: dict[str, set[str]], plain: set[str] = frozenset()) -> str:
    """Le fichier avec ces imports en plus (wanted : module → noms ; plain : lignes « import x as y »). Un import déjà
    présent du même module est complété sur place (s'il ne porte ni alias ni commentaire) ; le reste s'ajoute après le
    dernier import, ou en tête."""
    tree, lines = ast.parse(text), text.splitlines()
    imports = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    bound = {a.asname or a.name for n in imports for a in n.names}
    wanted = {m: {n for n in names if n not in bound} for m, names in wanted.items()}
    added = [line for line in sorted(plain) if line.rsplit(" ", 1)[-1] not in bound]
    for node in reversed(imports):  # du bas vers le haut : les numéros de ligne au-dessus restent justes
        names = wanted.get(node.module or "") if isinstance(node, ast.ImportFrom) and not node.level else None
        segment = lines[node.lineno - 1:node.end_lineno]
        if names and not any(a.asname for a in node.names) and not any("#" in line for line in segment):
            lines[node.lineno - 1:node.end_lineno] = _import(node.module, names | {a.name for a in node.names}).splitlines()
            wanted[node.module] = set()
    added += [_import(module, names) for module, names in sorted(wanted.items()) if names]
    if not added:
        return "\n".join(lines) + "\n"
    tree = ast.parse("\n".join(lines))
    imports = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    at = imports[-1].end_lineno if imports else 0
    block = "\n".join(added).splitlines()
    lines[at:at] = block if imports else [*block, ""]
    return "\n".join(lines) + "\n"


def _block(path: Path, name: str, known: dict[str, tuple[str, str]]) -> tuple[str, dict[str, set[str]], set[str], str]:
    """Le texte d'un onglet inversé prêt à ranger : (« MAPPING_NOM = {…} » indenté comme l'orchestrator, imports « from »
    qu'il lui faut, lignes « import … », ce qui manque). known : nom → (module, ligne d'import) lus dans imports.txt."""
    text = path.read_text(encoding="utf-8").strip()
    text = "\n".join(re.sub(r"^\t+", lambda m: "    " * len(m.group()), line) for line in text.splitlines())
    used = {n.id for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Name)} - {f"MAPPING_{name}", "True", "False", "None"}
    unknown = sorted(used - set(known))
    if unknown:
        return "", {}, set(), f"{name} : pas d'import connu pour {', '.join(unknown)}"
    froms: dict[str, set[str]] = {}
    for n in used:
        if known[n][0]:
            froms.setdefault(known[n][0], set()).add(n)
    return text, froms, {known[n][1] for n in used if not known[n][0]}, ""


def _known_imports(folder: Path) -> dict[str, tuple[str, str]]:
    """Les imports que le DAG a prévus pour toute la feuille (tmp/imports.txt) : nom → (module, "") pour un « from », ou
    ("", ligne) pour un « import x as y »."""
    try:
        tree = ast.parse((folder / "tmp" / "imports.txt").read_text(encoding="utf-8"))
    except (OSError, ValueError, SyntaxError):
        return {}
    known = {}
    for node in tree.body:
        for a in getattr(node, "names", ()):
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                known[a.asname or a.name] = (node.module, "")
            elif isinstance(node, ast.Import):
                known[a.asname or a.name] = ("", f"import {a.name} as {a.asname}" if a.asname else f"import {a.name}")
    return known


def _comment_at(text: str, line: int) -> int | None:
    """Colonne du commentaire de cette ligne (à partir de 1) ; None sans commentaire : un « # » dans un libellé n'en est pas un."""
    return next((t.start[1] for t in tokenize.generate_tokens(io.StringIO(text).readline) if t.type == tokenize.COMMENT and t.start[0] == line), None)


def _in_dictionary(text: str, dictionary: str, entries: list[str]) -> str:
    """Le fichier du dictionnaire avec ces lignes en plus : avant son accolade fermante quand il est écrit sur plusieurs
    lignes, sinon par un « DICO = {**DICO, …} » ajouté en fin de fichier."""
    lines = text.splitlines()
    node = next((n for n in ast.parse(text).body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Dict)
                 and any(isinstance(t, ast.Name) and t.id == dictionary for t in n.targets)), None)
    if node and node.end_lineno > node.lineno and lines[node.end_lineno - 1].strip() == "}":
        last, at = lines[node.end_lineno - 2], _comment_at(text, node.end_lineno - 1)
        code, comment = (last, "") if at is None else (last[:at], last[at:])  # dernière ligne sans virgule finale : l'ajouter, avant son commentaire
        if code.strip() and not code.rstrip().endswith((",", "{")):
            lines[node.end_lineno - 2] = code.rstrip() + "," + (f"  {comment}" if comment else "")
        lines[node.end_lineno - 1:node.end_lineno - 1] = [f"    {e}," for e in entries]
    else:
        lines += ["", f"{dictionary} = {{", f"    **{dictionary},", *(f"    {e}," for e in entries), "}"]
    return "\n".join(lines) + "\n"


def _ruff(repo: Path, files: list[Path]) -> bool:
    """Tri des imports et mise en forme par le ruff déjà installé (celui du clone, sinon celui de la machine), avec les
    réglages de l'orchestrator ; False sans ruff ou s'il échoue : les fichiers restent tels que Jarvis les a écrits."""
    ruff = next((str(p) for p in (repo / ".venv" / "bin" / "ruff",) if p.is_file()), None) or shutil.which("ruff")
    if not ruff:
        return False
    try:
        names = [str(f.relative_to(repo)) for f in files]
        runs = [subprocess.run([ruff, *args, *names], cwd=repo, capture_output=True, timeout=60, check=False, stdin=subprocess.DEVNULL,
                               env=child_environment()) for args in (["check", "--select", "I", "--fix", "--quiet"], ["format", "--quiet"])]
    except (OSError, subprocess.SubprocessError):
        return False
    return all(r.returncode == 0 for r in runs)


def preselected(line, found: Sheets | None) -> bool:
    """Ce mapping s'écrit d'office : prêt, ou sans onglet rempli dans une feuille qui, elle, existe."""
    return line.state == READY or line.state == NO_TAB and found is not None


def write(repo: Path, report: dict, found: Sheets | None, plans: list[ResourcePlan], chosen: set[str] | None = None) -> tuple[str, str]:
    """Écrit les mappings READY et NO_TAB de ces ressources (chosen : seulement ceux-là ; None : tous) dans le dossier du
    client. (ce qui a été écrit, "") ou ("", ce qui l'empêche) : tout est préparé et relu avant la première écriture, donc
    rien n'est écrit à moitié. Ne committe rien."""
    lines = {line.name: line for p in plans for line in p.lines if line.state in (READY, NO_TAB) and (chosen is None or line.name in chosen)}
    if not lines:
        return "aucun mapping à écrire", ""
    own = repo / report["fichier"]
    module = ".".join(own.parent.relative_to(repo).parts)
    known = _known_imports(found.folder) if found else {}
    try:
        texts: dict[Path, str] = {}
        ready: dict[str, list[str]] = {}
        for line in sorted((v for v in lines.values() if v.state == READY), key=lambda v: v.name):
            path = own.parent / line.target
            block, froms, plain, missing = _block(found.tabs[line.name], line.name, known)
            if missing:
                return "", f"Rien n'a été écrit : dans la feuille inversée, {missing} (imports.txt du dossier {found.folder.name})."
            text = texts[path] if path in texts else path.read_text(encoding="utf-8") if path.is_file() else ""
            if not re.search(rf"^MAPPING_{re.escape(line.name)}\s*(?::[^=]+)?=", text, re.MULTILINE):  # déjà défini là : seulement relié au dictionnaire
                text = _with_imports(text, froms, plain) if text.strip() else "\n".join([*sorted(plain), *(_import(m, n) for m, n in sorted(froms.items()))]) + "\n"
                text = text.rstrip("\n") + "\n\n" + block + "\n"
            texts[path] = text
            ready.setdefault(f"{module}.{path.stem}", []).append(line.name)
        empty = sorted(v.name for v in lines.values() if v.state == NO_TAB)
        entries = [f"MAPPING_NAMES.{n}: MAPPING_{n}" for names in ready.values() for n in names] + [f"MAPPING_NAMES.{n}: {{}}" for n in empty]
        text = _in_dictionary(own.read_text(encoding="utf-8"), report["dictionnaire"], sorted(entries))
        texts[own] = _with_imports(text, {m: {f"MAPPING_{n}" for n in names} for m, names in ready.items()}
                                   | {"src.shared.constants.thesaurus": {"MAPPING_NAMES"}})
        for text in texts.values():
            ast.parse(text)
    except (OSError, ValueError, SyntaxError) as e:
        return "", f"Rien n'a été écrit : {e.__class__.__name__} en préparant les fichiers de mappings ({e})."
    try:
        for path, text in texts.items():
            path.write_text(text, encoding="utf-8")  # pas safe_write : un fichier du clone garde les droits habituels (lu par l'Airflow local)
    except OSError as e:
        return "", f"Écriture interrompue dans le clone de l'orchestrator ({e.__class__.__name__}) : vérifie « git status »."
    formatted = _ruff(repo, list(texts))
    copied, done = sum(map(len, ready.values())), []
    if copied:
        done.append(f"{copied} {_s('mapping', copied)} {_s('copié', copied)} de la feuille inversée ({', '.join(sorted(p.name for p in texts if p != own))})")
    if empty:
        done.append(f"{len(empty)} sans onglet {_s('écrit', len(empty))} {_s('vide', len(empty))} ({', '.join(empty)})")
    return f"{' ; '.join(done)} ; {own.name} mis à jour" + ("" if formatted else " ; ruff introuvable : mise en forme à faire avant de committer"), ""


def _s(word: str, count: int) -> str:
    return word + ("s" if count > 1 else "")
