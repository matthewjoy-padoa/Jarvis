"""Interface « cockpit » : bascule par navigateur (cookie), barre du haut réduite, écran d'un client rangé par étape."""

import json
import re
from dataclasses import replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from jarvis import cockpit, dag_page, main
from jarvis.main import INTERFACE_COOKIE, app
from jarvis.models import Action, Deployment
from jarvis.sources.claude_runner import WAITING, AgentRun
from jarvis.sources.dag_watch import DagWatch
from jarvis.sources.dags import DagChoice

FICHE = "/deploiements/client-demo"
TODAY = date(2026, 11, 12)
COCKPIT_BY_DEFAULT = main.DEFAULT_INTERFACE  # le vrai défaut, lu avant que conftest.py ne le remplace dans chaque test


def in_cockpit() -> TestClient:
    c = TestClient(app)
    r = c.post("/interface", data={"interface": "cockpit", "vers": FICHE}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == FICHE and r.cookies.get(INTERFACE_COOKIE) == "cockpit"
    return c


def columns(html: str) -> list[str]:
    """Les blocs de droite de l'écran d'un client."""
    return re.findall(r'<h2 id="ck-([a-z]+)">', html)


def column(html: str, key: str) -> str:
    """Un bloc de l'écran d'un client : « a_faire » (« À toi de jouer »), « en_cours » (ce qui tourne, derniers runs), ou un bloc de droite."""
    start, end = {"a_faire": ("ck-next-actions", '<aside class="ck-side"'), "en_cours": ("ck-running", "</aside>")}.get(key, (f"ck-{key}", "</section>"))
    return html.split(f'id="{start}"', 1)[1].split(end, 1)[0]


def project(**milestones) -> Deployment:
    return Deployment(slug="x", client="X", software="Logiciel", milestones=milestones)


def at(days: int, hour: int = 0) -> datetime:
    """Un moment, `days` jours avant TODAY."""
    return datetime.combine(TODAY - timedelta(days=days), datetime.min.time()).replace(hour=hour)


def watch(i: int, days: int, status: str = "vert", slug: str = "x", **more) -> DagWatch:
    return DagWatch(id=i, slug=slug, client="X", customer="x", dag_id=f"dag_{i}", run_id="r", padoa_env="snap", card="", started_at=at(days, 10), status=status, **more)


def stage_key(d: Deployment) -> str:
    return cockpit.STAGES[cockpit.stage_index(d, TODAY)].key


@pytest.mark.parametrize("milestones, stage", [
    ({}, "cadrage"),
    ({"kickoff": TODAY - timedelta(days=5), "reception_donnees": TODAY + timedelta(days=3)}, "cadrage"),
    ({"reception_donnees": TODAY, "recette_1": TODAY + timedelta(days=20)}, "cadrage"),  # les données reçues n'ouvrent rien : voir le test suivant
    ({"reception_donnees": TODAY - timedelta(days=40), "recette_1": TODAY - timedelta(days=1), "freeze": TODAY + timedelta(days=9)}, "recette"),
    ({"recette_1": TODAY - timedelta(days=30), "freeze": TODAY, "deploiement": TODAY + timedelta(days=10)}, "mise-en-production"),
    ({"freeze": TODAY - timedelta(days=10), "deploiement": TODAY}, "mise-en-production"),  # le jour du déploiement en fait encore partie
    ({"freeze": TODAY - timedelta(days=10), "deploiement": TODAY - timedelta(days=1)}, "apres"),
])
def test_stage_follows_the_milestones(milestones, stage):
    assert stage_key(project(**milestones)) == stage


def test_construction_starts_as_soon_as_the_client_is_set_up_without_waiting_for_any_date():
    d = project()
    assert not cockpit.set_up(d) and stage_key(d) == "cadrage"
    d = Deployment(slug="x", client="X", software="Logiciel", configured=True, notion_url="https://notion.test/x", orchestrator=["x"],
                   synced_at="01/11/2026 09:00")
    assert cockpit.set_up(d) and stage_key(d) == "construction"  # ni date de réception des données, ni freeze
    steps = cockpit.setup_steps(d)
    assert [s["label"] for s in steps if not s["done"]] == ["Liens du client (Drive, stacks)"] and not steps[-1]["required"]
    assert not any("réception" in s["label"] for s in steps)
    d.milestones = {"recette_1": TODAY - timedelta(days=1)}  # les étapes suivantes gardent leur jalon
    assert stage_key(d) == "recette"
    assert stage_key(replace(d, orchestrator=[], milestones={})) == "cadrage"  # il manque le client de l'orchestrator
    early = replace(d, milestones={"reception_donnees": TODAY + timedelta(days=3)})  # en construction avant d'avoir reçu les données
    assert stage_key(early) == "construction" and not any(label == "En cours" for label, _ in cockpit.stage_report(early, cockpit.CONSTRUCTION, TODAY).figures)


def test_missing_mappings_come_from_the_last_finished_run_of_each_dag(demo_today, monkeypatch):
    reports = {4: "### Mappings manquants (3 valeurs)\n**visit_type** · 2 valeurs · volumétrie 1 204\n\n`mappings.py` :\n**exam_kind** · 1 valeurs · volumétrie 12\n",
               3: "**visit_type** · 9 valeurs · volumétrie 5 000\n", 1: ""}
    runs = [replace(watch(5, 0, "suivi en cours", slug="client-demo"), dag_id="dag_b"),  # en cours : pas encore de rapport
            replace(watch(4, 1, slug="client-demo"), dag_id="dag_a"),
            replace(watch(3, 2, slug="client-demo"), dag_id="dag_a"),  # run plus ancien du même DAG : remplacé par le dernier
            watch(1, 3, slug="client-demo")]  # terminé sans rapport
    found = cockpit.missing_mappings(runs, lambda w: reports.get(w.id, ""))
    assert [(m.name, m.values, m.volume, m.watch.id) for m in found] == [("visit_type", 2, "1 204", 4), ("exam_kind", 1, "12", 4)]

    # La colonne « Mappings » est retirée des écrans pour l'instant (demande du 2026-12-17) : le calcul reste, pas l'affichage.
    assert all("mappings" not in s.columns for s in cockpit.STAGES)
    assert all("mappings" not in columns(in_cockpit().get(f"{FICHE}?etape={s.key}").text) for s in cockpit.STAGES)


def test_second_batch_still_to_deploy_keeps_the_project_in_production_stage():
    lots = {"freeze": TODAY - timedelta(days=20), "deploiement": TODAY - timedelta(days=4), "deploiement_lot2": TODAY + timedelta(days=15)}
    assert stage_key(project(**lots)) == "mise-en-production"
    lots["deploiement_lot2"] = TODAY - timedelta(days=1)
    assert stage_key(project(**lots)) == "apres"


def test_archived_client_is_after_its_deployment():
    d = project(recette_1=TODAY + timedelta(days=5))
    d.archived = True
    assert stage_key(d) == "apres"


def test_the_classic_interface_has_a_visible_button_to_the_cockpit_in_its_bar_and_on_the_client_page():
    c = TestClient(app)
    page = c.get(f"{FICHE}/synthese").text
    bar = page[page.index('<header class="topbar">'):page.index("</header>")]
    assert 'class="tool-launch to-cockpit"' in bar and 'name="interface" value="cockpit"' in bar and "<span>Vue cockpit</span>" in bar  # dans la barre, sur toutes les pages
    assert 'class="to-cockpit-fiche"' in page and f'name="vers" value="{FICHE}"' in page and "Vue cockpit de Client Démo" in page  # et sur la fiche
    assert 'class="tool-launch to-cockpit"' in c.get("/clients").text
    home = c.get("/").text  # la page qui s'ouvre au lancement de l'app : l'entrée du cockpit en tête
    assert home.index('class="to-cockpit-home"') < home.index('class="page-head"') and "Ouvrir le cockpit" in home and 'action="/interface"' in home
    # Dans le cockpit, le menu mène déjà à l'écran du client : l'accueil ne porte ni ce bouton ni la bascule d'interface
    inside = in_cockpit()
    inside.get(FICHE)  # Client Démo devient le client en cours
    top = inside.get("/accueil").text.split("<main>", 1)[1].split("</main>")[0]
    assert "to-cockpit" not in top and 'action="/interface"' not in top
    went = c.post("/interface", data={"interface": "cockpit", "vers": FICHE}, follow_redirects=False)
    assert went.status_code == 303 and went.headers["location"] == FICHE and INTERFACE_COOKIE in went.headers["set-cookie"]
    assert "to-cockpit" not in in_cockpit().get(FICHE).text  # une fois dans le cockpit, le bouton n'a plus lieu d'être


def test_jarvis_opens_on_the_cockpit_of_the_current_client(monkeypatch):
    monkeypatch.setattr(main, "DEFAULT_INTERFACE", COCKPIT_BY_DEFAULT)
    c = TestClient(app)  # un navigateur qui n'a rien choisi
    c.get("/client/client-exemple")
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/deploiements/client-exemple"
    assert 'data-interface="cockpit"' in c.get("/").text
    assert "<title>Accueil" in c.get("/accueil").text  # l'accueil garde son adresse
    c.post("/interface", data={"interface": "classique", "vers": "/"})  # qui préfère l'ancienne version la garde
    assert "<title>Accueil" in c.get("/").text and 'data-interface="cockpit"' not in c.get("/").text


def test_without_a_client_jarvis_opens_on_the_home_page(monkeypatch):
    monkeypatch.setattr(main.fiches, "list_deployments", lambda: [])
    page = in_cockpit().get("/").text
    assert "<title>Accueil" in page and 'class="ck-home"' not in page


def test_the_client_button_leads_back_to_the_cockpit_and_its_arrow_lists_the_other_clients():
    c = in_cockpit()
    c.get(FICHE)
    for path in ("/accueil", "/clients", "/agents", "/reglages", f"{FICHE}/recette", f"{FICHE}/dags"):
        bar = c.get(path).text.split('<header class="ck-rail"', 1)[1].split("</header>", 1)[0]
        assert f'<a class="ck-home" href="{FICHE}" title="Ouvrir le cockpit de Client Démo' in bar, path
        name, menu = bar.split('<details class="client-switch"', 1)
        assert 'class="client-name">Client Démo<' in name and 'aria-label="Changer de client"' in menu, path
        assert 'href="/client/client-exemple?vers=/deploiements/client-exemple"' in menu and ">Cockpit</a>" in menu, path
        assert "Ouvrir la fiche de Client Démo" not in menu, path  # le nom y mène déjà
    assert f'<a class="ck-home" href="{FICHE}" aria-current="page"' in c.get(f"{FICHE}?etape=recette").text


def test_the_old_interface_button_always_leads_to_the_client_screen():
    c = TestClient(app)
    c.get(f"{FICHE}/synthese")
    for path in ("/agents", "/reglages", "/accueil"):
        form = c.get(path).text.split('class="tool-launch to-cockpit">', 1)[1].split("</form>", 1)[0]
        assert f'name="vers" value="{FICHE}"' in form, path


def test_old_interface_keeps_the_cockpit_one_click_away():
    c = TestClient(app)
    r = c.get(FICHE, follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == f"{FICHE}/synthese"
    page = c.get(f"{FICHE}/synthese").text
    assert 'data-interface="cockpit"' not in page and "cockpit.css" not in page
    assert 'name="interface" value="cockpit"' in page and "Ouvrir le cockpit" in page  # bascule du pied de page
    assert 'class="console-fab"' in page and 'class="dock"' in page


def test_cockpit_bar_replaces_navigation_dock_and_floating_buttons(demo_today):
    page = in_cockpit().get(FICHE).text
    assert 'data-interface="cockpit"' in page and "/static/cockpit.css" in page
    assert '<nav class="nav"' not in page and "console-fab" not in page and 'class="dock"' not in page
    bar = page.split('<header class="ck-rail"', 1)[1].split("</header>", 1)[0]
    for hook in ("data-client-switch", "data-palette-open", "data-notes-open", "data-console-open", 'id="notif-panel"', 'id="theme-toggle"'):
        assert hook in bar, hook
    assert bar.count('name="interface" value="classique"') == 1 and "Revenir à l'ancienne version" in bar
    assert 'name="interface"' not in page.split("</header>", 1)[1]  # plus de bascule en pied de page : elle est dans le menu
    for tab, _ in main.DEPLOYMENT_TABS:
        assert f'href="{FICHE}/{tab}"' in bar, tab  # tous les onglets de la fiche
    for url in (f"{FICHE}/dags", "/agents", "/deadlines", "/clients", "/bau", "/reglages", "/claude", "/sources", "/accueil", "/agents/archives", "/outils/flow-digger"):
        assert f'"{url}"' in bar, url  # aucune page ne se perd avec l'ancienne barre


def test_the_menu_counts_what_waits_and_marks_the_page(demo_today):
    c = in_cockpit()
    bar = c.get(f"{FICHE}/recette").text.split('<header class="ck-rail"', 1)[1].split("</header>", 1)[0]
    assert re.findall(r'<a href="([^"]+)" aria-current="page">', bar) == [f"{FICHE}/recette"]
    d = main.fiches.get_deployment("client-demo")
    assert f'id="rail-recette" title="{len(d.open_retours)} retours ouverts">{len(d.open_retours)}</span>' in bar
    assert "J-25" in bar and f"<b>{d.progress} %</b>" in bar and bar.count('aria-current="step"') == 1
    counts = c.get("/menu/compteurs?client=client-demo").text  # relus seuls : chacun remplace le sien
    assert re.findall('id="(tab-[^"]+)" hx-swap-oob', counts) == re.findall('id="(tab-[^"]+)"', c.get(FICHE).text)  # barre du bas, sur téléphone
    assert counts.count('id="rail-') == len(main.rail.CLIENT_PAGES) + len(main.rail.TEAM_PAGES) and f">{len(d.open_retours)}</span>" in counts
    assert 'id="rail-recette"' not in c.get("/menu/compteurs").text  # page sans client : les compteurs de l'équipe seulement


def test_the_menu_turns_amber_when_an_agent_waits():
    calm = main.rail.badges(None, waiting=0, dags_running=0, agents_running=2, agents_waiting=0)["agents"]
    asked = main.rail.badges(None, waiting=0, dags_running=0, agents_running=2, agents_waiting=1)["agents"]
    assert (calm.text, calm.live, calm.waiting) == ("2", True, False) and (asked.text, asked.live, asked.waiting) == ("1", False, True)


def test_client_screen_shows_the_columns_of_its_stage(demo_today):
    c = in_cockpit()
    page = c.get(FICHE).text  # Client Démo : recette 1 passée, freeze à venir
    assert "Étape 3 sur 5" in page and columns(page) == ["injections"] and "À toi de jouer" in page
    assert "J-25" in page and 'class="is-next" aria-current="step"' in page and "Recette 2" in page and "dans 5 j" in page
    assert f'data-ticket href="{FICHE}/ticket/retour/' in page  # une ligne ouvre la fenêtre du ticket
    assert f'href="{FICHE}/recette"' in page and f'href="{FICHE}/injections"' in page  # les vues en grand
    other = c.get("/deploiements/client-exemple").text  # Client Exemple : recette 1 à venir, et pas encore configuré dans Jarvis
    assert "Étape 1 sur 5" in other and columns(other) == [] and "is-alone" in other
    setup = other.split("Mise en place <span>", 1)[1].split("</ul>", 1)[0]  # seule, sur toute la largeur
    assert "Dates de réception" not in setup and "Facultatif" in setup and "Règles de reprise" not in other and setup.count("btn-primary") == 1


@pytest.mark.parametrize("stage", cockpit.STAGES, ids=lambda s: s.key)
def test_every_stage_screen_renders(demo_today, stage):
    r = in_cockpit().get(f"{FICHE}?etape={stage.key}")
    assert r.status_code == 200 and columns(r.text) == [c for c in stage.columns if c in ("injections", "bilan")]  # le reste est dans « À toi de jouer »
    listed = {"construction": "Préparer la recette 2", "recette": "Traiter", "mise-en-production": "Ce qui bloque la prod <span>", "apres": "Remontées de la prod <span>", "cadrage": "Mise en place <span>"}
    assert listed[stage.key] in r.text
    assert f"Étape {cockpit.STAGES.index(stage) + 1} sur 5" in r.text
    assert ("Aperçu : le projet est à l'étape 3" in r.text) == (stage.key != "recette")


def test_other_pages_keep_working_under_the_cockpit_bar():
    c = in_cockpit()
    for path in ("/accueil", "/clients", "/agents", "/deadlines", "/reglages", f"{FICHE}/recette"):
        r = c.get(path)
        assert r.status_code == 200 and '<header class="ck-rail"' in r.text, path


def test_trying_the_cockpit_from_a_fiche_tab_opens_the_client_screen():
    c = TestClient(app)
    r = c.post("/interface", data={"interface": "cockpit", "vers": f"{FICHE}/recette?vue=kanban"}, follow_redirects=False)
    assert r.headers["location"] == FICHE
    assert c.post("/interface", data={"interface": "cockpit", "vers": "/agents"}, follow_redirects=False).headers["location"] == "/agents"


def test_changing_client_stays_in_the_cockpit():
    c = in_cockpit()
    for vers in (FICHE, f"{FICHE}?etape=apres"):
        r = c.get("/client/client-exemple", params={"vers": vers}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/deploiements/client-exemple"
    r = c.get("/client/client-exemple", params={"vers": f"{FICHE}/recette"}, follow_redirects=False)
    assert r.headers["location"] == "/deploiements/client-exemple/recette"  # une vue en grand garde son onglet


def test_switch_back_to_the_old_interface():
    c = in_cockpit()
    r = c.post("/interface", data={"interface": "classique", "vers": f"{FICHE}/recette"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"{FICHE}/recette"
    assert c.cookies.get(INTERFACE_COOKIE) == "classique"
    assert c.get(FICHE, follow_redirects=False).status_code == 307
    assert c.post("/interface", data={"interface": "cockpit", "vers": "https://ailleurs.example"}, follow_redirects=False).headers["location"] == "/"


# --- Cartes de détail et résumé par étape ---------------------------------------------------------------------------------

LAUNCHED = re.compile(r'name="card" value="([a-z_]+)"')  # les lignes d'« Injections » qui se lancent
RESOURCES = re.compile(r'<a data-ticket href="[^"]+/carte/ressource/([a-z_]+)">')
CARD_LINKS = re.compile(r'data-ticket (?:class="[^"]*" )?href="(/deploiements/[a-z-]+/(?:carte|ticket)/[^"]+)"')


def card(c: TestClient, kind: str, ref, slug: str = "client-demo", htmx: bool = True):
    return c.get(f"/deploiements/{slug}/carte/{kind}/{ref}", headers={"HX-Request": "true"} if htmx else {})


def assert_cards_open(c: TestClient, html: str) -> set[str]:
    """Chaque lien de carte ou de ticket annoncé par une page ou une carte mène à une fenêtre qui existe."""
    links = set(CARD_LINKS.findall(html))
    for url in sorted(links):
        r = c.get(url, headers={"HX-Request": "true"})
        assert r.status_code == 200 and re.search('<article class="(ticket|tk)', r.text) and "<html" not in r.text, url
    return links


def test_everything_on_the_client_screen_opens_a_card(demo_today):
    c = in_cockpit()
    links = assert_cards_open(c, c.get(FICHE).text)
    assert {f"{FICHE}/carte/etape/recette", f"{FICHE}/carte/jalon/recette_2", f"{FICHE}/carte/jalon/deploiement", f"{FICHE}/carte/ressource/firm"} <= links
    for stage in cockpit.STAGES:  # les écrans des autres étapes aussi (règles au cadrage, remontées après le déploiement)
        assert_cards_open(c, c.get(f"{FICHE}?etape={stage.key}").text)
    assert not [row for row in re.findall(r'<li class="ck-row[^"]*"[^>]*>.*?</li>', c.get(FICHE).text, re.S) if "<a " not in row]  # aucune ligne sans lien


def test_a_card_opens_as_a_page_too_and_unknown_cards_are_404(demo_today):
    c = in_cockpit()
    full = card(c, "jalon", "freeze", htmx=False)
    assert full.status_code == 200 and "<html" in full.text and "Freeze" in full.text and "À finir avant ce jalon" in full.text
    for kind, ref in (("jalon", "inconnu"), ("etape", "inconnue"), ("ressource", "inconnue"), ("regle", "99"), ("regle", "x"),
                      ("regle", "²"), ("agent", "999999"), ("suivi", "999999"), ("autre", "1")):
        assert card(c, kind, ref).status_code == 404, (kind, ref)


def test_stage_card_shows_summary_history_and_the_other_stages(demo_today):
    page = card(in_cockpit(), "etape", "recette").text
    assert "Étape 3 sur 5" in page and "En cours" in page and "depuis 23 j, encore 15 j" in page
    assert "Recette 1" in page and "À venir : Recette 2 le 17/11" in page  # jalon passé dans l'historique, jalon à venir annoncé
    assert page.count('data-ticket href="/deploiements/client-demo/carte/etape/') == 5  # passer d'une étape à l'autre


def test_stage_report_counts_what_happened_between_its_two_dates():
    d = project(kickoff=TODAY - timedelta(days=70), reception_donnees=TODAY - timedelta(days=60), recette_1=TODAY - timedelta(days=20),
                freeze=TODAY + timedelta(days=10), deploiement=TODAY + timedelta(days=20))
    run = lambda i, days, pr="": SimpleNamespace(id=i, started_at=at(days, 10), name=f"retour {i}", status="terminé", group="done", pr_url=pr)
    change = lambda days, kind, status=True: SimpleNamespace(
        when=at(days, 9), type=kind, is_status=status, label="Retour R-01", field_label="statut", before="À faire", after="Terminé", verb="nouveau",
        link="/deploiements/x/ticket/retour/R-01", group_of=lambda value: "done")
    point = lambda days, injected, treated, opened: SimpleNamespace(day=TODAY - timedelta(days=days), injected=injected, treated=treated, open=opened)
    report = cockpit.stage_report(
        d, 1, TODAY,
        changes=[change(30, "modifie"), change(31, "nouveau"), change(32, "modifie", status=False), change(5, "modifie")],
        watches=[watch(1, 50), watch(2, 40, "en échec ou incomplet"), watch(3, 3)],
        runs=[run(7, 45, "https://github.com/o/r/pull/1"), run(8, 2)],
        points=[point(59, 0, 0, 4), point(21, 6, 3, 2), point(1, 9, 9, 0)])
    assert (report.state, report.start, report.end) == ("past", TODAY - timedelta(days=60), TODAY - timedelta(days=20))
    assert dict(report.figures) == {
        "Durée": f"40 j, du {report.start:%d/%m} au {report.end - timedelta(days=1):%d/%m/%Y}", "DAG lancés": "2, dont 1 en échec",
        "Agents lancés": "1, dont 1 PR", "Changements de statut": "1", "Retours et cartes créés": "1",
        "Injections terminées": "+6 (de 0 à 6)", "Retours traités": "+3 (de 0 à 3)", "Retours ouverts": "4 au début, 2 à la fin"}
    assert [e.kind for e in report.events] == ["notion", "notion", "dag", "agent", "dag", "jalon"]  # le plus récent d'abord
    assert report.events[0].detail == "statut : À faire → Terminé" and report.events[1].detail == "nouveau" and report.events[-1].title == "Réception des données"
    future = cockpit.stage_report(d, 3, TODAY, watches=[watch(4, 1)])
    assert future.state == "future" and not future.events and future.ahead == [("Freeze", TODAY + timedelta(days=10)), ("Déploiement", TODAY + timedelta(days=20))]
    assert dict(future.figures) == {"Commence": f"le {TODAY + timedelta(days=10):%d/%m/%Y}, dans 10 j"}


def test_agents_and_dag_watches_have_their_row_their_card_and_their_place_in_the_history(demo_today, monkeypatch):
    run = lambda i, status, **more: AgentRun(id=i, slug="client-demo", client="Client Démo", subject=f"retour R-0{i}", branch="", prompt="",
                                             started_at=datetime(2026, 11, 11, 14, i), status=status, **more)
    monkeypatch.setattr(main.claude, "runs", [run(1, WAITING, summary="Trouvé.\n\nQuestions :\n1. Je garde les examens sans date ?"),
                                              run(2, "terminé", pr_url="https://github.com/exemple/depot/pull/1"), run(3, WAITING), run(4, "en cours", reply_to=3)])
    monkeypatch.setattr(main.dag_watch, "watches", [watch(7, 0, "suivi en cours", slug="client-demo", clears=2)])
    c = in_cockpit()
    page = c.get(FICHE).text
    running, waiting = column(page, "en_cours"), column(page, "a_faire")
    # l'agent qui attend une réponse est dans « On t'attend », pas à droite : les DAGs, puis les agents qui travaillent (#3 : sa suite #4 traite déjà sa réponse)
    assert re.findall(r'/carte/(agent|suivi)/(\d+)"', running) == [("suivi", "7"), ("agent", "4")]
    assert waiting.count("<small>Agent</small>") == 1 and "Je garde les examens sans date ?" in waiting and "Te pose une question" in waiting and 'aria-label="Répondre à l\'agent #1">Répondre</a>' in waiting
    assert "https://github.com/exemple/depot/pull/1" in waiting and "Agent #2 · à relire sur GitHub" in waiting and "2 relances" in running
    # La liste se relit seule toutes les 5 secondes : un DAG lancé depuis une carte y apparaît sans recharger. Un enchaînement
    # y tient en une ligne (son étape en cours, la suite), et le suivi de cette étape n'est pas répété dessous.
    assert f'hx-get="{FICHE}/en-cours" hx-trigger="every 5s [!document.querySelector(\'#ck-running .base-first, #ck-running form.htmx-request\')], htmx:afterSwap from:#ck-relaunch-out,' in running  # et dès qu'un lancement est parti
    assert "1 DAG, 1 agent<" in running
    from jarvis.sources.dag_chain import DagChain, Step
    chain = DagChain(id=2, slug="client-demo", client="Client Démo", padoa_env="integration", started_at=datetime(2026, 11, 12, 9, 0),
                     steps=[Step("dag_a", "vert", 6), Step("dag_8", "en cours", 8), Step("dag_c"), Step("dag_d")])
    monkeypatch.setattr(main.dag_chains, "chains", [chain, replace(chain, id=1, status="arrêtée à l'étape 1"), replace(chain, id=3, slug="autre")])
    monkeypatch.setattr(main.dag_watch, "watches", [watch(8, 0, "suivi en cours", slug="client-demo"), watch(7, 0, "suivi en cours", slug="client-demo", clears=2)])
    done = [replace(watch(5, 1, "vert", slug="client-demo"), ended_at=at(1, 11)), replace(watch(4, 2, "en échec ou incomplet", slug="client-demo"), ended_at=at(2, 11)),
            replace(watch(3, 3, "vert", slug="autre"), ended_at=at(3, 11))]
    monkeypatch.setattr(main.dag_watch, "watches", [*main.dag_watch.watches, *done])
    whole = c.get(f"{FICHE}/en-cours").text
    live, _, history = whole.partition('class="ck-history"')
    assert "dag_8, puis 2 autres" in live and "Enchaînement #2 · integration" in live and "ensuite : dag_c, dag_d" in live and "Enchaînement #1" not in live and "Enchaînement #3" not in live
    # L'enchaînement se déplie sur toutes ses étapes (suivis #6 puis #8) ; #8 n'a pas de ligne à lui
    assert re.findall(r'/carte/(agent|suivi)/(\d+)"', live) == [("suivi", "6"), ("suivi", "8"), ("suivi", "7"), ("agent", "4")]
    assert '<details class="ck-line-text" data-keep-open="chaine-2">' in live and re.findall(r"<small>(\d\. [^<·]+)", live)[:4] == ["1. réussi", "2. en cours", "3. en attente", "4. en attente"]
    # Dessous, l'historique : les derniers DAGs et enchaînements finis de ce client, le plus récent d'abord (relus avec la liste)
    assert "Derniers runs" in history and "Enchaînement #3" not in history and "dag_3" not in history
    assert re.findall(r">(dag_\d|Enchaînement #\d)<", history) == ["Enchaînement #1", "dag_5", "dag_4"]
    assert "Réussi · snap" in history and "En échec · snap" in history and "Arrêté à l" in history and "1 sur 4 réussi" in history and "vert" not in history.lower()
    assert live.count('class="ck-line" data-ticket-card') == 2 and "1 enchaînement, 1 DAG, 1 agent<" in live  # dag_8 n'a que la ligne de son enchaînement
    # Un enchaînement arrêté sur un DAG vert dont une tâche a échoué : « On t'attend » propose de le continuer, la carte du suivi aussi.
    incomplete = "⚠️ dag_9 vert mais incomplet : 1 tâche(s) en échec ou bloquée(s) · voir le rapport"
    stopped = DagChain(id=4, slug="client-demo", client="Client Démo", padoa_env="integration", started_at=datetime.now() - timedelta(minutes=20),
                       status="arrêtée à l'étape 1", ended_at=datetime.now() - timedelta(minutes=5),
                       steps=[Step("dag_9", "en échec ou incomplet", 9, incomplete), Step("dag_e", "non lancé"), Step("dag_f", "non lancé")])
    monkeypatch.setattr(main.dag_chains, "chains", [stopped, replace(stopped, id=5, ended_at=datetime.now() - timedelta(days=2))])
    monkeypatch.setattr(main.dag_watch, "watches", [replace(watch(9, 0, "en échec ou incomplet", slug="client-demo"), summary=incomplete)])
    paused, older = c.get(f"{FICHE}/a-faire/actions").text, c.get(f"{FICHE}/en-cours").text
    assert "<small>Enchaînement</small><strong>#4</strong>" in paused and "dag_9 sur integration" in paused and "reste : dag_e, dag_f" in paused and 'hx-post="/agents/chaines/4/continuer"' in paused
    assert ">Continuer<" in paused and "<strong>#5</strong>" not in paused and "Enchaînement #5" in older and "Enchaînement #4" not in older  # l'ancien : dans l'historique
    stop_card = card(c, "suivi", 9).text
    assert "Enchaînement #4" in stop_card and "Continuer l'enchaînement" in stop_card.replace("&#39;", "'") and "<code>dag_e</code>" in stop_card
    resumed = []
    monkeypatch.setattr(main.dag_chains, "resume", lambda chain_id, without_base=False: resumed.append(chain_id) or (True, "Enchaînement #4 repris sur integration : dag_e → dag_f."))
    assert "repris sur integration : dag_e → dag_f" in c.post("/agents/chaines/4/continuer").text and resumed == [4]
    assert c.post("/agents/chaines/99/continuer").status_code == 404
    assert 'hx-post="/agents/chaines/4/abandonner"' in paused and ">Ne pas continuer<" in paused
    assert "non continué : dag_e, dag_f ne sont pas lancés" in c.post("/agents/chaines/4/abandonner").text  # le vrai abandon
    left, history = c.get(f"{FICHE}/a-faire/actions").text, c.get(f"{FICHE}/en-cours").text
    assert "<strong>#4</strong>" not in left and "Arrêté à l'étape 1, suite non lancée" in history.replace("&#39;", "'")
    assert c.post("/agents/chaines/99/abandonner").status_code == 404
    monkeypatch.setattr(main.dag_chains, "chains", [])
    monkeypatch.setattr(main.dag_watch, "watches", [watch(7, 0, "suivi en cours", slug="client-demo", clears=2)])
    waiting, answered, watched = card(c, "agent", 1).text, card(c, "agent", 3).text, card(c, "suivi", 7).text
    # sa question a sa réponse dans la carte même ; un agent déjà répondu n'en propose plus
    assert 'hx-post="/agents/1/repondre?carte=1"' in waiting and 'name="reponse_1"' in waiting and "Je garde les examens sans date" in waiting
    assert 'href="/agents/3">Ouvrir' in answered and "/repondre" not in answered
    assert "dag_7" in watched and 'href="/agents/suivis/7"' in watched and "Déroulé" in watched
    history = card(c, "etape", "recette").text
    assert "Agent #1 · retour R-01" in history and "DAG dag_7" in history and "DAG lancés" in history and "Agents lancés" in history
    assert {f"{FICHE}/carte/agent/1", f"{FICHE}/carte/suivi/7", f"{FICHE}/carte/jalon/recette_1"} <= assert_cards_open(c, history)  # l'historique ouvre ses cartes
    assert card(c, "agent", 1, slug="client-exemple").status_code == 404  # l'agent d'un autre client


def test_stage_report_says_when_the_notion_journal_starts_after_the_stage():
    d = project(kickoff=TODAY - timedelta(days=200), reception_donnees=TODAY - timedelta(days=150), recette_1=TODAY - timedelta(days=20))
    assert cockpit.stage_report(d, 1, TODAY, journal_days=60).notion_since == TODAY - timedelta(days=60)
    assert cockpit.stage_report(d, 2, TODAY, journal_days=60).notion_since is None  # étape commencée il y a 20 jours : tout y est
    assert cockpit.stage_report(d, 1, TODAY).notion_since is None


def test_cadrage_without_kickoff_covers_everything_before_the_next_stage():
    d = project(reception_donnees=TODAY - timedelta(days=30), recette_1=TODAY + timedelta(days=5))
    report = cockpit.stage_report(d, 0, TODAY, watches=[watch(1, 45)])
    assert (report.start, report.end) == (None, TODAY - timedelta(days=30)) and [e.kind for e in report.events] == ["dag"]
    assert "Durée" not in dict(report.figures) and dict(report.figures)["DAG lancés"] == "1"


def test_milestones_out_of_order_show_no_duration():
    d = project(kickoff=TODAY - timedelta(days=60), reception_donnees=TODAY - timedelta(days=50), recette_1=TODAY - timedelta(days=20), freeze=TODAY - timedelta(days=30))
    assert "Durée" not in dict(cockpit.stage_report(d, 2, TODAY).figures)


def test_stage_without_its_opening_date_has_nothing_attached():
    d = project(kickoff=TODAY - timedelta(days=30), freeze=TODAY + timedelta(days=10))
    report = cockpit.stage_report(d, 2, TODAY, watches=[watch(1, 0)])
    assert report.start is None and not report.events and not report.figures


def test_history_is_capped_and_says_how_many_are_hidden():
    d = project(kickoff=TODAY - timedelta(days=100), reception_donnees=TODAY + timedelta(days=5))
    report = cockpit.stage_report(d, 0, TODAY, watches=[watch(i, i % 90 + 1) for i in range(cockpit.HISTORY_SHOWN + 12)])
    assert len(report.events) == cockpit.HISTORY_SHOWN and report.hidden == 13  # 12 runs et le kick-off, plus anciens


# --- Retours inté ↔ delivery sous leur ticket, filtre « Moi », volet « Ma todo » -----------------------------------------------

def test_injection_lines_open_a_card_that_launches_the_dag(demo_today, monkeypatch):
    c = in_cockpit()
    injections = column(c.get(FICHE).text, "injections")
    assert LAUNCHED.findall(injections) == ["employer_user", "visit_histo", "vaccine_injection", "firm"]  # amt_task : aucun DAG ; firm, terminée, se relance
    assert "/carte/ressource/amt_task" in injections and "Pas encore de DAG" in injections  # sa ligne reste, et ouvre sa carte
    firm = card(c, "ressource", "firm").text
    assert 'hx-post="/actions/dag/demo_client_firm"' in firm and "data-dag-form" in firm and 'name="dag_id" value="demo_client_firm"' in firm
    assert "donné par la fiche" in firm and "Aucun DAG du catalogue" not in firm
    # stacks de test seulement ; à l'étape « recette », la stack proposée est « recette » (snap-recette côté Padoa)
    assert re.findall(r'<option value="([a-z-]+)"( selected)?>', firm) == [("integration", ""), ("snap", ""), ("recette", " selected")]
    assert [cockpit.airflow_env(s) for s in cockpit.STAGES] == ["", "snap", "recette", "", ""]
    assert "Aucun DAG ne la traite" in card(c, "ressource", "amt_task").text and "data-dag-form" not in card(c, "ressource", "amt_task").text
    monkeypatch.setattr(cockpit, "stage_index", lambda d, today=None: 1)  # construction : sa stack, « snap », est proposée d'abord
    assert '<option value="snap" selected>' in card(c, "ressource", "firm").text and "celle de l'étape en cours" in card(c, "ressource", "firm").text
    dag = lambda kind: SimpleNamespace(dag_id=f"demo_{kind}_firm", label=f"{kind} firm", short=kind, type=kind, customer="demo", groupe="")
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None: [dag("etl"), dag("tl")])
    listed = card(c, "ressource", "firm").text  # DAGs du catalogue : on choisit, et le lancement passe par la carte d'injection
    assert 'hx-post="/actions/injection/client-demo"' in listed and 'name="card" value="firm"' in listed
    assert re.findall(r'<option value="(demo_[a-z]+_firm)"', listed) == ["demo_etl_firm", "demo_tl_firm"]


def test_timeline_stops_where_the_project_is_on_the_way_to_the_next_milestone(demo_today):
    from jarvis import report
    d = project(kickoff=date(2026, 9, 1), recette_1=date(2026, 10, 20), recette_2=date(2026, 11, 17), freeze=date(2026, 11, 27))
    reached = lambda today: {m.key: m.reached for m in report.milestones(d, today)}
    assert reached(date(2026, 11, 12)) == {"kickoff": 100, "recette_1": 100, "recette_2": 82, "freeze": 0}  # 23 jours sur 28
    assert reached(date(2026, 10, 21))["recette_2"] == 4 and reached(date(2026, 11, 17))["recette_2"] == 100  # le lendemain, le jour même
    assert reached(date(2026, 8, 1)) == {"kickoff": 0, "recette_1": 0, "recette_2": 0, "freeze": 0}  # avant le premier jalon : rien à mesurer
    page = in_cockpit().get(FICHE).text  # la démo, le 12/11 : en chemin vers la recette 2 du 17/11
    assert page.count('class="is-next" aria-current="step"') == 1 and "ck-timeline" not in page  # une seule route, celle du menu


J1, J4, J12 = "Jalon 1 : Adhérents", "Jalon 4 : Dossiers", "Jalon 12 : Prépa recette"


def injection(title: str, n: int, resource: str, status: str, milestone: str, **more) -> Action:
    return Action(title=title, injection=True, status=status, resources=[resource] if resource else [], milestone=milestone,
                  notion_url=f"https://www.notion.so/x-{n:032x}", **more)


INJECTIONS = [injection("Adhérents", 0xC01, "firm", "Terminé", J1),
              injection("Visites anciennes", 0xC02, "visit_histo", "En cours", J4, injection_status="Validé"),  # colonne d'injection : ignorée
              injection("Types de visite", 0xC03, "visit_histo", "À faire", J4),
              injection("Vaccins", 0xC04, "vaccine_injection", "À valider", J4),
              injection("Notes", 0xC05, "note_academic", "À faire", J4),
              injection("Examens", 0xC06, "med_tag", "À faire", J4),
              injection("Documents des visites", 0xC07, "visit_histo", "À faire", J12),
              injection("Rappels", 0xC08, "manual_reminder", "À faire", "")]


def test_injection_cards_are_grouped_by_their_notion_milestone():
    from jarvis.models import milestone_number
    from jarvis.sync_notion import _action
    assert [milestone_number(n) for n in (J12, "Jalon 0 : Setup", "Hors jalon", "")] == [12, 0, None, None]
    read = lambda jalon: _action({"intitule": "Carte", "url": "", "jalon": jalon})["milestone"]
    assert (read(f"{J12}|{J4}"), read(J1), read(None), read("")) == (J4, J1, "", "")  # de deux jalons, celui du plus petit numéro
    d = Deployment(slug="x", client="X", software="Logiciel",  # des copies : ce test en modifie une
                   actions=[replace(a) for a in INJECTIONS] + [Action(title="Action hors injection", milestone=J1)])
    groups = cockpit.injection_milestones(d, {})
    assert [(g.label, g.ref, len(g.cards), g.done) for g in groups] == [(J1, "1", 1, True), (J4, "4", 5, False), (J12, "12", 1, False), ("Sans jalon", "sans", 1, False)]
    assert [len(g.todo) for g in groups] == [0, 4, 1, 1]  # ce qui reste à faire : les lignes dont une carte n'est pas terminée
    j4 = groups[1]  # ses lignes : une par ressource, réduites aux cartes du jalon, ce qui coince d'abord
    assert [(b["label"], [a.title for a in b["cards"]]) for b, _ in j4.lines][:2] == [  # les lignes en cours d'abord, la carte en cours en tête
        ("vaccine_injection", ["Vaccins"]), ("visit_histo", ["Visites anciennes", "Types de visite"])]
    assert j4.worst == "in_progress" and j4.counts == {"todo": 3, "in_progress": 2, "ko": 0, "done": 0}  # d'après « Statut »
    assert cockpit.MilestoneGroup("Hors/série", [], []).ref.isalnum()  # sans numéro : un condensé, sûr dans une adresse
    assert cockpit.milestone_group(d, "12").name == J12 and cockpit.milestone_group(d, "sans").cards[0].title == "Rappels" and cockpit.milestone_group(d, "99") is None
    line = next(b for b in d.injection_lines if b["label"] == "visit_histo")  # la carte d'une ressource range ses cartes par jalon
    assert [(name, [a.title for a in cards]) for name, cards in cockpit.by_milestone(line["cards"])] == [
        (J4, ["Visites anciennes", "Types de visite"]), (J12, ["Documents des visites"])]


def test_injections_column_shows_what_is_left_to_do_in_the_chosen_milestone(demo_today, monkeypatch):
    demo = main.fiches.get_deployment("client-demo")
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: replace(demo, actions=demo.actions + INJECTIONS))
    monkeypatch.setenv("JARVIS_NOTION_ME", ME)
    c = in_cockpit()
    first = column(c.get(FICHE).text, "injections")  # par défaut : le jalon en cours, le premier où il reste à faire
    assert f"<strong>{J4}</strong></summary>" in first
    everything = column(c.get(f"{FICHE}?jalon=toutes").text, "injections")
    choices = re.findall(r'href="[^"]*jalon=([a-z0-9]+)" class="([a-z]*)" data-view="cockpit[.]jalon:[a-z0-9]+"><span>([^<]+)</span> <small>([^<]+)</small></a>', everything)
    assert choices == [("1", "", J1, "terminé"), ("4", "", J4, "4 à faire"), ("12", "", J12, "1 à faire"),
                       ("sans", "", "Sans jalon", "1 à faire")]
    assert "<strong>Tous les jalons</strong></summary>" in everything and 'class="active" data-view="cockpit.jalon:toutes">Tous les jalons</a>' in everything
    page = c.get(f"{FICHE}?jalon=4")
    chosen = column(page.text, "injections")  # le jalon 4 : ses lignes à faire seulement, ce qui coince d'abord
    assert 'jalon=4" class="active" data-view="cockpit.jalon:4"' in chosen
    assert f"<strong>{J4}</strong></summary>" in chosen  # le bouton dit le jalon choisi
    assert RESOURCES.findall(chosen) == ["vaccine_injection", "visit_histo", "med_tag", "note_academic"]
    assert f'<a data-ticket href="{FICHE}/carte/jalon-inte/4">Cartes du jalon</a>' in chosen
    done = column(c.get(f"{FICHE}?jalon=1").text, "injections")  # un jalon terminé : ses ressources, terminées, à relancer
    assert RESOURCES.findall(done) == ["firm"] and "Terminé" in done
    assert "/carte/ressource/manual_reminder" in column(c.get(f"{FICHE}?jalon=sans").text, "injections")
    assert f'href="{FICHE}?qui=moi&amp;jalon=4"' in page.text  # « Moi / Tous » garde le jalon choisi, et inversement
    mine = column(c.get(f"{FICHE}?qui=moi&jalon=4").text, "injections")  # « Moi » ne réduit que les actions
    assert re.findall(r'/carte/ressource/([a-z_]+)">', mine) == re.findall(r'/carte/ressource/([a-z_]+)">', chosen) and "ck-jalon-pick" in mine
    c.cookies.set("jarvis_vues", "cockpit.jalon:12")  # choix gardé par le navigateur, d'un client à l'autre
    kept = column(c.get(FICHE).text, "injections")
    assert 'class="active" data-view="cockpit.jalon:12"' in kept and RESOURCES.findall(kept) == ["visit_histo"]
    assert f"<strong>{J4}</strong>" in column(c.get(f"{FICHE}?jalon=99").text, "injections")  # un jalon inconnu de ce client : celui en cours
    assert_cards_open(c, chosen)
    jalon = card(c, "jalon-inte", "4").text
    assert "Jalon inté" in jalon and J4 in jalon and "Ressources" in jalon and jalon.count("/carte/ressource/") == 4 and "Notes" in jalon
    resource = card(c, "ressource", "visit_histo").text
    assert [g.strip() for g in re.findall(r'<p class="ck-card-group">([^<]+)<', resource)] == [J4, J12]
    assert card(c, "jalon-inte", "99").status_code == 404
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: replace(demo, actions=[replace(a, milestone="") for a in INJECTIONS]))
    unread = column(c.get(FICHE).text, "injections")  # aucun jalon lu : pas de pastilles, et la raison
    assert "Aucun jalon lu dans Notion" in unread and "ck-jalon-pick" not in unread


def test_dag_report_is_built_from_the_runs_jarvis_followed_and_offers_an_agent(demo_today, monkeypatch, tmp_path):
    """Rapport des DAGs : le dernier run suivi de chaque DAG sur l'environnement de l'écran, ce qu'il faut y regarder (des
    comptes, tirés du suivi et de son rapport de fin), et un agent à lancer sur ces DAGs. Ni Slack ni Airflow ne sont lus."""
    from jarvis import dag_report
    from jarvis.sources import ActionResult
    d = replace(main.fiches.get_deployment("client-demo"), orchestrator=["demo"])
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d)
    choices = [DagChoice(f"demo_etl_{r}", "demo", "etl", "", (r,)) for r in ("firm", "visit_histo", "employee", "site", "vaccine")]
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: choices)
    monkeypatch.setattr(main.dag_catalogue, "ced_for", lambda customers, path=None: [])
    run = lambda i, days, dag, status="vert", env="recette", **more: replace(watch(i, days, status, slug="client-demo", **more), dag_id=f"demo_etl_{dag}", padoa_env=env)
    incomplete = "Run fini : vert mais incomplet : 1 tâche en échec."
    runs = [run(5, 0, "firm", "en échec ou incomplet", summary=incomplete), run(4, 1, "firm"),  # le plus récent d'abord : seul le dernier compte
            run(3, 1, "visit_histo", clears=2), run(2, 2, "employee"), run(1, 3, "site", env="snap")]
    reports = {5: "## ⚠️ demo_etl_firm · recette · success\n\n⚠️ Tâches en échec : `load_firm`, `compare_firm`\n",
               3: "## ✅ x\n\n### Compare and identify\n| resource | in flow only | flow ≠ db | not linked mandatory | not linked optional |\n|---|---:|---:|---:|---:|\n"
                  "| visit_histo | 1 204 | – | 12 | 3 |\n| visit_type | 4 | 2 | – | 9 |\n\n### Mappings manquants (41 valeurs)\n"
                  "**MAPPING_VISIT_TYPE** · 38 valeurs · volumétrie 1 204\n\n**MAPPING_OUTCOME** · 3 valeurs · volumétrie 7\n",
               2: "## ✅ x\n\n### Tâches les plus longues\n| task | instances | durée cumulée |\n"}
    monkeypatch.setattr(main.dag_watch, "watches", runs)
    monkeypatch.setattr(main.dag_watch, "report", lambda w: reports.get(w.id, ""))
    monkeypatch.setattr(main.dag_watch, "state_dir", tmp_path)
    for w in runs:  # les rapports de fin, tels qu'air.py les écrit : l'agent n'en lira que la version masquée
        if w.id in reports:
            main.dag_watch.report_path(w).parent.mkdir(parents=True, exist_ok=True)
            main.dag_watch.report_path(w).write_text(reports[w.id], encoding="utf-8")

    found = dag_report.lines(d, runs, main.dag_watch.report, "recette")
    assert [(l.entry.name, l.state, l.problem, l.notes) for l in found] == [
        ("firm", "warn", True, ("2 tâches en échec",)),  # vert dans Airflow, des tâches en échec : à regarder, en tête
        ("visit_histo", "ok", True, ("2 mappings à compléter (41 valeurs)", "12 lignes non liées (lien obligatoire)", "2 relances automatiques")),
        ("employee", "ok", False, ()),
        ("site", "none", False, ()), ("vaccine", "none", False, ())]  # site n'a tourné que sur snap : jamais suivi sur recette
    assert [l.entry.name for l in dag_report.lines(d, runs, main.dag_watch.report, "snap") if l.watch] == ["site"]

    c = in_cockpit()
    assert f'data-ticket href="{FICHE}/carte/rapport-dags/nouveau"' in column(c.get(FICHE).text, "injections")
    shown = card(c, "rapport-dags", "nouveau").text  # sans choix : l'environnement de l'étape (recette)
    assert 'class="active" data-view="dags.stack:recette">recette</a>' in shown and f'href="{FICHE}/carte/rapport-dags/nouveau?stack=snap"' in shown
    assert "2 à regarder" in shown and "1 sans alerte" in shown and "2 jamais suivis sur recette" in shown
    assert shown.index("À regarder") < shown.index(f'href="{FICHE}/carte/suivi/5">firm</a>') < shown.index(f'href="{FICHE}/carte/suivi/3">visit_histo</a>') < shown.index("Sans alerte")
    assert "2 tâches en échec" in shown and "2 mappings à compléter (41 valeurs)" in shown and "MAPPING_VISIT_TYPE" not in shown  # des comptes, pas de nom ni de valeur
    assert "site, vaccine" in shown and "Lancer un agent sur ces 2 DAGs" in shown and f'hx-post="{FICHE}/rapport-dags"' in shown
    assert "Slack" not in shown and "canal" not in shown
    snap = c.get(f"{FICHE}/carte/rapport-dags/nouveau?stack=snap", headers={"HX-Request": "true"}).text  # la pastille « snap »
    assert "0 à regarder" in snap and "1 sans alerte" in snap and "Rien à regarder sur snap" in snap and "Lancer un agent" not in snap
    c.cookies.set(main.VIEWS_COOKIE, "dags.stack:snap")  # le bouton « Environnement » de l'écran : le rapport le suit
    assert 'class="active" data-view="dags.stack:snap">snap</a>' in card(c, "rapport-dags", "nouveau").text
    c.cookies.clear()
    c = in_cockpit()

    asked = []
    monkeypatch.setattr(main.claude, "launch_about", lambda *args: asked.append(args) or ActionResult(True, "Agent #9 ouvert en discussion.", False, "9"))
    assert "Rien à analyser sur snap" in c.post(f"{FICHE}/rapport-dags", data={"padoa_env": "snap"}).text and not asked
    assert "Environnement inconnu : prod" in c.post(f"{FICHE}/rapport-dags", data={"padoa_env": "prod"}).text and not asked
    done = c.post(f"{FICHE}/rapport-dags", data={"padoa_env": "recette"}).text
    assert "Agent lancé sur 2 DAG(s) de recette" in done and "sans rien modifier" in done
    brief, *rest = asked[0]
    assert rest == ["Analyse des DAGs · Client Démo · recette", "client-demo", "rapport DAG", (f"Read(/{tmp_path / 'masque'}/**)",)]  # les fichiers masqués, rien d'autre
    from jarvis import dag_errors
    firm, visits = (dag_errors.masked_report_path(tmp_path, w.dag_id, w.run_id) for w in (runs[0], runs[2]))
    assert "- demo_etl_firm (firm) · réussi, incomplet · 2 tâches en échec" in brief and f"rapport de fin masqué : {firm}" in brief
    assert str(main.dag_watch.report_path(runs[0])) not in brief and str(tmp_path / "air") not in brief  # jamais le rapport brut
    masked = visits.read_text(encoding="utf-8")  # masqué : les comptes restent, les noms et valeurs que le code ne connaît pas non
    assert "MAPPING_VISIT_TYPE" not in masked and "38 valeurs" in masked and "⟨texte#" in masked and masked.startswith("> Masqué par Jarvis")
    assert "demo_etl_visit_histo" in brief and "demo_etl_employee" not in brief  # les seuls DAGs à regarder
    assert "ne modifie aucun fichier, ne lance aucun DAG" in brief and "Ne lis pas les logs d'Airflow" in brief and "jamais le nom d'un salarié" in brief
    assert "MAPPING_VISIT_TYPE" not in brief  # le contenu des rapports n'est pas recopié : l'agent les lit lui-même
    report = AgentRun(id=9, slug="_libre", client="Libre", subject="Analyse", branch="", prompt="", started_at=datetime(2026, 11, 12, 9, 0),
                      status="terminé", about="client-demo", category="rapport DAG", title="Analyse des DAGs · Client Démo · recette",
                      summary="2 DAGs analysés.\n\n| DAG | Cause |\n|---|---|\n| firm | mapping |")
    monkeypatch.setattr(main.claude, "runs", [report])  # l'analyse finie : dans la carte, et lisible mise en forme
    assert f'href="{FICHE}/carte/agent/9">Analyse des DAGs · Client Démo · recette' in card(c, "rapport-dags", "nouveau").text
    shown = card(c, "agent", 9).text  # sa carte : le compte rendu et de quoi lui écrire, sans passer par la page Claude
    assert "<table" in shown and "/claude/" not in shown and "2 DAGs analysés." in shown
    assert f'hx-post="{FICHE}/agents/9/message"' in shown and "Lui écrire" in shown and "Te pose une question" not in shown
    assert main._agent_card(replace(d, slug="autre-client"), "9") is None  # l'agent n'est celui que de son client

    # Un agent qui attend quelque chose est mis en avant dans « On t'attend » : une question posée dans son compte rendu…
    asking = replace(report, summary="Deux causes possibles.\n\nQuestions :\n1. Le mapping doit-il couvrir les valeurs vides ?", ended_at=datetime.now() - timedelta(minutes=3))
    monkeypatch.setattr(main.claude, "runs", [asking])
    waiting = column(c.get(FICHE).text, "a_faire")
    assert "Le mapping doit-il couvrir les valeurs vides ?" in waiting and "Te pose une question" in waiting
    assert f'data-ticket href="{FICHE}/carte/agent/9" aria-label="Répondre à l\'agent #9">Répondre' in waiting  # sa carte a de quoi répondre
    shown = card(c, "agent", 9).text
    assert "Lui répondre" in shown and 'class="badge g-todo is-wait">Te pose une question' in shown and 'name="reponse_1"' in shown and f'hx-post="{FICHE}/agents/9/message"' in shown
    said = []
    monkeypatch.setattr(main.claude, "say", lambda run_id, message: said.append((run_id, message)) or ActionResult(True, "Agent #9 reparti avec ton message.", False, "9"))
    assert "reparti avec ton message" in c.post(f"{FICHE}/agents/9/message", data={"message": "Oui, les vides aussi."}).text
    assert said == [(9, "Oui, les vides aussi.")] and c.post(f"{FICHE}/agents/99/message", data={"message": "x"}).status_code == 404 and len(said) == 1
    c.post(f"{FICHE}/agents/9/message", data={"reponse_1": "Oui."})  # répondu à la question elle-même : elle part avec sa réponse
    assert said[1][1].startswith("Question 1 : ") and said[1][1].endswith("Réponse : Oui.")
    old = replace(asking, ended_at=datetime.now() - timedelta(days=2))  # une question vieille de deux jours : plus signalée
    monkeypatch.setattr(main.claude, "runs", [old])
    assert "Répondre" not in column(c.get(FICHE).text, "a_faire")
    # … ou une autorisation demandée pendant qu'il travaille
    from jarvis.sources.claude_runner import Ask
    working = replace(report, status="en cours", summary="", ended_at=None)
    monkeypatch.setattr(main.claude, "runs", [working])
    monkeypatch.setattr(main.claude, "pending", lambda run: [Ask("a1", "Read", {"file_path": "/data/airflow/air/x.md"})])
    monkeypatch.setattr(main, "_progress", lambda run: (3, "Lit dags/config_deployment.py"))
    page = c.get(FICHE).text
    assert column(page, "a_faire").count(">Autoriser<") == 1 == page.count('data-ask="9-a1"') and "/carte/agent/9" not in column(page, "en_cours")  # dite une fois, là où on répond
    shown = card(c, "agent", 9).text
    assert "Demande une autorisation" in shown and "Il travaille : 3 actions · Lit dags/config_deployment.py" in shown and "Lui écrire" not in shown


