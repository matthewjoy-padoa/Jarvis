"""Mappings d'une ressource écrits dans le code de l'orchestrator (dag_mappings.py) : faux clone sur le disque, faux
client, fausses valeurs. Le relevé de ce que lit un transform est fait par le vrai générateur sur ce faux clone."""

import ast
import json
import os
import subprocess
import sys
import textwrap
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from jarvis import dag_mappings, main
from jarvis.dag_mappings import DECLARED, INHERITED, NO_TAB, READY

GENERATOR = Path(__file__).resolve().parents[1] / "sync" / "dags" / "generer_catalogue.py"
SAME = {"origin": "http://testserver"}
FICHE = "/deploiements/client-demo"
CLIENT_DIR = "src/mappings/software/logiciel_x/demo"


def put(repo: Path, path: str, text: str) -> Path:
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")
    return file


def clone(tmp_path: Path) -> Path:
    """Faux clone : le dictionnaire du client démo, un client voisin du même logiciel, et une feuille inversée."""
    repo = tmp_path / "orchestrator"
    put(repo, f"{CLIENT_DIR}/mappings.py", """
        from src.mappings.software.logiciel_x.mappings import MAPPINGS_LOGICIEL_X
        from src.shared.constants.thesaurus import MAPPING_NAMES

        MAPPINGS_DEMO = {
            **MAPPINGS_LOGICIEL_X,
            MAPPING_NAMES.GENDER: {'M': 'male'}
        }
    """)
    put(repo, "src/mappings/software/logiciel_x/voisin/mappings_firm.py", "MAPPING_FIRM_TYPES = {}\nMAPPING_LEGAL_FORM: dict = {}\n")
    put(repo, "src/mappings/software/logiciel_x/voisin/mappings.py", "MAPPING_CONTRACTS = {}\n")
    sheets = "data/demo/mapping/reverse_mapping/20260102T030405"
    (repo / sheets / "sheets").mkdir(parents=True)
    (repo / sheets / "sheets" / "firm_types.txt").write_text("MAPPING_FIRM_TYPES = {\n\t'A': FIRM_TYPE.COMPANY,\n\t'B': np.nan,\n}", encoding="utf-8")
    (repo / sheets / "sheets" / "legal_form.txt").write_text("MAPPING_LEGAL_FORM = {\n\t('S', 'A'): LEGAL_FORM.SA,\n}", encoding="utf-8")
    (repo / sheets / "sheets" / "contracts.txt").write_text("MAPPING_CONTRACTS = {\n\t'CDI': BINARY_VALUE.YES,\n}", encoding="utf-8")
    (repo / sheets / "sheets" / "pricing.txt").write_text("MAPPING_PRICING = {}", encoding="utf-8")  # onglet laissé vide
    (repo / sheets / "sheets" / "casse.txt").write_text("import os\nMAPPING_CASSE = {}", encoding="utf-8")
    put(repo, f"{sheets}/tmp/imports.txt", """
        import numpy as np
        from src.shared.constants.thesaurus import (
        \tBINARY_VALUE,
        \tFIRM_TYPE,
        \tLEGAL_FORM,
        \tMAPPING_NAMES,
        )
    """)
    old = repo / "data/demo/mapping/reverse_mapping/20250101T000000/sheets"
    old.mkdir(parents=True)
    (old / "ancien.txt").write_text("MAPPING_ANCIEN = {'x': 1}", encoding="utf-8")
    os.utime(old, (1, 1))
    return repo


REPORT = {"client": "demo", "logiciel": "logiciel_x", "fichier": f"{CLIENT_DIR}/mappings.py", "dictionnaire": "MAPPINGS_DEMO",
          "declares": {"GENDER": True, "BILLING": False}, "noms": {},
          "ressources": {"firm": {"composant": "src/lib/components/logiciel_x/firm.py", "mappings": ["BILLING", "FIRM_TYPES", "GENDER", "LEGAL_FORM", "PRICING"]},
                         "contract": {"composant": "c.py", "mappings": ["CONTRACTS", "FIRM_TYPES"]},
                         "note": {"composant": "n.py", "mappings": []}, "inconnue": {"erreur": "AssertionError: aucun composant"}}}


