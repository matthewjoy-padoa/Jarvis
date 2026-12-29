"""« Lancer le jalon » crée d'abord les DAGs qui manquent (une case, cochée d'avance), puis lance le tout dans l'ordre (main._create_then_launch, main._await_creation)."""
import re
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from jarvis import dag_creation, main
from jarvis.sources import MISSING, ActionResult
from jarvis.sources.claude_runner import AgentRun
from jarvis.sources.dag_chain import CREATED, CREATING, NOT_CREATED, SKIPPED, ChainRunner
from jarvis.sources.dag_watch import DagWatch
from jarvis.sources.dags import DagChoice
from jarvis.sources.import_errors import Trouble
from test_group_view import injection, J1
from test_group_view import client, grouped  # noqa: F401

PAGE = "/deploiements/acme"


@pytest.fixture
def jalon(grouped, monkeypatch, tmp_path):  # noqa: F811
    """Jalon 1 : employee et contract ont leurs DAGs (groupe « base », sans DAG à lui), planning_item n'en a pas (groupe « planning »)."""
    c = grouped
    c.path = tmp_path
    c.d.actions = [injection(1, "employee", J1), injection(2, "contract", J1), injection(3, "planning_item", J1)]
    c.dags = main.dag_catalogue.dags_for([])
    c.source = {"local": True, "label": "ma-branche", "commit": "abc1234", "repo": str(tmp_path), "running": "", "error": ""}
    monkeypatch.setattr(main.dag_source, "status", lambda *a, **k: c.source)
    monkeypatch.setattr(main.dag_source, "current", lambda: None)
    monkeypatch.setattr(main.dag_source, "refresh", lambda: None)
    monkeypatch.setattr(main.airflow, "preview", lambda dag_id, env: ActionResult(True, "ok", simulated=False))
    c.trouble = []  # ce qu'Airflow répond, une lecture après l'autre ; vide : tout est chargé
    monkeypatch.setattr(main.airflow, "trouble", lambda customers, dag_ids: c.trouble.pop(0) if c.trouble else None)
    c.launched, c.briefs, c.waits, c.during = [], [], [], []

    def launch(dag_id, env, slug, card):
        c.launched.append((dag_id, env))
        return ActionResult(True, "lancé", simulated=False, run_id="x"), DagWatch(len(c.launched), "acme", "Acme", "acme", dag_id, "x", env, card, datetime.now(), "suivi en cours")
    monkeypatch.setattr(main, "dag_chains", ChainRunner(tmp_path / "chaines.json", launch))
    c.agent = AgentRun(id=7, slug="_libre", client="Libre", subject="x", branch="", prompt="", started_at=datetime.now(), status="en cours", about="acme", category=dag_creation.CATEGORY, title="x")
    monkeypatch.setattr(main.claude, "runs", [c.agent])
    monkeypatch.setattr(main.claude, "launch_about", lambda brief, title, *a, **k: c.briefs.append((brief, title)) or ActionResult(True, "ouverte", simulated=False, run_id="7"))
    monkeypatch.setattr(main, "_dag_builds", {})
    monkeypatch.setattr(main, "_creation_starts", {})
    monkeypatch.setattr(main, "_write_mappings", lambda d, resources, chosen: c.waits.append(("mappings", resources, chosen)) or ("", ""))
    monkeypatch.setattr(main, "_follow_creation", lambda chain: c.waits.append(chain.id))

    def sleep(_):
        """Entre deux regards sur la création : ce que le test prévoit d'y faire arriver."""
        assert c.during, "l'enchaînement attend sans fin"
        c.during.pop(0)()
    monkeypatch.setattr(main, "time", SimpleNamespace(sleep=sleep, monotonic=time.monotonic))  # celui de main seulement
    c.follow = lambda: main._await_creation(c.waits[-1])
    return c


def card(c, view: str = "ressources") -> str:
    return c.get(f"{PAGE}/jalon/1/verifications?stack=snap&injections={view}").text


def ticked(html: str) -> list[str]:
    return re.findall(r'name="dag_id" value="([^"]+)" checked', html)


def to_create(html: str) -> list[str]:
    return re.findall(r'type="hidden" name="manquant" value="([^"]+)"', html)


def finish(c, *dags):
    c.agent.status, c.agent.ended_at = "terminé", datetime.now() - timedelta(seconds=30)
    c.dags += dags


def add(monkeypatch, c, *dags):
    known = c.dags
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: [x for x in known if resources is None or set(x.resources) & set(resources)])
    monkeypatch.setattr(main.dag_catalogue, "known_dag", lambda customers, dag_id: dag_id in {x.dag_id for x in known})