def test_a_resource_without_dag_offers_to_create_it_on_the_branch_of_the_clone(demo_today, monkeypatch):
    from jarvis.sources import ActionResult
    demo = main.fiches.get_deployment("client-demo")
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: replace(demo, orchestrator=["demo"]))
    source = {"local": True, "label": "ma-branche", "commit": "abc1234", "running": "", "error": ""}
    monkeypatch.setattr(main.dag_source, "status", lambda versioned: source)
    c = in_cockpit()
    injections = column(c.get(FICHE).text, "injections")  # amt_task n'a pas de DAG : « Créer le DAG »
    assert re.findall(r'class="btn-link ck-create" href="[^"]+/carte/ressource/([a-z_]+)" aria-label="Créer le DAG : [a-z_]+"[^>]+>Créer le DAG</a>', injections) == ["amt_task"]
    assert len(LAUNCHED.findall(injections)) == 4  # les autres se lancent
    amt = card(c, "ressource", "amt_task").text
    assert "sur <code>ma-branche</code> (<code>abc1234</code>)" in amt
    assert f'hx-post="{FICHE}/creer-dag/amt_task"' in amt and "data-dag-form" not in amt
    assert 'name="branche" value="ma-branche"' in amt and "La branche de ton clone." in amt  # la branche du clone, à remplacer par une autre
    assert '<option value="demo_amt_task_dag">' in amt and "par exemple <code>demo_amt_task_dag</code>" in amt  # un nom suggéré pour une nouvelle
    monkeypatch.setattr(main.dag_source, "status", lambda versioned: {**source, "label": "main"})  # clone sur main : un nouveau nom d'office
    on_main = card(c, "ressource", "amt_task").text
    assert 'name="branche" value="demo_amt_task_dag"' in on_main and "on ne crée pas de DAG" in on_main
    monkeypatch.setattr(main.dag_source, "status", lambda versioned: source)
    asked = []
    monkeypatch.setattr(main.claude, "launch_about", lambda *args: asked.append(args) or ActionResult(True, "Agent #4 ouvert en discussion.", False, "4"))
    placed = []
    monkeypatch.setattr(main.dag_creation, "place_on_branch", lambda repo, name, current: placed.append((name, current)) or (f"sur la branche {name}, où se trouve ton clone", ""))
    opened = c.post(f"{FICHE}/creer-dag/amt_task", data={"branche": " ma-branche "})
    assert "Création du DAG…" in opened.text and "result" not in opened.text  # le bouton se remplit ; le clone n'a pas bougé : rien d'autre à dire
    assert opened.headers["HX-Retarget"] == "find button[type=submit]"
    # les bandeaux d'autorisations de la page se relisent aussitôt, et le bouton de cette ressource se remplit derrière la carte
    assert json.loads(opened.headers["HX-Trigger"]) == {"ck-discussion": "", "ck-creation": {"noms": ["amt_task"]}}
    text, title, about, category = asked[0]  # une discussion dans le clone, sans outil permis d'avance : chaque modification se demande
    assert (title, about, category) == ("Créer le DAG · Client Démo · amt_task", "client-demo", "création DAG")
    assert "sur la branche ma-branche (commit abc1234)" in text and "ne committe pas" in text and "dags/config_deployment.py" in text
    assert "dans l'orchestrator : demo" in text and "Ne lance aucun DAG" in text and "logs des DAGs Airflow" in text
    assert "Pas d'exploration du dépôt, pas de test, pas de\nvérification" in text  # une modification courte : pas de vérifications
    assert "Un DAG traite déjà firm" in c.post(f"{FICHE}/creer-dag/firm").text and "pas une ressource" in c.post(f"{FICHE}/creer-dag/inconnue").text
    # Une branche au nom choisi : Jarvis y place le clone, le brief et la réponse l'annoncent ; un refus de git n'ouvre rien.
    monkeypatch.setattr(main.dag_creation, "place_on_branch", lambda repo, name, current: placed.append((name, current)) or (f"sur la branche {name}, créée à partir de {current}", ""))
    monkeypatch.setattr(main.dag_creation, "head", lambda repo: "def5678")
    assert "sur la branche demo_amt_dag, créée à partir de ma-branche" in c.post(f"{FICHE}/creer-dag/amt_task", data={"branche": "demo_amt_dag"}).text
    assert placed == [("ma-branche", "ma-branche"), ("demo_amt_dag", "ma-branche")] and "sur la branche demo_amt_dag (commit def5678)" in asked[1][0]
    monkeypatch.setattr(main.claude, "launch_about", lambda *args: ActionResult(False, "Claude Code introuvable."))  # discussion impossible : le clone a bougé, on le dit
    assert "Claude Code introuvable. Ton clone orchestrator est maintenant sur la branche autre, créée à partir de ma-branche." in c.post(f"{FICHE}/creer-dag/amt_task", data={"branche": "autre"}).text
    monkeypatch.setattr(main.dag_creation, "place_on_branch", lambda repo, name, current: ("", "Impossible de créer la branche x y : nom refusé"))
    assert "nom refusé" in c.post(f"{FICHE}/creer-dag/amt_task", data={"branche": "x y"}).text

    assert len(asked) == 2  # deux discussions ouvertes ; ni un refus ni une ressource déjà servie n'en ouvrent
    asking = AgentRun(id=4, slug="_libre", client="Libre", subject="Crée le DAG", branch="", prompt="", started_at=datetime(2026, 11, 12, 9, 0),
                      status="en cours", about="client-demo", category="création DAG", title="Créer le DAG · Client Démo · amt_task")
    monkeypatch.setattr(main.claude, "runs", [asking])  # déjà demandée : la barre, pas le formulaire, et une seconde est refusée
    underway = card(c, "ressource", "amt_task").text
    assert "Création du DAG…" in underway and "creer-dag/amt_task" not in underway and "Agent #4" not in underway
    assert "Création déjà en cours : amt_task." in c.post(f"{FICHE}/creer-dag/amt_task", data={"branche": "ma-branche"}).text
    monkeypatch.setattr(main.claude, "runs", [])
    assert "Déjà autorisé" not in card(c, "ressource", "amt_task").text  # rien de retenu : rien à oublier
    kept, forgotten = {"création DAG": ["modifications de fichiers", "Bash(uv run *)"]}, []
    monkeypatch.setattr(main.claude, "kept_labels", lambda category: kept.get(category, []))
    monkeypatch.setattr(main.claude, "forget", forgotten.append)
    remembered = card(c, "ressource", "amt_task").text  # ce qui reste permis aux prochaines créations, et de quoi l'oublier
    assert "Déjà autorisé pour ces discussions, sans redemander : modifications de fichiers, Bash(uv run *)." in remembered
    assert f'hx-post="{FICHE}/autorisations/oublier"' in remembered and 'name="sorte" value="création DAG"' in remembered
    assert "Oublié" in c.post(f"{FICHE}/autorisations/oublier", data={"sorte": "création DAG"}).text and forgotten == ["création DAG"]
    assert c.post(f"{FICHE}/autorisations/oublier", data={"sorte": "discussion"}).status_code == 404 and forgotten == ["création DAG"]
    monkeypatch.setattr(main.dag_source, "status", lambda versioned: {**source, "local": False})  # catalogue figé : pas de branche où créer
    frozen = card(c, "ressource", "amt_task").text
    assert "catalogue figé" in frozen and "creer-dag" not in frozen and "ck-create" not in column(c.get(FICHE).text, "injections")
    monkeypatch.setattr(main.dag_source, "status", lambda versioned: source)
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: demo)  # client inconnu de l'orchestrator : sa clé d'abord
    unknown = card(c, "ressource", "amt_task").text
    assert "pas de client orchestrator" in unknown and "creer-dag" not in unknown and "ck-create" not in column(c.get(FICHE).text, "injections")


