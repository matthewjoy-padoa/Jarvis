"""Vue « Groupes » de la colonne « Injections » (cockpit) : tous les groupes du client, leur détail, leur lancement."""

import json
import re
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from test_next_steps import PAGE, client, injection, J1, J2  # noqa: F401 : client est une fixture

from jarvis import dag_creation, dag_page, group_view, main
from jarvis.sources import ActionResult
from jarvis.sources import dags as dag_catalogue
from jarvis.sources.airflow import AirflowSource
from jarvis.sources.dag_watch import DagWatch
from jarvis.sources.dags import DagChoice

VIEW = f"{PAGE}/a-faire/injections?vue=a-faire&jalon=1&injections=groupes"
ADMIN = ("location", "zone", "center")
STEPS = ("transform", "clean", "compare_and_identify", "end_resource")


def ago(hours: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


def tasks(**states) -> list[dict]:
    """Les tâches d'un ETL du groupe administratif ; states : l'état de chaque étape d'une ressource."""
    found = [("check_connections.check_azure", "success")]
    for resource, seen in states.items():
        found += [(f"elt_all_resources_administratif.transform_and_load_{resource}.{step}", state) for step, state in zip(STEPS, seen)]
    return [{"task": t, "state": s or "", "start": ago(.1) if s else ""} for t, s in found]


OK = ["success"] * 4


@pytest.fixture
def grouped(client, monkeypatch):  # noqa: F811
    """Un groupe avec ses DAGs (administratif), un sans DAG à lui mais dont les ressources en ont (base), un sans aucun DAG."""
    c = client
    c.d.actions = [injection(1, "zone", J1, "Terminé"), injection(2, "location", J1), injection(3, "employee", J2), injection(4, "contract", J2)]
    dags = [DagChoice("tl-group-administratif", "acme", "transform_and_load-group", "administratif", ADMIN), DagChoice("etl-group-administratif", "acme", "etl_group", "administratif", ADMIN),
            DagChoice("etl-employee", "acme", "etl", "", ("employee",)), DagChoice("etl-contract", "acme", "etl", "", ("contract",)), DagChoice("tl-employee", "acme", "transform_and_load", "", ("employee",))]
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: [x for x in dags if resources is None or set(x.resources) & set(resources)])
    monkeypatch.setattr(main.dag_catalogue, "known_dag", lambda customers, dag_id: dag_id in {x.dag_id for x in dags})
    monkeypatch.setattr(main.dag_catalogue, "dependencies", lambda path=None: {"center": {"zone"}, "location": {"center"}, "contract": {"employee"}})
    monkeypatch.setattr(main.dag_catalogue, "all_groups", lambda customers, path=None: [
        {"groupe": "administratif", "customer": "acme", "resources": ADMIN, "dags": [dags[1], dags[0]]},
        {"groupe": "base", "customer": "acme", "resources": ("contract", "employee", "sans_dag"), "dags": []},
        {"groupe": "planning", "customer": "acme", "resources": ("planning_item",), "dags": []}])
    monkeypatch.setattr(main.dag_watch, "watches", [])
    c.runs, c.tasks, c.read = {}, None, []
    monkeypatch.setattr(main.airflow, "last_runs", lambda dag_ids: c.runs)
    monkeypatch.setattr(main.airflow, "run_tasks", lambda dag_id, run_id, over: c.read.append((dag_id, run_id, over)) or c.tasks)
    monkeypatch.setattr(main, "_base_check", lambda d, opening=False: ("", None))
    return c


def seen(dag_state: str, run_id: str, hours: float, env: str = "snap") -> dict:
    return {"state": dag_state, "run_id": run_id, "env": env, "at": ago(hours)}


def group(html: str, name: str) -> str:
    return next(part for part in html.split('<li class="ck-row ck-chain ck-grp">')[1:] if f'<span class="ck-chain-title">{name}</span>' in part)