def test_the_latest_inverted_sheet_and_the_state_of_each_mapping(tmp_path):
    repo = clone(tmp_path)
    found = dag_mappings.sheets(repo, "demo")
    assert found.folder.name == "20260102T030405" and sorted(found.tabs) == ["CASSE", "CONTRACTS", "FIRM_TYPES", "LEGAL_FORM", "PRICING"]
    assert dag_mappings.sheets(repo, "autre") is None and dag_mappings.sheets(tmp_path / "absent", "demo") is None
    firm, contract, note, unknown, absent = dag_mappings.plan(repo, REPORT, found, ["firm", "contract", "note", "inconnue", "jamais_relevee"])
    assert [(line.name, line.state, line.rows, line.target) for line in firm.lines] == [
        ("BILLING", INHERITED, 0, ""),  # dans le dictionnaire du logiciel, pas d'onglet : rien à faire
        ("FIRM_TYPES", READY, 2, "mappings_firm.py"),  # le fichier où le voisin le range
        ("GENDER", DECLARED, 0, ""),  # le client l'a déjà
        ("LEGAL_FORM", READY, 1, "mappings_firm.py"),
        ("PRICING", NO_TAB, 0, "")]  # onglet vide et nulle part dans le code : le transform planterait
    # le voisin le définit dans son mappings.py : jamais le fichier du dictionnaire, donc mappings_<ressource>.py
    assert [(line.name, line.target) for line in contract.lines if line.state == READY] == [("CONTRACTS", "mappings_contract.py"), ("FIRM_TYPES", "mappings_firm.py")]
    assert (firm.count(READY), firm.count(NO_TAB), note.lines, unknown.error, absent.error) == (2, 1, [], "AssertionError: aucun composant", "ressource absente du relevé")
    assert all(line.state != READY for line in dag_mappings.plan(repo, REPORT, None, ["firm"])[0].lines)  # sans feuille inversée : rien de prêt
    assert "pas encore de dictionnaire de mappings" in dag_mappings.problem({**REPORT, "fichier": ""}, "demo") and dag_mappings.problem(REPORT, "demo") == ""


def test_chosen_mappings_are_copied_into_domain_files_and_linked_in_the_dictionary(tmp_path, monkeypatch):
    repo = clone(tmp_path)
    monkeypatch.setattr(dag_mappings.shutil, "which", lambda name: None)  # pas de ruff sur cette machine
    found = dag_mappings.sheets(repo, "demo")
    plans = dag_mappings.plan(repo, REPORT, found, ["firm", "contract"])
    assert dag_mappings.write(repo, REPORT, found, plans, set()) == ("aucun mapping à écrire", "")
    done, problem = dag_mappings.write(repo, REPORT, found, plans, {"FIRM_TYPES", "PRICING", "GENDER"})  # GENDER déjà là : ignoré
    assert problem == "" and done == ("1 mapping copié de la feuille inversée (mappings_firm.py) ; 1 sans onglet écrit vide (PRICING) ; "
                                      "mappings.py mis à jour ; ruff introuvable : mise en forme à faire avant de committer")
    firm = (repo / CLIENT_DIR / "mappings_firm.py").read_text()
    assert firm == ("import numpy as np\nfrom src.shared.constants.thesaurus import FIRM_TYPE\n\n"
                    "MAPPING_FIRM_TYPES = {\n    'A': FIRM_TYPE.COMPANY,\n    'B': np.nan,\n}\n")  # seuls ses imports, indenté en espaces
    own = (repo / CLIENT_DIR / "mappings.py").read_text()
    assert "from src.mappings.software.logiciel_x.demo.mappings_firm import MAPPING_FIRM_TYPES\n" in own
    assert own.endswith("    MAPPING_NAMES.GENDER: {'M': 'male'},\n    MAPPING_NAMES.FIRM_TYPES: MAPPING_FIRM_TYPES,\n    MAPPING_NAMES.PRICING: {},\n}\n")
    assert not (repo / CLIENT_DIR / "mappings_contract.py").exists()  # pas choisi : pas écrit
    # Deuxième passage : le reste. Le fichier du domaine est complété (imports fusionnés), le dictionnaire aussi.
    plans = dag_mappings.plan(repo, REPORT, found, ["firm", "contract"])
    assert [(line.name, line.state) for line in plans[0].lines if line.name in ("FIRM_TYPES", "PRICING")] == [("FIRM_TYPES", DECLARED), ("PRICING", DECLARED)]
    done, problem = dag_mappings.write(repo, REPORT, found, plans)
    assert problem == "" and done.startswith("2 mappings copiés de la feuille inversée (mappings_contract.py, mappings_firm.py) ; mappings.py mis à jour")
    firm = (repo / CLIENT_DIR / "mappings_firm.py").read_text()
    assert "from src.shared.constants.thesaurus import FIRM_TYPE, LEGAL_FORM\n" in firm and firm.count("import numpy") == 1
    assert firm.endswith("}\n\nMAPPING_LEGAL_FORM = {\n    ('S', 'A'): LEGAL_FORM.SA,\n}\n") and firm.count("MAPPING_FIRM_TYPES = ") == 1
    own = (repo / CLIENT_DIR / "mappings.py").read_text()
    assert "from src.mappings.software.logiciel_x.demo.mappings_firm import MAPPING_FIRM_TYPES, MAPPING_LEGAL_FORM\n" in own
    assert "from src.mappings.software.logiciel_x.demo.mappings_contract import MAPPING_CONTRACTS\n" in own
    assert "    MAPPING_NAMES.CONTRACTS: MAPPING_CONTRACTS,\n    MAPPING_NAMES.LEGAL_FORM: MAPPING_LEGAL_FORM,\n}\n" in own
    for file in (repo / CLIENT_DIR).glob("*.py"):
        ast.parse(file.read_text())
    assert not any(line.state in (READY, NO_TAB) for p in dag_mappings.plan(repo, REPORT, found, ["firm", "contract"]) for line in p.lines)