def test_the_stack_chosen_last_is_offered_again_instead_of_the_stage_one(demo_today):
    c = in_cockpit()
    first = card(c, "ressource", "firm").text  # Client Démo est en recette : sa stack d'abord
    assert '<option value="recette" selected>' in first and "celle de l'étape en cours" in first and 'data-view-key="dags.stack"' in first
    c.cookies.set(main.VIEWS_COOKIE, "cockpit.qui:tous|dags.stack:integration")  # ce que filters.js note quand on choisit « integration »
    again = card(c, "ressource", "firm").text
    assert '<option value="integration" selected>' in again and "le dernier environnement choisi" in again and '<option value="recette" selected>' not in again
    c.cookies.set(main.VIEWS_COOKIE, "dags.stack:prod")  # une stack que la carte ne propose pas : ignorée
    assert '<option value="recette" selected>' in card(c, "ressource", "firm").text


def test_the_environment_button_sets_the_stack_of_the_whole_screen(demo_today):
    """Bouton « Environnement » de l'écran du client : un seul choix pour tous les lancements et pour le rapport des DAGs,
    gardé par le navigateur (même clé que la liste « Stack » d'une carte et que « Tous les DAGs »)."""
    c = in_cockpit()
    page = c.get(f"{FICHE}?qui=tous").text  # Client Démo est en recette : sans choix, l'environnement de son étape
    assert "Environnement <strong>recette</strong>" in page
    picks = re.findall(r'<a href="([^"]+)" class="([a-z]*)" data-view="dags[.]stack:([a-z]+)"( aria-current="true")?>([a-z]+)( <small>[^<]+</small>)?</a>', page)
    assert [(p[2], p[1], bool(p[3]), p[5]) for p in picks] == [("integration", "", False, ""), ("snap", "", False, ""),
                                                             ("recette", "active", True, " <small>(étape du projet)</small>")]  # jamais la prod
    assert {p[0] for p in picks} == {f"{FICHE}?qui=tous"}  # le lien recharge l'écran tel qu'il est : filters.js a noté le choix au clic
    c.cookies.set(main.VIEWS_COOKIE, "dags.stack:snap")  # ce que le clic sur « snap » note
    assert "Environnement <strong>snap</strong>" in c.get(FICHE).text
    assert '<option value="snap" selected>' in card(c, "ressource", "firm").text  # les cartes de lancement le reprennent
    assert 'class="active" data-view="dags.stack:snap"' in c.get(f"{FICHE}/dags").text  # et la page « Tous les DAGs »
    c.cookies.set(main.VIEWS_COOKIE, "dags.stack:prod")  # un environnement que le cockpit ne propose pas : celui de l'étape
    assert "Environnement <strong>recette</strong>" in c.get(FICHE).text