def lines(part: str) -> list[tuple[str, str, str]]:
    """(couleur, ressource, état) de chaque ressource d'un groupe."""
    return re.findall(r'g-(\w+)" aria-hidden="true"></span>\s*<span class="ck-row-text">\s*<(?:a data-ticket href="[^"]+"|span)>([^<]+)</(?:a|span)>\s*<small>([^<]*)</small>', part)


def test_the_column_switches_between_resources_and_groups(grouped):
    page = grouped.get(PAGE).text
    assert re.search(r'class="active" data-view="cockpit.injections:ressources"', page) and "ck-grp" not in page
    page = grouped.get(f"{PAGE}?injections=groupes").text
    assert re.search(r'class="active" data-view="cockpit.injections:groupes"', page) and 'class="ck-row ck-chain ck-grp"' in page
    assert "injections=groupes" in re.search(r'id="ck-next-injections"[^>]*hx-get="([^"]+)"', page)[1]  # la relecture garde la vue
    grouped.cookies.set(main.VIEWS_COOKIE, "dags.stack:snap|cockpit.injections:groupes")
    assert "ck-grp" in grouped.get(PAGE).text  # choix gardé
    grouped.d.orchestrator = []  # inconnu de l'orchestrator : aucun groupe, pas de bascule
    assert "cockpit.injections" not in grouped.get(PAGE).text


def test_every_group_is_listed_those_of_the_milestone_first(grouped):
    html = grouped.get(VIEW).text
    assert html.index(J1) < html.index(">administratif<") < html.index("Autres groupes") < html.index(">base<") < html.index(">planning<")
    assert "jamais lancé sur snap" in group(html, "administratif") and "aucun DAG" in group(html, "planning") and "<form" not in group(html, "planning")
    everything = grouped.get(VIEW.replace("jalon=1", "jalon=toutes")).text
    others = re.search(r'<details data-keep-open="autres-groupes">(.*)</details>', html, re.S)[1]  # repliés d'office
    assert ">base<" in others and ">planning<" in others and ">administratif<" not in others and '· 2</span></summary>' in others
    grouped.runs = {"etl-employee": seen("running", "r1", .1)}
    assert "· 2 · 1 en cours</span>" in grouped.get(VIEW).text  # lisible sans déplier
    assert "autres-groupes" not in everything and "Autres groupes" not in everything and everything.count('class="ck-grp-open"') == 3


def test_an_open_group_tells_where_each_resource_is_in_its_run(grouped):
    grouped.runs = {"etl-group-administratif": seen("failed", "manual__1", 3)}
    grouped.tasks = tasks(zone=OK, center=["success", "failed", "upstream_failed", "upstream_failed"], location=["upstream_failed"] * 4)
    closed = group(grouped.get(VIEW).text, "administratif")
    assert not grouped.read and "en échec sur snap" in closed and [x[2] for x in lines(closed)] == ["1. lecture… · Notion : Terminé", "2. lecture…", "3. lecture… · Notion : À faire"]
    shown = group(grouped.get(f"{VIEW}&ouvert=acme.administratif").text, "administratif")
    assert grouped.read == [("etl-group-administratif", "manual__1", True)]  # seulement le groupe déplié, et ses tâches seulement
    assert lines(shown) == [("done", "zone", "1. vert · Notion : Terminé"), ("ko", "center", "2. en échec : clean"),  # dans l'ordre des dépendances
                            ("ko", "location", "3. arrêtée : une tâche avant elle a échoué · Notion : À faire")]
    assert '/carte/ressource/zone"' in shown and '/carte/ressource/center"' not in shown  # inconnue de Notion : pas de carte à ouvrir
    assert "déjà terminée, le groupe la réinjecte" in shown  # à savoir avant de le lancer
    assert "Proposer une solution" not in shown  # run lancé hors de Jarvis : pas de fiche d'erreur à donner à un agent
    grouped.tasks = tasks(zone=OK, center=OK, location=OK) + [{"task": "reporting.send_to_slack", "state": "failed", "start": ""}]
    assert "Hors des ressources, en échec : send_to_slack" in grouped.get(f"{VIEW}&ouvert=acme.administratif").text
    grouped.tasks = None  # Airflow ne répond pas
    assert "Airflow n'a pas donné l'état des tâches" in grouped.get(f"{VIEW}&ouvert=acme.administratif").text