def test_nothing_is_written_when_a_tab_cannot_be_copied_safely(tmp_path, monkeypatch):
    repo = clone(tmp_path)
    monkeypatch.setattr(dag_mappings.shutil, "which", lambda name: None)
    before = (repo / CLIENT_DIR / "mappings.py").read_text()
    found = dag_mappings.sheets(repo, "demo")
    (found.folder / "tmp" / "imports.txt").write_text("import numpy as np\n")  # FIRM_TYPE n'a plus d'import connu
    done, problem = dag_mappings.write(repo, REPORT, found, dag_mappings.plan(repo, REPORT, found, ["firm"]))
    assert done == "" and "Rien n'a été écrit" in problem and "FIRM_TYPES : pas d'import connu pour FIRM_TYPE, LEGAL_FORM" not in problem
    assert "FIRM_TYPES : pas d'import connu pour FIRM_TYPE" in problem
    assert (repo / CLIENT_DIR / "mappings.py").read_text() == before and not (repo / CLIENT_DIR / "mappings_firm.py").exists()
    # Un onglet qui n'est pas « MAPPING_NOM = {…} » et rien d'autre n'est jamais prêt : on ne recopie pas de code quelconque.
    report = {**REPORT, "ressources": {"x": {"mappings": ["CASSE"]}}}
    assert [line.state for line in dag_mappings.plan(repo, report, found, ["x"])[0].lines] == [dag_mappings.UNREADABLE]
    # Dernière ligne sans virgule et commentée : la virgule passe avant le commentaire. Une clé déclarée dans un autre
    # fichier du dossier du client est déjà à lui.
    put(repo, f"{CLIENT_DIR}/mappings.py", "from src.shared.constants.thesaurus import MAPPING_NAMES\n\nMAPPINGS_DEMO = {\n    MAPPING_NAMES.GENDER: {}  # à revoir\n}\n")
    put(repo, f"{CLIENT_DIR}/mappings_generes.py", "GENERES = {MAPPING_NAMES.LEGAL_FORM: {'x': 1}}\n")
    plans = dag_mappings.plan(repo, REPORT, found, ["firm"])
    assert [line.state for line in plans[0].lines if line.name == "LEGAL_FORM"] == [DECLARED]
    assert dag_mappings.write(repo, REPORT, found, plans, {"PRICING"})[1] == ""
    assert "    MAPPING_NAMES.GENDER: {},  # à revoir\n    MAPPING_NAMES.PRICING: {},\n}\n" in (repo / CLIENT_DIR / "mappings.py").read_text()
    (repo / CLIENT_DIR / "mappings_generes.py").unlink()
    # Dictionnaire écrit sur une ligne : les lignes s'ajoutent par un second dictionnaire, en fin de fichier.
    put(repo, f"{CLIENT_DIR}/mappings.py", "from src.shared.constants.thesaurus import MAPPING_NAMES\n\nMAPPINGS_DEMO = {MAPPING_NAMES.GENDER: {}}\n")
    done, problem = dag_mappings.write(repo, REPORT, found, dag_mappings.plan(repo, REPORT, found, ["firm"]), {"PRICING"})
    assert problem == "" and (repo / CLIENT_DIR / "mappings.py").read_text().endswith("\nMAPPINGS_DEMO = {\n    **MAPPINGS_DEMO,\n    MAPPING_NAMES.PRICING: {},\n}\n")