def test_several_missing_dags_are_created_at_once_in_one_discussion(demo_today, monkeypatch):
    from jarvis.sources import ActionResult
    demo = main.fiches.get_deployment("client-demo")
    bare = replace(demo, orchestrator=["demo"], resources=[replace(r, dag_id="") for r in demo.resources])  # aucun DAG donné par la fiche
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: bare)
    source = {"local": True, "label": "ma-branche", "commit": "abc1234", "running": "", "error": ""}
    monkeypatch.setattr(main.dag_source, "status", lambda versioned: source)
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: [] if set(resources or ()) & {"amt_task", "vaccine_injection"} else [DagChoice("demo_etl_autre", "demo", "etl", "", ("firm",))])
    c = in_cockpit()
    assert main._missing_dags(main._get("client-demo")) == ["amt_task", "vaccine_injection"]
    link = re.search(r'<a data-ticket href="([^"]+/creer-dags/[^"]+)"[^>]*>([^<]+)<', column(c.get(FICHE).text, "injections"))
    assert link and link[1] == f"{FICHE}/carte/creer-dags/tous" and link[2] == "Créer des DAGs"
    many = card(c, "creer-dags", "tous").text
    assert re.findall(r'name="ressource" value="([a-z_]+)"( checked)?>', many) == [("amt_task", ""), ("vaccine_injection", "")]  # rien de coché d'office
    assert "2 ressources sans DAG" in many and "Tout cocher ou décocher" in many
    jalon = SimpleNamespace(label="Jalon 1 : Essai", to_inject=["vaccine_injection"])  # un jalon choisi : ses ressources à faire, cochées et d'abord
    monkeypatch.setattr(main.cockpit, "milestone_group", lambda d, ref: jalon if ref == "1" else None)
    picked = card(c, "creer-dags", "1").text
    assert re.findall(r'name="ressource" value="([a-z_]+)"( checked)?>', picked) == [("vaccine_injection", " checked"), ("amt_task", "")]
    assert "1 cochée pour <strong>Jalon 1 : Essai</strong>" in picked
    assert f'hx-post="{FICHE}/creer-dags"' in many and 'name="branche" value="ma-branche"' in many and '<option value="demo_dags">' in many
    asked, placed = [], []
    monkeypatch.setattr(main.claude, "launch_about", lambda *args: asked.append(args) or ActionResult(True, "ouverte", False, "9"))
    monkeypatch.setattr(main.dag_creation, "place_on_branch", lambda repo, name, current: placed.append(name) or (f"sur la branche {name}, créée à partir de {current}", ""))
    monkeypatch.setattr(main.dag_creation, "head", lambda repo: "def5678")
    done = c.post(f"{FICHE}/creer-dags", data={"ressource": ["amt_task", "vaccine_injection"], "branche": "demo_dags"})
    assert "Création de 2 DAGs…" in done.text and "Ton clone orchestrator est maintenant sur la branche demo_dags, créée à partir de ma-branche." in done.text
    assert json.loads(done.headers["HX-Trigger"])["ck-creation"] == {"noms": ["amt_task", "vaccine_injection"]}
    text, title, about, category = asked[0]  # une seule discussion, une seule branche
    assert len(asked) == 1 and placed == ["demo_dags"] and (title, about, category) == ("Créer 2 DAGs · Client Démo", "client-demo", "création DAG")
    assert "des DAGs qui manquent pour les ressources amt_task, vaccine_injection" in text and "sur la branche demo_dags (commit def5678)" in text
    assert "Coche au moins une ressource" in c.post(f"{FICHE}/creer-dags", data={"branche": "demo_dags"}).text
    assert "Un DAG traite déjà firm" in c.post(f"{FICHE}/creer-dags", data={"ressource": ["amt_task", "firm"], "branche": "x"}).text and len(asked) == 1


def test_claude_asks_for_permission_on_the_client_screen_and_is_answered_there(demo_today, monkeypatch):
    from jarvis.sources.claude_runner import Ask
    chat = AgentRun(id=7, slug="_libre", client="Libre", subject="Crée le DAG", branch="", prompt="", started_at=datetime(2026, 11, 12, 9, 0),
                    status="en cours", about="client-demo", category="création DAG", title="Créer le DAG · Client Démo · amt_task")
    other = replace(chat, id=8, about="autre-client")
    ask = Ask("a1", "Edit", {"file_path": "dags/config_deployment.py", "old_string": "x", "new_string": "y"})
    monkeypatch.setattr(main.claude, "runs", [chat, other])
    monkeypatch.setattr(main.claude, "pending", lambda run: [ask] if run.id == 7 else [])
    monkeypatch.setattr(main, "_progress", lambda run: (2, "Modifie dags/config_deployment.py"))
    c = in_cockpit()
    page = c.get(FICHE).text
    assert page.count('data-ask="7-a1"') == 1  # dite une seule fois sur l'écran, en tête de « On t'attend »
    band = column(page, "a_faire").split('id="ck-asks"', 1)[1].split("</ul>", 1)[0]
    assert "hx-preserve" in band.split("data-live", 1)[0] and 'id="ck-asks" hx-preserve' in c.get(f"{FICHE}/a-faire/actions").text  # la liste relue la garde telle quelle
    assert "hx-preserve" not in c.get(f"{FICHE}/autorisations").text  # sa propre relecture la remplace
    assert "Autorisation demandée par Claude" in band and "dags/config_deployment.py" in band and "Créer le DAG · Client Démo · amt_task" in band
    assert f'hx-post="{FICHE}/autorisations/7/a1"' in band and 'data-live="1"' in band and ">Autoriser<" in band and ">Refuser<" in band
    assert "every 3s [this.dataset.live==&#39;1&#39;]" in band or "every 3s [this.dataset.live=='1']" in band  # htmx ne relit que si la condition vaut vrai, pas « 1 »
    assert 'class="ck-asks ck-strips is-inline"' in card(c, "ressource", "amt_task").text  # et dans la carte d'où la création est partie
    answered = []
    monkeypatch.setattr(main.claude, "answer", lambda run_id, ask_id, choice: answered.append((run_id, ask_id, choice)))
    monkeypatch.setattr(main.claude, "pending", lambda run: [])
    after = c.post(f"{FICHE}/autorisations/7/a1", data={"choix": "oui"}).text
    assert answered == [(7, "a1", "oui")] and "data-ask" not in after
    # une création de DAG ne montre que ses demandes : son avancement est la barre de son bouton ; le bandeau reste relu
    assert "Claude travaille" not in after and 'data-live="1"' in after
    assert "Agent #7" not in column(c.get(FICHE).text, "en_cours") and "Claude travaille" not in c.get(f"{FICHE}/autorisations?carte=1").text
    monkeypatch.setattr(main.claude, "runs", [replace(chat, status="terminé", ended_at=datetime.now())])
    assert "Claude a fini" not in c.get(f"{FICHE}/autorisations?carte=1").text and "Agent #7" not in c.get(f"{FICHE}/en-cours").text
    # une analyse des DAGs, elle, dit son avancement : dans « Ce qui tourne » sur l'écran, dans la carte sinon
    report = replace(chat, category="rapport DAG", title="Analyse des DAGs")
    monkeypatch.setattr(main.claude, "runs", [report])
    assert "Claude travaille" not in c.get(f"{FICHE}/autorisations").text and "Agent #7 · 2 actions · Modifie dags/config_deployment.py" in c.get(f"{FICHE}/en-cours").text
    working = c.get(f"{FICHE}/autorisations?carte=1").text
    assert "<strong>Claude travaille · Analyse des DAGs</strong>" in working and "2 actions" in working and "Modifie dags/config_deployment.py" in working
    done = replace(report, status="terminé", ended_at=datetime.now())  # finie à l'instant : annoncée, la page relit encore
    monkeypatch.setattr(main.claude, "runs", [done])
    finished = c.get(f"{FICHE}/autorisations?carte=1").text
    assert "<strong>Claude a fini · Analyse des DAGs</strong>" in finished and f'href="{FICHE}/carte/agent/7"' in finished and 'data-live="1"' in finished
    monkeypatch.setattr(main.claude, "runs", [replace(done, ended_at=datetime.now() - timedelta(seconds=main.ASKS_DONE_SHOWN + 1))])
    gone = c.get(f"{FICHE}/autorisations").text  # un instant plus tard : le bandeau s'efface de lui-même et cesse de relire
    assert "Claude a fini" not in gone and 'data-live=""' in gone
    monkeypatch.setattr(main.claude, "runs", [chat])
    assert c.post(f"{FICHE}/autorisations/8/a1", data={"choix": "oui"}).status_code == 404 and len(answered) == 1  # la discussion d'un autre client
    monkeypatch.setattr(main.claude, "runs", [])
    idle = c.get(f"{FICHE}/autorisations").text
    assert 'data-live=""' in idle and "<li" not in idle  # plus rien : le bandeau ne prend aucune place et ne se relit plus
    # une création de DAG ne s'ajoute pas à la page Claude : ni dans sa liste, ni dans le champ « Demande à Claude… », ni en pastille
    # ni une analyse des DAGs : ces agents se suivent sur l'écran du client, colonne « En cours »
    free = replace(chat, id=9, about="", category="", title="Question libre", unread=True)
    analysis = replace(chat, id=10, category="rapport DAG", title="Analyse des DAGs · Client Démo · recette", unread=True)
    monkeypatch.setattr(main.claude, "runs", [replace(chat, unread=True), analysis, free])
    assert [r.id for r in main._sessions()] == [9] and main.claude_status().run.id == 9 and main.templates.env.globals["claude_unread"]() == 1
    listed = c.get("/claude").text
    assert "Question libre" in listed and "Créer le DAG · Client Démo · amt_task" not in listed and "Analyse des DAGs" not in listed
    assert c.get("/claude/7").status_code == 200  # elle reste ouvrable par son adresse (lien de sa carte)
    # hors cockpit, le lien de la notification mène à la discussion, où l'autorisation se donne
    assert TestClient(app).get(f"{FICHE}?autorisation=7", follow_redirects=False).headers["location"] == "/claude/7"


def test_the_clone_is_placed_on_the_chosen_branch_without_losing_work_in_progress(tmp_path):
    """dag_creation.place_on_branch, avec un vrai dépôt : branche créée à partir de l'actuelle (les modifications en cours
    suivent), branche existante rejointe, nom de l'actuelle sans effet, main et les noms invalides refusés."""
    import subprocess

    from jarvis import dag_creation

    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    git("init", "-q", "-b", "travail")
    (tmp_path / "dags.py").write_text("un\n")
    git("add", "-A"), git("commit", "-q", "-m", "départ")
    (tmp_path / "dags.py").write_text("un\ndeux\n")  # travail en cours, non commité
    assert dag_creation.place_on_branch(tmp_path, "travail", "travail") == ("sur la branche travail, où se trouve ton clone", "")
    assert dag_creation.place_on_branch(tmp_path, "demo/amt_task_dag", "travail") == ("sur la branche demo/amt_task_dag, créée à partir de travail", "")
    assert git("branch", "--show-current") == "demo/amt_task_dag" and (tmp_path / "dags.py").read_text() == "un\ndeux\n"
    assert dag_creation.head(tmp_path) == git("rev-parse", "--short", "HEAD") and git("log", "--oneline").count("\n") == 0  # rien de commité
    assert dag_creation.place_on_branch(tmp_path, "travail", "demo/amt_task_dag") == ("sur la branche travail, qui existait déjà", "")
    for name, why in (("main", "choisis une branche à toi"), ("master", "choisis une branche à toi"), ("deux mots", "pas un nom de branche valide"),
                      ("-f", "pas un nom de branche valide"), ("a..b", "pas un nom de branche valide")):
        done, problem = dag_creation.place_on_branch(tmp_path, name, "travail")
        assert not done and why in problem, name
    assert git("branch", "--show-current") == "travail"
    assert dag_creation.proposed_branch(Deployment(slug="acme-sst", client="Acme", software="L", orchestrator=["Acme 2"]), "amt_task") == "acme_2_amt_task_dag"


def test_a_chain_is_offered_the_order_that_follows_the_resource_dependencies(demo_today, monkeypatch, tmp_path):
    """Ordre conseillé d'un enchaînement : un DAG passe après ceux qui traitent une ressource dont les siennes ont besoin,
    directement ou non, d'après les dépendances que l'orchestrator déclare (catalogue, « dependances »)."""
    from jarvis.sources.dags import DagChoice
    needs = {"employee": {"firm", "center"}, "visit_histo": {"employee"}, "vaccine_injection": {"employee", "visit_histo"},
             "firm_contact": {"firm"}, "loop_a": {"loop_b"}, "loop_b": {"loop_a"}}
    entry = lambda dag, *resources: dag_page.DagEntry(dag, "demo", "etl", ", ".join(resources), tuple(resources))
    listed = [entry("vaccine", "vaccine_injection"), entry("visits", "visit_histo"), entry("contacts", "firm_contact"), entry("tl_visits", "visit_histo"),
              entry("site", "site"), entry("firm", "firm"), entry("loop_a", "loop_a"), entry("loop_b", "loop_b"), entry("group", "employee", "visit_histo")]
    ranks = dag_page.advised_ranks(listed, needs)
    order = sorted(ranks, key=ranks.get)
    before = lambda a, b: order.index(a) < order.index(b)
    # firm avant tout ce qui en a besoin, même sans le DAG des salariés entre les deux ; les visites avant les vaccins
    assert before("firm", "contacts") and before("firm", "visits") and before("firm", "group") and before("visits", "vaccine") and before("group", "vaccine")
    assert before("visits", "tl_visits")  # même ressource, aucun besoin entre eux : l'ordre de la liste
    assert before("loop_a", "loop_b") and before("site", "firm")  # besoin réciproque, ou aucun lien : l'ordre de la liste aussi
    assert sorted(ranks.values()) == list(range(len(listed))) and dag_page.advised_ranks(listed, {}) == {}  # un rang chacun ; rien sans dépendances

    d = replace(main.fiches.get_deployment("client-demo"), orchestrator=["demo"])
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d)
    choices = [DagChoice("demo_etl_visit_histo", "demo", "etl", "", ("visit_histo",)), DagChoice("demo_etl_firm", "demo", "etl", "", ("firm",)),
               DagChoice("demo_etl_employee", "demo", "etl", "", ("employee",))]
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: choices)
    monkeypatch.setattr(main.dag_catalogue, "ced_for", lambda customers, path=None: [])
    read_dependencies = main.dag_catalogue.dependencies  # la vraie lecture du catalogue, vérifiée plus bas
    monkeypatch.setattr(main.dag_catalogue, "dependencies", lambda path=None: needs)
    monkeypatch.setattr(main.airflow, "last_runs", lambda dag_ids: None)
    page = in_cockpit().get(f"{FICHE}/dags").text
    shown = dict(re.findall(r'data-dag="([a-z_]+)" data-rank="(\d+)"', page))  # la liste reste par nom ; chaque ligne porte son rang conseillé
    assert shown == {"demo_etl_firm": "0", "demo_etl_employee": "1", "demo_etl_visit_histo": "2"}
    assert "data-dg-advice hidden" in page and "data-dg-advised hidden>Remettre dans l'ordre conseillé</button>" in page and "dags.js?v=" in page
    assert "Coche au moins deux DAGs" in page

    # les dépendances viennent du catalogue généré depuis le clone ; un catalogue qui ne les a pas n'en conseille aucun
    import json
    import os
    path = tmp_path / "catalogue.json"
    path.write_text(json.dumps({"clients": {}, "dependances": {"employee": ["center", "firm"]}}), encoding="utf-8")
    assert read_dependencies(path) == {"employee": {"center", "firm"}}
    path.write_text(json.dumps({"clients": {}}), encoding="utf-8")
    os.utime(path, (1, 1))  # autre date : le cache du catalogue le relit
    assert read_dependencies(path) == {}


