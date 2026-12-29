# /// script
# requires-python = "==3.12.*"
# dependencies = ["numpy<2", "pandas<2.2", "pendulum", "pydantic", "pyyaml", "python-dateutil", "requests", "phonenumbers",
#                 "schwifty", "beautifulsoup4", "striprtf"]
# ///
"""Catalogue des DAGs d'injection de l'orchestrator : pour chaque client, les DAGs, les ressources qu'ils traitent,
et le contenu de son DAG CED (requêtes de fichiers par ressource).

Lit la config du dépôt integration-orchestrator (dags/config_deployment.py, groupes de ressources des réglages client,
requêtes CED du composant d'extraction) et écrit sync/dags/catalogue.json, lu par l'app. Airflow et les connecteurs
(Azure, SFTP, bases…) sont remplacés par des modules vides : le script ne fait que lire des constantes.

    cd ~/Documents/Jarvis
    AIRFLOW__CORE__DAGS_FOLDER=<dépôt orchestrator> uv run --script sync/dags/generer_catalogue.py <dépôt orchestrator> [--sortie FICHIER]

Python et les paquets viennent de l'en-tête « /// script » ci-dessus (seule liste, lue par uv). Jarvis l'appelle aussi
lui-même sur le clone local, tel qu'il est sur le disque (sources/dag_source.py) : catalogue dans data/dags/.

Formats d'identifiant (dags/*.py et dags/dag_builder/dependencies/*.py de l'orchestrator) :
  {client}-etl-{ressource}, {client}-transform_and_load-{ressource},
  {client}-etl_group-{groupe}, {client}-transform_and_load-group-{groupe}, {client}-ced (dags/dag_ced.py:42)
"""

import argparse
import ast
import importlib.abc
import importlib.machinery
import inspect
import json
import subprocess
import sys
import textwrap
import types
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

OUT = Path(__file__).with_name("catalogue.json")
# Modules remplacés par des modules vides : Airflow et les connecteurs, inutiles pour lire la config.
STUBS = {
    "airflow", "azure", "paramiko", "pysftp", "snowflake", "sqlalchemy", "psycopg2", "pymysql", "pyodbc", "pymssql",
    "slack_sdk", "googleapiclient", "google", "boto3", "smbclient", "requests_toolbelt", "openpyxl", "xlrd", "pyarrow",
    "cx_Oracle", "oracledb", "fdb", "jaydebeapi", "pyzipper", "pgpy", "gnupg", "sshtunnel", "msal", "office365", "docx",
    "PyPDF2", "pypdf", "fitz", "elasticsearch", "unidecode",
}


class _AnyAttribute(type):
    def __getattr__(cls, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return MagicMock()


class _Anything(MagicMock, metaclass=_AnyAttribute):
    """Ce qu'on importe d'un module vide : une classe qu'on peut appeler, dériver, et dont on lit n'importe quelle constante
    (State.FAILED…)."""


class _Stub(types.ModuleType):
    __path__: list = []

    def __getattr__(self, name):
        if name == "__version__":
            return "2.10.0"
        if name.startswith("__"):
            raise AttributeError(name)
        return _Anything


class _StubFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path, target=None):
        return importlib.machinery.ModuleSpec(name, self, is_package=True) if name.split(".")[0] in STUBS else None

    def create_module(self, spec):
        return _Stub(spec.name)

    def exec_module(self, module):
        pass


def _ced(customer, config, repo: Path) -> dict | None:
    from src.dag_builder_reference.dag_reference_extract import get_extract_component

    component = get_extract_component(customer, config["software"], version=config.get("software_version"))()
    queries = component.ced_queries or {}
    if not queries:
        return None

    def origin(q):
        path = Path(str(getattr(q, "query_path", "") or ""))
        try:
            path = path.relative_to(repo)
        except ValueError:
            pass
        return "client" if "/customers/" in str(path) else "logiciel"

    return {
        "dag_id": f"{customer}-ced",
        "ressources": {str(r): [{"requete": str(q.name), "niveau": origin(q)} for q in qs] for r, qs in queries.items()},
    }