def test_the_report_is_read_once_per_version_of_the_clone_and_per_resource(tmp_path):
    fake = tmp_path / "generateur.py"
    fake.write_text(textwrap.dedent("""
        import json, pathlib, sys
        repo, flag, customer, *resources = sys.argv[1:]
        calls = pathlib.Path(repo) / "appels.txt"
        calls.write_text((calls.read_text() if calls.exists() else "") + " ".join(resources) + "\\n")
        if customer == "casse":
            sys.exit("config illisible")
        print("bruit de l'import")
        print(json.dumps({"client": customer, "fichier": "f.py", "dictionnaire": "D",
                          "ressources": {r: {"erreur": "raté"} if r == "fragile" else {"mappings": [r.upper()]} for r in resources}}))
    """))
    repo = tmp_path / "clone"
    repo.mkdir()
    generator = [sys.executable, str(fake)]
    report, problem = dag_mappings.read(repo, "abc", "demo", ["firm"], generator)
    assert problem == "" and report["ressources"] == {"firm": {"mappings": ["FIRM"]}}
    report, _ = dag_mappings.read(repo, "abc", "demo", ["note", "firm"], generator)  # seule la ressource pas encore relevée est lue
    assert sorted(report["ressources"]) == ["firm", "note"] and (repo / "appels.txt").read_text() == "firm\nnote\n"
    dag_mappings.read(repo, "abc", "demo", ["firm", "note"], generator)
    assert (repo / "appels.txt").read_text() == "firm\nnote\n"
    dag_mappings.read(repo, "def", "demo", ["firm"], generator)  # le clone a changé : relu
    assert (repo / "appels.txt").read_text() == "firm\nnote\nfirm\n"
    for _ in range(2):  # une ressource en erreur n'est pas gardée : relue à chaque fois
        assert dag_mappings.read(repo, "ghi", "demo", ["fragile"], generator)[0]["ressources"] == {"fragile": {"erreur": "raté"}}
    assert (repo / "appels.txt").read_text().endswith("fragile\nfragile\n")
    assert dag_mappings.read(repo, "abc", "casse", ["firm"], generator) == ({}, "Lecture des mappings impossible dans le clone de l'orchestrator : config illisible")
    assert "impossible" in dag_mappings.read(repo, "abc", "demo", ["x"], ["/introuvable/python"])[1]