def test_one_box_ticked_beforehand_creates_what_misses(jalon):
    html = card(jalon)
    assert '<input type="checkbox" name="creer" value="1" checked> Créer les DAGs manquants' in html and html.count('name="creer"') == 1
    assert to_create(html) == ["planning_item"] and ticked(html) == ["etl-employee", "etl-contract"]
    assert 'name="branche" value="ma-branche"' in html and "nouvelle branche" not in html
    html = card(jalon, "groupes")  # la vue « Groupes » : ce sont les DAGs des groupes qui manquent
    assert sorted(to_create(html)) == ["groupe:acme.base", "groupe:acme.planning"]
    assert 'name="dag_id"' not in html  # jamais le DAG d'une ressource, même s'il existe


def test_what_is_already_green_is_not_created_nor_launched_again(jalon, monkeypatch):
    green = lambda dag_id: SimpleNamespace(slug="acme", dag_id=dag_id, padoa_env="snap", running=False, group="done", status="vert", summary="", run_id="r", started_at=datetime.now(), id=1)
    monkeypatch.setattr(main.dag_watch, "report", lambda w: "")
    monkeypatch.setattr(main.airflow, "last_runs", lambda dag_ids: None)
    monkeypatch.setattr(main.dag_watch, "watches", [green("etl-employee"), green("etl-contract")])
    html = card(jalon)
    assert to_create(html) == ["planning_item"] and not ticked(html)  # le reste à faire est le DAG à créer, pas les verts
    html = card(jalon, "groupes")
    assert to_create(html) == ["groupe:acme.planning"] and "rien à créer : groupe base." in html
    jalon.dags.append(DagChoice("etl-group-planning", "acme", "etl_group", "planning", ("planning_item",)))  # vue « Ressources » : passée au vert par son groupe
    monkeypatch.setattr(main.dag_watch, "watches", [green("etl-employee"), green("etl-contract"), green("etl-group-planning")])
    add(monkeypatch, jalon)
    html = card(jalon)
    assert "Créer les DAGs manquants" not in html and ticked(html) == ["etl-employee", "etl-contract"]


def test_on_a_protected_branch_the_card_names_the_branch_it_will_open(jalon):
    jalon.source["label"] = "main"
    assert 'name="branche" value="acme_dags"' in card(jalon) and "nouvelle branche, ton clone est sur <code>main</code>" in card(jalon)


def test_without_a_clone_nothing_is_offered_and_the_others_still_go(jalon):
    jalon.source["local"] = False
    html = card(jalon)
    assert "Créer les DAGs manquants" not in html and "Sans DAG, ne partira pas : planning_item." in html and "Lancer sur snap" in html


def test_the_box_unticked_creates_nothing(jalon, monkeypatch):
    add(monkeypatch, jalon)
    jalon.post("/actions/chaine/acme", data={"padoa_env": "snap", "jalon": "1", "dag_id": ["etl-employee"], "manquant": ["planning_item"], "branche": "ma-branche"})
    assert not jalon.briefs and jalon.launched == [("etl-employee", "snap")]
    assert "Coche au moins un DAG" in jalon.post("/actions/chaine/acme", data={"padoa_env": "snap", "jalon": "1", "manquant": ["planning_item"]}).text


def test_the_missing_dags_are_created_then_everything_leaves_in_order(jalon, monkeypatch):
    add(monkeypatch, jalon)
    monkeypatch.setattr(main.dag_catalogue, "dependencies", lambda path=None: {"contract": {"employee", "planning_item"}})
    answer = jalon.post("/actions/chaine/acme", data={"padoa_env": "snap", "jalon": "1", "creer": "1", "dag_id": ["etl-employee", "etl-contract"], "manquant": ["planning_item"], "branche": "ma-branche"})
    assert '"ck-lance"' in answer.headers["HX-Trigger"]  # la carte se ferme
    assert "je crée d'abord planning_item" in answer.text.replace("&#39;", "'") and '"ck-creation": {"noms": ["planning_item"]}' in answer.headers["HX-Trigger"]
    (brief, title), = jalon.briefs
    assert "pour la ressource planning_item" in brief and "contract" not in brief and ("mappings", ["planning_item"], None) in jalon.waits
    chain, = main.dag_chains.chains
    assert chain.creating.creator == 7 and not jalon.launched  # rien ne part avant
    running = jalon.get(f"{PAGE}/en-cours").text
    assert "Création de 1 DAG" in running and f"/agents/chaines/{chain.id}/arreter" in running
    jalon.trouble = [Trouble((), ("etl-planning_item",), 1, (), False), None]
    said = []
    jalon.during = [lambda: said.append(chain.steps[0].message) or finish(jalon, DagChoice("etl-planning_item", "acme", "etl", "", ("planning_item",))),
                    lambda: said.append(chain.steps[0].message)]
    jalon.follow()
    assert said == ["Claude les ajoute dans ton clone", "Airflow charge les nouveaux DAGs"]
    # Les DAGs sont au catalogue, mais Claude travaille encore dans le clone : on attend sa fin.
    jalon.agent.status, jalon.agent.ended_at = "en cours", None
    assert main._creation_state(jalon.d, chain.steps[0])[0] == "Claude les ajoute dans ton clone"
    names = [s.dag_id for s in chain.steps]
    assert names[0] == "Création de 1 DAG" and sorted(names[1:3]) == ["etl-employee", "etl-planning_item"] and names[3:] == ["etl-contract"]  # contract a besoin des deux
    assert chain.steps[0].status == CREATED and jalon.launched == [(chain.steps[1].dag_id, "snap")]