def test_all_dags_page_lists_every_dag_to_filter_launch_and_chain(demo_today, monkeypatch):
    from jarvis.sources.dags import DagChoice
    demo = main.fiches.get_deployment("client-demo")
    d = replace(demo, orchestrator=["demo"], actions=demo.actions + [replace(a) for a in INJECTIONS])
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d)
    choices = [DagChoice("demo_etl_firm", "demo", "etl", "", ("firm",)), DagChoice("demo_tl_visit_histo", "demo", "transform_and_load", "", ("visit_histo",)),
               DagChoice("demo_etl_visit_histo", "demo", "etl", "", ("visit_histo",)),
               DagChoice("demo_etl_group_medical", "demo", "etl_group", "medical", ("visit_histo", "vaccine_injection")),
               DagChoice("demo_etl_site", "demo", "etl", "", ("site",))]
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: [c for c in choices if resources is None or set(c.resources) & set(resources)])
    monkeypatch.setattr(main.dag_catalogue, "ced_for", lambda customers, path=None: [{"customer": "demo", "dag_id": "demo_ced", "ressources": {"document": []}}])
    runs = [replace(watch(31, -1, "en échec ou incomplet", slug="client-demo"), dag_id="demo_tl_visit_histo", padoa_env="recette"),
            replace(watch(30, -3, "vert", slug="client-demo"), dag_id="demo_tl_visit_histo"),
            replace(watch(29, -2, "vert", slug="client-demo"), dag_id="demo_etl_firm"),
            replace(watch(28, -1, "suivi en cours", slug="client-demo"), dag_id="demo_etl_group_medical"),
            replace(watch(27, -1, "en échec ou incomplet", slug="autre-client"), dag_id="demo_etl_site")]  # le run d'un autre client ne compte pas
    monkeypatch.setattr(main.dag_watch, "watches", runs)
    found = dag_page.entries(d, runs)  # rangés par jalon (1, 4, puis sans jalon), puis par nom
    assert [(e.name, e.kind_label, e.state, e.milestone) for e in found] == [
        ("firm", "ETL", "ok", J1), ("groupe medical", "ETL de groupe", "run", J4), ("visit_histo", "ETL", "none", J4),
        ("visit_histo", "Transform & load", "ko", J4), ("documents", "CED", "none", ""), ("site", "ETL", "none", "")]
    assert dag_page.facets(found) == {
        "kind": [("etl", "ETL", 3), ("transform_and_load", "Transform & load", 1), ("etl_group", "ETL de groupe", 1), ("ced", "CED", 1)],
        "state": [("ko", "En échec", 1), ("warn", "Réussi, incomplet", 0), ("run", "En cours", 1), ("ok", "Réussi", 1), ("lost", "Suivi interrompu", 0), ("none", "Jamais lancé", 3)],
        "milestone": [(J1, J1, 1), (J4, J4, 3), ("", "Sans jalon", 2)]}
    c = in_cockpit()
    assert f'href="{FICHE}/dags">Tous les DAGs</a>' in column(c.get(FICHE).text, "injections")
    page = c.get(f"{FICHE}/dags").text  # sans choix : la stack de l'étape (recette), pour tous les lancements de la page
    assert f'href="{FICHE}/dags?stack=recette" class="active" data-view="dags.stack:recette"' in page and "prod" not in re.findall(r'dags\?stack=([a-z]+)"', page)
    rows = re.findall(r'<li class="dg-row" data-dg-row data-dag="([a-z_]+)" data-rank="" data-kind="([a-z_&-]+)" data-state="([a-z]+)" data-milestone="([^"]*)"', page)
    assert "data-dg-advice" not in page  # catalogue sans dépendances entre ressources : aucun ordre conseillé (test suivant)
    assert [r[0] for r in rows] == [e.dag_id for e in found] and rows[3] == ("demo_tl_visit_histo", "transform_and_load", "ko", J4)
    assert page.count('name="dag_id" value="demo_tl_visit_histo" form="dg-chain"') == 1  # sa case : enchaînement, dans l'ordre des coches
    assert page.count('hx-post="/actions/injection/client-demo" hx-target="next .dag-out" hx-disabled-elt="find button" data-dag-form') == 6 and page.count('name="padoa_env" value="recette"') == 7
    assert 'id="dg-chain" class="dg-chain" hx-post="/actions/chaine/client-demo"' in page and '/static/dags.js' in page
    chain = re.search(r'<form id="dg-chain"[^>]*>', page)[0]
    assert "hx-confirm" not in chain and 'hx-disabled-elt="find [data-dg-go]"' in chain  # un clic lance ; un double clic, une seule fois
    assert 'data-dg-facet="state" data-value="ko"' in page and 'data-dg-facet="milestone" data-value=""' in page
    assert 'data-view="dags.stack:snap"' in page and "branche" not in page.split("dg-source", 1)[1].split("</span>", 1)[0]  # catalogue du dépôt : pas de branche
    c.cookies.set("jarvis_vues", "dags.stack:snap")  # la stack choisie est gardée
    assert f'href="{FICHE}/dags?stack=snap" class="active"' in c.get(f"{FICHE}/dags").text
    assert 'class="active" data-view="dags.stack:integration"' in c.get(f"{FICHE}/dags?stack=integration").text
    assert 'class="active" data-view="dags.stack:recette"' in c.get(f"{FICHE}/dags?stack=prod").text  # jamais la prod d'ici
    detail = c.get(f"{FICHE}/dags/detail", params={"dag_id": "demo_tl_visit_histo", "stack": "snap"}).text
    assert "En échec" in detail and detail.count(f'href="{FICHE}/carte/suivi/') == 2 and detail.count("data-ticket>") == 2 and detail.index("suivi/31") < detail.index("suivi/30")
    assert "Lancer seul sur snap" in detail and 'name="padoa_env" value="snap"' in detail and J4 in detail
    never = c.get(f"{FICHE}/dags/detail", params={"dag_id": "demo_ced"}).text
    assert "Jamais lancé depuis Jarvis." in never and "Lancer seul sur integration" in never
    assert c.get(f"{FICHE}/dags/detail", params={"dag_id": "inconnu"}).status_code == 404
    # Sans Airflow, la page le dit. Airflow lu : l'état vient de lui, y compris pour un DAG jamais lancé d'ici ; la page
    # le relit en direct, et l'écran du client annonce les DAGs en cours (bouton de la ligne, colonne « En cours »).
    assert "États d'après Jarvis seulement" in c.get(f"{FICHE}/dags").text
    seen = {"demo_etl_site": {"state": "success", "run_id": "m1", "env": "snap"}, "demo_etl_firm": {"state": "running", "run_id": "m2", "env": "snap"}}
    monkeypatch.setattr(main, "airflow", SimpleNamespace(last_runs=lambda ids: seen, base_url="", live=False))
    states = c.get(f"{FICHE}/dags/etats").json()
    assert (states["demo_etl_site"][0], states["demo_etl_firm"][0], states["demo_ced"][0]) == ("ok", "run", "none")
    assert "success, sur snap" in states["demo_etl_site"][1]
    live = c.get(f"{FICHE}/dags").text
    assert f'data-states="{FICHE}/dags/etats?stack=' in live and "États d'après Jarvis seulement" not in live and "Réussi, incomplet" in live
    screen = c.get(f"{FICHE}?etape=construction").text
    # La ligne de firm : « En cours », à suivre, à la place de « Lancer » ; les autres se lancent. La liste relue le dit seule.
    going = lambda html: re.findall(r'class="ck-going" href="[^"]+" aria-label="En cours : ([a-z_ ]+)"', html)
    reread = f"{FICHE}/a-faire/injections?etape=construction&jalon=toutes"
    assert "firm" in going(column(c.get(f"{FICHE}?etape=construction&jalon=toutes").text, "injections")) and "firm" in going(c.get(reread).text)
    launchable = LAUNCHED.findall(c.get(reread).text)
    assert launchable and "firm" not in launchable and "/static/cockpit.js" in screen
    seen["demo_etl_firm"]["state"] = "success"  # le DAG finit : la relecture rend « Lancer » à sa ligne
    assert "firm" not in going(c.get(reread).text) and "firm" in LAUNCHED.findall(c.get(reread).text)
    seen["demo_etl_firm"]["state"] = "running"
    assert 'title="demo_etl_firm"' in column(screen, "en_cours") and "lancé hors de Jarvis" in column(screen, "en_cours")
    old = TestClient(app).get(f"{FICHE}/dags", follow_redirects=False)  # l'interface d'avant garde son onglet Injections
    assert old.status_code == 307 and old.headers["location"] == f"{FICHE}/injections"
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: [])
    monkeypatch.setattr(main.dag_catalogue, "ced_for", lambda customers, path=None: [])
    assert "Aucun DAG au catalogue pour Client Démo" in c.get(f"{FICHE}/dags").text


ME = "Alex Martin"  # u-alex dans demo/notion/utilisateurs.json : responsable d'un ticket et d'un retour de Client Démo


def test_exchanges_are_read_from_the_fiche_with_their_ticket_and_owners(demo_today):
    d = main.fiches.get_deployment("client-demo")
    assert [(x.retour_type, x.parent_ref, x.owners, x.group) for x in d.exchanges] == [
        ("Retour CDP", "0A0001", [], "todo"), ("Demande inté", "0A0001", ["Alex Martin"], "in_progress"), ("Retour CDP", "0A0001", ["Sam Durand"], "done")]
    assert d.ticket("0A0001").title == "Préparer la recette 2" and [x.group for x in d.exchanges_on("0A0001")] == ["todo", "in_progress", "done"]
    assert d.exchanges_on("") == [] and d.ticket("") is None


def test_sync_keeps_the_exchange_type_its_ticket_and_its_owners():
    from jarvis.sync_notion import _action
    parent = "https://www.notion.so/Reprise-cafe-" + "0" * 26 + "0a0001"  # un titre qui finit en lettres hexadécimales
    by_sql = _action({"intitule": "Retour", "url": "https://www.notion.so/x-" + "0" * 26 + "0b0001", "type_retour_inte": "Retour CDP",
                      "parent": f'["{parent}"]', "responsables": '["user://u-alex"]'})
    assert (by_sql["retour_type"], by_sql["parent_ref"], by_sql["owners"]) == ("Retour CDP", "0A0001", ["u-alex"])
    by_api = _action({"intitule": "Retour", "url": "", "type_retour_inte": "Demande inté", "parent": "0" * 26 + "0a0001", "responsables": None})
    assert (by_api["retour_type"], by_api["parent_ref"], by_api["owners"]) == ("Demande inté", "0A0001", [])
    plain = _action({"intitule": "Action", "url": ""})
    assert (plain["retour_type"], plain["parent_ref"], plain["owners"]) == ("", "", [])


def test_exchanges_show_under_their_ticket_and_on_its_window(demo_today, monkeypatch):
    monkeypatch.setenv("JARVIS_NOTION_ME", ME)
    c = in_cockpit()
    todo = column(c.get(f"{FICHE}?etape=construction&qui=tous").text, "a_faire")
    rows = re.findall(r'<li class="(ck-strip(?: is-kid)?)"[^>]*>.*?<a data-ticket href="[^"]+" title="[^"]+">([^<]+)</a>', todo, re.S)
    at = rows.index(("ck-strip", "Préparer la recette 2"))
    assert rows[at + 1:at + 3] == [("ck-strip is-kid", "Les visites annulées gardent-elles leur type ?"), ("ck-strip is-kid", "Liste des centres fermés à confirmer")]
    assert "Format des dates" not in todo  # un retour terminé ne s'affiche plus sous son ticket
    assert todo.count("à prendre") == 1 and "En cours · Alex Martin" in todo  # qui s'en occupe
    recette = column(c.get(f"{FICHE}?qui=tous").text, "a_faire")  # la même liste en recette
    assert "Préparer la recette 2" in recette and "Les visites annulées" in recette
    ticket = c.get(f"{FICHE}/ticket/action/0A0001", headers={"HX-Request": "true"}).text
    assert "Échanges inté ↔ delivery" in ticket and "2 sur 3 à traiter" in ticket and "Format des dates" in ticket
    assert '<span class="badge g-done">Retour CDP</span>' in ticket and "ck-kind" not in ticket  # lisible sans cockpit.css (ancienne interface)
    child = c.get(f"{FICHE}/ticket/action/0B0001", headers={"HX-Request": "true"}).text
    assert "Type d'échange" in child and "Sur le ticket" in child and f'href="{FICHE}/ticket/action/0A0001">Préparer la recette 2' in child


def test_me_filter_keeps_only_what_waits_for_me_and_is_remembered(demo_today, monkeypatch):
    monkeypatch.setenv("JARVIS_NOTION_ME", ME)
    c = in_cockpit()
    page = c.get(f"{FICHE}?qui=moi")
    recette = column(page.text, "a_faire")
    assert "R-02" in recette and "R-03" not in recette  # R-02 est à Alex, R-03 à Sam
    assert f'href="{FICHE}?qui=moi&amp;jalon=toutes" class="active" data-view="cockpit.qui:moi"' in page.text  # filters.js note le choix au clic
    assert f'href="{FICHE}?qui=moi&amp;jalon=toutes" class="" data-view' in c.get(FICHE).text  # sans choix gardé : tout le monde
    c.cookies.set("jarvis_vues", "cockpit.qui:moi")  # le choix gardé par le navigateur vaut pour les fiches suivantes
    assert f'href="{FICHE}?qui=moi&amp;jalon=toutes" class="active"' in c.get(FICHE).text and "R-03" not in column(c.get(FICHE).text, "a_faire")
    todo = column(c.get(f"{FICHE}?etape=construction").text, "a_faire")
    assert "Préparer la recette 2" in todo and "Volume de documents CED" not in todo  # mon ticket et ses retours, pas celui d'un collègue
    everyone = column(c.get(f"{FICHE}?etape=construction&qui=tous").text, "a_faire")
    assert "Volume de documents CED" in everyone and "Mapping des codes AMT" not in everyone  # les cartes inté seulement, pas celle des OPS
    left = lambda who: column(c.get(f"{FICHE}?etape=apres&qui={who}").text, "a_faire")
    assert "R-03" in left("tous") and "R-03" not in left("moi") and "R-02" in left("moi")  # « Moi » vaut aussi pour « Reste ouvert »
    blocked = lambda who: column(c.get(f"{FICHE}?etape=mise-en-production&qui={who}").text, "a_faire")
    assert "Volume de documents CED" in blocked("tous") and "Volume de documents CED" not in blocked("moi")


def test_tickets_and_injection_lines_follow_the_open_exchanges_and_the_me_filter():
    page = lambda n: f"https://www.notion.so/x-{n:032x}"
    card = lambda title, n, **more: Action(title=title, notion_url=page(n), **more)
    d = Deployment(slug="x", client="X", software="Logiciel", actions=[
        card("Cadrer", 1, status="En cours", owners=["Sam Durand"]), card("Clos", 2, status="Terminé"), card("Plus tard", 3),
        card("Injection firm", 4, injection=True, resources=["firm"], owners=["Sam Durand"]),
        card("Injection visites", 5, injection=True, resources=["visit_histo"], owners=[ME]),
        card("Question sur le ticket clos", 6, retour_type="Demande inté", parent_ref="000002"),
        card("Retour pris par Sam", 7, retour_type="Retour CDP", parent_ref="000001", owners=["Sam Durand"]),
        card("Retour fermé", 8, retour_type="Retour CDP", parent_ref="000003", status="Terminé"),
        card("Retour sur l'injection", 9, retour_type="Retour CDP", parent_ref="000004")])
    titles = lambda rows: [a.title for a in rows]
    everyone, mine = cockpit.exchanges_by_ticket(d), cockpit.exchanges_by_ticket(d, ME)
    assert {ref: titles(found) for ref, found in everyone.items()} == {
        "000002": ["Question sur le ticket clos"], "000001": ["Retour pris par Sam"], "000004": ["Retour sur l'injection"]}
    assert mine == {}  # ni à moi, ni sous une carte à moi : même ceux que personne n'a pris
    assert titles(cockpit.tickets(d, everyone)) == ["Cadrer", "Clos"]  # un ticket clos reste tant qu'un retour l'attend ; ni injection ni retour
    assert cockpit.tickets(d, mine, ME) == []
    sam = cockpit.exchanges_by_ticket(d, "Sam Durand")  # ses cartes gardent toutes leurs sous-tâches
    assert {ref: titles(found) for ref, found in sam.items()} == {"000001": ["Retour pris par Sam"], "000004": ["Retour sur l'injection"]}
    assert titles(cockpit.tickets(d, sam, "Sam Durand")) == ["Cadrer"]
    teams = Deployment(slug="x", client="X", software="Logiciel", actions=[  # « À traiter » : les cartes de l'équipe inté seulement
        card("Requête inté", 11, status="En cours", teams=["INTE"]), card("Paramétrage OPS", 12, status="En cours", teams=["OPS"]),
        card("Sans équipe", 13, status="En cours"), card("Inté et OPS", 14, status="En cours", teams=["INTE", "OPS"]),
        card("Ticket OPS avec retour", 15, status="En cours", teams=["OPS"]), card("Question", 16, retour_type="Demande inté", parent_ref="00000F")])
    assert sorted(titles(cockpit.tickets(teams, cockpit.exchanges_by_ticket(teams)))) == ["Inté et OPS", "Requête inté", "Ticket OPS avec retour"]
    lines = lambda found: [(b["label"], titles(waiting)) for b, waiting in cockpit.injection_lines(d, found)]
    assert lines(everyone) == [("firm", ["Retour sur l'injection"]), ("visit_histo", [])]


def test_the_me_button_is_always_a_filter(demo_today, monkeypatch):
    monkeypatch.delenv("JARVIS_NOTION_ME", raising=False)
    c = in_cockpit()
    button = lambda html: re.search(r'<a href="([^"]+)"[^>]*data-view="cockpit.qui:moi"', html)[1]
    screen = lambda: c.get(f"{FICHE}?etape=construction&qui=moi").text
    todo = lambda: screen().split('id="ck-next-actions"')[1].split('id="ck-next-injections"')[0]
    assert button(c.get(FICHE).text).startswith(f"{FICHE}?")
    assert "Renseigner mon nom" in screen() and "Préparer la recette 2" not in todo()  # pas reconnu : rien n'est à moi, et l'écran dit pourquoi
    assert "Renseigner mon nom" in c.get(f"{FICHE}?etape=mise-en-production&qui=moi").text and "Renseigner mon nom" not in c.get(f"{FICHE}?qui=tous").text
    monkeypatch.setattr(main.fiches, "users", lambda: {"u1": ME, "u2": "Sam Petit"})
    monkeypatch.setattr(main, "_git_email", lambda: "alex.m@exemple.fr")
    assert main._me() == ME and "Préparer la recette 2" in todo() and "Renseigner mon nom" not in screen()
    monkeypatch.setenv("JARVIS_NOTION_ME", "Sam Petit")  # le réglage l'emporte
    assert main._me() == "Sam Petit"