def test_the_generator_reads_what_the_transform_of_a_resource_reads_in_a_clone(tmp_path):
    """Le vrai sync/dags/generer_catalogue.py --mappings sur un faux orchestrator : le composant est résolu par le dépôt,
    puis le code du transform est suivi d'appel en appel (fonctions du dépôt, super()), sans être exécuté."""
    repo = tmp_path / "orchestrator"
    for package in ("dags", "src", "src/shared", "src/shared/constants", "src/mappings", "src/mappings/software", "src/mappings/software/logiciel_x",
                    "src/mappings/software/logiciel_x/demo", "src/dag_builder_reference", "src/lib"):
        put(repo, f"{package}/__init__.py", "")
    put(repo, "src/shared/constants/thesaurus.py", """
        class _Names(type):
            @property
            def get_all_to_dict(cls):
                return {k: v for k, v in vars(cls).items() if k.isupper()}

        class MAPPING_NAMES(metaclass=_Names):
            FIRM_TYPES = "Type d adherent"
            LEGAL_FORM = "Forme juridique"
            PRICING = "Tarif"
            GENDER = "Sexe"
            UNUSED = "Jamais lu"
    """)
    put(repo, "src/shared/constants/customers.py", "class CustomerName:\n    DEMO = 'demo'\n    SANS = 'sans'\n")
    put(repo, "dags/config_deployment.py", """
        from src.shared.constants.customers import CustomerName
        CONFIG_DEPLOYMENT = {CustomerName.DEMO: {"software": "logiciel_x"}, CustomerName.SANS: {"software": "logiciel_x"}}
    """)
    put(repo, "src/mappings/software/logiciel_x/mappings.py", "from src.shared.constants.thesaurus import MAPPING_NAMES\nMAPPINGS_LOGICIEL_X = {MAPPING_NAMES.PRICING: {}}\n")
    put(repo, "src/mappings/software/logiciel_x/demo/mappings.py", """
        from src.mappings.software.logiciel_x.mappings import MAPPINGS_LOGICIEL_X
        from src.shared.constants.thesaurus import MAPPING_NAMES
        MAPPINGS_DEMO = {**MAPPINGS_LOGICIEL_X, MAPPING_NAMES.GENDER: {"M": "male"}}
    """)
    put(repo, "src/mappings/software/mappings_by_customer.py", """
        from src.mappings.software.logiciel_x.demo.mappings import MAPPINGS_DEMO
        from src.mappings.software.logiciel_x.mappings import MAPPINGS_LOGICIEL_X
        from src.shared.constants.customers import CustomerName
        MAPPINGS_BY_CUSTOMER = {
            CustomerName.DEMO: {**MAPPINGS_LOGICIEL_X, **MAPPINGS_DEMO},
            CustomerName.SANS: MAPPINGS_LOGICIEL_X,
        }
    """)
    put(repo, "src/lib/transforms.py", """
        from src.shared.constants.thesaurus import MAPPING_NAMES

        def helper(mappings):
            return mappings[MAPPING_NAMES.LEGAL_FORM]

        def never_called(mappings):
            return mappings[MAPPING_NAMES.UNUSED]

        def by_module(mappings):
            return mappings[MAPPING_NAMES.GENDER]

        def transform_firm(dfs, mappings, settings):
            raise RuntimeError("le transform ne doit pas être exécuté")
            return mappings[MAPPING_NAMES.FIRM_TYPES], helper(mappings)
    """)
    put(repo, "src/lib/components.py", """
        from src.lib import transforms
        from src.lib.transforms import transform_firm
        from src.shared.constants.thesaurus import MAPPING_NAMES

        class Firm:
            @staticmethod
            def transform(dfs, mappings=None, settings=None):
                return transform_firm(dfs, mappings, settings)

        class FirmDemo(Firm):
            def transform(self, dfs, mappings=None, settings=None):
                return super().transform(dfs, mappings, settings), self._own(mappings), transforms.by_module(mappings)

            def _own(self, mappings):
                return mappings[MAPPING_NAMES.PRICING]
    """)
    put(repo, "src/dag_builder_reference/dag_reference_transform_and_load.py", """
        from src.lib.components import Firm, FirmDemo

        def get_abstract_component(resource_type, customer, software, version=None):
            assert resource_type == "firm", f"No component for {resource_type}"
            return FirmDemo if customer == "demo" else Firm
    """)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    run = subprocess.run([sys.executable, str(GENERATOR), str(repo), "--mappings", "demo", "firm", "inconnue"], capture_output=True, text=True, env=env, check=True)
    report = json.loads(run.stdout.splitlines()[-1])
    assert (report["client"], report["logiciel"], report["fichier"], report["dictionnaire"]) == ("demo", "logiciel_x", f"{CLIENT_DIR}/mappings.py", "MAPPINGS_DEMO")
    assert report["ressources"]["firm"] == {"composant": "src/lib/components.py", "mappings": ["FIRM_TYPES", "GENDER", "LEGAL_FORM", "PRICING"]}  # par super(), self, module.fonction et par appel
    assert report["ressources"]["inconnue"] == {"erreur": "AssertionError: No component for inconnue"}
    assert report["declares"] == {"PRICING": False, "GENDER": True} and report["noms"]["FIRM_TYPES"] == "Type d adherent"
    assert not list(repo.rglob("__pycache__"))  # le clone n'est pas modifié
    bare = json.loads(subprocess.run([sys.executable, str(GENERATOR), str(repo), "--mappings", "sans", "firm"], capture_output=True, text=True, env=env, check=True).stdout.splitlines()[-1])
    assert (bare["fichier"], bare["dictionnaire"]) == ("", "") and bare["ressources"]["firm"]["mappings"] == ["FIRM_TYPES", "LEGAL_FORM"]
    refused = subprocess.run([sys.executable, str(GENERATOR), str(repo), "--mappings", "absent", "firm"], capture_output=True, text=True, env=env, check=False)
    assert refused.returncode and "absent n'est pas déclaré" in refused.stderr