def test_a_running_group_shows_its_progress_and_cannot_be_launched_twice(grouped):
    grouped.runs = {"etl-group-administratif": seen("running", "manual__2", .2)}
    grouped.tasks = tasks(zone=OK, center=["success", "running", None, None], location=[None] * 4)
    shown = group(grouped.get(f"{VIEW}&ouvert=acme.administratif").text, "administratif")
    assert [(c, r) for c, r, _ in lines(shown)] == [("done", "zone"), ("in_progress", "center"), ("todo", "location")]
    assert "2. en cours : clean · 1/4 tâches" in shown and "3. en attente" in shown
    assert "6/13 tâches" in shown and "center · clean" in shown  # l'avancement du run entier
    assert ">En cours</a>" in shown and "<form" not in shown and "réinjecte" not in shown


def test_the_latest_run_wins_between_the_group_and_the_dag_of_a_resource(grouped, monkeypatch):
    all_groups = main.dag_catalogue.all_groups([])
    all_groups[1]["dags"] = [DagChoice("etl-group-base", "acme", "etl_group", "base", ("contract", "employee"))]
    monkeypatch.setattr(main.dag_catalogue, "all_groups", lambda customers, path=None: all_groups)
    before = main.dag_catalogue.dags_for
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: before(customers, resources) + all_groups[1]["dags"])
    grouped.runs = {"etl-group-base": seen("success", "g", 5), "etl-employee": seen("failed", "e", 1), "etl-contract": seen("failed", "c", 9)}
    shown = group(grouped.get(VIEW).text, "base")
    states = {r: (c, text.split(" · ")[0]) for c, r, text in lines(shown)}
    assert states["employee"] == ("ko", "1. en échec") and states["contract"] == ("done", "2. vert")
    assert "1 en échec" in shown


def test_a_group_with_its_dag_launches_it_and_offers_its_other_dag_inside(grouped):
    form = group(grouped.get(VIEW).text, "administratif")
    sent = [dict(re.findall(r'name="(\w+)" value="([^"]*)"', f)) for f in re.findall(r"<form.*?</form>", form, re.S)]
    assert [f["dag_id"] for f in sent] == ["tl-group-administratif", "etl-group-administratif"]  # dans le détail, puis au bout de la ligne
    assert all(f["padoa_env"] == "snap" and f["sur_le_bouton"] == "1" for f in sent) and form.count('hx-post="/actions/injection/acme"') == 2
    assert "hx-confirm" not in form and ">Lancer</button>" in form and ">Transform &amp; load</button>" in form


def test_a_group_without_a_dag_launches_those_of_its_resources_one_after_the_other(grouped, monkeypatch):
    shown = group(grouped.get(f"{VIEW}&ouvert=acme.base").text, "base")
    assert 'hx-post="/actions/chaine/acme"' in shown and re.findall(r'name="dag_id" value="([^"]+)"', shown) == ["etl-employee", "etl-contract"]  # contract a besoin d'employee
    assert "les DAGs de ses ressources partent à la suite, sans sans_dag (pas de DAG)" in shown
    gone = []
    monkeypatch.setattr(main.dag_chains, "launch", lambda dag_id, env, slug, card, **k: (
        gone.append(dag_id) or ActionResult(True, "lancé", simulated=False, run_id="x"),
        DagWatch(5, "acme", "Acme", "acme", dag_id, "x", env, card, datetime.now(), "suivi en cours")))
    form = {"dag_id": ["etl-employee", "etl-contract"], "padoa_env": "snap", "sur_le_bouton": "1"}
    answer = grouped.post("/actions/chaine/acme", data=form)
    assert answer.status_code == 200 and answer.text == "" and gone == ["etl-employee"]  # le bouton dit déjà « En cours »
    busy = group(grouped.get(VIEW).text, "base")
    assert ">En cours</a>" in busy and "<form" not in busy and "étape 2/2 de l'enchaînement #1" in busy.replace("&#39;", "'")
    alone = {k: v for k, v in form.items() if k != "sur_le_bouton"}
    assert "déjà dans l&#39;enchaînement #1" in grouped.post("/actions/chaine/acme", data=alone).text and gone == ["etl-employee"]  # jamais deux fois les mêmes DAGs
    main.dag_chains.stop(1)
    assert "lancé sur snap" in grouped.post("/actions/chaine/acme", data=alone).text  # ailleurs, le texte reste