@pytest.mark.parametrize("email, found", [
    ("alex.martin@exemple.fr", "Alex Martin"), ("alex.m@exemple.fr", "Alex Martin"), ("Helene.D@exemple.fr", "Hélène Durand"), ("jean-paul.r@exemple.fr", "Jean-Paul Roy"),
    ("sam.p@exemple.fr", ""),  # deux personnes possibles : personne
    ("alex.mart@exemple.fr", ""), ("jean.p@exemple.fr", ""),  # un nom qui commence pareil, un prénom composé : quelqu'un d'autre
    ("alex@exemple.fr", ""), ("inconnu.x@exemple.fr", ""), ("1234+alex@users.noreply.github.com", ""), ("", "")])
def test_a_work_address_names_one_person_or_nobody(email, found):
    assert cockpit.person_of(email, ["Alex Martin", "Hélène Durand", "Jean-Paul Roy", "Sam Petit", "Sam Pradel"]) == found


def test_my_todo_panel_lists_what_waits_for_me(demo_today, monkeypatch):
    monkeypatch.setenv("JARVIS_NOTION_ME", ME)
    c = in_cockpit()
    page = c.get(FICHE).text
    assert 'data-todo-open' in page and '<span class="ck-count-badge">3</span>' in page and 'id="todo-body" hx-get="/ma-todo?client=client-demo"' in page
    panel = c.get("/ma-todo", params={"client": "client-demo"}).text
    exchanges, actions = panel.split("Retours inté ↔ delivery", 1)[1].split("Actions client", 1)
    assert "Les visites annulées" in exchanges and "Liste des centres fermés" in exchanges and "Format des dates" not in exchanges
    assert "sur « Préparer la recette 2 »" in exchanges and "à prendre" in exchanges and "Client Démo ·" not in exchanges  # un seul client : pas de nom
    assert "Préparer la recette 2" in actions.split("Actions BAU inté", 1)[0] and "Mapping des codes AMT" not in actions
    assert_cards_open(c, panel)
    everywhere = c.get("/ma-todo").text
    assert "Client Démo ·" in everywhere and 'class="active">Tous les clients 3' in everywhere and "Vérifier mon nom" not in everywhere
    monkeypatch.setenv("JARVIS_NOTION_ME", "Alex Martni")  # une faute de frappe : personne ne porte ce nom, la todo le dit
    assert "Aucune personne lue dans Notion ne s'appelle « Alex Martni »" in c.get("/ma-todo").text
    monkeypatch.delenv("JARVIS_NOTION_ME")
    nobody = c.get("/ma-todo").text
    assert "Renseigner mon nom" in nobody and "Les visites annulées" in nobody and "Liste des centres fermés" not in nobody  # seul le retour sans responsable


def test_old_interface_has_no_todo_panel():
    page = TestClient(app).get(f"{FICHE}/synthese").text
    assert "data-todo-open" not in page and 'id="todo"' not in page and "todo.js" not in page


def test_the_state_of_a_dag_comes_from_airflow_and_a_green_run_with_failed_tasks_is_not_called_a_failure(demo_today, monkeypatch):
    """Page « Tous les DAGs » : Airflow dit l'état du dernier run de chaque DAG, lancé de Jarvis ou non. Un run vert dont le
    suivi de Jarvis a relevé des tâches en échec est « Réussi, incomplet », pas « En échec ». Sans Airflow, les suivis seuls."""
    incomplete = replace(watch(1, 0, "en échec ou incomplet"), dag_id="d_emp", run_id="r1", summary="⚠️ etl vert mais incomplet : 25 tâche(s) en échec ou bloquée(s)")
    failed = replace(watch(2, 0, "en échec ou incomplet"), dag_id="d_emp", run_id="r0", summary="❌ etl en échec")
    entry = lambda runs, airflow: dag_page.DagEntry("d_emp", "demo", "etl", "employee", ("employee",), runs=runs, airflow=airflow)
    assert entry([incomplete], {"state": "success", "run_id": "r1", "env": "integration"}).state == "warn"
    assert "25 tâche(s)" in entry([incomplete], {"state": "success", "run_id": "r1"}).state_note
    assert entry([incomplete], {"state": "success", "run_id": "r2"}).state == "ok"  # relancé depuis, hors de Jarvis : vert
    assert entry([], {"state": "success", "run_id": "x", "env": "snap"}).state == "ok"  # jamais lancé d'ici, réussi dans Airflow
    assert "success, sur snap" in entry([], {"state": "success", "run_id": "x", "env": "snap"}).state_note
    assert entry([failed], {"state": "running", "run_id": "r9"}).state == "run" and entry([], {"state": "queued"}).state == "run"
    assert entry([], {"state": "failed"}).state == "ko" and entry([incomplete], {}).state == "none"  # aucun run dans Airflow
    assert entry([incomplete], None).state == "warn" and entry([failed], None).state == "ko" and entry([], None).state == "none"  # Airflow pas lu



def test_the_last_run_of_every_dag_is_read_from_airflow_in_batches_and_kept_a_few_seconds():
    import httpx

    from jarvis.sources import airflow as airflow_source
    from jarvis.sources.airflow import AirflowSource
    calls = []

    def api(request):
        if request.url.path == "/auth/token":
            return httpx.Response(201, json={"access_token": "jeton"})
        body = __import__("json").loads(request.content)
        calls.append(body)
        runs = [{"dag_id": "a", "dag_run_id": "a2", "state": "success", "conf": {"padoa_env": "snap"}, "start_date": "2026-12-29T08:00:00Z"},
                {"dag_id": "a", "dag_run_id": "a1", "state": "failed", "conf": {}},
                {"dag_id": "b", "dag_run_id": "b1", "state": "running", "conf": None}]
        return httpx.Response(200, json={"dag_runs": runs if body["page_offset"] == 0 else []})

    source = AirflowSource("http://airflow.test", "u", "p", transport=httpx.MockTransport(api))
    found = source.last_runs(["b", "a", "c"])
    assert found == {"a": {"state": "success", "run_id": "a2", "env": "snap", "at": "2026-12-29T08:00:00Z"}, "b": {"state": "running", "run_id": "b1", "env": "", "at": ""}}  # le plus récent de chacun
    assert calls[0]["dag_ids"] == ["a", "b", "c"] and calls[0]["order_by"] == "-run_after" and calls[0]["page_limit"] == airflow_source.RUNS_PAGE
    assert source.last_runs(["a", "b", "c"]) is found and len(calls) == 1  # gardé quelques secondes : pas de nouvel appel
    assert AirflowSource("", "", "").last_runs(["a"]) is None and source.last_runs([]) is None  # non configuré, ou rien à lire
    tried = []
    down = AirflowSource("http://airflow.test", "u", "p", transport=httpx.MockTransport(lambda r: tried.append(r.url.path) or httpx.Response(503)))
    assert down.last_runs(["a"]) is None and (once := len(tried)) and down.last_runs(["a"]) is None and len(tried) == once  # injoignable : None, gardé aussi pour ne pas ralentir chaque page


# ------------------------------------------------------------ Réparation automatique d'un enchaînement (« Réparer seul »)
def test_the_error_sheet_is_masked_and_the_repair_agent_is_told_where_to_stop(tmp_path):
    from pathlib import Path

    from jarvis import dag_errors, dag_repair, log_mask
    air = SimpleNamespace(  # l'API d'Airflow, remplacée : un log inventé, avec des données piégées
        tis=lambda dag, run: [{"task_id": "transform_firm", "state": "failed", "try_number": 2}, {"task_id": "load_firm", "state": "upstream_failed", "try_number": 0}],
        ti_log=lambda dag, run, ti: "[2026-12-18, 10:42:05 UTC] {python.py:201} ERROR - doublon sur MAT00417 suivie par Lenoir\nTraceback (most recent call last):\nKeyError: 'colonne_absente'",
        classify=lambda log: ("fatal", log), ti_label=lambda ti: ti["task_id"])
    sheet, own = dag_errors.error_sheet("demo_etl_firm", "run-1", log_mask.Vocabulary(), air)
    assert own == {"# Erreurs de demo_etl_firm · run run-1", "## Tâche transform_firm · tentative 2 · échec fatal", "1 tâche(s) en échec."}  # ses seules lignes à lui
    assert "# Erreurs de demo_etl_firm · run run-1" in sheet and "## Tâche transform_firm · tentative 2 · échec fatal" in sheet and "1 tâche(s) en échec." in sheet
    assert "MAT00417" not in sheet and "Lenoir" not in sheet and "colonne_absente" not in sheet  # sans vocabulaire du dépôt, même la clé est masquée
    assert "Traceback (most recent call last):" in sheet and "KeyError: '⟨texte#" in sheet and "[2026-12-18, 10:42:05 UTC] {python.py:201} ERROR" in sheet
    assert dag_errors.error_sheet("demo_etl_firm", "run-1", log_mask.Vocabulary(), SimpleNamespace(tis=lambda dag, run: [])) == ("", frozenset())  # aucune tâche en échec : pas de fiche
    # la garde avant écriture contrôle tout sauf ces lignes-là, à l'identique : une ligne de log « > … » n'y échappe pas
    assert dag_errors._write(tmp_path / "masque" / "ok.md", sheet, log_mask.Vocabulary(), own=own)
    assert not dag_errors._write(tmp_path / "masque" / "non.md", sheet + "\n> Dupont Jean 0612345678", log_mask.Vocabulary(), own=own)
    assert not (tmp_path / "masque" / "non.md").exists()
    report = tmp_path / "rapport.md"  # un rapport de fin : masqué dans un dossier à part, jamais écrit s'il n'existe pas
    report.write_text("### Mappings manquants (1 valeurs)\n**MAPPING_X** · 1 valeurs · volumétrie 7\n\"Lenoir Camille\"\t7\n", encoding="utf-8")
    out = dag_errors.masked_report_path(tmp_path, "demo_etl_firm", "run-1")
    assert dag_errors.mask_report(report, out, log_mask.Vocabulary()) and out.parent.name == "masque" and "Lenoir" not in out.read_text(encoding="utf-8")
    assert not dag_errors.mask_report(tmp_path / "absent.md", tmp_path / "masque" / "x.md", log_mask.Vocabulary())

    assert dag_repair.outcome("Cause trouvée.\n\nRÉPARATION : corrigé — clé absente du mapping du client.") == ("corrigé", "clé absente du mapping du client")
    assert dag_repair.outcome("…\n**RÉPARATION : à valider** — toucher src/lib/steps/load.py") == ("à valider", "toucher src/lib/steps/load.py")
    assert dag_repair.outcome("…\n**RÉPARATION :** corrigé — mapping complété.") == ("corrigé", "mapping complété")  # gras fermé avant le mot
    assert dag_repair.outcome("RÉPARATION : passager — relancer suffit\nEn fait non, voici pourquoi.")[0] == "à valider"  # pas en dernière ligne : ne compte pas
    twice = dag_repair.outcome("RÉPARATION : question — quelle valeur ?\nRÉPARATION : corrigé — si tu réponds oui")
    assert twice == ("à valider", "l'agent a conclu plusieurs fois : relis son compte rendu")
    assert dag_repair.outcome("J'ai regardé.")[0] == "à valider" and dag_repair.outcome(None)[0] == "à valider"  # sans conclusion : à toi de voir
    files = ["src/mappings/software/pulse/demo/mappings_firm.py", "tests/src/lib/components/pulse/demo/test_firm.py", "src/lib/steps/load.py"]
    assert dag_repair.shared(files, ["demo"]) == ["src/lib/steps/load.py"] and dag_repair.shared(files[:2], ["demo"]) == []
    # le nom du client doit être un dossier du chemin ou un mot du nom du fichier, pas un morceau d'un autre mot
    short = ["dags/dags_baserow_export.py", "dags/dag_builder/dags_test_spec_base.py", "src/mappings/software/x/bas/m.py", "src/m/mappings_bas_firm.py"]
    assert dag_repair.shared(short, ["bas"]) == short[:2] and dag_repair.shared(["dags/dags_tamia.py", "src/x/amiem/a.py", "sql/family_history.sql"], ["ami"]) != []
    assert dag_repair.shared(["src/customers/acme-uegar/x.py", "src/customers/acme_uegar/y.py"], ["acme-uegar"]) == [] and dag_repair.shared(files, []) == files
    assert dag_repair.blocked("main") and dag_repair.blocked("master") and dag_repair.blocked("") and dag_repair.blocked("demo-jalon-3") == ""
    d = replace(main.fiches.get_deployment("client-demo"), orchestrator=["demo"])
    brief = dag_repair.brief(d, "demo_etl_firm", "snap", "demo-jalon-3", 1, Path("/etat/masque/a.erreurs.md"), None, 9)
    for said in ("tentative 1 sur 2", "/etat/masque/a.erreurs.md", "Ne lis pas les logs d'Airflow", "Ne pousse rien", "code partagé", "choix métier",
                 "Committe sur la branche demo-jalon-3", "RÉPARATION : corrigé —", "RÉPARATION : question —", "Ne lance aucun DAG"):
        assert said in brief, said
    grants = dag_repair.grants(tmp_path)  # lire les fichiers masqués, regarder et committer : ni pousser, ni lire les rapports bruts
    assert grants[0] == f"Read(/{tmp_path / 'masque'}/**)" and "Bash(git commit *)" in grants and not any("push" in g or "/air/" in g or "git log" in g for g in grants)
    for refused in ("Read(logs/**)", "Bash(git push *)", "Bash(git checkout *)", "Bash(git diff --no-index *)", "Bash(git * --output*)", "Bash(airflow *)"):
        assert refused in dag_repair.DENIED, refused  # interdit, même si on le lui autorise dans la discussion


def test_jarvis_relaunches_a_repaired_dag_only_for_a_committed_fix_in_client_files(demo_today, monkeypatch, tmp_path):
    from jarvis.sources import ActionResult
    from jarvis.sources.dag_chain import ChainRunner, Step
    d = replace(main.fiches.get_deployment("client-demo"), orchestrator=["demo"])
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d)
    agent = AgentRun(id=61, slug="_libre", client="Libre", subject="Réparer", branch="", prompt="", started_at=datetime(2026, 11, 12, 9, 0), status="terminé",
                     about="client-demo", category="réparation DAG", title="Réparer demo_etl_firm · Client Démo", summary="Cause trouvée.\n\nRÉPARATION : corrigé — mapping complété.")
    step = Step("demo_etl_firm", status="en réparation", repairs=1, repair_run=61, repair_base="abc")
    committed, loose, on_branch = {}, {"v": []}, {"v": "demo-jalon-3"}
    monkeypatch.setattr(main.dag_repair, "committed_files", lambda repo, since: committed[since])
    monkeypatch.setattr(main.dag_repair, "uncommitted_changes", lambda repo, before: loose["v"])
    monkeypatch.setattr(main.dag_repair, "branch", lambda repo: on_branch["v"])
    monkeypatch.setattr(main, "_repair_starts", {61: ("demo-jalon-3", {})})  # l'état du clone relevé au départ de la réparation
    client_file = "src/mappings/software/pulse/demo/mappings_firm.py"
    committed["abc"] = [client_file]
    assert main._repair_verdict(agent, step, ["demo"]) == (True, "corrigé dans 1 fichier(s) du client : mapping complété")
    committed["abc"] = []  # « corrigé » sans commit : Jarvis ne le croit pas sur parole
    assert main._repair_verdict(agent, step, ["demo"]) == (False, "correctif annoncé, mais rien n'est commité : mapping complété")
    committed["abc"] = [client_file, "src/lib/steps/load.py"]
    relaunch, note = main._repair_verdict(agent, step, ["demo"])
    assert not relaunch and "code partagé touché, à valider avant de relancer : src/lib/steps/load.py" in note
    # l'Airflow local exécute le clone tel qu'il est : une modification non commitée compte, même à côté d'un commit propre
    committed["abc"], loose["v"] = [client_file], ["src/lib/steps/load.py"]
    assert main._repair_verdict(agent, step, ["demo"]) == (False, "des modifications ne sont pas commitées (src/lib/steps/load.py) : mapping complété")
    transient = replace(agent, summary="RÉPARATION : passager — délai dépassé côté base")
    relaunch, note = main._repair_verdict(transient, step, ["demo"])  # « passager », mais des fichiers ont changé : pas de relance
    assert not relaunch and "« passager » annoncé, mais des fichiers ont changé" in note
    committed["abc"], loose["v"] = [], []
    assert main._repair_verdict(transient, step, ["demo"])[0] is True
    assert main._repair_verdict(replace(agent, summary="RÉPARATION : question — quelle valeur pour ce libellé ?"), step, ["demo"]) == (False, "question : quelle valeur pour ce libellé ?")
    assert main._repair_verdict(replace(agent, status="échec"), step, ["demo"])[0] is False
    committed["abc"], on_branch["v"] = [client_file], "main"  # le clone a changé de branche entre-temps
    assert "le clone a changé de branche pendant la réparation (demo-jalon-3 → main)" in main._repair_verdict(agent, step, ["demo"])[1]
    on_branch["v"] = "demo-jalon-3"
    relaunch, note = main._repair_verdict(replace(agent, id=62), step, ["demo"])  # aucun relevé de départ (Jarvis relancé entre-temps)
    assert not relaunch and "Jarvis a été relancé pendant la réparation" in note

    # le départ d'une réparation : jamais sur une branche principale, jamais sans fiche d'erreur ; sinon un agent, avec le droit de modifier
    chain, watch = SimpleNamespace(slug="client-demo", padoa_env="snap", id=9), SimpleNamespace(dag_id="demo_etl_firm", run_id="run-1", status="en échec ou incomplet", summary="")
    monkeypatch.setattr(main.claude, "problem", lambda: None)
    monkeypatch.setattr(main.dag_source, "current", lambda: SimpleNamespace(label="main", version="x"))
    assert main._start_repair(chain, step, watch) == (None, "", "le clone est sur main : ni correctif automatique ni envoi sur une branche principale")
    monkeypatch.setattr(main.dag_source, "current", lambda: SimpleNamespace(label="demo-jalon-3", version="x"))
    monkeypatch.setattr(main.dag_repair, "prepare", lambda *a: (None, None))
    assert "pas de fiche d'erreur" in main._start_repair(chain, step, watch)[2]
    assert "pas sur un échec du DAG" in main._start_repair(chain, step, replace_ns(watch, status="Airflow injoignable"))[2]
    monkeypatch.setattr(main.dag_repair, "prepare", lambda *a: (tmp_path / "masque" / "a.erreurs.md", None))
    monkeypatch.setattr(main.dag_repair, "head", lambda repo: "abc")
    monkeypatch.setattr(main.dag_repair, "dirty_state", lambda repo: {"notes.txt": "e3b0"})
    stopped_meanwhile = replace(step, status="réparation abandonnée")  # arrêtée pendant l'écriture de la fiche : aucun agent ne part
    assert main._start_repair(chain, stopped_meanwhile, watch) == (None, "", "l'enchaînement a été arrêté pendant la préparation")
    asked = []
    monkeypatch.setattr(main.claude, "launch_about", lambda *args, **more: asked.append((args, more)) or ActionResult(True, "Agent #61 ouvert.", False, "61"))
    assert main._start_repair(chain, step, watch) == (61, "abc", "")
    (brief, title, about, category, grants), more = asked[0]
    assert (title, about, category) == ("Réparer demo_etl_firm · Client Démo", "client-demo", "réparation DAG")
    assert more == {"edits": True, "denied": main.dag_repair.DENIED, "forbid": main.dag_repair.NOT_KEPT}
    assert main._repair_starts[61] == ("demo-jalon-3", {"notes.txt": "e3b0"})  # branche et modifications en cours, relevées avant l'agent
    assert str(tmp_path / "masque" / "a.erreurs.md") in brief and "branche demo-jalon-3" in brief and grants[0].startswith("Read(/") and "/masque/**)" in grants[0]

    # la fin de l'agent : le DAG repart et la chaîne continue ; elle n'apparaît pas sur la page Claude
    launched = []
    def launch(dag_id, padoa_env, slug, card):
        launched.append(dag_id)
        return SimpleNamespace(ok=True, message="lancé"), SimpleNamespace(id=len(launched), status="suivi en cours", summary="", running=True)
    runner = ChainRunner(tmp_path / "chaines.json", launch, repairer=lambda chain, step, watch: (61, "abc", ""))
    monkeypatch.setattr(main, "dag_chains", runner)
    running = runner.start("client-demo", "Client Démo", "snap", ["demo_etl_firm", "demo_etl_site"], repair=True)
    runner.watch_ended(SimpleNamespace(id=1, status="en échec ou incomplet", summary="Tâche transform en échec.", running=False))
    monkeypatch.setattr(main.claude, "runs", [replace(agent, status="en cours")])
    c = in_cockpit()
    column_now = column(c.get(FICHE).text, "en_cours")  # la chaîne attend son agent : on le voit, et on ouvre sa carte
    assert "firm en réparation, puis 1 autre" in column_now and "Réparation 1 sur 2 · un agent cherche la cause" in column_now
    assert f'href="{FICHE}/carte/agent/61"' in column_now and "répare seul" in column_now
    assert "Réparer demo_etl_firm" not in c.get("/claude").text
    committed["abc"] = [client_file]
    main._agent_ended(agent)
    assert launched == ["demo_etl_firm", "demo_etl_firm"] and running.running and running.steps[0].status == "en cours"
    assert 61 not in main._repair_starts  # le relevé de départ a servi
    main._agent_ended(agent)  # la même fin vue deux fois : rien de plus
    assert len(launched) == 2

    # réparation non concluante : la chaîne s'arrête, mise en avant, avec « Relancer et continuer » et « Passer outre »
    runner.watch_ended(SimpleNamespace(id=2, status="en échec ou incomplet", summary="Toujours en échec.", running=False))
    committed["abc"] = ["src/lib/steps/load.py"]
    main._repair_starts[61] = ("demo-jalon-3", {})
    main._agent_ended(agent)
    assert not running.running and running.to_validate
    stopped = column(c.get(FICHE).text, "a_faire")
    assert "<small>Enchaînement</small><strong>#1</strong>" in stopped and "firm sur snap" in stopped and "réparation à valider" in stopped and "code partagé touché" in stopped and "reste : demo_etl_site" in stopped
    assert 'hx-post="/agents/chaines/1/relancer"' in stopped and "Relancer et continuer" in stopped and 'hx-post="/agents/chaines/1/continuer"' in stopped and "Passer outre" in stopped
    assert "reparti sur snap : demo_etl_firm relancé" in c.post("/agents/chaines/1/relancer").text and launched[-1] == "demo_etl_firm" and running.running
    assert c.post("/agents/chaines/99/relancer").status_code == 404