def test_the_cards_show_the_mappings_and_write_them_with_the_dag_or_alone(tmp_path, monkeypatch):
    from jarvis.sources import ActionResult
    repo = clone(tmp_path)
    monkeypatch.setattr(dag_mappings.shutil, "which", lambda name: None)
    demo = main.fiches.get_deployment("client-demo")
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: replace(demo, orchestrator=["demo"]))
    source = {"local": True, "label": "ma-branche", "commit": "abc1234", "running": "", "error": "", "repo": str(repo)}
    monkeypatch.setattr(main.dag_source, "status", lambda versioned: source)
    monkeypatch.setattr(main.dag_source, "current", lambda: None)
    asked_for = []
    monkeypatch.setattr(main.dag_mappings, "read", lambda repo, version, customer, resources: asked_for.append((customer, resources)) or (REPORT, ""))
    c = TestClient(main.app, headers=SAME)
    shown = c.get(f"{FICHE}/mappings", params={"ressource": ["firm", "--sortie", "inconnue"]}).text  # seules les ressources du client sont lues
    assert asked_for == [("demo", ["firm"])]
    assert "Feuille de <code>demo</code> inversée" in shown and "dossier <code>20260102T030405</code>" in shown
    assert 'name="mappings" value="1" checked' in shown and "hx-post" not in shown  # dans le formulaire de création : des cases
    assert 'name="mapping" value="FIRM_TYPES" checked> <code>FIRM_TYPES</code> · 2 lignes → <code>mappings_firm.py</code>' in shown
    assert 'name="mapping" value="PRICING" checked> <code>PRICING</code> · sans onglet rempli' in shown
    assert "<code>GENDER</code> · déjà dans le code" in shown and "<code>BILLING</code> · hérité du logiciel" in shown
    assert "FIRM_TYPE.COMPANY" not in shown and "male" not in shown  # jamais le contenu d'un onglet
    assert "Coche une ressource" in c.get(f"{FICHE}/mappings").text
    again = c.get(f"{FICHE}/mappings", params={"ressource": "firm", "vu": ["FIRM_TYPES", "PRICING"], "mapping": ["FIRM_TYPES"]}).text
    assert 'value="FIRM_TYPES" checked' in again and 'value="PRICING">' in again and 'value="LEGAL_FORM" checked' in again  # une case décochée le reste
    alone = c.get(f"{FICHE}/mappings", params={"ressource": "firm", "seule": "1"}).text
    assert f'hx-post="{FICHE}/mappings"' in alone and 'name="ressource" value="firm"' in alone and 'name="mappings"' not in alone
    # Avec le DAG : Jarvis écrit les mappings cochés sur la branche, puis ouvre la discussion, qui sait de ne pas y toucher.
    monkeypatch.setattr(main, "_has_dag", lambda d, r: False)
    briefs = []
    monkeypatch.setattr(main.claude, "launch_about", lambda *args: briefs.append(args[0]) or ActionResult(True, "ouverte", False, "9"))
    monkeypatch.setattr(main.dag_creation, "place_on_branch", lambda repo, name, current: (f"sur la branche {name}", ""))
    done = c.post(f"{FICHE}/creer-dags", data={"ressource": ["firm"], "branche": "ma-branche", "mappings": "1", "mapping": ["FIRM_TYPES"]}).text
    assert "Claude ajoute le DAG de firm sur la branche ma-branche. Mappings : 1 mapping copié de la feuille inversée (mappings_firm.py)" in done
    assert "Jarvis vient d'écrire les mappings" in briefs[0] and (repo / CLIENT_DIR / "mappings_firm.py").is_file()
    c.post(f"{FICHE}/creer-dag/firm", data={"branche": "ma-branche", "mapping": ["PRICING"]})  # case « Écrire aussi » décochée : rien
    assert "Jarvis vient d'écrire" not in briefs[1] and "PRICING" not in (repo / CLIENT_DIR / "mappings.py").read_text()
    # Seul, depuis la carte d'une ressource qui a son DAG : là où se trouve le clone, jamais sur une branche principale.
    assert "Coche au moins un mapping" in c.post(f"{FICHE}/mappings", data={"ressource": ["firm"]}).text
    wrote = c.post(f"{FICHE}/mappings", data={"ressource": ["firm"], "mapping": ["PRICING", "LEGAL_FORM"]}).text
    assert "Mappings écrits sur la branche ma-branche de ton clone orchestrator : 1 mapping copié" in wrote and "Rien n&#39;est commité" in wrote
    assert "MAPPING_NAMES.PRICING: {}," in (repo / CLIENT_DIR / "mappings.py").read_text()
    from jarvis.sources.dag_source import Checkout
    monkeypatch.setattr(main.dag_source, "current", lambda: Checkout("main", "abc1234"))  # le clone vient de repasser sur main : le catalogue ne le sait pas encore
    assert "sur une branche à toi, les mappings" in c.post(f"{FICHE}/mappings", data={"ressource": ["firm"], "mapping": ["PRICING"]}).text
    monkeypatch.setattr(main.dag_mappings, "sheets", lambda repo, customer: None)  # sans feuille inversée : rien de coché d'office
    monkeypatch.setattr(main.dag_mappings, "read", lambda *args: ({**REPORT, "ressources": {"firm": {"mappings": ["NOUVEAU"]}}}, ""))
    bare = c.get(f"{FICHE}/mappings", params={"ressource": "firm"}).text
    assert "Aucune feuille inversée" in bare and "checked> <code>" not in bare and "pas de feuille inversée : écrit vide" in bare
    source["local"] = False  # sans clone : dit, rien à cocher
    assert "sans clone, pas de mappings" in c.get(f"{FICHE}/mappings", params={"ressource": "firm"}).text