@pytest.mark.parametrize(("task", "found"), [
    ("elt_all_resources_base.transform_and_load_firm.clean", "firm"), ("elt_all_resources_base.extract_firm.extract.run", "firm"), ("firm_info.clean", "firm_info"),
    ("elt_all_resources_base.extract_autre.run", ""), ("reporting.send_to_slack", ""), ("firm", "")])
def test_a_task_belongs_to_the_resource_of_its_block(task, found):
    assert group_view.owner(task, {"firm", "firm_info"}) == found


def test_resources_come_after_those_they_need_even_when_needs_go_round():
    assert dag_page.in_order(["c", "b", "a", "x"], dag_page.all_needs({"c": {"b"}, "b": {"a"}})) == ["a", "b", "c", "x"]
    assert sorted(dag_page.in_order(["a", "b"], dag_page.all_needs({"a": {"b"}, "b": {"a"}}))) == ["a", "b"]


def test_the_catalogue_gives_every_group_in_the_order_of_the_orchestrator(tmp_path):
    path = tmp_path / "catalogue.json"
    dags = {"acme-etl_group-base": {"type": "etl_group", "groupe": "base", "ressources": ["firm"]}}
    groups = [{"nom": "zeta", "ressources": ["zone"]}, {"nom": "base", "ressources": ["firm"]}, {"nom": "vide", "ressources": []}]
    path.write_text(json.dumps({"clients": {"acme": {"dags": dags, "groupes": groups}, "ancien": {"dags": dags}}}))
    assert [(g["groupe"], [c.dag_id for c in g["dags"]]) for g in dag_catalogue.all_groups(["acme"], path)] == [("zeta", []), ("base", ["acme-etl_group-base"])]
    assert [g["groupe"] for g in dag_catalogue.all_groups(["ancien"], path)] == ["base"]  # catalogue d'avant : ceux qui ont un DAG


def test_the_tasks_of_a_run_are_read_page_by_page_and_kept(monkeypatch):
    asked, down = [], []

    def answer(request):
        if request.url.path.endswith("/auth/token"):
            return httpx.Response(201, json={"access_token": "x"})
        asked.append((request.url.raw_path.decode().split("?")[0], int(request.url.params["offset"])))
        start = asked[-1][1]
        found = [{"task_id": f"t{i}", "state": "success", "start_date": None} for i in range(130)][start:start + 100]
        return httpx.Response(503) if down else httpx.Response(200, json={"task_instances": found, "total_entries": 130})

    source = AirflowSource("http://airflow.test", "u", "p", transport=httpx.MockTransport(answer))
    found = source.run_tasks("etl-group", "manual__2026-12-29T09:00:00+00:00", True)
    assert len(found) == 130 and found[0] == {"task": "t0", "state": "success", "start": "", "end": "", "tries": 0, "index": -1}
    assert [offset for _, offset in asked] == [0, 100] and "manual__2026-12-29T09%3A00%3A00%2B00%3A00/taskInstances" in asked[0][0]
    assert source.run_tasks("etl-group", "manual__2026-12-29T09:00:00+00:00", True) == found and len(asked) == 2  # gardées
    down.append(1)
    assert source.run_tasks("etl-group", "autre", False) is None and AirflowSource("", "", "").run_tasks("x", "y", True) is None