def test_preparing_a_repair_runs_the_masking_apart_and_never_reuses_an_old_sheet(tmp_path):
    """dag_repair.prepare : la fiche est écrite par un processus à part (accès à Airflow du suivi) ; celle d'un essai d'avant
    est d'abord supprimée, et sans fiche écrite il n'y a pas de réparation."""
    import sys

    from jarvis import dag_errors, dag_repair
    sheet = dag_errors.sheet_path(tmp_path, "demo_etl_firm", "run-1")
    sheet.parent.mkdir(parents=True)
    sheet.write_text("fiche d'un essai précédent", encoding="utf-8")
    silent = [sys.executable, "-c", "pass"]  # le processus n'écrit rien (Airflow muet) : pas de fiche, surtout pas l'ancienne
    assert dag_repair.prepare("demo_etl_firm", "run-1", tmp_path, tmp_path, {}, silent) == (None, None)
    writer = [sys.executable, "-c", "import os, sys, pathlib; from jarvis import dag_errors; "
              "p = dag_errors.sheet_path(pathlib.Path(os.environ['AIR_STATE_DIR']), sys.argv[1], sys.argv[2]); p.write_text('# Erreurs', encoding='utf-8')"]
    assert dag_repair.prepare("demo_etl_firm", "run-1", tmp_path, tmp_path, {"AIRFLOW_URL": "http://exemple"}, writer) == (sheet, None)
    assert sheet.read_text(encoding="utf-8") == "# Erreurs"


def replace_ns(ns: SimpleNamespace, **more) -> SimpleNamespace:
    return SimpleNamespace(**{**vars(ns), **more})


def test_the_chain_form_offers_to_repair_alone_and_passes_it_on(demo_today, monkeypatch):
    d = replace(main.fiches.get_deployment("client-demo"), orchestrator=["demo"])
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d)
    choices = [DagChoice("demo_etl_firm", "demo", "etl", "", ("firm",)), DagChoice("demo_etl_site", "demo", "etl", "", ("site",))]
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: choices)
    monkeypatch.setattr(main.dag_catalogue, "ced_for", lambda customers, path=None: [])
    monkeypatch.setattr(main.dag_catalogue, "known_dag", lambda customers, dag_id, path=None: True)
    monkeypatch.setattr(main.airflow, "last_runs", lambda dag_ids: None)
    c = in_cockpit()
    page = c.get(f"{FICHE}/dags").text
    assert '<input type="checkbox" name="reparer" value="true"> Réparer seul' in page
    started = []
    chain = SimpleNamespace(id=3, steps=[SimpleNamespace(dag_id="demo_etl_firm", message="")], group="in_progress", status="en cours")
    monkeypatch.setattr(main.dag_chains, "start", lambda slug, client, env, dags, repair=False, without_base=False: started.append(repair) or chain)
    data = {"padoa_env": "snap", "dag_id": ["demo_etl_firm", "demo_etl_site"], "ordre": "demo_etl_firm,demo_etl_site"}
    assert "réparation automatique" not in c.post("/actions/chaine/client-demo", data=data).text
    assert "réparation automatique : un DAG en échec est confié à un agent (2 tentatives au plus), puis relancé" in c.post("/actions/chaine/client-demo", data={**data, "reparer": "true"}).text
    assert started == [False, True]


def test_the_report_of_a_green_dag_is_read_for_non_blocking_errors_the_agent_can_repair(demo_today, monkeypatch, tmp_path):
    """Un DAG vert dont le compte rendu relève des lignes non liées par un lien obligatoire passe par l'agent de réparation,
    avec son rapport de fin masqué (pas de fiche d'erreur : aucune tâche n'a échoué). S'il ne répare rien sans rien toucher,
    l'enchaînement continue."""
    from jarvis import dag_report
    from jarvis.sources import ActionResult
    from jarvis.sources.dag_chain import ChainRunner, Step
    d = replace(main.fiches.get_deployment("client-demo"), orchestrator=["demo"])
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d)
    compare = ("## ✅ x\n\n### Compare and identify\n| resource | in flow only | flow ≠ db | not linked mandatory | not linked optional |\n|---|---:|---:|---:|---:|\n"
               "| visit_histo | 1 204 | – | 12 | 3 |\n| visit_type | 4 | 2 | – | 9 |\n")
    assert dag_report.unlinked_mandatory(compare) == 12 and dag_report.unlinked_mandatory("## ✅ x\n\n### Tâches les plus longues\n") == 0
    reports = {"w1": compare, "w2": "## ✅ x\n\n### Mappings manquants (3 valeurs)\n**MAPPING_X** · 3 valeurs · volumétrie 7\n"}
    monkeypatch.setattr(main.dag_watch, "report", lambda w: reports.get(w.run_id, ""))
    green = lambda run_id: SimpleNamespace(id=1, dag_id="demo_etl_visit_histo", run_id=run_id, status="vert", summary="", running=False)
    assert main._soft_issues(green("w1")) == "12 lignes non liées par un lien obligatoire"
    assert main._soft_issues(green("w2")) == "" and main._soft_issues(green("w3")) == ""  # des mappings manquants seuls, ou pas de rapport : pas d'agent

    # le départ : un rapport de fin masqué suffit, et le brief dit que le DAG est vert
    chain = SimpleNamespace(slug="client-demo", padoa_env="snap", id=9)
    step = Step("demo_etl_visit_histo", status="en réparation", repairs=1, soft=True, message="12 lignes non liées par un lien obligatoire")
    monkeypatch.setattr(main.claude, "problem", lambda: None)
    monkeypatch.setattr(main.dag_source, "current", lambda: SimpleNamespace(label="demo-jalon-3", version="x"))
    monkeypatch.setattr(main.dag_repair, "head", lambda repo: "abc")
    monkeypatch.setattr(main.dag_repair, "dirty_state", lambda repo: {})
    monkeypatch.setattr(main.dag_repair, "prepare", lambda *a: (None, None))
    assert main._start_repair(chain, step, green("w1")) == (None, "", "pas de rapport de fin masqué pour ce run")
    masked = tmp_path / "masque" / "a.rapport.md"
    monkeypatch.setattr(main.dag_repair, "prepare", lambda *a: (None, masked))
    asked = []
    monkeypatch.setattr(main.claude, "launch_about", lambda *args, **more: asked.append(args) or ActionResult(True, "Agent #71 ouvert.", False, "71"))
    assert main._start_repair(chain, step, green("w1")) == (71, "abc", "")
    brief = asked[0][0]
    assert "a fini vert sur snap, mais son compte rendu relève des erreurs non bloquantes : 12 lignes non liées par un lien obligatoire" in brief
    assert str(masked) in brief and "fiche d'erreur" not in brief.split("Ce que tu fais")[0] and "pourquoi ces lignes ne se lient pas" in brief
    failed = SimpleNamespace(id=1, dag_id="demo_etl_visit_histo", run_id="w1", status="en échec ou incomplet", summary="")
    assert "pas sur un échec du DAG" in main._start_repair(chain, step, failed)[2]  # une étape « non bloquante » ne répare qu'un run vert

    # la fin : question sans rien toucher → la chaîne continue ; clone touché → elle s'arrête
    launched = []
    def launch(dag_id, padoa_env, slug, card):
        launched.append(dag_id)
        return SimpleNamespace(ok=True, message="lancé"), SimpleNamespace(id=len(launched), dag_id=dag_id, run_id="w1", status="suivi en cours", summary="", running=True)
    runner = ChainRunner(tmp_path / "chaines.json", launch, repairer=lambda chain, step, watch: (71, "abc", ""))
    runner.reviewer = main._soft_issues
    monkeypatch.setattr(main, "dag_chains", runner)
    running = runner.start("client-demo", "Client Démo", "snap", ["demo_etl_visit_histo", "demo_etl_site", "demo_etl_firm"], repair=True)
    runner.watch_ended(green("w1"))
    assert running.steps[0].status == "en réparation" and running.steps[0].soft
    c = in_cockpit()
    agent = AgentRun(id=71, slug="_libre", client="Libre", subject="Réparer", branch="", prompt="", started_at=datetime(2026, 11, 12, 9, 0), status="en cours",
                     about="client-demo", category="réparation DAG", title="Réparer demo_etl_visit_histo · Client Démo")
    monkeypatch.setattr(main.claude, "runs", [agent])
    shown = column(c.get(FICHE).text, "en_cours")
    assert "Réparation 1 sur 2 d&#39;une erreur non bloquante (12 lignes non liées par un lien obligatoire)" in shown
    changed = {"committed": [], "loose": []}
    monkeypatch.setattr(main.dag_repair, "committed_files", lambda repo, since: changed["committed"])
    monkeypatch.setattr(main.dag_repair, "uncommitted_changes", lambda repo, before: changed["loose"])
    monkeypatch.setattr(main.dag_repair, "branch", lambda repo: "demo-jalon-3")
    monkeypatch.setattr(main, "_repair_starts", {71: ("demo-jalon-3", {})})
    main._agent_ended(replace(agent, status="terminé", summary="Les visites sans salarié viennent des données.\n\nRÉPARATION : question — faut-il les écarter ?"))
    first = running.steps[0]
    assert first.status == "vert" and first.repair_note == "non réparé, l'enchaînement continue · question : faut-il les écarter ?"
    assert running.running and launched == ["demo_etl_visit_histo", "demo_etl_site"]
    assert "non réparé, l&#39;enchaînement continue" in c.get(f"{FICHE}/en-cours").text  # noté sur son étape, dans la chaîne dépliée

    reports["w1"] = compare
    runner.watch_ended(SimpleNamespace(id=2, dag_id="demo_etl_site", run_id="w1", status="vert", summary="", running=False))
    changed["loose"] = ["src/lib/steps/load.py"]  # l'agent a touché du code partagé sans conclure : pas de suite automatique
    main._repair_starts[71] = ("demo-jalon-3", {})
    main._agent_ended(replace(agent, status="terminé", summary="RÉPARATION : à valider — renommer la clé dans src/lib/steps/load.py"))
    assert not running.running and running.to_validate and launched == ["demo_etl_visit_histo", "demo_etl_site"]


# ------------------------------------------------------------ Bouton « Branche » : la branche du clone de l'orchestrator
def test_the_branch_button_shows_the_clone_branch_and_moves_it_only_when_nothing_uses_the_clone(demo_today, monkeypatch):
    from jarvis.sources import ActionResult  # noqa: F401
    c = in_cockpit()
    assert 'hx-get="/dags/branche?retour=/deploiements/client-demo" hx-trigger="load"' in c.get(FICHE).text  # chargé à part : il interroge git
    monkeypatch.setattr(main.dag_source, "current", lambda: SimpleNamespace(label="demo-jalon-3", version="abc"))
    monkeypatch.setattr(main.dag_source, "running", "")
    monkeypatch.setattr(main.dag_creation, "branches", lambda repo, skip="": [b for b in ["demo-jalon-3", "demo-jalon-2", "autre-sujet"] if b != skip])
    monkeypatch.setattr(main.dag_chains, "chains", [])
    monkeypatch.setattr(main.dag_watch, "watches", [])
    monkeypatch.setattr(main.claude, "runs", [])
    shown = c.get(f"/dags/branche?retour={FICHE}").text
    assert 'Branche <strong class="">demo-jalon-3</strong>' in shown and "l'Airflow local l'exécute" in shown
    assert re.findall(r'name="branche" value="([^"]+)"', shown) == ["demo-jalon-2", "autre-sujet"]  # les autres branches ; pas celle où l'on est
    assert 'placeholder="nouvelle-branche"' in shown and f'name="retour" value="{FICHE}"' in shown and "tes modifications en cours suivent, non commitées." in shown
    assert 'name="retour" value="/"' in c.get("/dags/branche?retour=//ailleurs.exemple").text  # jamais une adresse hors de Jarvis

    moved = []
    monkeypatch.setattr(main.dag_creation, "place_on_branch", lambda repo, name, current: moved.append((name, current)) or (f"sur la branche {name}, qui existait déjà", ""))
    monkeypatch.setattr(main.dag_source, "refresh", lambda force=False: moved.append("catalogue relu"))
    # le clone sert : on ne le déplace pas sous un DAG, un enchaînement ou un agent
    monkeypatch.setattr(main.dag_watch, "watches", [watch(1, 0, "suivi en cours", slug="client-demo")])
    refused = c.post("/dags/branche", data={"branche": "demo-jalon-2", "retour": FICHE})
    assert "Pas maintenant : un DAG suivi tourne encore." in refused.text and not moved and "HX-Refresh" not in refused.headers
    assert "data-ck-menu open" in refused.text and refused.text.count(" disabled") == 4  # le menu reste ouvert sur la raison, boutons éteints
    monkeypatch.setattr(main.dag_watch, "watches", [])
    agent = AgentRun(id=5, slug="_libre", client="Libre", subject="x", branch="", prompt="", started_at=datetime(2026, 11, 12, 9, 0), status="en cours")
    monkeypatch.setattr(main.claude, "runs", [agent])
    assert "Pas maintenant : un agent travaille dans le clone." in c.post("/dags/branche", data={"branche": "demo-jalon-2"}).text
    # Le volet affiché pendant que l'agent travaille se relit seul : rien de neuf tant qu'il travaille, puis son menu, rallumé
    blocked = c.get(f"/dags/branche?retour={FICHE}").text
    waiting = "/dags/branche?retour=/deploiements/client-demo&amp;attente=un%20agent%20travaille%20dans%20le%20clone"
    assert f'hx-get="{waiting}" hx-trigger="every 5s" hx-target="closest .ck-menu" hx-select=".ck-menu"' in blocked
    again = waiting.replace("&amp;", "&")
    assert c.get(again).status_code == 204
    monkeypatch.setattr(main.claude, "runs", [])
    freed = c.get(again)
    assert freed.status_code == 200 and 'class="ck-menu"' in freed.text and "Pas de changement maintenant" not in freed.text and " disabled" not in freed.text
    assert "Jarvis ne place pas le clone sur main" in c.post("/dags/branche", data={"branche": "main"}).text
    assert "Donne un nom de branche." in c.post("/dags/branche", data={"branche": "  "}).text and not moved

    done = c.post("/dags/branche", data={"branche": " demo-jalon-2 ", "retour": FICHE})  # rien ne s'en sert : le clone change, l'écran se recharge
    assert moved == [("demo-jalon-2", "demo-jalon-3"), "catalogue relu"] and done.headers["HX-Refresh"] == "true"
    assert "Clone sur la branche demo-jalon-2, qui existait déjà." in done.text
    monkeypatch.setattr(main.dag_creation, "place_on_branch", lambda repo, name, current: ("", "Impossible de créer la branche x y : nom invalide"))
    failed = c.post("/dags/branche", data={"branche": "x y"})
    assert "Impossible de créer la branche x y" in failed.text and "HX-Refresh" not in failed.headers

    monkeypatch.setattr(main.dag_source, "current", lambda: SimpleNamespace(label="main", version="abc"))  # sur une branche principale : signalé
    on_main = c.get("/dags/branche").text
    assert 'Branche <strong class="is-off">main</strong>' in on_main and "rien n'y est créé ni corrigé d'ici" in on_main
    monkeypatch.setattr(main.dag_source, "current", lambda: None)  # pas de clone : on dit où le régler
    missing = c.get("/dags/branche").text
    assert 'class="is-off">aucune</strong>' in missing and 'href="/reglages#ORCHESTRATOR_DIR"' in missing and 'name="branche"' not in missing
    assert "Clone de l&#39;orchestrator introuvable." in c.post("/dags/branche", data={"branche": "x"}).text


def test_the_chain_form_says_on_which_branch_the_fixes_go_and_the_branches_come_from_the_clone(demo_today, monkeypatch, tmp_path):
    import subprocess

    from jarvis import dag_creation
    d = replace(main.fiches.get_deployment("client-demo"), orchestrator=["demo"])
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d)
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: [DagChoice("demo_etl_firm", "demo", "etl", "", ("firm",))])
    monkeypatch.setattr(main.dag_catalogue, "ced_for", lambda customers, path=None: [])
    monkeypatch.setattr(main.airflow, "last_runs", lambda dag_ids: None)
    status = main.dag_source.status(main.dag_catalogue.CATALOGUE)
    monkeypatch.setattr(main.dag_source, "status", lambda versioned: {**status, "local": True, "label": "demo-jalon-3"})
    c = in_cockpit()
    page = c.get(f"{FICHE}/dags").text
    assert "Les correctifs vont sur la PR de <code>demo-jalon-3</code>." in page
    assert 'hx-get="/dags/branche?retour=/deploiements/client-demo/dags"' in page  # le bouton « Branche » est aussi sur cette page
    monkeypatch.setattr(main.dag_source, "status", lambda versioned: {**status, "local": True, "label": "main"})
    assert "Le clone est sur main : aucune réparation ne partira." in c.get(f"{FICHE}/dags").text

    # les branches proposées : les 5 dernières utilisées du clone (où l'on s'est placé en dernier), sans les branches principales
    git = lambda *args: subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "init")
    for n in range(1, 9):  # huit branches créées l'une après l'autre : sujet-8 est la dernière utilisée
        git("switch", "-qc", f"sujet-{n}")
    git("branch", "jamais-utilisee")
    git("switch", "-q", "sujet-2")  # on revient sur une ancienne : elle repasse en tête
    git("switch", "-q", "main")
    git("branch", "-D", "sujet-7")  # supprimée depuis : plus proposée
    assert dag_creation.branches(tmp_path) == ["sujet-2", "sujet-8", "sujet-6", "sujet-5", "sujet-4"]
    assert dag_creation.branches(tmp_path, skip="sujet-2") == ["sujet-8", "sujet-6", "sujet-5", "sujet-4", "sujet-3"]  # sans celle où l'on est : cinq autres
    assert "main" not in dag_creation.branches(tmp_path) and len(dag_creation.branches(tmp_path)) == dag_creation.BRANCHES_SHOWN == 5
    assert dag_creation.branches(tmp_path / "absent") == []