def _open(repo: Path) -> None:
    """Rend le dépôt importable, Airflow et les connecteurs remplacés par des modules vides."""
    sys.meta_path.insert(0, _StubFinder())
    sys.path.insert(0, str(repo))


def _importing(load):
    """Résultat de load() ; un paquet extérieur au dépôt qui manque à cet environnement est remplacé par un module vide,
    puis on recommence (les composants importent plus de paquets que la config, et leur code n'est que lu)."""
    for _ in range(50):
        try:
            return load()
        except ModuleNotFoundError as e:
            package = (e.name or "").split(".")[0]
            if not package or package in STUBS or package in ("src", "dags", "tests"):
                raise
            STUBS.add(package)
    return load()


def _read_by(function, seen: set, owner: type | None = None) -> set[str]:
    """Noms des mappings (attributs de MAPPING_NAMES) lus par une fonction et par celles du dépôt qu'elle appelle, de
    proche en proche (noms appelés, module.fonction, Classe.methode, self et cls, super()). Le code est lu, jamais exécuté.
    owner : la classe d'une méthode."""
    function = inspect.unwrap(getattr(function, "__func__", function))
    if not isinstance(function, types.FunctionType) or function in seen or not function.__module__.startswith(("src.", "dags.")):
        return set()
    seen.add(function)
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    except (OSError, TypeError, SyntaxError):
        return set()
    found, called = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "MAPPING_NAMES":
            found.add(node.attr)
        elif isinstance(node, ast.Name):
            called.add(node.id)
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in ("self", "cls") and owner:
            found |= _read_by(inspect.getattr_static(owner, node.attr, None), seen, owner)  # self.x(), cls.x()
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):  # module.fonction(), Classe.methode()
            holder = function.__globals__.get(node.value.id)
            if isinstance(holder, types.ModuleType) and not isinstance(holder, _Stub):
                found |= _read_by(getattr(holder, node.attr, None), seen)
            elif isinstance(holder, type) and holder.__module__.startswith(("src.", "dags.")):
                found |= _read_by(inspect.getattr_static(holder, node.attr, None), seen, holder)
        elif (owner and isinstance(node, ast.Attribute) and isinstance(node.value, ast.Call)
              and isinstance(node.value.func, ast.Name) and node.value.func.id == "super"):
            above = next((c for c in owner.__mro__[owner.__mro__.index(_definer(owner, function)) + 1:] if node.attr in vars(c)), None)
            if above:
                found |= _read_by(vars(above)[node.attr], seen, owner)
    for name in called:
        other = function.__globals__.get(name)
        if isinstance(other, type) and other.__module__.startswith("src.lib.steps.transform"):
            for method in vars(other).values():
                found |= _read_by(method, seen, other)
        else:
            found |= _read_by(other, seen)
    return found


def _definer(owner: type, function) -> type:
    """Classe de la hiérarchie qui définit cette méthode (owner si on ne la retrouve pas)."""
    return next((c for c in owner.__mro__ if any(inspect.unwrap(getattr(v, "__func__", v)) is function for v in vars(c).values())), owner)