def test_an_unreachable_airflow_is_not_waited_for_once_per_open_group():
    tried = []

    def cut(request):
        tried.append(request.url.path)
        raise httpx.ConnectTimeout("coupé")

    source = AirflowSource("http://airflow.test", "u", "p", transport=httpx.MockTransport(cut))
    assert [source.run_tasks(f"groupe-{n}", "r", False) for n in range(6)] == [None] * 6 and len(tried) == 1


def test_the_largest_group_of_the_orchestrator_fits_in_one_chain(grouped, monkeypatch):
    names = [f"r{n}" for n in range(26)]
    dags = [DagChoice(f"etl-{r}", "acme", "etl", "", (r,)) for r in names]
    monkeypatch.setattr(main.dag_catalogue, "known_dag", lambda customers, dag_id: True)
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda *a, **k: dags)
    monkeypatch.setattr(main.dag_chains, "launch", lambda dag_id, env, slug, card, **k: (
        ActionResult(True, "lancé", simulated=False, run_id="x"), DagWatch(5, "acme", "Acme", "acme", dag_id, "x", env, card, datetime.now(), "suivi en cours")))
    ids = [c.dag_id for c in dags]
    answer = grouped.post("/actions/chaine/acme", data={"dag_id": ids, "padoa_env": "snap", "sur_le_bouton": "1"})
    assert answer.text == ""


@pytest.fixture
def clone(grouped, monkeypatch, tmp_path):
    """Jarvis lit le clone de l'orchestrator, sur la branche « ma-branche » : il peut y créer un DAG."""
    source = {"local": True, "label": "ma-branche", "commit": "abc1234", "repo": str(tmp_path)}
    monkeypatch.setattr(main.dag_source, "status", lambda *a, **k: source)
    grouped.asked = []
    monkeypatch.setattr(main.claude, "launch_about", lambda brief, title, about, category: grouped.asked.append((brief, title, category)) or ActionResult(True, "ouverte", simulated=True))
    return grouped


def test_a_group_without_its_dag_offers_to_create_it(clone):
    html = clone.get(VIEW).text
    for name in ("base", "planning"):  # ses ressources ont leurs DAGs, ou aucune
        assert f'href="/deploiements/acme/carte/groupe/acme.{name}"' in group(html, name) and ">Créer le DAG</a>" in group(html, name)
    assert ">Lancer ses 2 DAGs</button>" in group(html, "base") and "<form" not in group(html, "planning")
    assert "Créer le DAG" not in group(html, "administratif")  # il a le sien
    card = clone.get("/deploiements/acme/carte/groupe/acme.planning").text
    assert 'hx-post="/deploiements/acme/creer-dag-groupe/acme.planning"' in card and "planning_item" in card and 'value="ma-branche"' in card and "ck-mappings" not in card
    assert "a déjà son DAG" in clone.get("/deploiements/acme/carte/groupe/acme.administratif").text
    assert clone.get("/deploiements/acme/carte/groupe/acme.inconnu").status_code == 404


def test_creating_the_dag_of_a_group_asks_claude_for_that_group_only(clone):
    answer = clone.post("/deploiements/acme/creer-dag-groupe/acme.planning", data={"branche": "ma-branche"}).text
    (brief, title, category), = clone.asked
    assert "Création du DAG…" in answer and category == dag_creation.CATEGORY and title.endswith("groupe planning")
    assert "groupe de ressources « planning »" in brief and "DagName.ETL_GROUP" in brief and "dans l'orchestrator : acme)" in brief and "celles des autres groupes" in brief
    assert "a déjà son DAG" in clone.post("/deploiements/acme/creer-dag-groupe/acme.administratif").text
    assert "ne définit pas ce groupe" in clone.post("/deploiements/acme/creer-dag-groupe/acme.inconnu").text and len(clone.asked) == 1