def test_the_stage_bar_no_longer_links_to_the_injections_tab(demo_today):
    """Bouton « Injections » de la barre de l'étape retiré (demande du 2026-12-22) : la colonne « Injections » et la page
    « Tous les DAGs » suffisent."""
    assert all(label != "Injections" for stage in cockpit.STAGES for label, _ in stage.links)
    for key in ("construction", "mise-en-production"):
        bar = in_cockpit().get(f"{FICHE}?etape={key}").text.split('class="ck-stage-pick ck-stage-menu"', 1)[1].split("</details>", 1)[0]
        assert 'href="/deploiements/client-demo/injections"' not in bar and "Résumé et historique" in bar  # les raccourcis sont dans le menu de l'étape


# ------------------------------------------------------------ Groupes de ressources de l'orchestrator
def test_the_chain_panel_can_tell_a_dag_already_covered_by_a_checked_group(demo_today, monkeypatch):
    d = replace(main.fiches.get_deployment("client-demo"), orchestrator=["demo"])
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d)
    choices = [DagChoice("demo_etl_firm", "demo", "etl", "", ("firm",)), DagChoice("demo_etl_group_base", "demo", "etl_group", "base", ("firm", "firm_status"))]
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: choices)
    monkeypatch.setattr(main.dag_catalogue, "ced_for", lambda customers, path=None: [])
    monkeypatch.setattr(main.airflow, "last_runs", lambda dag_ids: None)
    page = in_cockpit().get(f"{FICHE}/dags").text
    # chaque ligne dit les DAGs dont elle fait déjà le travail : dags.js prévient quand les deux sont cochés
    assert 'data-dag="demo_etl_firm"' in page and 'data-dag="demo_etl_group_base"' in page
    assert "data-dg-dups hidden" in page and "Retirer les doublons" in page and "dags.js?v=" in page
    assert re.findall(r'data-covers="([^"]+)"', page) == ["demo_etl_firm"]  # le groupe fait déjà son travail, pas l'inverse
    kinds = [dag_page.DagEntry(kind, "c", kind, "x", ("firm",)) for kind in ("transform_and_load", "etl", "transform_and_load-group", "etl_group")]
    assert dag_page.covers(kinds) == {"transform_and_load": [], "etl": ["transform_and_load"], "transform_and_load-group": ["transform_and_load"],
                                      "etl_group": ["transform_and_load", "etl", "transform_and_load-group"]}
    assert dag_page.covers([replace(kinds[0], resources=()), replace(kinds[1], resources=())])["etl"] == []  # sans ressource connue, rien à dire


def test_a_group_dag_runs_all_its_resources_so_each_one_is_checked_before_launching(demo_today, monkeypatch):
    """Un DAG de groupe traite toutes ses ressources, pas seulement celles dont on voit la ligne : avant de le lancer, Jarvis
    dit ce qui cloche pour chacune (Non concerné, sans carte, déjà terminée, d'un jalon plus tardif, dépendance pas prête)
    et le rappelle dans la confirmation. Un lancement qui chevauche un run en cours est refusé."""
    demo = main.fiches.get_deployment("client-demo")
    cards = [injection("Adhérents", 0xD01, "firm", "Terminé", J1), injection("Contrats", 0xD02, "employment_contract", "À faire", J1),
             injection("Visites", 0xD03, "visit_histo", "En cours", J4), injection("Documents", 0xD04, "visit_document", "À faire", J12),
             injection("Salariés", 0xD05, "employee", "En cours", J1)]
    d = replace(demo, orchestrator=["demo"], actions=cards, not_concerned=["vaccine"])
    group = SimpleNamespace(resources=("firm", "visit_histo", "visit_document", "vaccine", "exposure"), has_etl=True)
    needs = {"visit_histo": {"employee", "firm"}, "visit_document": {"visit_histo"}, "exposure": {"employee"}}
    risks = cockpit.group_risks(d, group.resources, group.has_etl, needs)
    assert risks == [
        "vaccine : marquée « Non concerné » pour ce client dans Notion, mais le groupe l'injecte quand même",
        "exposure : aucune carte d'injection dans Notion, rien ne dit si elle est attendue",
        "firm : déjà terminée, le groupe la réinjecte",
        "visit_histo (jalon 4), visit_document (jalon 12) : de jalons plus tardifs que le reste du groupe (jalon 1)",
        "employee n'est pas terminée, et visit_histo, exposure en ont besoin : des lignes risquent de ne pas se lier"]
    # un groupe sans ETL, et un groupe sans rien à signaler
    only_tl = SimpleNamespace(resources=("employee",), has_etl=False)
    assert cockpit.group_risks(d, only_tl.resources, only_tl.has_etl, {}) == ["ce groupe n'a pas d'ETL, seulement un transform & load : rien n'est extrait, il relit les fichiers du dernier extract"]
    clean = SimpleNamespace(resources=("employee", "employment_contract"), has_etl=True)
    assert cockpit.group_risks(d, clean.resources, clean.has_etl, {"employment_contract": {"employee", "firm"}}) == []

    # « Non concerné » : relevé à la lecture de la fiche, là où ces cartes sont écartées
    from jarvis.sources.fiches import _not_concerned
    data = {"actions": [{"injection": True, "status": "Non concerné", "resources": ["vaccine", "firm"]}, {"injection": True, "status": "À faire", "resources": ["firm"]},
                        {"injection": False, "status": "Non concerné", "resources": ["site"]}]}
    assert _not_concerned(data) == ["vaccine"]  # firm a aussi une carte attendue ; site n'est pas une injection

    # à l'écran : les points sous le groupe, et dans la confirmation du lancement
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d)
    choices = [DagChoice("demo_etl_group_medical", "demo", "etl_group", "medical", ("firm", "visit_histo", "visit_document", "vaccine", "exposure")),
               DagChoice("demo_etl_visit_histo", "demo", "etl", "", ("visit_histo",)), DagChoice("demo_etl_employee", "demo", "etl", "", ("employee",))]
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: [c for c in choices if resources is None or set(c.resources) & set(resources)])
    monkeypatch.setattr(main.dag_catalogue, "known_dag", lambda customers, dag_id, path=None: True)
    monkeypatch.setattr(main.dag_catalogue, "dependencies", lambda path=None: needs)
    c = in_cockpit()
    shown = c.get(f"{FICHE}/a-faire/injections?injections=groupes&jalon=toutes&ouvert=demo.medical").text
    assert "vaccine : marquée « Non concerné »" in shown and "exposure : aucune carte" in shown

    # deux DAGs ne chargent pas la même ressource en même temps sur le même environnement
    launched = []
    monkeypatch.setattr(main, "_launch", lambda dag_id, env, d=None, card="", prod_authorized=False: launched.append(dag_id) or main.ActionResult(True, "lancé", False))
    monkeypatch.setattr(main.dag_watch, "watches", [replace(watch(7, 0, "suivi en cours", slug="client-demo"), dag_id="demo_etl_visit_histo", padoa_env="snap")])
    refused = c.post("/actions/injection/client-demo", data={"dag_id": "demo_etl_group_medical", "padoa_env": "snap", "card": "groupe medical"}).text
    assert "demo_etl_visit_histo tourne déjà sur snap et traite aussi visit_histo : attends sa fin (suivi #7)" in refused and not launched
    c.post("/actions/injection/client-demo", data={"dag_id": "demo_etl_group_medical", "padoa_env": "recette"})  # un autre environnement : rien ne se chevauche
    c.post("/actions/injection/client-demo", data={"dag_id": "demo_etl_employee", "padoa_env": "snap"})  # une autre ressource
    assert launched == ["demo_etl_group_medical", "demo_etl_employee"]


# ---- Chiffres et textes de l'écran d'un client

def test_two_milestones_with_the_same_number_each_have_their_address():
    twin = f"{J4} bis"
    d = Deployment(slug="x", client="X", software="Logiciel", actions=[injection("Visites", 1, "visit_histo", "À faire", J4),
                   injection("Vaccins", 2, "vaccine_injection", "À faire", twin, owners=[ME]), injection("Adhérents", 3, "firm", "À faire", J1)])
    refs = {g.name: g.ref for g in cockpit.injection_milestones(d, {})}
    assert refs[J1] == "1" and refs[J4] == "4" and refs[twin] not in ("4", J4)  # une adresse « ?jalon=4 » gardée continue de marcher
    assert re.fullmatch(r"[a-z0-9-]+", refs[twin]) and cockpit.milestone_group(d, refs[twin]).name == twin and cockpit.milestone_group(d, "4").name == J4


def test_a_client_without_dates_is_told_its_real_stage(demo_today, monkeypatch):
    demo = main.fiches.get_deployment("client-demo")
    ready = replace(demo, milestones={}, configured=True, notion_url="https://notion.test/x", orchestrator=["demo"], synced_at="01/11/2026 09:00")
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: ready)
    page = in_cockpit().get(FICHE).text
    assert "Étape 2 sur 5" in page and "Aucun jalon lu dans Notion : le projet reste à cette étape." in page and "au cadrage" not in page
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: replace(ready, orchestrator=[]))
    page = in_cockpit().get(FICHE).text
    assert "Étape 1 sur 5" in page and "le projet reste à cette étape" in page


def test_owners_read_from_notion_show_on_the_client_screen(demo_today, monkeypatch):
    demo = main.fiches.get_deployment("client-demo")
    a = Action(title="Valider les statuts", status="En cours", teams=["INTE"], owners=["Alex Martin", "Inconnu (0a1b2c3d)"], notion_url=f"https://www.notion.so/x-{77:032x}")
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: replace(demo, actions=[a]))
    assert "En cours · Alex Martin, Inconnu (0a1b2c3d)" in in_cockpit().get(f"{FICHE}?etape=construction").text


def test_the_number_of_open_actions_is_the_number_of_lines_it_opens(demo_today, monkeypatch):
    demo = main.fiches.get_deployment("client-demo")
    actions = [Action(title="En cours", status="En cours", teams=["OPS"]), Action(title="Sans date", status="À faire", teams=["OPS"]),
               Action(title="Finie", status="Terminé", teams=["OPS"]), *INJECTIONS]
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: replace(demo, actions=actions))
    c = in_cockpit()
    page = c.get(f"{FICHE}?etape=construction").text
    href, count = re.search(r'href="([^"]*/actions[^"]*)"[^>]*>Toutes les équipes : (\d+) actions ouvertes', page).groups()
    listed = c.get(href.replace("&amp;", "&")).text
    lines = re.findall(r'<article class="ck-strip [^"]*"([^>]*)>', listed)
    assert int(count) == 2 == sum("hidden" not in line for line in lines) and len(lines) == len(actions)
    assert 'class="active" data-view="actions.tous:ouvertes"' in listed
    board = c.get(href.replace("&amp;", "&") + "&vue=kanban").text
    assert sum("hidden" not in tag for tag in re.findall(r'<article class="kb-card"[^>]*>', board)) == 2
    assert f'{FICHE}/actions?tous=ouvertes' in c.get(f"{FICHE}?etape=apres").text  # le bilan ouvre la même liste


def test_one_card_is_not_written_in_the_plural(demo_today, monkeypatch):
    demo = main.fiches.get_deployment("client-demo")
    one = replace(demo, actions=[INJECTIONS[1]], retours=demo.retours[:1], injection_counts={"En cours": 1})
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: one)
    c = in_cockpit()
    text = lambda path: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c.get(path).text))
    assert "0 sur 1 terminée " in text(f"{FICHE}?jalon=4") and "0 sur 1 carte " in text(f"{FICHE}?etape=cadrage")
    assert re.search(r"Recette \d ouvert sur 1 ", text(f"{FICHE}/recette")) and "1 terminés" not in text(f"{FICHE}/synthese")
    c.cookies.set("jarvis_interface", "classique")
    summary = text(f"{FICHE}/synthese")
    assert "· 1 carte " in summary and "· 1 retour " in summary and "1 cartes" not in summary and "1 retours" not in summary


def test_a_bar_never_says_done_while_something_is_left():
    bar = main.templates.env.get_template("_charts.html").module.segbar("Injections", {"todo": 1, "done": 249}, "cartes")
    assert "<strong>99 %</strong> terminé" in bar and "100 %" not in bar and "· 250 cartes" in bar
    assert "<strong>100 %</strong> terminé" in main.templates.env.get_template("_charts.html").module.segbar("Injections", {"todo": 0, "done": 3}, "cartes")


def test_only_failures_nothing_has_settled_since_are_recent():
    failed = "en échec ou incomplet"
    w = lambda i, hours, status, dag="dag", env="snap": replace(watch(i, 0, status, slug="client-demo"), dag_id=dag, padoa_env=env, started_at=NOW_FIXED - timedelta(hours=hours), ended_at=NOW_FIXED - timedelta(hours=hours) + timedelta(minutes=5))
    NOW_FIXED = datetime(2026, 12, 29, 12, 0)
    runs = [w(1, 5, failed), w(2, 1, "vert"), w(3, 3, failed, env="recette"), w(4, 2, failed, "autre"), w(5, 24 * 9, failed, "vieux"), w(6, 1, "DAG arrêté", "stop"), replace(w(7, 1, failed, "ailleurs"), slug="x")]
    assert [x.id for x in dag_page.recent_failures(runs, "client-demo", now=NOW_FIXED)] == [4, 3]  # relancé vert, trop vieux, arrêté à la main, autre client : non
    elsewhere = dag_page.DagEntry("autre", "demo", "etl", "autre", runs=[runs[3]], airflow={"state": "success", "run_id": "ailleurs", "env": "snap"})
    assert [x.id for x in dag_page.recent_failures(runs, "client-demo", [elsewhere], NOW_FIXED)] == [3]  # reverdi hors de Jarvis
    assert [dag_page.state_word(s) for s in ("vert", failed, "DAG arrêté", "arrêté", "suivi en cours", "non lancé")] == ["Réussi", "En échec", "Arrêté", "Suivi interrompu", "En cours", "Non lancé"]
    assert dag_page.state_word(failed, f"⚠️ {dag_page.INCOMPLETE}") == "Réussi, incomplet"


def test_a_recent_failure_heads_the_dags_page_and_the_card_of_its_resource(demo_today, monkeypatch):
    d = replace(main.fiches.get_deployment("client-demo"), orchestrator=["demo"])
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d)
    choices = [DagChoice("demo_etl_firm", "demo", "etl", "", ("firm",)), DagChoice("demo_etl_site", "demo", "etl", "", ("site",))]
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: [c for c in choices if resources is None or set(c.resources) & set(resources)])
    monkeypatch.setattr(main.dag_catalogue, "ced_for", lambda customers, path=None: [])
    monkeypatch.setattr(main.airflow, "last_runs", lambda dag_ids: None)
    monkeypatch.setattr(main.dag_watch, "watches", [replace(watch(9, 0, "en échec ou incomplet", slug="client-demo"), dag_id="demo_etl_firm", summary="❌ Colonne absente", started_at=datetime.now(), ended_at=datetime.now()),
                                                    replace(watch(8, 0, "suivi en cours", slug="client-demo"), dag_id="demo_etl_site", padoa_env="snap")])
    c = in_cockpit()
    page = c.get(f"{FICHE}/dags?stack=snap").text
    assert page.index("Échec récent") < page.index("❌ Colonne absente") < page.index("data-dg-row") and f'href="{FICHE}">←' not in page
    shown = card(c, "ressource", "firm").text
    assert "❌ Colonne absente" in shown and shown.index("❌ Colonne absente") < shown.index("Derniers runs")
    # « En cours » à la place de « Lancer », seulement sur la stack où il tourne
    busy = lambda stack: {dag: state[4] for dag, state in c.get(f"{FICHE}/dags/etats?stack={stack}").json().items()}
    assert busy("snap") == {"demo_etl_firm": False, "demo_etl_site": True} and busy("recette")["demo_etl_site"] is False
    assert re.findall(r'data-dag="(\w+)"[^>]* data-busy', page) == ["demo_etl_site"] and "data-busy" not in c.get(f"{FICHE}/dags?stack=recette").text


def test_an_authorization_shows_only_on_the_card_it_concerns(demo_today, monkeypatch):
    from jarvis.sources.claude_runner import Ask
    creation = AgentRun(id=7, slug="_libre", client="Libre", subject="x", branch="", prompt="", started_at=datetime.now(), status="en cours", about="client-demo",
                        category="création DAG", title="Créer le DAG · Client Démo · amt_task")
    monkeypatch.setattr(main.claude, "runs", [creation, replace(creation, id=8, category="réparation DAG", title="Réparer demo_firm · Client Démo")])
    monkeypatch.setattr(main.claude, "pending", lambda run: [Ask(f"a{run.id}", "Bash", {"command": "make"})])
    c = in_cockpit()
    asked = lambda *ref: set(re.findall(r"/autorisations/(\d+)/a\d", card(c, *ref).text))
    assert (asked("ressource", "amt_task"), asked("ressource", "visit_histo"), asked("reparations", "toutes"), asked("agent", "7")) == ({"7"}, set(), {"8"}, {"7"})
    assert "pour=ressource/amt_task" in card(c, "ressource", "amt_task").text  # sa relecture et sa réponse gardent la même limite
    assert set(re.findall(r"/autorisations/(\d+)/a\d", c.post(f"{FICHE}/autorisations/7/a7?carte=1&pour=agent/7", data={"choix": "oui"}).text)) == {"7"}
    assert set(re.findall(r"/autorisations/(\d+)/a\d", c.get(f"{FICHE}/autorisations").text)) == {"7", "8"}  # l'écran du client, lui, les montre toutes
    # un nom qui commence pareil n'est pas la même ressource ; une création groupée, dont le titre ne nomme personne, se reconnaît à _dag_builds
    d = main.fiches.get_deployment("client-demo")
    assert [main._creates(d, replace(creation, title="Créer le DAG · Client Démo · firm"), name) for name in ("firm", "firm_status")] == [True, False]
    monkeypatch.setattr(main.claude, "runs", [replace(creation, title="Créer 2 DAGs · Client Démo")])
    monkeypatch.setattr(main, "_dag_builds", {("client-demo", "amt_task"): 7, ("client-demo", "visit_histo"): 7})
    assert (asked("ressource", "amt_task"), asked("ressource", "visit_histo"), asked("ressource", "firm")) == ({"7"}, {"7"}, set())


def test_the_home_page_survives_a_request_answered_while_it_is_built(demo_today, monkeypatch):
    from jarvis.sources.claude_runner import Ask
    monkeypatch.setattr(main.claude, "runs", [AgentRun(id=7, slug="_libre", client="Libre", subject="x", branch="", prompt="", started_at=datetime.now(), status="en cours",
                                                       about="client-demo", category="création DAG", title="Créer le DAG · Client Démo · amt_task")])
    reads = iter([[Ask("a7", "Bash", {"command": "make"})]])
    monkeypatch.setattr(main.claude, "pending", lambda run: next(reads, []))
    assert main._waiting([]) == []


def test_answering_an_agent_from_its_card_stays_on_the_card(demo_today, monkeypatch):
    from jarvis.sources import ActionResult
    questions = '<questions>{"questions": [{"question": "Garder les dates vides ?", "options": [{"libelle": "Oui"}, {"libelle": "Non"}]}]}</questions>'
    monkeypatch.setattr(main.claude, "runs", [AgentRun(id=1, slug="client-demo", client="Client Démo", subject="retour R-01", branch="b", prompt="", started_at=datetime.now(),
                                                       ended_at=datetime.now(), status="question en attente", summary="Vu. " + questions)])
    said = []
    monkeypatch.setattr(main.claude, "reply", lambda run_id, text: said.append(text) or ActionResult(True, "Agent #1 reparti.", False, "1"))
    c = in_cockpit()
    shown = card(c, "agent", 1).text
    assert "Garder les dates vides" in shown and shown.count('name="choix_1"') == 3 and 'name="reponse_1"' in shown
    stayed = c.post("/agents/1/repondre?carte=1", data={"choix_1": "2", "reponse_1": "sauf 2020"})
    assert "Agent #1 reparti." in stayed.text and "HX-Redirect" not in stayed.headers and "option « Non » · sauf 2020" in said[0]
    assert c.post("/agents/1/repondre", data={"choix_1": "1"}).headers["HX-Redirect"] == "/agents/1"  # depuis sa page : comme avant