def _own_dictionary(module, customer: str) -> tuple[str, str]:
    """(fichier, nom) du dictionnaire de mappings propre au client, lu dans mappings_by_customer.py : celui que sa ligne
    cite et qui vient d'un module du client (…software.<logiciel>.<client>.<fichier>), le dernier s'il y en a plusieurs.
    ("", "") quand le client n'en a pas (dictionnaire du logiciel, ou vide)."""
    tree = ast.parse(inspect.getsource(module))
    origin = {a.asname or a.name: n.module for n in tree.body if isinstance(n, ast.ImportFrom) and n.module for a in n.names}
    table = next((n.value for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Dict)
                  and any(isinstance(t, ast.Name) and t.id == "MAPPINGS_BY_CUSTOMER" for t in n.targets)), None)
    for key, value in zip(table.keys, table.values) if table else ():
        if not (isinstance(key, ast.Attribute) and str(getattr(getattr(module, getattr(key.value, "id", ""), None), key.attr, "")) == customer):
            continue
        own = [n.id for n in ast.walk(value) if isinstance(n, ast.Name) and origin.get(n.id, "").count(".") >= 5]
        if own:
            return origin[own[-1]].replace(".", "/") + ".py", own[-1]
    return "", ""


def mappings(repo: Path, customer: str, resources: list[str]) -> dict:
    """Pour un client : les mappings lus par le transform de chaque ressource, tels que l'orchestrator les résout (composant
    du client, sinon de sa version, sinon de son logiciel), et ceux que son dictionnaire de mappings contient déjà.

    Sortie : {"client", "logiciel", "fichier" et "dictionnaire" : le dictionnaire de mappings propre au client ("" s'il n'en
    a pas), "noms": {attribut de MAPPING_NAMES: titre de l'onglet}, "declares": {attribut: rempli ?},
    "ressources": {ressource: {"composant": fichier, "mappings": [attributs]} ou {"erreur": message}}}."""
    _open(repo)

    def load():
        from dags.config_deployment import CONFIG_DEPLOYMENT
        from src.dag_builder_reference.dag_reference_transform_and_load import get_abstract_component
        from src.mappings.software import mappings_by_customer
        from src.shared.constants.thesaurus import MAPPING_NAMES
        return CONFIG_DEPLOYMENT, get_abstract_component, mappings_by_customer, MAPPING_NAMES

    CONFIG_DEPLOYMENT, get_abstract_component, mappings_by_customer, MAPPING_NAMES = _importing(load)
    MAPPINGS_BY_CUSTOMER = mappings_by_customer.MAPPINGS_BY_CUSTOMER

    config = next((c for name, c in CONFIG_DEPLOYMENT.items() if str(name) == customer), None)
    if config is None:
        raise SystemExit(f"{customer} n'est pas déclaré dans dags/config_deployment.py")
    names = {attribute: str(title) for attribute, title in MAPPING_NAMES.get_all_to_dict.items()}
    by_title = {title: attribute for attribute, title in names.items()}
    declared = next((m for name, m in MAPPINGS_BY_CUSTOMER.items() if str(name) == customer), None) or {}
    out = {}
    for resource in resources:
        try:
            component = _importing(lambda: get_abstract_component(resource, customer, config["software"], config.get("software_version")))
            source = Path(inspect.getsourcefile(component))
            out[resource] = {"composant": str(source.relative_to(repo)) if source.is_relative_to(repo) else str(source),
                             "mappings": sorted(_read_by(component.transform, set(), component))}
        except Exception as e:  # ressource inconnue ou sans composant : dite, sans bloquer les autres
            out[resource] = {"erreur": f"{type(e).__name__}: {e}"[:300]}
    file, dictionary = _own_dictionary(mappings_by_customer, customer)
    return {"client": customer, "logiciel": str(config.get("software_version") or config.get("software")), "noms": names,
            "fichier": file, "dictionnaire": dictionary,
            "declares": {by_title.get(str(title), str(title)): bool(content) for title, content in declared.items()}, "ressources": out}


def _dependencies() -> dict[str, list[str]]:
    """Ce dont chaque ressource a besoin pour être fonctionnelle, tel que l'orchestrator le déclare pour construire ses DAGs
    (src/dag_builder_reference/dependencies/default_resource_relationship_dependencies.py) : {ressource: [ressources]}.
    Vide si le dépôt ne les déclare pas ainsi : Jarvis ne conseille alors aucun ordre."""
    try:
        from src.dag_builder_reference.dependencies.default_resource_relationship_dependencies import ALL_RESOURCES_DEPENDENCIES_BY_RESOURCE
    except Exception:  # dépôt plus ancien, ou module déplacé : le catalogue reste utilisable
        return {}
    return {str(resource): sorted(str(r) for r in dependency.needs_resources) for resource, dependency in ALL_RESOURCES_DEPENDENCIES_BY_RESOURCE.items()}