def rows(html: str) -> dict[str, tuple[str, list[str]]]:
    """Vue « Ressources » : {titre d'une ligne: (son texte, les DAGs que lance son bouton)}."""
    found = {}
    for li in re.findall(r'<li class="ck-row.*?</li>', html, re.S):
        found[re.search(r'<span class="ck-row-text"><a [^>]*>([^<]+)</a>', li)[1]] = (" ".join(re.sub(r"<[^>]+>", " ", li).split()), re.findall(r'name="dag_id" value="([^"]+)"', li))
    return found


def test_the_resources_view_has_no_group_dag_but_keeps_what_the_group_did_to_a_resource(grouped):
    view = VIEW.replace("injections=groupes", "injections=ressources")
    grouped.runs = {"etl-group-administratif": seen("running", "g", .1)}
    shown = rows(grouped.get(view).text)
    assert not [name for name in shown if name.startswith("groupe")]  # il est dans « En cours » et dans « Groupes »
    assert "groupe administratif" in shown["location"][0] and shown["location"][0].endswith("En cours") and not shown["location"][1]
    grouped.runs = {"etl-group-administratif": seen("failed", "g", 1)}
    mine, folded = map(rows, grouped.get(view).text.split('data-keep-open="a-faire-passes"'))
    assert list(mine) == ["location"] and "groupe administratif : en échec · snap" in mine["location"][0]
    assert list(folded) == ["center", "zone"]  # sans carte, et terminée dans Notion : à jour aussi, repliées
    grouped.runs = {"etl-group-administratif": seen("success", "g", 1)}
    shown = rows(grouped.get(view).text)
    assert list(shown) == ["location", "center", "zone"] and "vert · groupe administratif · snap" in shown["location"][0]
    assert not shown["location"][1]  # elle n'a pas de DAG à elle : sa ligne ne relance pas le groupe
    grouped.runs = {}
    text, launched = rows(grouped.get(view).text)["location"]
    assert "pas de DAG à elle, seulement celui du groupe administratif" in text and not launched


def test_a_resource_never_launches_its_group_in_its_place(grouped):
    """Lancer une ressource sans DAG à elle injectait tout son groupe : sa carte propose de créer son DAG, et le groupe ne part
    que d'un bouton qui le nomme, après avoir dit tout ce qu'il injecte."""
    card = grouped.get("/deploiements/acme/carte/ressource/location").text
    launch = card[card.index('class="ck-group-launch"'):]
    assert "n'a pas de DAG à elle" in card and "etl-group-administratif" not in card[:card.index('class="ck-group-launch"')]
    assert "<code>etl-group-administratif</code>" in launch and "Aucun DAG du catalogue" not in card  # nommé dans la liste de ses DAGs
    assert "Lancer tout le groupe</button>" in launch and re.search(r'hx-confirm="Lancer tout le groupe administratif \? Il injecte \d+ ressources : [^"]*location', launch)
    own = grouped.get("/deploiements/acme/carte/ressource/contract").text  # elle a son DAG : rien ne parle de groupe
    assert 'value="etl-contract"' in own and "ck-group-launch" not in own and "etl_group" not in own


def test_a_resource_of_a_failed_group_launches_its_own_dag(grouped, monkeypatch):
    group_dag, before = DagChoice("etl-group-base", "acme", "etl_group", "base", ("contract", "employee")), main.dag_catalogue.dags_for
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: before(customers, resources) + [group_dag])
    view = VIEW.replace("injections=groupes", "injections=ressources").replace("jalon=1", "jalon=toutes")
    grouped.runs = {"etl-group-base": seen("failed", "g", 5), "etl-employee": seen("success", "e", 1)}
    shown = rows(grouped.get(view).text)
    assert "groupe base : en échec" in shown["contract"][0] and shown["contract"][1] == ["etl-contract"] and "lance tout" not in shown["contract"][0]
    assert "vert sur snap" in shown["employee"][0] and shown["employee"][1] == ["etl-employee"]  # réussie depuis, par son propre DAG