def test_by_groups_only_groups_are_created_and_launched(jalon, monkeypatch):
    add(monkeypatch, jalon)
    jalon.post("/actions/chaine/acme", data={"padoa_env": "snap", "jalon": "1", "creer": "1", "manquant": ["groupe:acme.base", "groupe:acme.planning"], "branche": "ma-branche"})
    chain, = main.dag_chains.chains
    assert chain.steps[0].dag_id == "Création de 2 DAGs" and chain.steps[0].creates == ["groupe:acme.base", "groupe:acme.planning"]
    brief, title = jalon.briefs[0]
    assert "« base »" in brief and "« planning »" in brief and "celles des autres groupes" in brief and title == "Créer 2 DAGs · Acme"
    made = [DagChoice(f"etl-group-{name}", "acme", "etl_group", name, resources) for name, resources in (("base", ("contract", "employee", "sans_dag")), ("planning", ("planning_item",)))]
    known = [{**g, "dags": [x for x in made if x.groupe == g["groupe"]] or g["dags"]} for g in main.dag_catalogue.all_groups(["acme"])]
    finish(jalon, *made)
    monkeypatch.setattr(main.dag_catalogue, "all_groups", lambda customers, path=None: known)
    jalon.follow()
    assert sorted(s.dag_id for s in chain.steps[1:]) == ["etl-group-base", "etl-group-planning"] and len(jalon.launched) == 1


def test_a_creation_that_fails_launches_nothing_and_the_rest_can_go_without_it(jalon, monkeypatch):
    add(monkeypatch, jalon)
    jalon.post("/actions/chaine/acme", data={"padoa_env": "snap", "jalon": "1", "creer": "1", "dag_id": ["etl-employee"], "manquant": ["planning_item"], "branche": "ma-branche"})
    main._creation_starts[7] = object()  # Claude finit sans toucher à la déclaration
    jalon.during = [lambda: finish(jalon)]
    jalon.follow()
    chain, = main.dag_chains.chains
    assert not jalon.launched and [s.status for s in chain.steps] == [NOT_CREATED, SKIPPED] and chain.steps[0].message == "planning_item : Claude a fini sans ajouter le DAG."
    shown = jalon.get(f"{PAGE}/en-cours").text
    assert ">Lancer le reste</button>" in shown and "Relancer et continuer" not in shown and not chain.rerunnable
    jalon.post(f"/agents/chaines/{chain.id}/continuer")
    assert jalon.launched == [("etl-employee", "snap")] and not chain.to_validate


def test_dags_that_airflow_never_loads_stop_the_chain(jalon, monkeypatch):
    add(monkeypatch, jalon)
    jalon.post("/actions/chaine/acme", data={"padoa_env": "snap", "jalon": "1", "creer": "1", "manquant": ["planning_item"], "branche": "ma-branche"})
    finish(jalon, DagChoice("etl-planning_item", "acme", "etl", "", ("planning_item",)))
    jalon.trouble = [Trouble((), ("etl-planning_item",), 1, ("acme",), False)]
    jalon.follow()
    chain, = main.dag_chains.chains
    assert not jalon.launched and "acme n'est pas dans les clients actifs" in chain.steps[0].message
    assert main._loading_state(jalon.d, ["x"], 0) == ("", "")  # Airflow ne répond pas : le lancement dira pourquoi il est refusé
    jalon.trouble = [Trouble((), ("x",), 1, (), False)]
    assert main._loading_state(jalon.d, ["x"], main.LOADING_S + 1)[1] == "DAGs créés, mais Airflow ne charge pas x."