def test_a_hash_inside_a_label_of_the_dictionary_is_not_a_comment():
    text = "A = {\n    MAPPING_NAMES.X: {'Poste #3': V},\n}\n"
    done = dag_mappings._in_dictionary(text, "A", ["MAPPING_NAMES.Z: MAPPING_Z"])
    assert done == "A = {\n    MAPPING_NAMES.X: {'Poste #3': V},\n    MAPPING_NAMES.Z: MAPPING_Z,\n}\n"
    bare = dag_mappings._in_dictionary("A = {\n    MAPPING_NAMES.X: {'Poste #3': V}  # à revoir, #2\n}\n", "A", ["MAPPING_NAMES.Z: MAPPING_Z"])
    assert "    MAPPING_NAMES.X: {'Poste #3': V},  # à revoir, #2\n    MAPPING_NAMES.Z: MAPPING_Z,\n}" in bare


def test_a_tab_that_cannot_be_read_is_said_and_never_written_empty(tmp_path):
    folder = tmp_path / "src/mappings/logiciel/acme"
    folder.mkdir(parents=True)
    (folder / "mappings.py").write_text("D = {\n}\n", encoding="utf-8")
    tab = tmp_path / "X.txt"
    tab.write_text("MAPPING_X = {\n\t'L'atelier': 1,\n}\n", encoding="utf-8")
    report = {"fichier": "src/mappings/logiciel/acme/mappings.py", "dictionnaire": "D", "declares": {}, "ressources": {"firm": {"mappings": ["X"]}}}
    found = dag_mappings.Sheets(tmp_path, datetime.now(), {"X": tab})
    plans = dag_mappings.plan(tmp_path, report, found, ["firm"])
    assert [(line.name, line.state) for line in plans[0].lines] == [("X", dag_mappings.UNREADABLE)]
    assert dag_mappings.write(tmp_path, report, found, plans, {"X"}) == ("aucun mapping à écrire", "") and (folder / "mappings.py").read_text() == "D = {\n}\n"