def main(repo: Path) -> dict:
    _open(repo)
    from dags.config_deployment import CONFIG_DEPLOYMENT
    from src.lib.constants.dag_name import DagName
    from src.settings.settings_by_customer import SETTINGS_BY_CUSTOMER
    from src.shared.constants.settings import SETTING_NAMES

    clients = {}
    for customer, config in CONFIG_DEPLOYMENT.items():
        active = config.get("active_dags") or {}
        groups = (SETTINGS_BY_CUSTOMER.get(customer) or {}).get(SETTING_NAMES.RESOURCE_GROUPS) or {}
        dags = {}
        for kind in (DagName.ETL, DagName.TRANSFORM_AND_LOAD):
            for resource in active.get(kind) or []:
                dags[f"{customer}-{kind}-{resource}"] = {"type": str(kind), "ressources": [str(resource)]}
        for kind in (DagName.ETL_GROUP, DagName.TRANSFORM_AND_LOAD_GROUP):
            for group in active.get(kind) or []:
                dags[f"{customer}-{kind}-{group}"] = {
                    "type": str(kind),
                    "groupe": str(group),
                    "ressources": [str(r) for r in groups.get(group, ())],
                }
        entry = {"logiciel": str(config.get("software_version") or config.get("software")), "dags": dags,
                 # tous les groupes du client, avec ou sans DAG ; une liste, pour garder leur ordre (le JSON trie ses clés)
                 "groupes": [{"nom": str(group), "ressources": [str(r) for r in resources]} for group, resources in groups.items()]}
        if active.get(DagName.CED) is True:
            try:
                entry["ced"] = _ced(customer, config, repo)
            except Exception as e:  # un client mal configuré ne bloque pas le catalogue
                entry["ced_erreur"] = f"{type(e).__name__}: {e}"[:300]
        if dags or entry.get("ced"):
            clients[str(customer)] = entry

    commit = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%h %cs"], capture_output=True, text=True, check=False).stdout.strip()
    return {"genere_le": datetime.now().strftime("%Y-%m-%d %H:%M"), "commit_orchestrator": commit, "clients": clients,
            "dependances": _dependencies()}


if __name__ == "__main__":
    args = argparse.ArgumentParser(description="Catalogue des DAGs d'injection de l'orchestrator")
    args.add_argument("repo", type=Path)
    args.add_argument("--sortie", type=Path, default=OUT, help="fichier écrit (défaut : sync/dags/catalogue.json)")
    args.add_argument("--mappings", nargs="+", metavar=("CLIENT", "RESSOURCE"),
                      help="au lieu du catalogue : les mappings lus par le transform de ces ressources du client, en JSON sur la sortie standard")
    a = args.parse_args()
    if a.mappings:
        report = mappings(a.repo.resolve(), a.mappings[0], a.mappings[1:])
        sys.stdout = sys.__stdout__  # l'import de l'orchestrator a pu écrire avant : le JSON est la dernière ligne
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        sys.exit(0)
    catalogue = main(a.repo.resolve())
    a.sortie.parent.mkdir(parents=True, exist_ok=True)
    a.sortie.write_text(json.dumps(catalogue, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    n = sum(len(c["dags"]) for c in catalogue["clients"].values())
    ced = sum(1 for c in catalogue["clients"].values() if c.get("ced"))
    print(f"{len(catalogue['clients'])} clients, {n} DAGs, {ced} DAGs CED → {a.sortie} (orchestrator {catalogue['commit_orchestrator']})")