def test_a_refused_creation_starts_no_chain(jalon, monkeypatch):
    add(monkeypatch, jalon)
    monkeypatch.setattr(main.claude, "launch_about", lambda *a, **k: ActionResult(False, "Claude Code introuvable", simulated=False))
    answer = jalon.post("/actions/chaine/acme", data={"padoa_env": "snap", "jalon": "1", "creer": "1", "dag_id": ["etl-employee"], "manquant": ["planning_item"], "branche": "ma-branche"}).text
    assert "Claude Code introuvable" in answer and not main.dag_chains.chains and not jalon.launched
    outside = jalon.post("/actions/chaine/acme", data={"padoa_env": "snap", "creer": "1", "manquant": ["planning_item"]}).text  # hors d'un jalon : rien à créer
    assert "Coche au moins deux DAG" in outside


def test_a_chain_stopped_or_reloaded_during_the_creation(jalon, monkeypatch, tmp_path):
    add(monkeypatch, jalon)
    jalon.post("/actions/chaine/acme", data={"padoa_env": "snap", "jalon": "1", "creer": "1", "dag_id": ["etl-employee"], "manquant": ["planning_item"], "branche": "ma-branche"})
    again = ChainRunner(tmp_path / "chaines.json", main.dag_chains.launch)  # Jarvis relancé : l'attente reprend, rien n'est déclaré perdu
    again.reconcile(lambda watch_id: None)
    assert again.chains[0].creating.creates == ["planning_item"] and again.chains[0].steps[0].status == CREATING
    chain, = main.dag_chains.chains
    main.dag_chains.stop(chain.id)
    finish(jalon, DagChoice("etl-planning_item", "acme", "etl", "", ("planning_item",)))
    jalon.follow()
    assert not jalon.launched and not chain.running and "ne partiront pas" in chain.steps[0].message


def test_by_groups_a_resource_of_no_group_is_named_and_neither_created_nor_launched(jalon):
    jalon.d.actions = [*jalon.d.actions, injection(4, "visit", J1)]
    main.dag_catalogue.dags_for([]).append(DagChoice("etl-visit", "acme", "etl", "", ("visit",)))
    shown = jalon.get(f"{PAGE}/carte/lancer-jalon/1?stack=snap&injections=groupes", headers={"HX-Request": "true"}).text
    assert "Dans aucun groupe" in shown and "visit : elle se lance depuis la vue « Ressources »" in shown and "creer-dags" not in shown
    html = card(jalon, "groupes")
    assert "visit" not in html and all(x.startswith("groupe:") for x in to_create(html))
    assert "planning_item" in to_create(card(jalon))  # la vue « Ressources », elle, ne change pas


def test_the_boxes_ticked_beforehand_leave_room_for_the_dags_to_create(jalon, monkeypatch):
    monkeypatch.setattr(main, "MAX_STEPS", 2)
    assert ticked(card(jalon)) == ["etl-employee"]  # et planning_item, à créer


def test_dags_whose_mappings_could_not_be_written_do_not_leave_on_their_own(jalon, monkeypatch):
    add(monkeypatch, jalon)
    monkeypatch.setattr(main, "_write_mappings", lambda d, resources, chosen: ("", "dictionnaire illisible"))
    answer = jalon.post("/actions/chaine/acme", data={"padoa_env": "snap", "jalon": "1", "creer": "1", "manquant": ["planning_item"], "branche": "ma-branche"}).text
    assert "rien ne partira tout seul" in answer and "dictionnaire illisible" in answer
    finish(jalon, DagChoice("etl-planning_item", "acme", "etl", "", ("planning_item",)))
    jalon.follow()
    chain, = main.dag_chains.chains
    assert not jalon.launched and chain.left == ["etl-planning_item"] and "Mappings non écrits" in chain.steps[0].message
    jalon.post(f"/agents/chaines/{chain.id}/continuer")
    assert jalon.launched == [("etl-planning_item", "snap")]


def test_the_card_closes_only_when_the_milestone_left(jalon, monkeypatch):
    add(monkeypatch, jalon)
    assert re.search(r'<form [^>]*hx-post="/actions/chaine/acme"[^>]* data-closes>', card(jalon))
    launch = lambda **data: jalon.post("/actions/chaine/acme", data={"padoa_env": "snap", **data}).headers.get("HX-Trigger", "")
    assert "ck-lance" not in launch(jalon="1")  # rien de coché : la carte revient, avec la raison
    monkeypatch.setattr(main, "_write_mappings", lambda d, resources, chosen: ("", "dictionnaire illisible"))
    assert "ck-lance" not in launch(jalon="1", creer="1", manquant=["planning_item"], branche="ma-branche")  # créé, mais rien ne partira seul
    assert "ck-lance" in launch(jalon="1", dag_id=["etl-employee"])
    monkeypatch.setattr(main, "dag_chains", ChainRunner(jalon.path / "autres.json", main.dag_chains.launch))
    assert "ck-lance" not in launch(dag_id=["etl-employee", "etl-contract"])  # un enchaînement lancé d'ailleurs ne ferme rien
